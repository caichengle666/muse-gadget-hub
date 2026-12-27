"""Android: what was taken from MuseDive for Android (typing three ways, clicks through the
node, the screen read safely, the owner's pause and payment apps) and the indicator."""
from pathlib import Path

import pytest

from musegadget import host, textlen
from musegadget.platforms.android import droid, droidcmds, droidguard
from musegadget.platforms.android.droid import DroidError

ROOT = Path(__file__).resolve().parents[1]
HUB = ROOT / "android/app/src/main/java/com/musegadget/hub"
APP = "com.example.notes"


def window(package, wid=1, active=True, kind="app", bounds=(0, 0, 1080, 2400), layer=1):
    return {"id": wid, "type": kind, "package": package, "title": package, "bounds": list(bounds),
            "layer": layer, "active": active}


class FakeBridge:
    def __init__(self):
        self.calls = []
        self.front = APP
        self.extra = []
        self.answers = {}

    def __call__(self, op, args):
        if op == "windows" and "windows" not in self.answers:
            return {"windows": ([window(self.front)] if self.front else []) + self.extra}
        self.calls.append((op, args))
        answer = self.answers.get(op, {"done": True})
        return answer(args) if callable(answer) else answer

    def ops(self, name):
        return [a for op, a in self.calls if op == name]


@pytest.fixture
def bridge(monkeypatch, state):
    monkeypatch.setattr(host, "WINDOWS", False)
    monkeypatch.setattr(host, "ANDROID", True)
    fake = FakeBridge()
    droid.use(fake)
    droidcmds.TARGET.clear()
    droidguard.forget_cache()
    yield fake
    droid.use(None)
    droidcmds.TARGET.clear()
    droidguard.forget_cache()


def src(name):
    return (HUB / name).read_text(encoding="utf-8")


# --- 10: characters as a person counts them -----------------------------------------

@pytest.mark.parametrize("text, n", [
    ("", 0), ("abc", 3), ("你好", 2), ("か\u3099", 1), ("が", 1), ("e\u0301", 1),
    ("👍🏽", 1), ("👨‍👩‍👧", 1), ("🇨🇳🇯🇵", 2), ("1\ufe0f\u20e3", 1), ("a\r\nb", 3), ("❤️", 1),
])
def test_grapheme_count(text, n):
    assert textlen.count(text) == n


def test_typing_label_shows_length_never_text():
    label = textlen.typing_label("密码 hunter2")
    assert label == "输入文本（10 字）" and "hunter2" not in label


# --- 1: typing three ways -------------------------------------------------------------

def test_keyboard_passes_method_and_logs_no_text(bridge, caplog):
    bridge.answers["type"] = {"typed": 6, "chars": 6, "method": "paste", "verified": True}
    caplog.set_level("INFO")
    out = droidcmds.keyboard({"text": "secret", "method": "paste", "check_foreground": False})
    assert out["method"] == "paste" and bridge.ops("type")[-1] == {"text": "secret", "method": "paste"}
    assert "输入文本（6 字）" in caplog.text and "secret" not in caplog.text
    droidcmds.keyboard({"text": "x", "check_foreground": False})
    assert "method" not in bridge.ops("type")[-1]          # auto: the app's own order
    with pytest.raises(DroidError, match="method must be one of"):
        droidcmds.keyboard({"text": "x", "method": "hid", "check_foreground": False})


def test_typed_text_not_read_back_is_unknown(bridge):
    from musegadget.executor import Executor
    bridge.answers["type"] = {"typed": 2, "chars": 2, "method": "paste", "verified": False, "stage": "verify"}
    out = Executor(windows=False, android=True).run("input.keyboard", {"text": "hi", "check_foreground": False})
    assert out["payload"]["outcome"] == "unknown" and out["payload"]["outcome_reason"] == "readback_mismatch"
    bridge.answers["type"] = {"typed": 2, "chars": 2, "method": "set_text", "verified": True}
    out = Executor(windows=False, android=True).run("input.keyboard", {"text": "hi", "check_foreground": False})
    assert out["payload"]["outcome"] == "done" and out["payload"]["outcome_reason"] == "confirmed"


def test_text_entry_source_follows_the_three_steps():
    s = src("TextEntry.kt")
    assert s.startswith("// Copyright 2026 notef") and "SPDX-License-Identifier: Apache-2.0" in s
    assert s.index("SET_TEXT -> setText") < s.index("PASTE -> paste") < s.index("else -> imeCommit")
    assert "if (m != SET_TEXT || field.password) return result" in s          # no retry after paste/ime
    assert "field.password && field.text.isNotEmpty()" in s                    # filled password: no set_text
    assert "EXTRA_IS_SENSITIVE" in s and "Build.VERSION.SDK_INT >= 33" in s
    assert "cm.setPrimaryClip(o) else clear(cm)" in s                         # user's clip back, else cleared
    assert "ACTION_IME_ENTER" in s and s.index("ime_enter_action") < s.index("ime_key")
    assert "FOCUS_WAIT_MS = 1_000L" in s
    xml = (ROOT / "android/app/src/main/res/xml/accessibility.xml").read_text(encoding="utf-8")
    assert "flagInputMethodEditor" in xml


# --- 5: clicks through the node ---------------------------------------------------------

def test_tap_on_ref_lets_the_app_use_the_click_action(bridge):
    bridge.answers["center"] = {"x": 70, "y": 80, "snapshot": 1}
    bridge.answers["gesture"] = {"done": True, "method": "click_action"}
    out = droidcmds.touch({"ref": 4, "check_foreground": False})
    assert out["method"] == "click_action" and bridge.ops("gesture")[-1]["ref"] == 4
    droidcmds.touch({"x": 5, "y": 5, "check_foreground": False})
    assert "ref" not in bridge.ops("gesture")[-1]
    droidcmds.touch({"ref": 4, "action": "long", "check_foreground": False})
    assert "ref" not in bridge.ops("gesture")[-1]                     # only a plain tap


def test_click_source_prefers_covering_ancestor_and_holds_30ms():
    s = src("MuseAccessibility.kt")
    assert "clickableAncestor" in s and "r.contains(box.centerX(), box.centerY())" in s
    assert 'method = "click_action"' in s and 'method = "gesture"' in s
    assert "MIN_PRESS_MS = 30L" in s
