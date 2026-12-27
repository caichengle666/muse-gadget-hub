"""Android commands brought over from the iPhone app: ui.alert, app.stop/install/uninstall,
location.set/clear, the restart-proof action ledger, last_exits in device.health."""
from pathlib import Path

import pytest

from musegadget import outcome
from musegadget.executor import Executor
from musegadget.link_client import InvokeCache
from musegadget.platforms.android import droid, droidextra
from musegadget.platforms.android.droid import DroidError

HUB = Path(__file__).resolve().parents[1] / "android/app/src/main/java/com/musegadget/hub"
MANIFEST = Path(__file__).resolve().parents[1] / "android/app/src/main/AndroidManifest.xml"

SCREEN = {"id": 1, "type": "app", "package": "com.example.app", "layer": 1, "active": False,
          "bounds": [0, 0, 1080, 2400]}
PERMISSION = {"id": 7, "type": "app", "package": "com.google.android.permissioncontroller",
              "layer": 5, "active": True, "bounds": [0, 1500, 1080, 2400]}
PERMISSION_NODES = [
    {"ref": 1, "class": "TextView", "id": "permission_message", "text": "Allow Maps to access this device's location?",
     "bounds": [60, 1600, 1020, 1700]},
    {"ref": 2, "class": "Button", "id": "permission_allow_foreground_only_button", "text": "While using the app",
     "can": "click", "bounds": [60, 1800, 1020, 1900]},
    {"ref": 3, "class": "Button", "id": "permission_deny_button", "text": "Don't allow",
     "can": "click", "bounds": [60, 2000, 1020, 2100]},
]


class Fake:
    def __init__(self, windows, nodes_by_window):
        self.windows, self.nodes, self.calls = windows, nodes_by_window, []

    def __call__(self, op, args):
        self.calls.append((op, args))
        if op == "windows":
            return {"windows": self.windows}
        if op == "find":
            return {"nodes": self.nodes.get(args.get("window"), [])}
        if op == "install_status":
            return {"state": "pending_user_action", "status": -1}
        if op == "app_install":
            return {"session": 42, "state": "installing"}
        if op == "exit_info":
            return {"supported": True, "exits": [{"reason": "low_memory", "time": "2026-12-27 10:00:00"}]}
        return {"ok": True}


@pytest.fixture
def use():
    def install(fake):
        droid.use(fake)
        return fake
    yield install
    droid.use(None)


def test_alert_get_reads_the_permission_prompt(use):
    fake = use(Fake([SCREEN, PERMISSION], {7: PERMISSION_NODES}))
    out = droidextra.alert({})
    alert = out["alert"]
    assert alert["title"].startswith("Allow Maps")
    assert [b["role"] for b in alert["buttons"]] == ["positive", "negative"]
    assert alert["buttons"][0]["center"] == [540, 1850]
    assert not any(op == "act" for op, _ in fake.calls)
    # refs handed out without dropping the ones Muse holds
    assert all(args.get("add") for op, args in fake.calls if op == "find")


def test_alert_accept_and_dismiss_press_by_role(use):
    fake = use(Fake([PERMISSION], {7: PERMISSION_NODES}))
    assert droidextra.alert({"action": "accept"})["pressed"] == "While using the app"
    assert ("act", {"ref": 2, "action": "click"}) in fake.calls
    assert droidextra.alert({"action": "dismiss"})["pressed"] == "Don't allow"
    assert ("act", {"ref": 3, "action": "click"}) in fake.calls


def test_alert_button_by_text_and_missing(use):
    use(Fake([PERMISSION], {7: PERMISSION_NODES}))
    assert droidextra.alert({"button": "don't"})["role"] == "negative"
    with pytest.raises(DroidError, match="no button 'Later'"):
        droidextra.alert({"button": "Later"})


def test_no_alert(use):
    use(Fake([SCREEN], {1: [{"ref": 1, "class": "EditText", "can": "click,edit", "bounds": [0, 0, 1080, 200]},
                            {"ref": 2, "class": "Button", "text": "Send", "can": "click", "bounds": [0, 0, 10, 10]}]}))
    assert droidextra.alert({}) == {"alert": None}
    with pytest.raises(DroidError, match="no dialog"):
        droidextra.alert({"action": "accept"})


def test_custom_dialog_shaped_window_positive_last(use):
    dialog = {"id": 9, "type": "app", "package": "com.example.app", "layer": 3, "active": True,
              "bounds": [100, 900, 980, 1500]}
    nodes = [{"ref": 5, "class": "TextView", "text": "Delete this chat?", "bounds": [120, 920, 960, 1000]},
             {"ref": 6, "class": "TextView", "text": "Cancel", "can": "click", "bounds": [120, 1400, 500, 1480]},
             {"ref": 7, "class": "TextView", "text": "Delete", "can": "click", "bounds": [520, 1400, 960, 1480]}]
    use(Fake([SCREEN, dialog], {9: nodes}))
    alert = droidextra.alert({})["alert"]
    assert alert["title"] == "Delete this chat?"
    assert {b["text"]: b["role"] for b in alert["buttons"]} == {"Cancel": "negative", "Delete": "positive"}


