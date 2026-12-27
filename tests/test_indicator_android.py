"""The indicator's Android backend (droidindicator) on the shared indicator logic."""
from pathlib import Path

from musegadget import indicator
from musegadget.executor import Executor
from musegadget.platforms.android import droid, droidguard, droidindicator

HUB = Path(__file__).resolve().parents[1] / "android/app/src/main/java/com/musegadget/hub"


class Timers:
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


def test_android_typing_shows_length_then_hides_and_device_indicator(state):
    timers = Timers()
    ind = indicator.Indicator(timer_factory=timers, enabled=True)
    old = indicator.set_default(ind)
    calls = []

    def app(op, args):
        calls.append((op, dict(args)))
        return {"windows": []} if op == "windows" else {"done": True, "acted": True, "shown": True}
    droid.use(app)
    droidguard.forget_cache()
    try:
        droidindicator.install()
        ex = Executor(windows=False, android=True)
        assert ex.run("input.keyboard", {"text": "a😀b", "check_foreground": False})["ok"]
        shows = [a for op, a in calls if op == "indicator_show"]
        assert shows and shows[-1]["text"] == "输入文本（3 字）" and "a😀b" not in str(shows)
        timers.run_due()
        assert calls[-1][0] == "indicator_hide"
        n = len(calls)
        ex.run("clipboard.get", {})
        assert not [op for op, _ in calls[n:] if op.startswith("indicator_")]   # read-only: nothing
        assert ex.run("device.health", {})["payload"]["indicator"]["state"] == "on"
        out = ex.run("device.indicator", {"enabled": False})
        assert out["ok"] and out["payload"]["enabled"] is False
        assert not ex.run("device.indicator", {"enabled": "no"})["ok"]
        assert "device.indicator" in ex.builtins
    finally:
        droid.use(None)
        indicator.set_default(old)


def test_degraded_reply_degrades_never_fails(state):
    timers = Timers()
    ind = indicator.Indicator(timer_factory=timers, enabled=True)

    class B:
        def show(self, text):
            return {"shown": False, "degraded": "bad token"}

        def hide(self):
            return {}
    ind.install(B())
    tok = ind.begin("input.touch", {"x": 1, "y": 1, "action": "tap"})
    ind.on_sending()
    ind.end(tok)
    assert ind.status()["state"] == "degraded"


def test_android_backend_calls_the_app():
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


def test_touch_and_android_ui_act_wording():
    assert indicator.describe("input.touch", {"action": "long"}) == "长按"
    assert indicator.describe("ui.act", {"action": "set_text", "text": "秘密"}) == "输入文本（2 字）"
    assert indicator.describe("ui.act", {"action": "long_click", "find_text": "设置"}).startswith("长按")


def test_overlay_source_meets_the_rules():
    s = (HUB / "Indicator.kt").read_text(encoding="utf-8")
    assert "TYPE_ACCESSIBILITY_OVERLAY" in s and "FLAG_NOT_TOUCHABLE" in s and "FLAG_NOT_FOCUSABLE" in s
    assert "BadTokenException" in s and "InvalidDisplayException" in s
    assert s.startswith("// Copyright 2026 notef")
    bridge = (HUB / "Bridge.kt").read_text(encoding="utf-8")
    assert '"screenshot" -> Indicator.hiddenForCapture' in bridge
    acc = (HUB / "MuseAccessibility.kt").read_text(encoding="utf-8")
    assert "Indicator.ROOT_CLASS) return" in acc
    manifest = (HUB.parents[3] / "AndroidManifest.xml").read_text(encoding="utf-8")
    assert "SYSTEM_ALERT_WINDOW" not in manifest
