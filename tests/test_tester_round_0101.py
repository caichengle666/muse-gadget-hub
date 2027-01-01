"""The 2027-01-01 tester round: the ui.* search time budget, open menus searched first,
control_ready / version_info in device.health, platform-fitting save_path examples,
camera.list notes, the ca_roots hint and OCR score_source."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from musegadget import autoupdate, config, controlready, diagnose, media, ocr, options, screen, uibudget

ROOT = Path(__file__).resolve().parents[1]

from tests import test_macos as tm  # noqa: E402
from tests.test_macos import mac  # noqa: E402,F401  (the fake Mac fixture)


class Clock:
    """Advances ``step`` seconds each time it is read."""

    def __init__(self, step: float) -> None:
        self.t, self.step = 0.0, step

    def __call__(self) -> float:
        self.t += self.step
        return self.t


# --- uibudget ---------------------------------------------------------------------------

def test_budget_fields_keys():
    assert uibudget.BUDGET_S < 30 and uibudget.BUDGET_MS == int(uibudget.BUDGET_S * 1000)
    assert uibudget.fields(2, 40, False) == {"scanned": 40}
    done = uibudget.fields(2, 40, True)
    assert done["truncated"] is True and "time budget" in done["note"] and "reason" not in done
    none = uibudget.fields(0, 40, True)
    assert none["count"] == 0 and none["reason"] == "time_budget" and none["scanned"] == 40
    budget = uibudget.Budget(seconds=1.0, clock=Clock(0.6))
    assert budget.tick() and budget.tick() is False and budget.expired and budget.scanned == 1
    out = uibudget.join_note({"note": "first"}, {"note": "second", "scanned": 1})
    assert out == {"note": "first; second", "scanned": 1}


# --- macOS ------------------------------------------------------------------------------

def test_mac_find_stops_at_the_time_budget_with_what_it_found(mac, monkeypatch):
    kids = [tm._El("AXButton", f"b{i}") for i in range(30)]
    window = tm._El("AXWindow", "notes.txt", kids, rect=tm.NOTES)
    monkeypatch.setitem(sys.modules, "ApplicationServices", tm._fake_ax(window))
    from musegadget.platforms.macos import maccess
    # normal: scanned is reported
    out = maccess.find({"role": "AXButton", "limit": 100})
    assert out["count"] == 30 and out["scanned"] == 31 and "truncated" not in out
    assert out["elements"][0]["ax_actions"] == ["AXPress"]          # read for matches only
    # the clock runs out after a few elements: the matches so far, truncated
    monkeypatch.setattr(uibudget, "Budget", lambda seconds=uibudget.BUDGET_S: _Real(45.0, Clock(1.0)))
    out = maccess.find({"role": "AXButton", "limit": 100})
    assert out["truncated"] is True and 0 < out["count"] < 30 and "time budget" in out["note"]
    assert out["scanned"] == out["count"] + 1
    none = maccess.find({"name": "nothing-like-this"})
    assert none["count"] == 0 and none["reason"] == "time_budget" and none["scanned"] > 0
    monkeypatch.setattr(uibudget, "Budget", lambda seconds=uibudget.BUDGET_S: _Real(20.0, Clock(1.0)))
    tree = maccess.tree({"depth": 3})
    assert tree["truncated"] is True and 1 <= tree["scanned"] < 31 and len(tree["elements"]) == tree["scanned"]
    with pytest.raises(maccess.MacError, match="time budget"):
        maccess.act({"action": "click", "name": "nothing-like-this"})


_Real = uibudget.Budget


def test_mac_open_menu_is_searched_first_and_its_ref_acts(mac, monkeypatch):
    item = tm._El("AXMenuItem", "桌面", rect=(300, 200, 120, 20))
    menu = tm._El("AXMenu", "", [tm._El("AXMenuItem", "文稿"), item])
    window = tm._El("AXWindow", "notes.txt", [tm._El("AXPopUpButton", "位置")], rect=tm.NOTES)
    ax = tm._fake_ax(window)
    app = ax.AXUIElementCreateApplication(100)
    app.a["AXChildren"] = [window, menu]
    monkeypatch.setitem(sys.modules, "ApplicationServices", ax)
    from musegadget.platforms.macos import maccess
    out = maccess.find({"role": "AXMenuItem", "name": "桌面"})
    assert out["count"] == 1 and out["elements"][0]["name"] == "桌面"
    maccess.act({"action": "click", "ref": out["elements"][0]["ref"]})
    assert item.pressed == 1
    app.a["AXChildren"] = [window]                                   # the menu closed
    with pytest.raises(maccess.MacError, match="menu has closed"):
        maccess.act({"action": "click", "ref": out["elements"][0]["ref"]})
    none = maccess.find({"name": "桌面"})
    assert none["reason"] == "not_found" and "AXPress" in none["hint"]


def test_mac_menu_inside_the_window_comes_first(mac, monkeypatch):
    late = tm._El("AXButton", "桌面 button")
    menu = tm._El("AXMenu", "", [tm._El("AXMenuItem", "桌面")])
    popup = tm._El("AXPopUpButton", "位置", [menu])
    window = tm._El("AXWindow", "notes.txt", [tm._El("AXGroup", "", [late]), popup], rect=tm.NOTES)
    monkeypatch.setitem(sys.modules, "ApplicationServices", tm._fake_ax(window))
    from musegadget.platforms.macos import maccess
    out = maccess.find({"name": "桌面"})
    assert [e["role"] for e in out["elements"]] == ["AXMenuItem", "AXButton"]     # menu first, once


# --- Linux AT-SPI -----------------------------------------------------------------------

def test_atspi_open_menu_window_searched_first_and_budget(monkeypatch):
    from tests.test_xatspi import FakeAtspi, FakeNode
    from musegadget.platforms.linux import xatspi
    item = FakeNode("menu item", "Desktop", states=("enabled", "showing"))
    menu_window = FakeNode("window", "", children=[FakeNode("menu", "", children=[item],
                                                            states=("showing",))],
                           states=("showing",))
    button = FakeNode("push button", "Desktop folder", states=("enabled", "showing"))
    frame = FakeNode("frame", "Main window", children=[button], states=("enabled", "showing"))
    app = FakeNode("application", "Example", children=[frame, menu_window])
    desktop = FakeNode("desktop", "desktop", children=[app])
    monkeypatch.setattr(xatspi, "_api", lambda: (FakeAtspi, desktop))
    out = xatspi.find({"window": "Main", "name": "desktop"})
    assert [e["role"] for e in out["elements"]] == ["menu item", "push button"]
    assert out["scanned"] >= 4 and out["count"] == 2
    monkeypatch.setattr(uibudget, "Budget", lambda seconds=uibudget.BUDGET_S: _Real(seconds, Clock(30.0)))
    out = xatspi.find({"window": "Main", "name": "nothing"})
    assert out["reason"] == "time_budget" and out["elements"] == [] and out["truncated"] is True


# --- Windows UIA (the loop around FindAll) ------------------------------------------------

def test_uia_find_elements_stops_at_the_budget(monkeypatch):
    from musegadget.platforms.windows import uia
    items = [(object(), 0, {"name": f"n{i}", "control_type": 50000}) for i in range(10)]
    monkeypatch.setattr(uia, "_search_roots", lambda params, notes=None: [])
    monkeypatch.setattr(uia, "_scan", lambda *a: iter(items))
    monkeypatch.setattr(uia, "matches", lambda props, *a, **k: True)
    budget = _Real(5.0, Clock(1.0))
    found = uia._find_elements({"name": "n"}, 100, budget=budget)
    assert 0 < len(found) < 10 and budget.expired and budget.scanned == len(found)
    full = _Real(100.0, Clock(0.001))
    assert len(uia._find_elements({"name": "n"}, 100, budget=full)) == 10 and full.scanned == 10


def test_windows_menu_class_always_counts_as_a_popup():
    from musegadget.platforms.windows import surfaces
    assert surfaces.MENU_CLASS == "#32768"


# --- Android ----------------------------------------------------------------------------

def test_android_find_maps_the_apps_budget_keys(monkeypatch):
    from musegadget.platforms.android import droid, droidcmds
    answers = {"find": {"nodes": [], "count": 0, "scanned": 812, "timed_out": True}}
    monkeypatch.setattr(droid, "call", lambda op, **a: dict(answers[op]))
    out = droidcmds.find({"text": "x"})
    assert out["reason"] == "time_budget" and out["scanned"] == 812 and "timed_out" not in out
    answers["find"] = {"nodes": [{"ref": 1}], "count": 1, "scanned": 30, "timed_out": False}
    out = droidcmds.find({"text": "x"})
    assert out["scanned"] == 30 and "truncated" not in out


# --- device.health ----------------------------------------------------------------------

def test_control_ready_per_platform():
    j = controlready.judge
    assert j({"session": {"locked": False, "state": "active"}}, True, False, False) == {"control_ready": True}
    locked = j({"session": {"locked": True, "note": "the screen is locked"}}, True, False, False)
    assert locked == {"control_ready": False, "control_reason": "the screen is locked"}
    mac = j({"mac_desktop": {"desktop": True, "accessibility": False}}, False, False, True)
    assert mac["control_ready"] is False and "Accessibility" in mac["control_reason"]
    assert j({"mac_desktop": {"desktop": True, "accessibility": True}}, False, False, True)["control_ready"]
    off = j({"phone": {"permissions": {"accessibility_connected": False, "accessibility_enabled": False}}},
            False, True, False)
    assert off["control_ready"] is False and "Accessibility" in off["control_reason"]
    assert j({"phone_error": "bridge gone"}, False, True, False)["control_ready"] is False
    assert j({}, False, False, False, linux_desktop=False)["control_ready"] is False
    assert j({}, False, False, False, linux_desktop=True) == {"control_ready": True}


def test_version_info_keys(monkeypatch, tmp_path):
    monkeypatch.setenv(config.STATE_DIR_ENV, str(tmp_path))
    keys = {"current", "prerelease", "latest_release", "channel", "auto_update_enabled", "auto_update_off_by"}
    monkeypatch.setattr(autoupdate, "_loop", None)
    info = autoupdate.version_info()
    assert set(info) == keys and info["latest_release"] is None
    assert info["channel"] == ("prerelease" if info["prerelease"] else "release")
    phone = autoupdate.version_info(android=True)
    assert set(phone) == keys and phone["auto_update_enabled"] is False
    loop = autoupdate.Loop.__new__(autoupdate.Loop)
    import threading
    loop._lock = threading.Lock()
    loop.status = {"latest_release": "0.2.20"}
    loop.guard_refused = None
    monkeypatch.setattr(autoupdate, "_loop", loop)
    monkeypatch.setattr(loop, "snapshot", lambda: {}, raising=False)
    assert autoupdate.version_info()["latest_release"] == "0.2.20"


def test_device_health_has_the_new_keys(monkeypatch, tmp_path):
    monkeypatch.setenv(config.STATE_DIR_ENV, str(tmp_path))
    from musegadget import executor
    health = executor.device_health(windows=False)
    assert "control_ready" in health and set(health["version_info"]) >= {"current", "channel"}


def test_ios_reports_the_same_health_keys():
    swift = (ROOT / "ios/App/Sources/Commands.swift").read_text(encoding="utf-8")
    for key in ("control_ready", "control_reason", "version_info", "latest_release", "auto_update_off_by"):
        assert f'"{key}"' in swift
    media_swift = (ROOT / "ios/App/Sources/Media.swift").read_text(encoding="utf-8")
    assert '"camera_available"' in media_swift and '"microphone_available"' in media_swift


# --- save_path, camera.list, ca_roots, OCR ------------------------------------------------

def test_save_path_example_fits_the_platform():
    assert "C:\\shots" in screen.save_path_error("windows")
    assert screen.save_path_example("macos").startswith("/Users/") and screen.save_path_example("macos").endswith("/Desktop/a.jpg")
    assert screen.save_path_example("android") == "/sdcard/Pictures/a.jpg"
    assert "relative path has no fixed base" in screen.save_path_error("linux")
    with pytest.raises(screen.ScreenError, match="absolute path such as"):
        screen.save_jpeg("a.jpg", b"x")


def test_camera_list_empty_says_why(monkeypatch, tmp_path):
    monkeypatch.setenv(config.STATE_DIR_ENV, str(tmp_path))
    options.reset_for_tests()

    class Nothing:
        def devices(self):
            return [], [{"index": 0, "name": "Mic", "dev": "0"}]
    media.set_backend(Nothing())
    try:
        out = media.camera_list({})
    finally:
        media.set_backend(None)
        options.reset_for_tests()
    assert out["camera_available"] is False and out["microphone_available"] is True
    assert out["note"].startswith("no camera found") and "owner's switches" in out["note"]
    assert "Privacy" in media.empty_note(False, False, "macos")
    assert media.empty_note(True, True) is None


def test_ca_roots_hint_safe_to_ignore_per_os():
    for name in ("macos", "windows", "linux"):
        assert diagnose.ca_roots_hint(name).startswith("safe to ignore")
    assert "Never Trust" in diagnose.ca_roots_hint("macos")
    assert "certmgr.msc" in diagnose.ca_roots_hint("windows")
    assert "update-ca-certificates" in diagnose.ca_roots_hint("linux")


def test_ocr_score_source_named_everywhere():
    assert (ocr.SCORE_SOURCE_RAPIDOCR, ocr.SCORE_SOURCE_VISION, ocr.SCORE_SOURCE_MLKIT) == ("rapidocr", "vision", "mlkit")
    assert "score_source" in ocr._SPEC["description"]
    swift = (ROOT / "ios/App/Sources/CommandsMore.swift").read_text(encoding="utf-8")
    assert '"score_source": "vision"' in swift


def test_ios_bridge_names_the_pairing_ui_per_version():
    rust = (ROOT / "ios/bridge/src/lib.rs").read_text(encoding="utf-8")
    assert "tap 配对 first" not in rust
    assert "「本机配对」" in rust and "「从剪贴板粘贴」" in rust and "「选择文件」" in rust
    swift = (ROOT / "ios/App/Sources/Muse/MuseLink.swift").read_text(encoding="utf-8")
    assert '"platform": platform' in swift and "Muse Gadget iPad" in swift
