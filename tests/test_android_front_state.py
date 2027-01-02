"""Android parity with the iPhone (2027-01-02): ui.windows / ui.tree front_state and
ui.app_switcher (Recents through GLOBAL_ACTION_RECENTS), same keys and wording as iOS."""
from pathlib import Path

import pytest

from musegadget import device_guide, outcome
from musegadget.executor import Executor
from musegadget.platforms.android import droid, droidcmds
from musegadget.platforms.android.droid import DroidError

ROOT = Path(__file__).resolve().parents[1]
HUB = ROOT / "android/app/src/main/java/com/musegadget/hub"
IOS = ROOT / "ios/App/Sources"

APP = {"package": "com.example.app", "front_state": "app", "front_state_by": "active_window"}
SWITCHER = {"package": "com.android.launcher3", "front_state": "app_switcher", "front_state_by": "tree",
            "switcher_cards": ["com.example.app", "com.android.settings"],
            "note": "多任务界面（App 切换器）在前台，不是某个 App；点卡片或上滑回到 App"}
LOCKED = {"package": "com.android.systemui", "front_state": "lock_screen", "front_state_by": "lock_state"}


class Fake:
    """front_state answers in turn (the last one repeats); key/switcher_open/gesture recorded."""

    def __init__(self, fronts, after_recents=None, after_open=None, clicked=True):
        self.fronts = list(fronts)
        self.after_recents = after_recents
        self.after_open = after_open
        self.clicked = clicked
        self.calls = []

    def __call__(self, op, args):
        self.calls.append((op, args))
        if op == "front_state":
            return dict(self.fronts[0] if len(self.fronts) == 1 else self.fronts.pop(0))
        if op == "key":
            if self.after_recents is not None:
                self.fronts = [self.after_recents]
            return {"done": True}
        if op == "switcher_open":
            if args["package"] not in SWITCHER["switcher_cards"]:
                return {"error": f"no card for {args['package']} in the App Switcher; nothing was tapped"}
            if self.clicked and self.after_open is not None:
                self.fronts = [self.after_open]
            return {"clicked": self.clicked, "tapped": [0.25, 0.5], "bounds": [0, 600, 540, 1800]}
        if op == "gesture":
            if self.after_open is not None:
                self.fronts = [self.after_open]
            return {"done": True}
        if op == "windows":
            return {"windows": [{"id": 1, "type": "app", "package": "com.example.app", "layer": 1,
                                 "active": True, "bounds": [0, 0, 1080, 2400]}]}
        if op == "tree":
            return {"package": "com.example.app", "nodes": [], "count": 0, "truncated": False}
        return {}


@pytest.fixture
def use():
    def install(fake):
        droid.use(fake)
        return fake
    yield install
    droid.use(None)


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


def run(params, clock=None):
    clock = clock or Clock()
    return droidcmds.app_switcher(params, clock=clock, sleep=clock.sleep)


def keys(fake, op):
    return [a for o, a in fake.calls if o == op]


def test_windows_and_tree_carry_front_state(use):
    use(Fake([SWITCHER]))
    w = droidcmds.windows({})
    assert w["front_state"] == "app_switcher" and w["front_state_by"] == "tree"
    assert w["switcher_cards"] == ["com.example.app", "com.android.settings"] and w["note"] == SWITCHER["note"]
    assert "package" not in w and w["windows"]
    t = droidcmds.tree({})
    assert t["front_state"] == "app_switcher" and t["switcher_cards"]


def test_front_state_missing_adds_nothing(use):
    use(Fake([{"package": ""}]))
    assert "front_state" not in droidcmds.windows({})


def test_opens_recents_with_the_recents_action(use):
    fake = use(Fake([APP], after_recents=SWITCHER))
    out = run({})
    assert keys(fake, "key") == [{"key": "recents"}]
    assert out["front_state"] == "app_switcher" and out["attempts"] == 1
    assert out["via"] == "global_action_recents" and out["package"] == "com.android.launcher3"
    assert out["switcher_cards"] == SWITCHER["switcher_cards"] and out["note"] == SWITCHER["note"]
    assert isinstance(out["elapsed_ms"], int)


def test_already_open_sends_nothing(use):
    fake = use(Fake([SWITCHER]))
    out = run({})
    assert out["attempts"] == 0 and not keys(fake, "key") and "via" not in out


def test_locked_is_refused_before_anything_is_sent(use):
    fake = use(Fake([LOCKED]))
    with pytest.raises(droidcmds.SwitcherError) as err:
        run({})
    assert err.value.fields["reason"] == "locked" and err.value.fields["attempts"] == 0
    assert not keys(fake, "key")


def test_not_opened_presses_twice_only_when_nothing_changed(use):
    fake = use(Fake([APP]))          # the press changes nothing
    with pytest.raises(droidcmds.SwitcherError) as err:
        run({})
    assert len(keys(fake, "key")) == 2
    f = err.value.fields
    assert f["reason"] == "not_opened" and f["attempts"] == 2 and "多任务界面仍没有打开" in f["note"]
    # Something changed (home screen, not detected as Recents): no second press, which in
    # Recents would switch back to the last app.
    home = {"package": "com.android.launcher3", "front_state": "home_screen", "front_state_by": "launcher"}
    fake = use(Fake([APP], after_recents=home))
    with pytest.raises(droidcmds.SwitcherError) as err:
        run({})
    assert len(keys(fake, "key")) == 1 and err.value.fields["front_state"] == "home_screen"


