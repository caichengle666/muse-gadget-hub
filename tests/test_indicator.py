"""The indicator's logic (indicator.py) and its Android backend."""
from pathlib import Path

import pytest

from musegadget import indicator
from musegadget.executor import Executor
from musegadget.platforms.android import droid, droidcmds, droidguard, droidindicator

HUB = Path(__file__).resolve().parents[1] / "android/app/src/main/java/com/musegadget/hub"


class Backend:
    def __init__(self):
        self.calls = []

    def show(self, text):
        self.calls.append(("show", text))
        return {"shown": True, "degraded": ""}

    def hide(self):
        self.calls.append(("hide",))
        return {"hidden": True}


class Timers:
    """threading.Timer stand-in: fired by hand (the 2 s pass when the test says so)."""

    def __init__(self):
        self.made = []

    def __call__(self, seconds, fn):
        timers = self

        class T:
            daemon = False
            cancelled = False

            def start(self):
                timers.made.append(self)

            def cancel(self):
                self.cancelled = True

            def fire(self):
                if not self.cancelled:
                    fn()
        t = T()
        t.seconds = seconds
        return t

    def run_due(self):
        for t in list(self.made):
            t.fire()


@pytest.fixture
def ind(state):
    backend, timers = Backend(), Timers()
    return indicator.Indicator(backend, enabled=True, timer=timers), backend, timers


TAP = ("input.touch", {"x": 1, "y": 1})


def test_action_shows_and_hides_two_seconds_after(ind):
    i, backend, timers = ind
    i.action_started(*TAP)
    assert backend.calls == [("show", "点击")] and i.state()["visible"]
    i.action_finished(*TAP)
    assert backend.calls[-1] == ("show", "点击")             # still up
    assert timers.made[-1].seconds == indicator.HIDE_AFTER_S == 2.0
    timers.run_due()
    assert backend.calls[-1] == ("hide",) and not i.state()["visible"]


def test_back_to_back_actions_do_not_flicker(ind):
    i, backend, timers = ind
    for _ in range(3):
        i.action_started(*TAP)
        i.action_finished(*TAP)
    i.action_started("app.start", {"package": "com.x"})
    timers.run_due()                    # earlier hides were cancelled by the next action
    assert ("hide",) not in backend.calls
    assert backend.calls == [("show", "点击"), ("show", "打开应用『com.x』")]   # same line: no redraw
    i.action_finished("app.start", {"package": "com.x"})
    timers.run_due()
    assert backend.calls[-1] == ("hide",)


def test_read_only_commands_never_show(ind):
    i, backend, timers = ind
    for command, params in (("screen.capture", {}), ("ui.tree", {}), ("ui.find", {"text": "x"}),
                            ("screen.ocr", {}), ("ui.act", {"action": "get_text", "ref": 1})):
        i.action_started(command, params)
        i.action_finished(command, params)
    assert backend.calls == [] and timers.made == []


@pytest.mark.parametrize("command, params", [
    ("input.keyboard", {"text": "我的密码 hunter2"}),
    ("ui.act", {"action": "set_text", "text": "hunter2", "ref": 3}),
    ("clipboard.set", {"text": "hunter2"}),
])
def test_typed_text_never_shown(ind, command, params):
    i, backend, _ = ind
    i.action_started(command, params)
    shown = backend.calls[-1][1]
    assert "hunter2" not in shown
    if command != "clipboard.set":
        assert shown == "输入文本（{} 字）".format(len(params["text"]))


def test_off_creates_nothing_and_can_be_switched(state):
    backend, timers = Backend(), Timers()
    i = indicator.Indicator(backend, enabled=False, timer=timers)
    i.action_started(*TAP)
    i.action_finished(*TAP)
    i.show("x")
    assert backend.calls == [] and i.status() == "off"
    assert i.set_enabled(True)["enabled"] is True
    i.action_started(*TAP)
    assert backend.calls == [("show", "点击")] and i.status() == "on"
    i.set_enabled(False)
    assert backend.calls[-1] == ("hide",)
    assert indicator.load_enabled() is False                  # saved: indicator.enabled