def test_alert_is_an_action_only_when_it_presses():
    assert not outcome.is_action("ui.alert", {})
    assert not outcome.is_action("ui.alert", {"action": "get"})
    assert outcome.is_action("ui.alert", {"action": "accept"})
    assert outcome.is_action("ui.alert", {"button": "OK"})
    for name in ("app.stop", "app.install", "app.uninstall", "location.set"):
        assert outcome.is_action(name, {})


def test_app_and_location_commands(use):
    fake = use(Fake([], {}))
    droidextra.app_stop({"package": "com.example.app"})
    droidextra.app_uninstall({"package": "com.example.app"})
    assert ("app_stop", {"package": "com.example.app"}) in fake.calls
    with pytest.raises(DroidError, match="package"):
        droidextra.app_stop({"package": ""})
    out = droidextra.app_install({"path": "/sdcard/Download/x.apk"}, sleep=lambda _s: None)
    assert out["session"] == 42 and out["state"] == "pending_user_action" and "ui.alert" in out["next"]
    with pytest.raises(DroidError, match=".apk"):
        droidextra.app_install({"path": "/sdcard/x.zip"})
    droidextra.location_set({"latitude": 31.23, "longitude": 121.47})
    assert ("location_set", {"latitude": 31.23, "longitude": 121.47, "accuracy": 5.0, "altitude": 0.0}) in fake.calls
    with pytest.raises(DroidError, match="latitude"):
        droidextra.location_set({"latitude": 91, "longitude": 0})


def test_registered_on_android_only():
    android = Executor(windows=False, android=True).specs(node_id="gadget-abcdef", display_name="phone")
    assert {"ui.alert", "app.stop", "app.install", "app.uninstall", "location.set", "location.clear"} <= set(android)
    assert "force" in android["app.stop"]["optional"]
    linux = Executor(windows=False, android=False, desktop=False).specs(node_id="gadget-abcdef", display_name="pc")
    assert "ui.alert" not in linux


def test_health_has_last_exits(use, monkeypatch):
    use(Fake([], {}))
    from musegadget import executor
    health = executor.device_health(windows=False, android=True)
    assert health["last_exits"][0]["reason"] == "low_memory"


def test_action_ledger_survives_a_restart(tmp_path):
    ledger = tmp_path / "action-ledger.json"
    now = [1000.0]
    first = InvokeCache(ledger=ledger, wall=lambda: now[0])
    first.start("inv-1", "input.touch", object(), action=True)
    first.start("inv-2", "screen.capture", object(), action=False)
    restarted = InvokeCache(ledger=ledger, wall=lambda: now[0])
    assert restarted.ran_action("inv-1", "input.touch")
    assert not restarted.ran_action("inv-1", "input.keyboard")
    assert not restarted.ran_action("inv-2", "screen.capture")
    restarted.finish("inv-1", "input.touch", None)        # did not run: forgotten everywhere
    assert not InvokeCache(ledger=ledger, wall=lambda: now[0]).ran_action("inv-1", "input.touch")
    first.start("inv-3", "input.touch", object(), action=True)
    now[0] += 25 * 3600                                    # older than a day: gone
    assert not InvokeCache(ledger=ledger, wall=lambda: now[0]).ran_action("inv-3", "input.touch")


def test_ledger_is_optional_and_tolerates_a_bad_file(tmp_path):
    bad = tmp_path / "action-ledger.json"
    bad.write_text("{not json")
    cache = InvokeCache(ledger=bad)
    assert not cache.ran_action("x", "input.touch")
    cache.start("x", "input.touch", object(), action=True)
    assert InvokeCache(ledger=bad).ran_action("x", "input.touch")
    assert not InvokeCache().ran_action("x", "input.touch")


def test_kotlin_side_is_wired():
    bridge = (HUB / "Bridge.kt").read_text()
    for op in ("app_stop", "app_uninstall", "app_install", "install_status", "location_set",
               "location_clear", "exit_info"):
        assert f'"{op}"' in bridge
    extras = (HUB / "DeviceExtras.kt").read_text()
    assert "killBackgroundProcesses" in extras and "addTestProvider" in extras
    assert "getHistoricalProcessExitReasons" in extras and "SDK_INT < 30" in extras
    human = (HUB / "HumanInput.kt").read_text()
    assert '"app_stop"' in human and '"location_set"' in human
    manifest = MANIFEST.read_text()
    for perm in ("KILL_BACKGROUND_PROCESSES", "REQUEST_DELETE_PACKAGES", "ACCESS_MOCK_LOCATION"):
        assert perm in manifest
    assert ".AppInstallReceiver" in manifest