def test_open_clicks_the_card(use):
    settings = {"package": "com.android.settings", "front_state": "app", "front_state_by": "active_window"}
    fake = use(Fake([APP], after_recents=SWITCHER, after_open=settings))
    out = run({"open": "com.android.settings"})
    assert keys(fake, "switcher_open") == [{"package": "com.android.settings"}]
    assert out["opened"] is True and out["package"] == "com.android.settings" and out["front_state"] == "app"
    assert out["switcher_cards"] is None and out["note"] is None and out["tapped"] == [0.25, 0.5]
    assert "open_error" not in out and not keys(fake, "gesture")


def test_open_taps_when_the_click_action_is_refused(use):
    settings = {"package": "com.android.settings", "front_state": "app", "front_state_by": "active_window"}
    fake = use(Fake([SWITCHER], after_open=settings, clicked=False))
    out = run({"open": "com.android.settings"})
    assert keys(fake, "gesture")[0]["strokes"][0]["points"] == [[270, 1200]]
    assert out["opened"] is True and out["attempts"] == 0


def test_open_missing_card_taps_nothing(use):
    fake = use(Fake([SWITCHER]))
    out = run({"open": "com.nowhere"})
    assert out["opened"] is False and "no card for com.nowhere" in out["open_error"]
    assert not keys(fake, "gesture")


def test_executor_failure_carries_reason_and_keys(use):
    use(Fake([LOCKED]))
    ex = Executor(windows=False, android=True)
    result = ex._run_command("ui.app_switcher", {"force": True})
    assert result["ok"] is False and result["reason"] == "locked"
    assert result["front_state"] == "lock_screen" and result["outcome"] == outcome.NOT_SENT


def test_registered_as_an_action_with_force():
    specs = Executor(windows=False, android=True).specs(node_id="gadget-abcdef", display_name="phone")
    assert "ui.app_switcher" in specs and "force" in specs["ui.app_switcher"]["optional"]
    assert "open" in specs["ui.app_switcher"]["optional"]
    assert "ui.app_switcher" in outcome.ACTION_COMMANDS
    assert "front_state" in specs["ui.windows"]["description"]
    assert "front_state" in specs["ui.tree"]["description"]
    linux = Executor(windows=False, android=False, desktop=False).specs(node_id="gadget-abcdef", display_name="pc")
    assert "ui.app_switcher" not in linux
    assert "ui.app_switcher" in device_guide.ANDROID_GUIDE
    assert len(device_guide.ANDROID_GUIDE.encode()) <= device_guide.MAX_BYTES


def test_same_wording_and_keys_as_ios():
    ios = (IOS / "FrontState.swift").read_text(encoding="utf-8")
    kt = (HUB / "FrontState.kt").read_text(encoding="utf-8")
    note = SWITCHER["note"]
    assert note in ios and note in kt
    sw = (IOS / "AppSwitcher.swift").read_text(encoding="utf-8")
    py = (ROOT / "musegadget/platforms/android/droidcmds.py").read_text(encoding="utf-8")
    for key in ('"front_state"', '"switcher_cards"', '"attempts"', '"elapsed_ms"',
                '"opened"', '"open_error"', '"not_opened"', '"locked"', '"tapped"'):
        assert key in sw and key in py, key
    assert '"front_state_by"' in ios and '"front_state_by"' in py
    assert "锁屏了，没有打开多任务界面" in sw and "锁屏了，没有打开多任务界面" in py
    for value in ('"app_switcher"', '"home_screen"', '"lock_screen"', '"springboard"', '"app"'):
        assert value in kt and value in ios, value


def test_kotlin_is_wired():
    bridge = (HUB / "Bridge.kt").read_text(encoding="utf-8")
    assert '"front_state" -> FrontState.read' in bridge and '"switcher_open" -> FrontState.open' in bridge
    assert '"switcher_open"' in (HUB / "HumanInput.kt").read_text(encoding="utf-8")
    assert "switcher_open" in droid.ACTION_OPS and "front_state" not in droid.ACTION_OPS
    svc = (HUB / "MuseAccessibility.kt").read_text(encoding="utf-8")
    assert "FrontState.onWindowEvent" in svc and "GLOBAL_ACTION_RECENTS" in svc
    kt = (HUB / "FrontState.kt").read_text(encoding="utf-8")
    for s in ("isKeyguardLocked", "CATEGORY_HOME", "overview_panel", "recents_view", "ACTION_CLICK"):
        assert s in kt, s


def test_ios_keep_awake_counts_a_refused_pulse_as_failed():
    """A pulse the bridge answered ok:false (no HID button service, e.g.) is failed, not sent."""
    ag = (IOS / "AgentOps.swift").read_text(encoding="utf-8")
    assert "failed += 1" in ag and 'awakeInfo["failed"] = failed' in ag
    i = ag.index("case .sent(let r):")
    assert ag.index('if (r["ok"] as? Bool) == true', i) < ag.index("sent += 1", i)


def test_android_has_no_keep_awake_skip_pattern():
    """The iOS 2accd53 bug (a "skipped" key in a sent answer read as not sent) has no
    Android counterpart: no keep_awake command, no reader of a bridge "skipped" key."""
    specs = Executor(windows=False, android=True).specs(node_id="gadget-abcdef", display_name="phone")
    assert "device.keep_awake" not in specs
    for f in (ROOT / "musegadget/platforms/android").glob("*.py"):
        assert '"skipped"' not in f.read_text(encoding="utf-8"), f.name