def test_setting_defaults_on_and_env_turns_it_off(state, monkeypatch):
    assert indicator.load_enabled() is True
    monkeypatch.setenv(indicator.ENV, "0")
    assert indicator.load_enabled() is False


def test_backend_failure_degrades_never_fails(ind):
    i, backend, _ = ind

    def boom(text):
        raise RuntimeError("bad token")
    backend.show = boom
    i.action_started(*TAP)              # no exception
    assert i.status() == "degraded" and "bad token" in i.state()["degraded"]
    backend.show = lambda text: {"shown": False, "degraded": "BadToken: gone"}
    i.show("again")
    assert i.status() == "degraded"
    backend.show = lambda text: {"shown": True, "degraded": ""}
    i.show("ok now")
    assert i.status() == "on"


def test_executor_drives_the_indicator_and_device_indicator(state, monkeypatch):
    backend, timers = Backend(), Timers()
    i = indicator.Indicator(backend, enabled=True, timer=timers)
    monkeypatch.setattr(indicator, "INDICATOR", i)
    calls = []
    droid.use(lambda op, args: calls.append(op) or ({"windows": []} if op == "windows" else {"done": True}))
    droidguard.forget_cache()
    try:
        ex = Executor(windows=False, android=True)
        assert ex.run("input.keyboard", {"text": "abc", "check_foreground": False})["ok"]
        assert backend.calls == [("show", "输入文本（3 字）")]
        timers.run_due()
        assert backend.calls[-1] == ("hide",)
        ex.run("clipboard.get", {})
        assert len(backend.calls) == 2                      # read-only: nothing
        out = ex.run("device.indicator", {"enabled": False})
        assert out["ok"] and out["payload"]["enabled"] is False and out["payload"]["status"] == "off"
        assert ex.run("device.indicator", {})["payload"]["enabled"] is False
        assert not ex.run("device.indicator", {"enabled": "no"})["ok"]
        assert ex.run("device.health", {})["payload"]["indicator"] == "off"
        assert "device.indicator" in ex.builtins
    finally:
        droid.use(None)


def test_android_backend_calls_the_app(monkeypatch):
    calls = []
    droid.use(lambda op, args: calls.append((op, args)) or {"shown": True})
    try:
        b = droidindicator.Backend()
        b.show("点击")
        b.hide()
    finally:
        droid.use(None)
    assert calls == [("indicator_show", {"title": "Muse 正在操作", "text": "点击"}), ("indicator_hide", {})]
    assert "indicator_show" not in droid.ACTION_OPS and "indicator_show" not in droid.READ_OPS


def test_overlay_source_meets_the_rules():
    s = (HUB / "Indicator.kt").read_text(encoding="utf-8")
    assert "TYPE_ACCESSIBILITY_OVERLAY" in s and "FLAG_NOT_TOUCHABLE" in s and "FLAG_NOT_FOCUSABLE" in s
    assert "BadTokenException" in s and "InvalidDisplayException" in s
    assert "IMPORTANT_FOR_ACCESSIBILITY_NO_HIDE_DESCENDANTS" in s and "SYSTEM_ALERT_WINDOW" not in s
    assert s.startswith("// Copyright 2026 notef")
    bridge = (HUB / "Bridge.kt").read_text(encoding="utf-8")
    assert '"screenshot" -> Indicator.hiddenForCapture' in bridge
    acc = (HUB / "MuseAccessibility.kt").read_text(encoding="utf-8")
    assert "Indicator.ROOT_CLASS) return" in acc          # never a person (HumanInput)
    manifest = (HUB.parents[3] / "AndroidManifest.xml").read_text(encoding="utf-8")
    assert "SYSTEM_ALERT_WINDOW" not in manifest
