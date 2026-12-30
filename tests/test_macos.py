"""macOS desktop (musegadget/platforms/macos) against fake Quartz/AppKit modules:
what is posted, listed and run, without a Mac."""

from __future__ import annotations

import ast
import json
import os
import sys
import time
import types
from pathlib import Path

import pytest

from musegadget import executor, host

ROOT = Path(__file__).resolve().parent.parent


class _Point:
    def __init__(self, x, y):
        self.x, self.y = x, y


class _Size:
    def __init__(self, w, h):
        self.width, self.height = w, h


class _Rect:
    def __init__(self, x, y, w, h):
        self.origin, self.size = _Point(x, y), _Size(w, h)


class FakeQuartz(types.ModuleType):
    """Enough of pyobjc's Quartz: every event made is kept, posted ones in order."""

    kCGHIDEventTap = 0
    kCGEventSourceStateHIDSystemState = 1
    kCGMouseEventClickState = 1
    kCGScrollEventUnitLine = 1
    kCGEventMouseMoved = 5
    kCGEventLeftMouseDown, kCGEventLeftMouseUp, kCGEventLeftMouseDragged = 1, 2, 6
    kCGEventRightMouseDown, kCGEventRightMouseUp, kCGEventRightMouseDragged = 3, 4, 7
    kCGEventOtherMouseDown, kCGEventOtherMouseUp, kCGEventOtherMouseDragged = 25, 26, 27
    kCGMouseButtonLeft, kCGMouseButtonRight, kCGMouseButtonCenter = 0, 1, 2
    kCGWindowListOptionOnScreenOnly, kCGWindowListExcludeDesktopElements, kCGNullWindowID = 1, 16, 0

    def __init__(self):
        super().__init__("Quartz")
        self.posted = []
        self.cursor = (10.0, 20.0)
        self.flags_held = 0
        self.windows = []
        self.displays = [(1, _Rect(0, 0, 1440, 900)), (2, _Rect(1440, 0, 1920, 1080))]
        self.screen_ok = True
        self.idle = 100.0

    # keyboard
    def CGEventCreateKeyboardEvent(self, _src, code, down):
        return {"kind": "key", "code": code, "down": bool(down), "flags": 0}

    def CGEventSetFlags(self, ev, flags):
        ev["flags"] = flags

    def CGEventKeyboardSetUnicodeString(self, ev, _n, text):
        ev["text"] = text

    # mouse
    def CGEventCreateMouseEvent(self, _src, kind, point, button):
        return {"kind": "mouse", "type": kind, "at": tuple(point), "button": button}

    def CGEventSetIntegerValueField(self, ev, _field, value):
        ev["clicks"] = value

    def CGEventCreateScrollWheelEvent(self, _src, _unit, _n, dy, dx):
        return {"kind": "scroll", "dy": dy, "dx": dx}

    def CGEventCreate(self, _src):
        return {}

    def CGEventGetLocation(self, _ev):
        return _Point(*self.cursor)

    def CGEventSourceFlagsState(self, _state):
        return self.flags_held

    def CGEventPost(self, _tap, ev):
        self.posted.append(ev)
        if ev.get("kind") == "mouse":
            self.cursor = ev["at"]

    def CGEventSourceSecondsSinceLastEventType(self, _state, _type):
        return self.idle

    # windows / displays / session
    def CGWindowListCopyWindowInfo(self, _opts, _rel):
        return list(self.windows)

    def CGGetActiveDisplayList(self, _max, _a, _b):
        return 0, [d for d, _ in self.displays], len(self.displays)

    def CGMainDisplayID(self):
        return self.displays[0][0]

    def CGDisplayBounds(self, display):
        return dict(self.displays)[display]

    def CGPreflightScreenCaptureAccess(self):
        return self.screen_ok

    def CGRequestScreenCaptureAccess(self):
        return False

    def CGSessionCopyCurrentDictionary(self):
        return {"kCGSSessionOnConsoleKey": True}


class _App:
    def __init__(self, pid, bundle=""):
        self.pid, self.bundle = pid, bundle

    def processIdentifier(self):
        return self.pid

    def bundleIdentifier(self):
        return self.bundle

    def activateWithOptions_(self, _o):
        return True


class _Screen:
    def __init__(self, frame, visible):
        self._f, self._v = frame, visible

    def frame(self):
        return self._f

    def visibleFrame(self):
        return self._v


def _fake_appkit(front_pid):
    ak = types.ModuleType("AppKit")
    state = {"front": front_pid}

    class Workspace:
        def frontmostApplication(self):
            return _App(state["front"])

        def runningApplications(self):
            return [_App(100, "com.apple.TextEdit"), _App(200, "com.apple.Safari")]

    ak.NSWorkspace = types.SimpleNamespace(sharedWorkspace=lambda: Workspace())
    ak.NSRunningApplication = types.SimpleNamespace(
        runningApplicationWithProcessIdentifier_=lambda pid: _App(pid))
    ak.NSApplicationActivateIgnoringOtherApps = 2
    # main screen 1440x900, menu bar 25 at the top, Dock 70 at the bottom (AppKit: origin bottom left)
    ak.NSScreen = types.SimpleNamespace(screens=lambda: [_Screen(_Rect(0, 0, 1440, 900),
                                                                 _Rect(0, 70, 1440, 805))])
    ak.state = state
    return ak


def _win(num, pid, owner, title, x, y, w, h, layer=0):
    return {"kCGWindowNumber": num, "kCGWindowOwnerPID": pid, "kCGWindowOwnerName": owner,
            "kCGWindowName": title, "kCGWindowLayer": layer, "kCGWindowAlpha": 1.0,
            "kCGWindowBounds": {"X": x, "Y": y, "Width": w, "Height": h}}


@pytest.fixture
def mac(monkeypatch):
    """A Mac: fake Quartz/AppKit, Accessibility allowed, TextEdit in front of Safari."""
    q = FakeQuartz()
    q.windows = [
        _win(0, 1, "Window Server", "Menubar", 0, 0, 1440, 25, layer=25),
        _win(11, 100, "TextEdit", "notes.txt", 100, 100, 600, 400),
        _win(12, 200, "Safari", "Apple", 50, 50, 1200, 800),
        _win(13, 100, "TextEdit", "other.txt", 300, 300, 400, 300),
    ]
    ak = _fake_appkit(100)
    monkeypatch.setitem(sys.modules, "Quartz", q)
    monkeypatch.setitem(sys.modules, "AppKit", ak)
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(host, "WINDOWS", False)
    monkeypatch.setattr(host, "MACOS", True)
    from musegadget.platforms.macos import maccess, macsession, minput, mwindows
    monkeypatch.setattr(macsession, "accessibility", lambda: True)
    monkeypatch.setattr(maccess, "WAKE_S", 0)
    monkeypatch.setattr(maccess, "_MANUAL", {})
    monkeypatch.setattr(maccess, "_ENHANCED", {})
    monkeypatch.setattr(minput, "HELD_BUTTONS", [])
    monkeypatch.setattr(minput, "secure_input", lambda: False)
    monkeypatch.setattr(mwindows, "_APP_NAMES", {})
    monkeypatch.setattr(minput, "KEY_GAP_S", 0)
    monkeypatch.setattr(minput, "HOVER_S", 0)
    monkeypatch.setattr(minput, "HOLD_S", 0)
    monkeypatch.setattr(minput, "CLICK_GAP_S", 0)
    monkeypatch.setattr(mwindows, "SETTLE_S", 0)
    from musegadget import smoothmove
    monkeypatch.setattr(smoothmove, "enabled", lambda: False)
    mwindows.TARGET.clear()
    q.appkit = ak
    return q


# --- layout and wiring ------------------------------------------------------------

def test_macos_folder_imports_no_other_platform():
    others = ("musegadget.platforms.windows", "musegadget.platforms.linux", "musegadget.platforms.android")
    for path in (ROOT / "musegadget" / "platforms" / "macos").glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = ([node.module or ""] if isinstance(node, ast.ImportFrom)
                     else [a.name for a in node.names] if isinstance(node, ast.Import) else [])
            assert not any(n.startswith(others) for n in names), f"{path.name} imports {names}"


def test_host_name_is_macos(monkeypatch):
    monkeypatch.setattr(host, "WINDOWS", False)
    monkeypatch.setattr(host, "ANDROID", False)
    monkeypatch.setattr(host, "MACOS", True)
    assert host.name() == "macos"


def test_mac_command_sets():
    headless = executor.command_specs(False, desktop=False, macos=True)
    desktop = executor.command_specs(False, desktop=True, macos=True)
    assert "bash" in headless["system.run"]["description"] and "Mac" in headless["system.run"]["description"]
    assert "screen.capture" not in headless and "file.read" in headless
    for name in ("screen.capture", "input.mouse", "input.keyboard", "ui.windows", "ui.window",
                 "app.start", "clipboard.get", "clipboard.set"):
        assert name in desktop, name
    for name in ("input.sequence", "routine.run", "screen.ocr", "screen.find_image", "ui.tree", "ui.find",
                 "ui.act", "browser.start", "trigger.start"):
        assert name in desktop, name
    for name in ("input.post", "device.indicator", "device.wait_auth", "ui.wait", "ui.element_at"):
        assert name in desktop, name
    assert set(executor.handlers(False, desktop=True, macos=True)) >= set(desktop) - {"device.health", "device.diagnose", "system.run", "code.run",
                                                                                   "file.read", "file.write", "file.list"}
    assert "force" in desktop["input.mouse"]["optional"]      # a person's input holds Muse back


def test_mac_handlers_are_the_mac_modules():
    from musegadget.platforms.macos import mapps, minput, mscreen, mwindows
    found = executor.handlers(False, desktop=True, macos=True)
    assert found["screen.capture"] is mscreen.capture
    assert found["input.mouse"] is minput.mouse and found["input.keyboard"] is minput.keyboard
    assert found["ui.window"] is mwindows.window and found["app.start"] is mapps.app_start
    linux_gap = set(executor.command_specs(False, True)) - set(executor.handlers(False, True))
    assert set(executor.command_specs(False, True, macos=True)) - set(found) == linux_gap   # run by the executor itself


def test_executor_picks_mac(mac):
    ex = executor.Executor(windows=False, android=False)
    assert ex.macos and ex.desktop
    assert "screen.capture" in ex.builtins
    assert ex.current_builtins() is ex.builtins


def test_mac_model_and_state_dir(monkeypatch, tmp_path):
    from musegadget import config
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    assert config.default_state_dir() == tmp_path / "Library" / "Application Support" / "MuseGadget"


def test_mac_facts():
    def run(argv, **_kw):
        out = {"kern.boottime": b"{ sec = 1000, usec = 0 } Thu Jan  1", "hw.memsize": b"17179869184"}
        return types.SimpleNamespace(returncode=0, stdout=out[argv[2]])
    facts = executor._mac_facts(run=run, now=lambda: 4600)
    assert facts["uptime_s"] == 3600
    assert facts["memory_mb"]["total"] == 16384


# --- keyboard -----------------------------------------------------------------------

def test_parse_combo():
    from musegadget.platforms.macos import minput
    mods, key = minput.parse_combo("cmd+shift+s")
    assert [m[0] for m in mods] == [55, 56] and key == minput.KEYCODES["s"]
    assert minput.parse_combo("ctrl+alt+delete") == ([(59, 0x40000), (58, 0x80000)], 117)
    assert minput.parse_combo("super") == ([(55, 0x100000)], None)
    assert minput.parse_combo("cmd++")[1] == 24
    with pytest.raises(Exception):
        minput.parse_combo("cmd+nosuchkey")
    with pytest.raises(Exception):
        minput.parse_combo("s+cmd")


def test_switches():
    from musegadget.platforms.macos import minput
    assert minput.switches("cmd+tab") and minput.switches("cmd+space") and minput.switches("ctrl+right")
    assert not minput.switches("cmd+s") and not minput.switches("enter")


def test_keyboard_types_unicode_and_presses_combo(mac):
    from musegadget.platforms.macos import minput
    result = minput.keyboard({"text": "你好\n", "keys": "cmd+s", "check_foreground": False})
    assert result["typed"] == 3 and result["pressed"] == "cmd+s"
    texts = [e["text"] for e in mac.posted if "text" in e and e["down"]]
    assert texts == ["你", "好"]
    keys = [(e["code"], e["down"], e["flags"]) for e in mac.posted if e["kind"] == "key" and "text" not in e]
    assert (36, True, 0) in keys                         # the newline is Return
    assert keys[-4:] == [(55, True, 0x100000), (1, True, 0x100000), (1, False, 0x100000), (55, False, 0)]


def test_keyboard_refused_when_front_window_changed(mac):
    from musegadget.platforms.macos import minput, mwindows
    mwindows.TARGET.remember({"id": 12, "title": "Apple", "exe": "Safari"})   # was working in Safari
    with pytest.raises(Exception, match="nothing typed"):
        minput.keyboard({"text": "x"})
    assert mac.posted == []


def test_keyboard_needs_accessibility(mac, monkeypatch):
    from musegadget.platforms.macos import macsession, minput
    monkeypatch.setattr(macsession, "accessibility", lambda: False)
    monkeypatch.setattr(macsession, "prompt_accessibility", lambda: None)
    with pytest.raises(macsession.MacError, match="Accessibility"):
        minput.keyboard({"text": "x", "check_foreground": False})
    assert mac.posted == []


def test_held_modifiers_released_first(mac):
    from musegadget.platforms.macos import minput
    mac.flags_held = 0x100000 | 0x20000
    result = minput.keyboard({"keys": "enter", "check_foreground": False})
    assert result["released_modifiers"] == ["cmd", "shift"]


# --- mouse --------------------------------------------------------------------------

def test_click_with_capture_scale(mac):
    from musegadget.platforms.macos import minput
    result = minput.mouse({"x": 200, "y": 100, "scale": 0.5, "origin_x": 10, "origin_y": 0,
                           "check_foreground": False})
    assert (result["x"], result["y"]) == (410, 200)
    downs = [e for e in mac.posted if e.get("type") == mac.kCGEventLeftMouseDown]
    ups = [e for e in mac.posted if e.get("type") == mac.kCGEventLeftMouseUp]
    assert len(downs) == len(ups) == 1 and downs[0]["at"] == (410.0, 200.0)
    assert result["cursor"] == {"x": 410, "y": 200}


def test_double_click_counts_clicks(mac):
    from musegadget.platforms.macos import minput
    minput.mouse({"action": "double", "x": 5, "y": 5, "check_foreground": False})
    states = [e["clicks"] for e in mac.posted if e.get("type") == mac.kCGEventLeftMouseDown]
    assert states == [1, 2]


def test_right_click_and_scroll(mac):
    from musegadget.platforms.macos import minput
    minput.mouse({"action": "right", "x": 5, "y": 5, "check_foreground": False})
    assert any(e.get("type") == mac.kCGEventRightMouseDown for e in mac.posted)
    minput.mouse({"action": "scroll", "dy": -3})
    assert mac.posted[-1] == {"kind": "scroll", "dy": -3, "dx": 0}
    with pytest.raises(Exception, match="scroll needs"):
        minput.mouse({"action": "scroll"})


def test_click_refused_outside_target_window(mac):
    from musegadget.platforms.macos import minput, mwindows
    mwindows.TARGET.remember({"id": 11, "title": "notes.txt", "exe": "TextEdit"})
    with pytest.raises(Exception, match="nothing clicked"):
        minput.mouse({"x": 1000, "y": 700})          # Safari is there, not notes.txt
    assert not any(e.get("type") == mac.kCGEventLeftMouseDown for e in mac.posted)


# --- windows ------------------------------------------------------------------------

def test_windows_list(mac):
    from musegadget.platforms.macos import mwindows
    listed = mwindows.windows({})["windows"]
    assert [w["id"] for w in listed] == [11, 12, 13]       # the menu bar layer is left out
    assert listed[0]["foreground"] and not listed[2]["foreground"]   # only TextEdit's front window
    assert listed[1]["class_name"] == "com.apple.Safari"
    assert listed[0]["rect"] == {"left": 100, "top": 100, "width": 600, "height": 400}
    assert "owner" not in listed[0]


def test_pick_by_title_exe_id(mac):
    from musegadget.platforms.macos import mwindows
    items = mwindows._list()
    assert mwindows.pick(items, {"title": "apple"})["id"] == 12
    assert mwindows.pick(items, {"exe": "textedit", "title": "other"})["id"] == 13
    assert mwindows.pick(items, {"id": 13})["exe"] == "TextEdit"
    assert mwindows.pick(items, {"title": "Safari"})["id"] == 12      # by program name
    with pytest.raises(Exception):
        mwindows.pick(items, {"title": "nothing like it"})


def test_window_focus_runs_system_events(mac):
    from musegadget.platforms.macos import mwindows
    calls = []
    result = mwindows.window({"action": "focus", "title": "Apple"},
                             osascript=lambda script, args: calls.append(args) or "ok")
    assert calls == [[200, "Apple", "focus", "", "", "", "", 50, 50, 1200, 800]]
    assert result["window"]["title"] == "Apple"


def test_window_maximize_fills_visible_frame(mac):
    from musegadget.platforms.macos import mwindows
    calls = []
    mwindows.window({"action": "maximize", "title": "notes"},
                    osascript=lambda script, args: calls.append(args) or "ok")
    assert calls == [[100, "notes.txt", "move", 0, 25, 1440, 805, 100, 100, 600, 400]]   # below the menu bar, above the Dock


def test_window_maximize_uses_current_displays_not_a_stale_nsscreen_list(mac):
    from musegadget.platforms.macos import mwindows
    # NSScreen still lists only the built-in screen; CoreGraphics knows the display plugged in since
    mac.windows.append(_win(14, 100, "TextEdit", "far.txt", 1600, 100, 500, 400))
    calls = []
    mwindows.window({"action": "maximize", "title": "far.txt"},
                    osascript=lambda script, args: calls.append(args) or "ok")
    assert calls[0][3:7] == [1440, 0, 1920, 1080]
    mac.displays = [(1, _Rect(0, 0, 1440, 900))]
    mac.appkit.NSScreen = types.SimpleNamespace(screens=lambda: [])      # no NSScreen at all
    calls.clear()
    mwindows.window({"action": "maximize", "title": "notes"},
                    osascript=lambda script, args: calls.append(args) or "ok")
    assert calls[0][3:7] == [0, mwindows.MENU_BAR_PT, 1440, 900 - mwindows.MENU_BAR_PT]


def test_window_move_and_topmost(mac):
    from musegadget.platforms.macos import mwindows
    calls = []
    mwindows.window({"action": "move", "title": "notes", "x": 5, "width": 700},
                    osascript=lambda script, args: calls.append(args) or "ok")
    assert calls == [[100, "notes.txt", "move", 5, "", 700, "", 100, 100, 600, 400]]
    with pytest.raises(Exception, match="on top"):
        mwindows.window({"action": "topmost", "title": "notes"})


def test_restore_finds_minimized_window(mac):
    from musegadget.platforms.macos import mwindows
    calls = []
    result = mwindows.window({"action": "restore", "title": "report"},
                             osascript=lambda script, args: calls.append(args) or "300\treport.pdf")
    assert calls == [["report"]] and result["window"] == {"title": "report.pdf", "pid": 300}


# --- screen -------------------------------------------------------------------------

def test_capture_targets(mac):
    from musegadget.platforms.macos import mscreen
    assert mscreen.target({})[0] == {"left": 0, "top": 0, "width": 3360, "height": 1080}
    assert mscreen.target({"monitor": 2})[0] == {"left": 1440, "top": 0, "width": 1920, "height": 1080}
    assert mscreen.target({"window": "notes"})[0] == {"left": 100, "top": 100, "width": 600, "height": 400}
    with pytest.raises(Exception, match="does not exist"):
        mscreen.target({"monitor": 3})


def test_retina_grab_scaled_to_points():
    from PIL import Image
    from musegadget.platforms.macos import mscreen
    retina = Image.new("RGB", (1200, 800))
    assert mscreen.to_points(retina, {"left": 0, "top": 0, "width": 600, "height": 400}).size == (600, 400)


def test_capture_result_shape(mac, tmp_path):
    from PIL import Image
    from musegadget.platforms.macos import mscreen
    result = mscreen.capture({"monitor": 1, "grid": "off", "save_path": str(tmp_path / "s.jpg")},
                             grab=lambda rect: Image.new("RGB", (rect["width"], rect["height"]), "white"))
    payload = result.get("payload", result)
    assert payload["source_width"] == 1440 and payload["origin"] == {"x": 0, "y": 0}
    assert payload["scale"] == pytest.approx(1280 / 1440, rel=1e-3)
    assert (tmp_path / "s.jpg").is_file()


def test_capture_notes_missing_screen_recording(mac, tmp_path):
    from PIL import Image
    from musegadget.platforms.macos import mscreen
    mac.screen_ok = False
    result = mscreen.capture({"grid": "off", "save_path": str(tmp_path / "s.jpg")},
                             grab=lambda rect: Image.new("RGB", (rect["width"], rect["height"])))
    assert "Screen Recording" in result.get("payload", result)["note"]


# --- apps ---------------------------------------------------------------------------

def test_resolve(tmp_path):
    from musegadget.platforms.macos import mapps
    doc = tmp_path / "todo.txt"
    doc.write_text("x")
    none = lambda _n: None      # noqa: E731
    assert mapps.resolve("Safari", which=none) == ["open", "-a", "Safari"]
    assert mapps.resolve("记事本", which=none) == ["open", "-a", "TextEdit"]
    assert mapps.resolve("https://example.com") == ["open", "https://example.com"]
    assert mapps.resolve(str(doc)) == ["open", str(doc)]
    assert mapps.resolve("TextEdit", str(doc), which=none) == ["open", "-a", "TextEdit", str(doc)]
    assert mapps.resolve("Google Chrome", "--incognito", which=none) == \
        ["open", "-a", "Google Chrome", "--args", "--incognito"]
    assert mapps.resolve("/Applications/Foo.app") == ["open", "-a", "/Applications/Foo.app"]
    assert mapps.resolve("ffmpeg", "-version", which=lambda n: "/opt/bin/ffmpeg") == \
        ["/opt/bin/ffmpeg", "-version"]


def _app_windows(*items, front=0):
    return [{"id": i, "title": t, "exe": e, "pid": p, "foreground": i == front} for i, t, e, p in items], front


def test_app_start_reports_new_front_window(mac):
    from musegadget import outcome
    from musegadget.platforms.macos import mapps, mwindows
    notes = (11, "notes.txt", "TextEdit", 100)
    new = (50, "Untitled", "TextEdit", 100)
    lists = iter([_app_windows(notes, front=11), _app_windows(notes, front=11),
                  _app_windows(notes, new, front=50), _app_windows(notes, new, front=50)])
    launched = []
    clock = iter(range(100))
    result = mapps.app_start({"name": "TextEdit"}, launch=lambda argv: launched.append(argv) or 0,
                             listed=lambda: next(lists), focus=lambda w: pytest.fail("already in front"),
                             sleep=lambda s: None, clock=lambda: next(clock) * 0.1)
    assert launched == [["open", "-a", "TextEdit"]]
    assert result["started"] == "TextEdit" and result["pid"] == 100          # the name asked for, as elsewhere
    assert result["window"] == {"hwnd": 50, "title": "Untitled", "exe": "TextEdit", "new_window": True}
    assert result["foreground"] == {"title": "Untitled", "exe": "TextEdit", "hwnd": 50}
    assert (result["outcome"], result["outcome_reason"]) == (outcome.DONE, outcome.CONFIRMED)
    assert mwindows.TARGET.get()["id"] == 50


def test_app_start_same_keys_as_windows_and_linux(mac):
    from musegadget.platforms.macos import mapps
    code = (60, "proj", "Code", 300)                 # "Visual Studio Code" lists its windows as Code
    safari = (12, "Apple", "Safari", 200)
    lists = iter([_app_windows(safari, front=12), _app_windows(safari, code, front=12),
                  _app_windows(safari, code, front=60), _app_windows(safari, code, front=60)])
    clock = iter(range(100))
    result = mapps.app_start({"name": "vscode"}, launch=lambda argv: 0, listed=lambda: next(lists),
                             sleep=lambda s: None, clock=lambda: next(clock) * 0.1)
    assert result["window"]["hwnd"] == 60 and result["window"]["new_window"] and result["pid"] == 300
    lists = iter([_app_windows(safari, front=12)] * 3)
    clock = iter(range(100))
    result = mapps.app_start({"name": "ffmpeg", "wait_ms": 300}, launch=lambda argv: 4321,
                             listed=lambda: next(lists), sleep=lambda s: None, clock=lambda: next(clock) * 0.2)
    assert set(result) == {"started", "pid", "foreground", "note"} and result["pid"] == 4321
    assert "outcome" not in result and "no window" in result["note"]


def test_app_start_failed_open_is_not_sent(monkeypatch):
    import subprocess
    from musegadget import outcome
    from musegadget.platforms.macos import mapps
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: types.SimpleNamespace(returncode=1, stderr=b"no app"))
    with pytest.raises(mapps.MacError) as caught:
        mapps._launch(["open", "-a", "Nope"])
    assert caught.value.outcome_state == outcome.NOT_SENT


# --- human input, clipboard, folder watch ------------------------------------------

def test_human_idle_source():
    from musegadget.platforms.macos import mhuman
    seen = []
    now = [100.0]
    idle = [50.0]
    src = mhuman.IdleSource(lambda kind, at: seen.append(at), lambda *a: None,
                            lambda at: False, idle=lambda: idle[0], clock=lambda: now[0])
    assert not src.poll_once()          # first look: just remembers
    now[0], idle[0] = 101.0, 0.2        # someone touched the mouse
    assert src.poll_once() and seen == [pytest.approx(100.8)]
    now[0], idle[0] = 102.0, 1.2        # nothing new
    assert not src.poll_once()
    src.muse_sending = lambda at: True
    now[0], idle[0] = 103.0, 0.0        # Muse's own event
    assert not src.poll_once()


def test_mac_clipboard(monkeypatch):
    from musegadget import clipboard
    monkeypatch.setattr(sys, "platform", "darwin")
    store = {}

    def run(argv, input=None, **_kw):
        if argv == ["pbcopy"]:
            store["text"] = input.decode("utf-8")
            return types.SimpleNamespace(returncode=0, stdout=b"")
        return types.SimpleNamespace(returncode=0, stdout=store.get("text", "").encode("utf-8"))
    monkeypatch.setattr(clipboard.subprocess, "run", run)
    assert clipboard.clipboard_set({"text": "剪贴板"}) == {"set": 3}
    assert clipboard.clipboard_get({}) == {"text": "剪贴板"}


def test_poll_watch(tmp_path, monkeypatch):
    from musegadget import events
    monkeypatch.setattr(sys, "platform", "darwin")
    (tmp_path / "a.txt").write_text("1")
    watch = events.file_watch(str(tmp_path), recursive=True)
    assert isinstance(watch, events.PollWatch)
    (tmp_path / "b.txt").write_text("2")
    (tmp_path / "a.txt").write_text("changed")
    os.utime(tmp_path / "a.txt", ns=(1, 1))
    sub = tmp_path / "sub"
    sub.mkdir()
    (sub / "c.txt").write_text("3")
    got = set(watch.drain())
    assert ("added", "b.txt") in got and ("modified", "a.txt") in got
    assert ("added", os.path.join("sub", "c.txt")) in got
    (tmp_path / "b.txt").unlink()
    assert ("removed", "b.txt") in watch.drain()
    watch.close()
    assert watch.drain() == []


def test_mac_guide(monkeypatch):
    from musegadget import device_guide
    monkeypatch.setattr(host, "WINDOWS", False)
    monkeypatch.setattr(host, "ANDROID", False)
    monkeypatch.setattr(host, "MACOS", True)
    guide = device_guide.default_guide()
    assert guide.startswith("# Mac gadget") and len(guide.encode("utf-8")) <= device_guide.MAX_BYTES


# --- pairing over the Mac's own Bluetooth ------------------------------------------

def test_ble_database_matches_android_order():
    from musegadget.platforms.macos import mble
    services = [s for s, _ in mble.database("MuseGadget-ABC123", "node", "1.0.0")]
    assert services[0] == mble.SETUP_SERVICE and services[3] == mble.MG_SERVICE
    assert mble.u16(0x180F) in services and len(services) == 8
    chars = {uuid: value for uuid, _props, value in mble.database("n", "node1", "1.0.0")[1][1]}
    assert b'"node":"node1"' in chars[mble.FACTORY_DEVINFO]


def test_ble_helpers():
    from musegadget.platforms.macos import mble
    assert mble.canonical("180f") == mble.u16(0x180F)
    assert mble.canonical(mble.SETUP_RX.lower()) == mble.SETUP_RX
    assert mble.assemble([("A", 0, b"he"), ("A", 2, b"llo"), ("B", 0, b"x")]) == {"A": b"hello", "B": b"x"}
    with pytest.raises(ValueError):
        mble.assemble([("A", 5000, b"x")])
    assert len(mble.mg_control_answers(bytes([10]))) == 3 and mble.mg_control_answers(b"\x01") == []


def test_peripheral_reads_writes_and_disconnect():
    import threading
    from musegadget.platforms.macos import mble
    got, gone = [], threading.Event()
    p = mble.Peripheral("MuseGadget-X", "node", "1.0.0", on_setup_write=got.append,
                        on_disconnect=gone.set, log_line=lambda m: None)
    p.values[mble.SETUP_TX] = b"abcdef"
    assert p.handle_read(mble.SETUP_TX, 2) == (mble.ATT_SUCCESS, b"cdef")
    assert p.handle_read(mble.SETUP_TX, 9)[0] == mble.ATT_INVALID_OFFSET
    assert p.handle_writes([(mble.SETUP_RX, 0, b"{\"a\""), (mble.SETUP_RX, 4, b":1}")]) == mble.ATT_SUCCESS
    for _ in range(50):
        if got:
            break
        import time
        time.sleep(0.01)
    assert got == [b'{"a":1}']

    class Central:
        def maximumUpdateValueLength(self):
            return 182
    p.manager = types.SimpleNamespace(stopAdvertising=lambda: None)
    p._seen(Central())                          # a read: not yet connected
    assert not p.connected and p.mtu() == 185
    p.subscribed(mble.SETUP_TX, Central())
    assert p.connected
    p.unsubscribed(mble.SETUP_TX)
    assert gone.is_set() and not p.connected


def test_setup_writes_reach_the_handler_in_order():
    import random
    import threading
    from musegadget.platforms.macos import mble
    got, done = [], threading.Event()

    def slow(value):
        time.sleep(random.random() * 0.003)        # a thread per write would reorder these
        got.append(value)
        if len(got) == 40:
            done.set()
    p = mble.Peripheral("MuseGadget-X", "node", "1.0.0", on_setup_write=slow, log_line=lambda m: None)
    for i in range(40):
        p.deliver(mble.SETUP_RX, bytes([i]))
    assert done.wait(5)
    assert got == [bytes([i]) for i in range(40)]
    assert p.setup_worker is not None and p.setup_worker.name == "mble-setup-rx"


def test_pairing_run_wires_setup_controller(tmp_path, monkeypatch):
    from musegadget.platforms.macos import mpair

    class FakePeripheral:
        def __init__(self, name, node_id, firmware, on_setup_write, on_disconnect, log_line):
            self.name, self.node_id = name, node_id
            self.write, self.opened, self.served, self.adverts, self.rotations = on_setup_write, 0, 0, [], 0

        def open(self, pump=None):
            self.opened += 1

        def serve(self, pump=None):
            self.served += 1

        def advertise(self, setup_turn=True):
            self.adverts.append(setup_turn)

        def rotate(self):
            self.rotations += 1

        def mtu(self):
            return 185

        def send_packets(self, packets):
            pass

        def disconnect(self, delay):
            pass

        def stop(self):
            pass

    run = mpair.PairingRun(tmp_path / "state", "mgst_" + "a" * 43, peripheral_factory=FakePeripheral,
                           log_line=lambda m: None)
    name = run.start()
    assert name.startswith("MuseGadget") and run.peripheral.opened == run.peripheral.served == 1
    assert run.peripheral.adverts == [True] and run.phase == "waiting"
    assert (tmp_path / "state" / "identity.json").is_file()
    assert run.wait(timeout=0.05, pump=lambda s: None, tick=0.01) is False
    assert run.peripheral.rotations >= 1
    run.stop()


def _repair_state(tmp_path):
    state = tmp_path / "state"
    state.mkdir()
    (state / "pairing.json").write_text('{"old": true}')
    (state / "identity.json").write_text('{"mac": "old"}')
    (state / "sdk_token").write_text("mgst_keep")
    return state


def test_repairing_keeps_the_old_pairing_until_the_new_one_succeeds(tmp_path):
    from musegadget.platforms.macos import mpair
    state = _repair_state(tmp_path)
    mpair.set_aside(state)
    assert not (state / "pairing.json").exists() and (state / "sdk_token").exists()
    (state / "identity.json").write_text('{"mac": "new"}')          # the new run's identity
    assert mpair.settle_aside(state) == "restored"                  # no new pairing: the old one back
    assert (state / "pairing.json").read_text() == '{"old": true}'
    assert (state / "identity.json").read_text() == '{"mac": "old"}'
    mpair.set_aside(state)
    (state / "pairing.json").write_text('{"new": true}')
    assert mpair.settle_aside(state) == "dropped" and not (state / mpair.ASIDE_DIR).exists()
    assert (state / "pairing.json").read_text() == '{"new": true}'
    assert mpair.settle_aside(state) == ""


def test_failed_start_stops_and_puts_the_old_pairing_back(tmp_path):
    from musegadget.platforms.macos import mble, mpair
    state = _repair_state(tmp_path)
    stopped = []

    class Broken:
        def __init__(self, *a, **k):
            pass

        def open(self, pump=None):
            pass

        def serve(self, pump=None):
            raise mble.BleError("service refused")

        def advertise(self, setup_turn=True):
            pytest.fail("advertised after a failed serve")

        def stop(self):
            stopped.append(True)
    run_ = mpair.PairingRun(state, "mgst_" + "a" * 43, peripheral_factory=Broken, log_line=lambda m: None,
                            replace=True)
    with pytest.raises(mble.BleError):
        run_.start()
    assert stopped == [True]
    assert (state / "pairing.json").read_text() == '{"old": true}' and not (state / mpair.ASIDE_DIR).exists()


def test_launcher_copies_program_once(tmp_path, monkeypatch):
    sys.path.insert(0, str(ROOT))
    from macos.app import launcher
    src = tmp_path / "bundle"
    (src / "musegadget").mkdir(parents=True)
    (src / "musegadget" / "__init__.py").write_text('__version__ = "9.9.9"\n')
    (src / "windaemon.py").write_text("print('hi')\n")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    dest = tmp_path / "program"
    assert launcher.ensure_program(src, dest) == dest
    assert (dest / "windaemon.py").is_file() and launcher.bundled_version(dest) == "9.9.9"
    (dest / "proxy.txt").write_text("socks5://x:1\n")
    (dest / "windaemon.py").write_text("changed\n")
    launcher.ensure_program(src, dest)                    # same version: left alone
    assert (dest / "windaemon.py").read_text() == "changed\n" and (dest / "proxy.txt").exists()


def test_menu_script_writes_its_plist_with_plistlib(tmp_path):
    import plistlib
    import re
    import subprocess
    script = (ROOT / "macos" / "muse-gadget-mac.sh").read_text(encoding="utf-8")
    assert "<plist" not in script                       # no plist pasted together from strings
    code = re.search(r'PLIST_STATE="\$STATE" "\$PY" -c \'(.*?)\' \|\|', script, re.S).group(1)
    odd = str(tmp_path / "Muse & <Co> \"x\"")
    env = {**os.environ, "PLIST_OUT": str(tmp_path / "a.plist"), "PLIST_LABEL": "com.musegadget.daemon",
           "PLIST_PY": odd + "/python", "PLIST_DAEMON": odd + "/windaemon.py", "PLIST_HERE": odd,
           "PLIST_STATE": odd + "/state"}
    subprocess.run([sys.executable, "-c", code], env=env, check=True)
    data = plistlib.loads((tmp_path / "a.plist").read_bytes())
    assert data["ProgramArguments"] == [odd + "/python", odd + "/windaemon.py", "--no-token-prompt"]
    assert data["EnvironmentVariables"] == {
        "MUSEGADGET_STATE_DIR": odd + "/state", "LANG": "en_US.UTF-8",
        "PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"}
    assert data["KeepAlive"] == {"SuccessfulExit": False} and data["StandardOutPath"] == odd + "/state/launchd.log"


def test_menu_script_picks_its_python_before_any_item(tmp_path):
    import subprocess
    script = (ROOT / "macos" / "muse-gadget-mac.sh").read_text(encoding="utf-8")
    top = script[:script.index("ensure_deps() {")]
    import re as _re
    rest = script[script.index("ensure_deps() {"):]
    assert 'PY="$APP_RUNTIME"' in top and not _re.search(r"^\s*PY=", rest, _re.M)
    # no venv and no Python 3.10+: the app's Python, chosen at the top (account lists use it)
    app = tmp_path / "Applications" / "Muse Gadget.app" / "Contents" / "MacOS"
    app.mkdir(parents=True)
    (app / "Muse Gadget").write_text("#!/bin/sh\n")
    (app / "Muse Gadget").chmod(0o755)
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "python3").write_text("#!/bin/sh\nexit 1\n")         # macOS's 3.9
    (bin_ / "python3").chmod(0o755)
    probe = top + '\necho "PY=$PY"\n'
    (tmp_path / "probe.sh").write_text(probe)
    out = subprocess.run(["bash", str(tmp_path / "probe.sh")], capture_output=True, text=True,
                         env={"HOME": str(tmp_path), "PATH": f"{bin_}:/usr/bin:/bin",
                              "MUSEGADGET_STATE_DIR": str(tmp_path / "s")})
    assert out.stdout.strip().endswith(f"PY={app / 'Muse Gadget'}"), out.stdout + out.stderr


def test_autostart_plist():
    import plistlib
    sys.path.insert(0, str(ROOT))
    from macos.app import menubar
    data = plistlib.loads(menubar.autostart_plist(["/Applications/Muse Gadget.app/Contents/MacOS/Muse Gadget",
                                                   "--daemon"], Path("/tmp/s")))
    assert data["Label"] == menubar.LABEL and data["ProgramArguments"][1] == "--daemon"
    assert data["KeepAlive"] == {"SuccessfulExit": False}


# --- input.sequence, input.post, ui.* (Accessibility), indicator, observe on a Mac ------

def _post_to_pid(q):
    q.to_pid = []
    q.CGEventPostToPid = lambda pid, ev: q.to_pid.append((pid, ev))


def test_mac_sequence_runs_keys_and_clicks(mac):
    from musegadget import sequence
    steps = sequence.parse_steps([{"do": "key", "keys": "cmd+s"}, {"do": "click", "x": 30, "y": 40},
                                  {"do": "type", "text": "hi"}])
    runner = sequence.make_runner()
    from musegadget.platforms.macos import msteps
    assert isinstance(runner, msteps.MacRunner)
    runner.run(steps)
    keys = [(e["code"], e["down"]) for e in mac.posted if e.get("kind") == "key" and "text" not in e]
    assert keys[:4] == [(55, True), (1, True), (1, False), (55, False)]
    downs = [e for e in mac.posted if e.get("kind") == "mouse" and e["type"] == mac.kCGEventLeftMouseDown]
    assert downs and downs[0]["at"] == (30.0, 40.0)
    assert "".join(e["text"] for e in mac.posted if e.get("text") and e["down"]) == "hi"


def test_mac_sequence_releases_held_keys(mac):
    from musegadget import sequence
    from musegadget.platforms.macos import msteps
    runner = msteps.MacRunner()
    runner.run(sequence.parse_steps([{"do": "key_down", "keys": "shift"}]))      # the run ends holding it
    assert runner.held_keys == [] and "key shift" in runner.released
    assert mac.posted[0] == {"kind": "key", "code": 56, "down": True, "flags": 0x20000}
    assert mac.posted[-1] == {"kind": "key", "code": 56, "down": False, "flags": 0}


def test_mac_post_keys_and_text_go_to_the_program(mac, monkeypatch):
    _post_to_pid(mac)
    from musegadget.platforms.macos import macsession, mpost
    monkeypatch.setattr(macsession, "screen_recording", lambda: False)
    out = mpost.post({"action": "keys", "window": "Safari", "keys": "cmd+l"})
    assert out["window"]["pid"] == 200 and out["pressed"] == "cmd+l"
    assert [(p, e["code"], e["down"]) for p, e in mac.to_pid] == [
        (200, 55, True), (200, 37, True), (200, 37, False), (200, 55, False)]
    assert mac.posted == []                         # nothing went to the real keyboard
    mac.to_pid.clear()
    mpost.post({"action": "text", "window": "Safari", "text": "好a"})
    assert [e.get("text") for _p, e in mac.to_pid if e["down"]] == ["好", "a"]


def test_mac_post_click_defaults_to_the_window_centre(mac, monkeypatch):
    _post_to_pid(mac)
    from musegadget.platforms.macos import macsession, mpost
    monkeypatch.setattr(macsession, "screen_recording", lambda: False)
    out = mpost.post({"action": "click", "window": "notes.txt"})
    assert (out["x"], out["y"]) == (400, 300)
    assert [e["type"] for _p, e in mac.to_pid] == [mac.kCGEventLeftMouseDown, mac.kCGEventLeftMouseUp]
    assert mac.cursor == (10.0, 20.0)               # the real pointer never moved


NOTES = (100, 100, 600, 400)        # where the window list has notes.txt (TextEdit, in front)


class _El:
    def __init__(self, role, title="", kids=(), rect=(0, 0, 10, 10), value=None):
        self.a = {"AXRole": role, "AXTitle": title, "AXChildren": list(kids),
                  "AXPosition": ("pt", rect[0], rect[1]), "AXSize": ("sz", rect[2], rect[3])}
        if value is not None:
            self.a["AXValue"] = value
        self.pressed = 0
        for kid in kids:
            kid.a["AXParent"] = self


def _fake_ax(window):
    ax = types.ModuleType("ApplicationServices")
    ax.kAXValueCGPointType, ax.kAXValueCGSizeType = "pt", "sz"
    app = types.SimpleNamespace(a={"AXWindows": [window], "AXFocusedWindow": window})

    def copy(el, name, _none):
        return (0, el.a[name]) if name in el.a else (-25212, None)
    ax.AXUIElementCopyAttributeValue = copy
    ax.AXUIElementCreateApplication = lambda pid: app
    ax.AXValueGetValue = lambda v, kind, _n: (True, _Point(v[1], v[2]) if kind == "pt" else _Size(v[1], v[2]))
    ax.AXUIElementCopyActionNames = lambda el, _n: (0, ["AXPress"])

    def perform(el, action):
        el.pressed += 1
        return 0
    ax.AXUIElementPerformAction = perform

    def set_attr(el, name, value):
        el.a[name] = value
        return 0
    ax.AXUIElementSetAttributeValue = set_attr
    return ax


def test_mac_ui_find_and_act_press_a_button(mac, monkeypatch):
    ok = _El("AXButton", "OK", rect=(120, 150, 60, 24))
    field = _El("AXTextField", "", rect=(120, 120, 200, 22), value="old")
    window = _El("AXWindow", "notes.txt", [field, _El("AXGroup", "", [ok])], rect=NOTES)
    monkeypatch.setitem(sys.modules, "ApplicationServices", _fake_ax(window))
    from musegadget import executor
    from musegadget.platforms.macos import maccess
    found = maccess.find({"name": "ok", "role": "button"})
    assert found["count"] == 1 and found["elements"][0]["rect"] == {"left": 120, "top": 150, "width": 60, "height": 24}
    ref = found["elements"][0]["ref"]
    out = maccess.act({"action": "click", "ref": ref})
    assert ok.pressed == 1 and out["ref"] == ref
    tree = maccess.tree({})
    assert [e["role"] for e in tree["elements"]] == ["AXWindow", "AXTextField", "AXGroup", "AXButton"]
    fref = tree["elements"][1]["ref"]
    maccess.act({"action": "set_value", "ref": fref, "text": "new"})
    assert field.a["AXValue"] == "new"
    assert maccess.ref_point(ref) == (150, 162)
    assert "ui.wait" in executor.handlers(False, desktop=True, macos=True)


def test_mac_ui_expand_sets_expanded(mac, monkeypatch):
    row = _El("AXRow", "Folder", rect=(10, 10, 100, 20))
    window = _El("AXWindow", "notes.txt", [row], rect=NOTES)
    monkeypatch.setitem(sys.modules, "ApplicationServices", _fake_ax(window))
    from musegadget.platforms.macos import maccess
    ref = maccess.find({"name": "Folder"})["elements"][0]["ref"]
    maccess.act({"action": "expand", "ref": ref})
    assert row.a["AXExpanded"] is True and row.pressed == 0          # not AXShowMenu (a context menu)
    maccess.act({"action": "collapse", "ref": ref})
    assert row.a["AXExpanded"] is False


def test_mac_ax_walk_stops_when_the_program_stops_answering(mac, monkeypatch):
    late = [_El("AXButton", f"b{i}") for i in range(50)]
    window = _El("AXWindow", "notes.txt", [_El("AXButton", "first"), _El("AXGroup", "", late)], rect=NOTES)
    ax = _fake_ax(window)
    timeouts, calls = [], []
    ax.AXUIElementSetMessagingTimeout = lambda el, s: timeouts.append(s) or 0
    copy = ax.AXUIElementCopyAttributeValue

    def hung(el, name, n):
        calls.append(name)
        if el in late:
            return (-25204, None)                   # kAXErrorCannotComplete
        return copy(el, name, n)
    ax.AXUIElementCopyAttributeValue = hung
    monkeypatch.setitem(sys.modules, "ApplicationServices", ax)
    from musegadget.platforms.macos import maccess
    out = maccess.tree({"depth": 5})
    assert len(timeouts) > 3 and set(timeouts) == {maccess.AX_TIMEOUT_S}   # app, windows, children
    assert out["truncated"] and "not answering" in out["note"]
    assert [e["name"] for e in out["elements"]] == ["notes.txt", "first", ""]
    assert len(calls) < 40                                           # not 50 more timeouts
    found = maccess.find({"name": "first"})
    assert found["count"] == 1 and found["truncated"]


def test_mac_ref_goes_stale_when_the_element_changes(mac, monkeypatch):
    ok = _El("AXButton", "OK", rect=(120, 150, 60, 24))
    window = _El("AXWindow", "notes.txt", [ok], rect=NOTES)
    monkeypatch.setitem(sys.modules, "ApplicationServices", _fake_ax(window))
    from musegadget.platforms.macos import maccess
    ref = maccess.find({"name": "OK"})["elements"][0]["ref"]
    ok.a["AXTitle"] = "Cancel"
    with pytest.raises(maccess.MacError, match="stale"):
        maccess.act({"action": "click", "ref": ref})


def test_mac_ui_wait_for_a_window(mac):
    from musegadget.platforms.macos import maccess
    out = maccess.wait({"window": "Apple", "timeout_ms": 100}, sleep=lambda s: None)
    assert out["ok"] and out["matched"]["kind"] == "window" and out["matched"]["exe"] == "Safari"
    with pytest.raises(maccess.MacError, match="timed out"):
        maccess.wait({"window": "nothing-here", "timeout_ms": 0}, sleep=lambda s: None)


def test_mac_indicator_backend_and_child_protocol(mac, monkeypatch):
    from musegadget import indicator
    from musegadget.platforms.macos import macsession, mindicator
    monkeypatch.setattr(macsession, "desktop", lambda: True)
    assert isinstance(indicator.platform_backend(), mindicator.MacIndicator)
    sent = []

    class Proc:
        stdout = ()

        def __init__(self):
            self.stdin = types.SimpleNamespace(write=sent.append, flush=lambda: None)

        def poll(self):
            return None
    argv = []
    backend = mindicator.MacIndicator(spawn=lambda a: argv.append(a) or Proc())
    backend.show("点击「OK」")
    backend.hide()
    assert argv[0][1:3] == ["-m", "musegadget.platforms.macos.mindicator"]
    assert [json.loads(line)["cmd"] for line in sent] == ["show", "hide"]
    assert mindicator.pill_frame(((0, 0), (1440, 805)), 200) == (598.0, 90, 244, 34)


def test_mac_observe_parse_uses_the_window(mac):
    from musegadget.platforms.macos import mobserve
    options = mobserve.parse({"window": "notes.txt", "settle_ms": 100})
    assert options["area"] == {"left": 100, "top": 100, "width": 600, "height": 400}
    assert options["settle_s"] == 0.1


def test_mac_tls_fills_an_empty_ca_list_from_the_keychains(monkeypatch):
    import ssl
    from musegadget import tls
    bundle = "/etc/ssl/certs/ca-certificates.crt"
    if not os.path.exists(bundle):
        pytest.skip("no system CA bundle to stand in for the keychain")
    pem = open(bundle).read()
    asked = []

    def security(argv):
        asked.append(argv[-1])
        return pem if "SystemRoot" in argv[-1] else "garbage -----BEGIN CERTIFICATE-----\nnot base64\n-----END CERTIFICATE-----\n"
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    assert tls._load_mac_roots(context, run=security) > 50
    assert asked == list(tls.MAC_KEYCHAINS)
    monkeypatch.setattr(sys, "platform", "darwin")
    loaded = []
    monkeypatch.setattr(tls, "_load_mac_roots", lambda c: loaded.append(c))
    empty = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    tls._fill_empty_store(empty)
    assert loaded == [empty]


def _fake_vision(lines):
    """Vision with one observation per (text, (x, y, w, h) normalised, origin bottom left)."""
    vision = types.ModuleType("Vision")
    foundation = types.ModuleType("Foundation")
    foundation.NSData = types.SimpleNamespace(dataWithBytes_length_=lambda raw, n: raw)
    foundation.NSMakeRange = lambda start, length: (start, length)
    vision.VNRequestTextRecognitionLevelAccurate = 0
    seen = {}

    class Box:
        def __init__(self, rect):
            self.rect = rect

        def boundingBox(self):
            x, y, w, h = self.rect
            return (x, y), (w, h)

    class Candidate:
        def __init__(self, text, rect):
            self.text, self.rect = text, rect

        def string(self):
            return self.text

        def confidence(self):
            return 0.9

        def boundingBoxForRange_error_(self, rng, _err):
            x, y, w, h = self.rect
            per = w / len(self.text)
            return Box((x + per * rng[0], y, per * rng[1], h)), None

    class Observation(Box):
        def __init__(self, text, rect):
            super().__init__(rect)
            self.candidate = Candidate(text, rect)

        def topCandidates_(self, n):
            return [self.candidate]

    class Request:
        def setRecognitionLevel_(self, v):
            seen["level"] = v

        def setUsesLanguageCorrection_(self, v):
            pass

        def setRecognitionLanguages_(self, v):
            seen["languages"] = v

        def results(self):
            return [Observation(t, r) for t, r in lines]

    class Handler:
        def initWithData_options_(self, data, _o):
            seen["png"] = bytes(data[:8])
            return self

        def performRequests_error_(self, reqs, _e):
            return True, None

    vision.VNRecognizeTextRequest = types.SimpleNamespace(alloc=lambda: types.SimpleNamespace(init=Request))
    vision.VNImageRequestHandler = types.SimpleNamespace(alloc=Handler)
    return vision, foundation, seen


def test_mac_native_ocr_reads_the_gadgets_own_capture(mac, monkeypatch):
    from PIL import Image
    from musegadget import ocr
    from musegadget.platforms.macos import macsession, mscreen
    vision, foundation, seen = _fake_vision([("文件 编辑", (0.0, 0.95, 0.2, 0.04)),
                                             ("Save changes", (0.25, 0.5, 0.5, 0.1))])
    monkeypatch.setitem(sys.modules, "Vision", vision)
    monkeypatch.setitem(sys.modules, "Foundation", foundation)
    monkeypatch.setattr(macsession, "screen_recording", lambda: True)
    grabbed = []

    def grab(rect):
        grabbed.append(dict(rect))
        return Image.new("RGB", (rect["width"], rect["height"]), "white")
    monkeypatch.setattr(mscreen, "_grab", grab)
    assert ocr.native_mac() and ocr.missing() == [] and ocr.status()["engine"] == "apple-vision"
    out = ocr.ocr({"region": "100,100,400,200", "words": True})
    assert grabbed and grabbed[0]["left"] == 100 and grabbed[0]["width"] == 400   # the Gadget's capture, not screencapture
    assert seen["png"].startswith(b"\x89PNG") and seen["languages"][0] == "zh-Hans"
    texts = [line["text"] for line in out["lines"]]
    assert texts == ["文件 编辑", "Save changes"]
    save = out["lines"][1]
    assert save["words"][0]["text"] == "Save" and save["words"][1]["text"] == "changes"
    # Save changes: x 0.25..0.75 of 400 at 100, y (1-0.5-0.1)*200 at 100 -> top 180, height 20
    assert save["rect"]["left"] == 200 and save["rect"]["top"] == 180 and save["rect"]["height"] == 20
    cjk = out["lines"][0]["words"]
    assert [w["text"] for w in cjk] == ["文", "件", "编", "辑"]


def test_mac_indicator_edges_cover_the_screen_like_windows():
    from musegadget.platforms.macos import mindicator
    edges = mindicator.edge_frames(((0, 0), (1440, 900)))
    assert len(edges) == 4
    frames = [f for _s, f in edges]
    g = edges[0][0]["h"]
    assert frames[0] == (0, 900 - g, 1440, g)          # top strip: at the top in AppKit's flipped y
    assert frames[1] == (0, 0, 1440, g)                # bottom
    assert frames[2][0] == 1440 - g and frames[3][0] == 0
    from musegadget import indicator_draw
    px = indicator_draw.rainbow_strip(edges[0][0], 0.25)
    assert px.shape == (g, 1440, 4) and px[0, :, 3].max() > 200


# --- runtime fixes: front window, ref_stale, IME, held modifiers, app names, launchd ------

def test_front_window_comes_from_the_window_server_not_nsworkspace(mac):
    """NSWorkspace stays stale in a daemon with no run loop: the top window decides."""
    from musegadget.platforms.macos import mwindows
    mac.appkit.state["front"] = 200                 # a stale NSWorkspace answer (Safari)
    items = mwindows._list()
    assert [i["exe"] for i in items if i["foreground"]] == ["TextEdit"]
    assert next(i for i in items if i["foreground"])["id"] == 11
    mac.windows.insert(1, _win(14, 200, "Safari", "Front now", 0, 0, 800, 600))
    assert mwindows.front_pid() == 200


def test_front_window_skips_the_daemons_own_windows(mac, monkeypatch):
    import os
    from musegadget.platforms.macos import mwindows
    mac.windows.insert(1, _win(15, os.getpid(), "Python", "", 0, 0, 1440, 900))
    assert mwindows.front_pid() == 100
    assert all(i["pid"] != os.getpid() for i in mwindows._list())


def test_mac_lost_ref_is_ref_stale(mac, monkeypatch):
    from musegadget import outcome
    ok = _El("AXButton", "OK", rect=(120, 150, 60, 24))
    window = _El("AXWindow", "notes.txt", [ok], rect=NOTES)
    ax = _fake_ax(window)
    monkeypatch.setitem(sys.modules, "ApplicationServices", ax)
    from musegadget.platforms.macos import maccess
    with pytest.raises(maccess.MacError) as unknown:
        maccess.act({"action": "click", "ref": 987654})
    assert outcome.reason_for(unknown.value) == outcome.REF_STALE
    ref = maccess.find({"name": "OK"})["elements"][0]["ref"]
    window.a["AXChildren"] = []                     # the button went away
    with pytest.raises(maccess.MacError) as gone:
        maccess.act({"action": "click", "ref": ref})
    assert outcome.reason_for(gone.value) == outcome.REF_STALE
    ref2 = maccess.find({"role": "AXWindow"})["elements"][0]["ref"] if maccess.find({"role": "AXWindow"})["count"] else None
    ax.AXUIElementCreateApplication = lambda pid: types.SimpleNamespace(a={"AXWindows": []})
    if ref2:
        with pytest.raises(maccess.MacError) as closed:
            maccess.act({"action": "click", "ref": ref2})
        assert outcome.reason_for(closed.value) == outcome.REF_STALE


class _FakeTIS:
    """minputsource's ctypes API with an input method (pinyin) or a plain layout on."""
    prop_type, type_layout = "type", "layout"

    def __init__(self, current="ime", select_ok=True):
        self.current, self.select_ok, self.selected = current, select_ok, []

    def copy_current(self):
        return self.current

    def copy_ascii(self):
        return "abc"

    def get_property(self, source, _prop):
        return "layout" if source in ("abc", "us") else "input_mode"

    def equal(self, a, b):
        return a == b

    def select(self, source):
        if not self.select_ok:
            return -50
        self.selected.append(source)
        self.current = source
        return 0

    def release(self, _source):
        pass


def test_ascii_input_switches_away_from_an_input_method_and_back(monkeypatch):
    from musegadget.platforms.macos import minputsource
    monkeypatch.delenv("MUSEGADGET_MAC_IME", raising=False)
    api = _FakeTIS()
    with minputsource.ascii_input(api, sleep=lambda s: None) as ime:
        assert ime == {"input_method": True, "switched": True, "paste": False}
        assert api.current == "abc"
    assert api.selected == ["abc", "ime"]           # put back
    plain = _FakeTIS("us")
    with minputsource.ascii_input(plain, sleep=lambda s: None) as ime:
        assert ime["input_method"] is False
    assert plain.selected == []
    stuck = _FakeTIS(select_ok=False)
    with minputsource.ascii_input(stuck, sleep=lambda s: None) as ime:
        assert ime["paste"] is True                 # cannot switch: minput pastes
    monkeypatch.setenv("MUSEGADGET_MAC_IME", "off")
    with minputsource.ascii_input(_FakeTIS(), sleep=lambda s: None) as ime:
        assert ime["input_method"] is False


class FakeData(bytes):
    @classmethod
    def dataWithBytes_length_(cls, data, n):
        return cls(bytes(data)[:n])


class FakeItem:
    def __init__(self, data=None):
        self.data = dict(data or {})

    @classmethod
    def alloc(cls):
        return cls()

    def init(self):
        return self

    def types(self):
        return list(self.data)

    def dataForType_(self, kind):
        return self.data.get(kind)

    def setData_forType_(self, data, kind):
        self.data[kind] = bytes(data)


class FakeBoard:
    """NSPasteboard: items with several types each, and a change count."""
    def __init__(self, items):
        self.items, self.count = [FakeItem(i) for i in items], 1

    def pasteboardItems(self):
        return self.items

    def changeCount(self):
        return self.count

    def clearContents(self):
        self.items, self.count = [], self.count + 1

    def setString_forType_(self, text, kind):
        self.items.append(FakeItem({kind: text.encode()}))
        return True

    def writeObjects_(self, objects):
        self.items.extend(objects)
        return True

    def text(self):
        return [i.data.get("public.utf8-plain-text", b"").decode() for i in self.items]


@pytest.fixture
def board(mac, monkeypatch):
    from musegadget.platforms.macos import minput
    b = FakeBoard([{"public.utf8-plain-text": b"kept", "public.png": b"\x89PNG"},
                   {"public.file-url": b"file:///a"}])
    monkeypatch.setattr(minput, "_pasteboard", lambda: b)
    monkeypatch.setattr(minput, "PASTE_SETTLE_S", 0)
    mac.appkit.NSPasteboardItem = FakeItem
    monkeypatch.setitem(sys.modules, "Foundation", types.SimpleNamespace(NSData=FakeData))
    return b


def test_typing_pastes_when_the_input_method_cannot_be_switched(mac, board, monkeypatch):
    import contextlib
    from musegadget.platforms.macos import minput, minputsource
    before = [dict(i.data) for i in board.items]
    pasted = []
    monkeypatch.setattr(minput, "press_combo", lambda c: pasted.append((c, board.text())))

    @contextlib.contextmanager
    def stuck():
        yield {"input_method": True, "switched": False, "paste": True}
    monkeypatch.setattr(minputsource, "ascii_input", stuck)
    assert minput.type_text("你好\nab") == 5
    assert pasted == [("cmd+v", ["你好"]), ("cmd+v", ["ab"])]
    assert [i.data for i in board.items] == before   # every item and type put back (image, file too)
    assert [(e["code"], e["down"]) for e in mac.posted] == [(36, True), (36, False)]


def test_paste_keeps_a_clipboard_changed_meanwhile(board):
    from musegadget.platforms.macos import minput
    with minput.pasting("x" * 50000, 0):
        assert board.text() == ["x" * 50000]                  # long text whole, no truncation
        board.clearContents()
        board.setString_forType_("the user's copy", "public.utf8-plain-text")
    assert board.text() == ["the user's copy"]                # not overwritten by the old content


def test_post_paste_waits_longer_and_restores(mac, board, monkeypatch):
    from musegadget.platforms.macos import minput, mpost
    waits = []
    monkeypatch.setattr(mpost, "_key", lambda *a: None)
    monkeypatch.setattr(minput.time, "sleep", waits.append)
    mpost._paste_to(100, "你好")
    assert waits == [mpost.POST_PASTE_SETTLE_S] and mpost.POST_PASTE_SETTLE_S > minput.PASTE_SETTLE_S
    assert board.text() == ["kept", ""]


def test_sequence_held_shift_reaches_later_keys_and_clicks(mac):
    from musegadget import sequence
    from musegadget.platforms.macos import minput, msteps
    runner = msteps.MacRunner()
    runner.run(sequence.parse_steps([{"do": "key_down", "keys": "shift"}, {"do": "key", "keys": "right"},
                                     {"do": "click", "x": 5, "y": 6}, {"do": "key_up", "keys": "shift"},
                                     {"do": "key", "keys": "left"}]))
    shift = 0x20000
    arrows = [e for e in mac.posted if e.get("kind") == "key" and e["code"] in (124, 123)]
    assert all(e["flags"] & shift for e in arrows if e["code"] == 124)     # shift+right
    assert all(not e["flags"] & shift for e in arrows if e["code"] == 123)  # after key_up
    downs = [e for e in mac.posted if e.get("kind") == "mouse" and e["type"] == mac.kCGEventLeftMouseDown]
    assert downs and downs[0]["flags"] & shift                              # shift+click
    assert minput.HELD_FLAGS == 0


def test_held_flags_cleared_when_a_run_ends_holding_cmd(mac):
    from musegadget import sequence
    from musegadget.platforms.macos import minput, msteps
    msteps.MacRunner().run(sequence.parse_steps([{"do": "key_down", "keys": "cmd"}]))
    assert minput.HELD_FLAGS == 0


def test_app_names_are_not_command_line_tools_on_a_case_blind_disk(tmp_path):
    from musegadget.platforms.macos import mapps

    def which(name):
        return {"Mail": "/usr/bin/Mail", "Shortcuts": "/usr/bin/Shortcuts", "ffmpeg": "/opt/bin/ffmpeg"}.get(name)
    listing = {"/usr/bin": ["mail", "shortcuts"], "/opt/bin": ["ffmpeg"]}
    listdir = lambda folder: listing[folder]
    no_app = lambda n: None
    assert mapps.resolve("Mail", which=which, listdir=listdir, app=no_app) == ["open", "-a", "Mail"]
    assert mapps.resolve("Shortcuts", which=which, listdir=listdir, app=no_app) == ["open", "-a", "Shortcuts"]
    assert mapps.resolve("ffmpeg", which=which, listdir=listdir, app=no_app) == ["/opt/bin/ffmpeg"]
    # an app bundle with the same name as a command wins
    assert mapps.resolve("ffmpeg", which=which, listdir=listdir,
                         app=lambda n: "/Applications/ffmpeg.app") == ["open", "-a", "ffmpeg"]


def test_window_actions_refuse_when_the_window_is_gone(mac):
    from musegadget.platforms.macos import mwindows
    assert "the window is gone or has moved" in mwindows.ACT_SCRIPT
    assert "set w to window 1 of p" not in mwindows.ACT_SCRIPT     # never "the first window"


def test_post_scroll_lands_on_the_window(mac, monkeypatch):
    _post_to_pid(mac)
    mac.CGEventSetLocation = lambda ev, at: ev.update(at=tuple(at))
    from musegadget.platforms.macos import macsession, mpost
    monkeypatch.setattr(macsession, "screen_recording", lambda: False)
    mpost.post({"action": "scroll", "window": "notes.txt", "notches": -2})
    assert mac.to_pid[-1][1]["at"] == (400.0, 300.0)
    with pytest.raises(mpost.MacError, match="too long"):
        mpost.post({"action": "text", "window": "notes.txt", "text": "x" * (mpost.MAX_TEXT_CHARS + 1)})


def test_daemon_pids_only_match_muse_gadget():
    sys.path.insert(0, str(ROOT))
    from macos.app import menubar
    app = "/Applications/Muse Gadget.app/Contents/MacOS/Muse Gadget"
    assert menubar.is_daemon_cmdline(["/usr/bin/python3", "/opt/mg/windaemon.py", "--no-token-prompt"])
    assert menubar.is_daemon_cmdline([app, "--daemon", "--no-token-prompt"], app)
    assert menubar.is_daemon_cmdline([app, "/Users/a/Library/Application Support/MuseGadget Program/windaemon.py"])
    assert not menubar.is_daemon_cmdline(["/opt/homebrew/bin/gpg-agent", "--homedir", "/x", "--daemon"])
    assert not menubar.is_daemon_cmdline(["ssh-agent", "--daemon"], app)


def test_launchd_start_loads_a_stopped_agent_again():
    sys.path.insert(0, str(ROOT))
    from macos.app import menubar
    calls = []

    def run(*args, loaded=False):
        calls.append(args[0])
        if args[0] == "print":
            return 0 if loaded else 113
        return 0
    assert menubar.launchd_start(run=run) == 0
    assert calls == ["print", "bootstrap", "kickstart"]   # booted out by a stop: load it again, start it
    calls.clear()
    assert menubar.launchd_start(run=lambda *a: run(*a, loaded=True)) == 0
    assert calls == ["print", "kickstart"]
    failing = lambda *a: 113 if a[0] == "print" else 5
    assert menubar.launchd_start(run=failing) == 5   # the error reaches the caller
    assert menubar.launchd_stop(run=lambda *a: 113) == 0
    assert menubar.LABEL != menubar.LEGACY_LABEL     # the Terminal script keeps its own label


def test_login_item_refuses_a_translocated_app():
    sys.path.insert(0, str(ROOT))
    from macos.app import menubar
    assert menubar.translocated("/private/var/folders/x/AppTranslocation/ABC/d/Muse Gadget.app/Contents/MacOS/Muse Gadget")
    assert menubar.translocated("/Volumes/Muse Gadget/Muse Gadget.app/Contents/MacOS/Muse Gadget")
    assert menubar.translocated("/Applications/Muse Gadget.app/Contents/MacOS/Muse Gadget") is None


def test_program_finder_prefers_the_copied_program(tmp_path, monkeypatch):
    sys.path.insert(0, str(ROOT))
    from macos.app import launcher
    (tmp_path / "token_wizard.py").write_text("WHERE = 'copy'\n")
    finder = launcher.ProgramFinder(tmp_path)
    spec = finder.find_spec("token_wizard")
    assert spec is not None and spec.origin == str(tmp_path / "token_wizard.py")
    assert finder.find_spec("json") is None


def test_ensure_program_swaps_in_a_whole_copy(tmp_path, monkeypatch):
    sys.path.insert(0, str(ROOT))
    from macos.app import launcher
    src, dest = tmp_path / "src", tmp_path / "dest"
    (src / "musegadget").mkdir(parents=True)
    (src / "musegadget" / "__init__.py").write_text('__version__ = "2.0.0"\n')
    (src / "windaemon.py").write_text("new\n")
    (dest / "musegadget").mkdir(parents=True)
    (dest / "musegadget" / "old_only.py").write_text("old\n")
    (dest / "proxy.txt").write_text("socks5://x:1\n")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    launcher.ensure_program(src, dest)
    assert (dest / "windaemon.py").read_text() == "new\n"
    assert not (dest / "musegadget" / "old_only.py").exists()        # a whole new folder
    assert (dest / "proxy.txt").exists()
    assert not [p for p in dest.iterdir() if p.name.startswith(".staging")]


def test_vision_languages_follow_what_this_mac_supports(monkeypatch):
    from musegadget.platforms.macos import mvision

    class Req:
        @classmethod
        def alloc(cls):
            return cls()

        def init(self):
            return self

        def setRecognitionLevel_(self, _l):
            pass

        def supportedRecognitionLanguagesAndReturnError_(self, _e):
            return ["en-US", "fr-FR", "de-DE"], None          # macOS 12: no Chinese
    vision = types.SimpleNamespace(VNRecognizeTextRequest=Req, VNRequestTextRecognitionLevelAccurate=0)
    monkeypatch.setattr(mvision, "_vision", lambda: (vision, None))
    monkeypatch.setattr(mvision, "_supported", None)
    assert mvision.languages() == ["en-US"]


def test_osascript_errors_name_the_right_permission():
    from musegadget.platforms.macos import macsession

    def fail(text):
        return lambda *a, **k: types.SimpleNamespace(returncode=1, stderr=text.encode(), stdout=b"")
    with pytest.raises(macsession.MacError, match="Automation"):
        macsession.osascript("x", run=fail("execution error: Not authorized to send Apple events to System Events. (-1743)"))
    with pytest.raises(macsession.MacError, match="Accessibility"):
        macsession.osascript("x", run=fail("osascript is not allowed assistive access. (-25211)"))
    with pytest.raises(macsession.MacError, match="no such window"):
        macsession.osascript("x", run=fail("execution error: System Events got an error: Invalid index. (-1719)"))


def test_mac_tls_takes_only_trusted_roots(monkeypatch):
    import plistlib
    from musegadget import tls
    bundle = "/etc/ssl/certs/ca-certificates.crt"
    if not os.path.exists(bundle):
        pytest.skip("no system CA bundle to stand in for the keychain")
    blocks = tls._pem_blocks(open(bundle).read())[:3]
    apple, mdm, stray = blocks
    sha = [tls._sha1(b) for b in blocks]
    admin = plistlib.dumps({"trustList": {
        sha[1]: {"trustSettings": [{"kSecTrustSettingsResult": 1}]},     # MDM root, trusted
        sha[0]: {"trustSettings": [{"kSecTrustSettingsResult": 3}]},     # an Apple root marked Never Trust
    }})

    def security(argv):
        return apple if "SystemRoot" in argv[-1] else mdm + stray
    pem = tls._mac_roots_pem(run=security, export=lambda flag: admin if flag == "-d" else None)
    assert mdm in pem and apple not in pem and stray not in pem
    monkeypatch.setattr(tls, "_mac_pem", None)
    assert tls._mac_roots_pem(run=lambda a: "") == ""     # injected run: nothing cached
    assert tls._mac_pem is None


def test_pairing_cancel_is_not_a_success():
    from musegadget.platforms.macos import mpair
    run_ = mpair.PairingRun(Path("/tmp/none"), "t")
    run_.peripheral = types.SimpleNamespace(rotate=lambda: None)
    run_.controller = types.SimpleNamespace(confirm_press=lambda: True)
    run_.cancel()
    assert run_.wait(timeout=1, pump=lambda s: None) is False
    assert run_.confirm() is False                    # a confirm dialog outliving the run does nothing


def test_pairing_stops_when_a_service_is_never_confirmed(monkeypatch):
    from musegadget.platforms.macos import mble
    p = mble.Peripheral("MuseGadget-1", "n", "1.0.0", on_setup_write=lambda d: None)

    class Obj:
        def __getattr__(self, name):
            return lambda *a, **k: Obj()
    cb = types.SimpleNamespace(CBMutableService=Obj(), CBMutableCharacteristic=Obj(), CBUUID=Obj())
    p.cb, p.foundation = cb, None
    p.manager = types.SimpleNamespace(addService_=lambda s: None)      # no didAddService ever comes
    with pytest.raises(mble.BleError, match="did not confirm"):
        p.serve(timeout=0.05, pump=lambda s: time.sleep(0.01))


def test_poll_watch_reports_overflow_not_false_removals(tmp_path, monkeypatch):
    from musegadget import events
    for i in range(5):
        (tmp_path / f"f{i}").write_text("x")
    monkeypatch.setattr(events, "MAX_POLL_ENTRIES", 10)
    watch = events.PollWatch(str(tmp_path), recursive=False)
    for i in range(5, 12):
        (tmp_path / f"f{i}").write_text("x")
    assert watch.drain() == [("overflow", "")]
    assert watch.drain() == []                         # once, and no "removed" for files past the cut
    monkeypatch.setattr(events, "MAX_POLL_ENTRIES", 4)
    with pytest.raises(events.EventError, match="too many files"):
        events.PollWatch(str(tmp_path), recursive=False)


def test_captured_daemon_logs_are_trimmed(tmp_path):
    import windaemon
    log = tmp_path / "launchd.log"
    log.write_bytes(b"a" * 3000 + b"TAIL")
    windaemon.trim_captured_logs(tmp_path, max_bytes=1000, keep=100)
    data = log.read_bytes()
    assert len(data) == 100 and data.endswith(b"TAIL")


def test_indicator_on_macos_15_hides_for_captures_and_stays_still(monkeypatch):
    from musegadget.platforms.macos import mindicator
    monkeypatch.delenv("MUSEGADGET_MAC_INDICATOR_HIDE", raising=False)
    assert mindicator.sharing_none_reliable(14) and not mindicator.sharing_none_reliable(15)
    monkeypatch.setenv("MUSEGADGET_MAC_INDICATOR_HIDE", "never")
    assert mindicator.sharing_none_reliable(15)
    assert "--static" in mindicator.child_argv(1, static=True)
    assert "--static" not in mindicator.child_argv(1, static=False)


def test_indicator_strip_image_owns_its_pixels():
    from musegadget.platforms.macos import mindicator
    made = {}
    q = types.SimpleNamespace(
        CFDataCreate=lambda _a, data, n: made.setdefault("cfdata", bytes(data[:n])),
        CGDataProviderCreateWithCFData=lambda cf: ("provider", cf),
        CGDataProviderCreateWithData=lambda *a: pytest.fail("borrows a temporary buffer"),
        kCGImageAlphaPremultipliedFirst=2, kCGBitmapByteOrder32Little=8192, kCGRenderingIntentDefault=0,
        CGColorSpaceCreateDeviceRGB=lambda: "rgb",
        CGImageCreate=lambda *a: ("image", a[7]))
    strip = mindicator.edge_frames(((0, 0), (200, 100)))[0][0]
    image = mindicator.strip_image(strip, 0.0, q)
    assert image[1][0] == "provider" and made["cfdata"]


# --- macOS input/accessibility fixes (2026-12-30) -----------------------------------

def _mouse_events(q):
    return [(e["type"], e["at"], e["button"]) for e in q.posted if e.get("kind") == "mouse"]


def test_mouse_down_move_up_drags_with_the_held_button(mac):
    from musegadget.platforms.macos import minput
    minput.mouse({"action": "down", "x": 150, "y": 150})
    minput.mouse({"action": "move", "x": 300, "y": 200})
    minput.mouse({"action": "up", "x": 320, "y": 210})
    kinds = [t for t, _at, _b in _mouse_events(mac)]
    assert kinds == [mac.kCGEventMouseMoved, mac.kCGEventLeftMouseDown, mac.kCGEventLeftMouseDragged,
                     mac.kCGEventLeftMouseDragged, mac.kCGEventLeftMouseUp]
    assert minput.HELD_BUTTONS == []
    mac.posted.clear()
    minput.mouse({"action": "move", "x": 10, "y": 10})             # nothing held: a plain move
    assert [t for t, _a, _b in _mouse_events(mac)] == [mac.kCGEventMouseMoved]


def test_right_button_held_moves_are_right_drags(mac):
    from musegadget.platforms.macos import minput
    minput.mouse({"action": "down", "button": "right", "x": 150, "y": 150})
    minput.mouse({"action": "move", "x": 200, "y": 160})
    assert _mouse_events(mac)[-1] == (mac.kCGEventRightMouseDragged, (200.0, 160.0), mac.kCGMouseButtonRight)
    minput.mouse({"action": "up", "button": "right"})
    assert minput.HELD_BUTTONS == []


def test_held_button_seen_by_the_window_server_drags_too(mac):
    from musegadget.platforms.macos import minput
    mac.kCGEventSourceStateCombinedSessionState = 0
    mac.CGEventSourceButtonState = lambda _state, button: button == mac.kCGMouseButtonCenter
    minput._move(40, 50)
    assert _mouse_events(mac)[-1] == (mac.kCGEventOtherMouseDragged, (40.0, 50.0), mac.kCGMouseButtonCenter)


def test_sequence_down_move_up_drags(mac):
    from musegadget import sequence
    from musegadget.platforms.macos import msteps
    steps = sequence.parse_steps([{"do": "down", "x": 150, "y": 150}, {"do": "move", "x": 400, "y": 300},
                                  {"do": "up", "x": 410, "y": 310}])
    msteps.MacRunner().run(steps)
    kinds = [t for t, _a, _b in _mouse_events(mac)]
    assert kinds[-3:] == [mac.kCGEventLeftMouseDragged, mac.kCGEventLeftMouseDragged, mac.kCGEventLeftMouseUp]
    assert kinds.count(mac.kCGEventLeftMouseDown) == 1


def test_ocr_and_image_refs_click_at_their_box(mac, monkeypatch):
    from musegadget import refs
    from musegadget.platforms.macos import maccess, minput, msteps
    ref = refs.TABLE.add_text("Sign in zz-mac", {"left": 200, "top": 300, "width": 100, "height": 20})
    assert maccess.ref_point(ref) == (250, 310)
    assert maccess.ref_point(f"#{ref}") == (250, 310)
    assert msteps._locate_ref(ref) == (250, 310)
    out = minput.mouse({"ref": ref, "check_foreground": False})
    assert (out["x"], out["y"]) == (250, 310)
    assert _mouse_events(mac)[-1][:2] == (mac.kCGEventLeftMouseUp, (250.0, 310.0))
    monkeypatch.setitem(sys.modules, "ApplicationServices", _fake_ax(_ax_window_at("notes.txt", NOTES)))
    with pytest.raises(maccess.MacError, match="not a UI element"):
        maccess.act({"action": "click", "ref": ref})


def test_bad_refs_are_mac_errors_not_value_errors(mac):
    from musegadget.platforms.macos import maccess, minput
    for bad in ("abc", "#x", 0, True):
        with pytest.raises(maccess.MacError):
            maccess.ref_point(bad)
    with pytest.raises(maccess.MacError):
        minput.mouse({"ref": "#nope"})
    with pytest.raises(maccess.MacError):
        maccess.act({"action": "click", "ref": "twelve"})


def test_post_to_an_ocr_ref_targets_the_window_under_it(mac, monkeypatch):
    _post_to_pid(mac)
    from musegadget import refs
    from musegadget.platforms.macos import macsession, mpost
    monkeypatch.setattr(macsession, "screen_recording", lambda: False)
    ref = refs.TABLE.add_text("Go zz-post", {"left": 1000, "top": 600, "width": 40, "height": 20})
    out = mpost.post({"action": "click", "ref": ref, "verify": False})
    assert out["window"]["pid"] == 200 and (out["x"], out["y"]) == (1020, 610)     # Safari is there
    assert {p for p, _e in mac.to_pid} == {200}


def _ax_window_at(title, rect, kids=()):
    return _El("AXWindow", title, list(kids), rect=rect)


def test_root_matches_the_window_by_place_not_title(mac, monkeypatch):
    first = _ax_window_at("notes.txt", (300, 300, 400, 300), [_El("AXButton", "Wrong")])
    second = _ax_window_at("notes.txt", NOTES, [_El("AXButton", "Right")])
    ax = _fake_ax(first)
    ax.AXUIElementCreateApplication = lambda pid: types.SimpleNamespace(
        a={"AXWindows": [first, second], "AXFocusedWindow": first})
    monkeypatch.setitem(sys.modules, "ApplicationServices", ax)
    from musegadget.platforms.macos import maccess
    names = [e["name"] for e in maccess.tree({})["elements"]]
    assert "Right" in names and "Wrong" not in names


def test_root_refuses_when_no_ax_window_is_at_the_window(mac, monkeypatch):
    elsewhere = _ax_window_at("notes.txt", (0, 0, 10, 10), [_El("AXButton", "OK")])
    monkeypatch.setitem(sys.modules, "ApplicationServices", _fake_ax(elsewhere))
    from musegadget.platforms.macos import maccess
    with pytest.raises(maccess.MacError, match="no window at 100,100 600x400"):
        maccess.find({"name": "OK"})


def test_ax_api_disabled_is_the_accessibility_permission(mac, monkeypatch):
    from musegadget import outcome
    window = _ax_window_at("notes.txt", NOTES, [_El("AXButton", "OK")])
    ax = _fake_ax(window)
    ax.AXUIElementCopyAttributeValue = lambda el, name, n: (-25211, None)
    monkeypatch.setitem(sys.modules, "ApplicationServices", ax)
    from musegadget.platforms.macos import maccess
    with pytest.raises(maccess.MacError, match="Accessibility") as err:
        maccess.find({"name": "OK"})
    assert outcome.reason_for(err.value) == outcome.PERMISSION


def test_ui_wait_gone_does_not_succeed_when_ax_is_unavailable(mac, monkeypatch):
    window = _ax_window_at("notes.txt", NOTES, [_El("AXButton", "OK")])
    ax = _fake_ax(window)
    ax.AXUIElementCopyAttributeValue = lambda el, name, n: (-25211, None)
    monkeypatch.setitem(sys.modules, "ApplicationServices", ax)
    from musegadget.platforms.macos import maccess
    with pytest.raises(maccess.MacError, match="Accessibility"):
        maccess.wait({"name": "OK", "gone": True, "timeout_ms": 100}, sleep=lambda s: None)
    finder = maccess.ElementFinder({"name": "OK"})
    with pytest.raises(maccess.MacError):
        finder()


def test_unresponsive_program_is_not_gone(mac, monkeypatch):
    window = _ax_window_at("notes.txt", NOTES, [_El("AXButton", "OK")])
    ax = _fake_ax(window)
    copy = ax.AXUIElementCopyAttributeValue
    ax.AXUIElementCopyAttributeValue = lambda el, name, n: (-25204, None) if el is window and name == "AXChildren" \
        else copy(el, name, n)
    monkeypatch.setitem(sys.modules, "ApplicationServices", ax)
    from musegadget.platforms.macos import maccess
    with pytest.raises(maccess.Unresponsive):
        maccess.wait({"name": "OK", "gone": True, "timeout_ms": 100}, sleep=lambda s: None)


def test_element_in_a_window_not_open_is_absent_not_an_error(mac, monkeypatch):
    monkeypatch.setitem(sys.modules, "ApplicationServices", _fake_ax(_ax_window_at("notes.txt", NOTES)))
    from musegadget.platforms.macos import maccess
    assert maccess.ElementFinder({"name": "OK", "window": "no-such-window"})() is None
    out = maccess.wait({"name": "OK", "window": "no-such-window", "gone": True, "timeout_ms": 100},
                       sleep=lambda s: None)
    assert out["ok"] and out["gone"]


def test_trigger_element_check_raises_instead_of_reporting_gone(mac, monkeypatch):
    window = _ax_window_at("notes.txt", NOTES, [_El("AXButton", "OK")])
    ax = _fake_ax(window)
    ax.AXUIElementCopyAttributeValue = lambda el, name, n: (-25211, None)
    monkeypatch.setitem(sys.modules, "ApplicationServices", ax)
    from musegadget import triggers
    from musegadget.platforms.macos import maccess
    condition = triggers.Element({"name": "OK", "gone": True})
    with pytest.raises(maccess.MacError):
        condition.check()                       # the trigger loop skips this tick


def test_chromium_is_asked_for_its_tree_once(mac, monkeypatch):
    web = _ax_window_at("Apple", (50, 50, 1200, 800), [_El("AXGroup", "")])
    ax = _fake_ax(web)
    app = types.SimpleNamespace(a={"AXWindows": [web], "AXFocusedWindow": web})
    ax.AXUIElementCreateApplication = lambda pid: app
    sets = []
    real_set = ax.AXUIElementSetAttributeValue
    ax.AXUIElementSetAttributeValue = lambda el, name, value: sets.append((el, name)) or real_set(el, name, value)
    monkeypatch.setitem(sys.modules, "ApplicationServices", ax)
    from musegadget.platforms.macos import maccess, mwindows
    monkeypatch.setattr(mwindows, "_bundle_ids", lambda pids=(): {100: "com.apple.TextEdit",
                                                                   200: "com.google.Chrome"})
    maccess.tree({"window": "Apple"})
    maccess.tree({"window": "Apple"})
    assert [n for el, n in sets if el is app] == ["AXManualAccessibility", "AXEnhancedUserInterface"]


def test_chromium_with_web_content_is_left_alone_and_others_not_enhanced(mac, monkeypatch):
    web = _ax_window_at("Apple", (50, 50, 1200, 800), [_El("AXGroup", "", [_El("AXWebArea", "page")])])
    ax = _fake_ax(web)
    app = types.SimpleNamespace(a={"AXWindows": [web], "AXFocusedWindow": web})
    ax.AXUIElementCreateApplication = lambda pid: app
    monkeypatch.setitem(sys.modules, "ApplicationServices", ax)
    from musegadget.platforms.macos import maccess, mwindows
    monkeypatch.setattr(mwindows, "_bundle_ids", lambda pids=(): {200: "com.brave.Browser"})
    maccess.tree({"window": "Apple"})
    assert "AXEnhancedUserInterface" not in app.a and app.a["AXManualAccessibility"] is True
    assert not maccess.chromium_family({"class_name": "com.apple.Safari", "pid": 200})
    assert maccess.chromium_family({"class_name": "com.microsoft.edgemac.Beta", "pid": 1})


def test_electron_app_is_chromium_family(mac, monkeypatch, tmp_path):
    from musegadget.platforms.macos import maccess, mwindows
    bundle = tmp_path / "Slack.app"
    (bundle / "Contents" / "Frameworks" / "Electron Framework.framework").mkdir(parents=True)
    monkeypatch.setattr(mwindows, "bundle_path", lambda pid: str(bundle))
    assert maccess.chromium_family({"class_name": "com.tinyspeck.slackmacgap", "pid": 5})
    monkeypatch.setattr(mwindows, "bundle_path", lambda pid: str(tmp_path / "Other.app"))
    assert not maccess.chromium_family({"class_name": "com.example.other", "pid": 5})


class _Url:
    def __init__(self, path):
        self._p = path

    def path(self):
        return self._p

    def lastPathComponent(self):
        return self._p.rsplit("/", 1)[-1]


def _localized_mac(mac, monkeypatch):
    """A Mac in Chinese: the window list names programs 文本编辑, 访达, 谷歌浏览器."""
    mac.windows = [
        _win(21, 100, "文本编辑", "未命名", 100, 100, 600, 400),
        _win(22, 300, "Google Chrome", "新标签页", 50, 50, 1200, 800),
        _win(23, 400, "访达", "下载", 200, 200, 500, 300),
        _win(24, 500, "Safari浏览器", "Apple", 10, 10, 900, 700),
    ]
    paths = {100: "/System/Applications/TextEdit.app", 300: "/Applications/Google Chrome.app",
             400: "/System/Library/CoreServices/Finder.app", 500: "/Applications/Safari.app"}
    bundles = {100: "com.apple.TextEdit", 300: "com.google.Chrome", 400: "com.apple.finder",
               500: "com.apple.Safari"}

    class App(_App):
        def bundleURL(self):
            return _Url(paths[self.pid]) if self.pid in paths else None
    mac.appkit.NSRunningApplication = types.SimpleNamespace(
        runningApplicationWithProcessIdentifier_=lambda pid: App(pid, bundles.get(pid, "")))
    from musegadget.platforms.macos import mwindows
    monkeypatch.setattr(mwindows, "_bundle_ids", lambda pids=(): {p: bundles.get(p, "") for p in pids})


def test_mac_windows_carry_the_unlocalized_app_name(mac, monkeypatch):
    _localized_mac(mac, monkeypatch)
    from musegadget.platforms.macos import mwindows
    items = {i["id"]: i for i in mwindows.windows({})["windows"]}
    assert items[21]["exe"] == "文本编辑" and items[21]["app"] == "TextEdit"
    assert items[21]["class_name"] == "com.apple.TextEdit" and items[23]["app"] == "Finder"


def test_mac_aliases_find_localized_programs(mac, monkeypatch):
    _localized_mac(mac, monkeypatch)
    from musegadget.platforms.macos import mwindows
    items = mwindows._list()
    pick = lambda **p: mwindows.pick(items, p)["id"]        # noqa: E731
    assert pick(title="记事本") == 21 and pick(title="TextEdit") == 21 and pick(title="Notepad") == 21
    assert pick(title="访达") == 23 and pick(title="Finder") == 23
    assert pick(title="Chrome") == 22 and pick(title="Safari") == 24
    assert pick(exe="TextEdit") == 21 and pick(exe="com.apple.finder") == 23 and pick(exe="文本编辑") == 21
    assert {i["id"] for i in mwindows.match("浏览器", items)} == {22, 24}
    assert [i["id"] for i in mwindows.match("Edge", items)] == []
    from musegadget.platforms.macos import mwatch
    assert [w["id"] for w in mwatch.WindowFinder()("记事本")] == [21]


def test_mac_app_start_recognises_its_window_by_bundle_name(mac, monkeypatch):
    _localized_mac(mac, monkeypatch)
    from musegadget.platforms.macos import mwindows
    item = next(i for i in mwindows._list() if i["id"] == 21)
    assert "textedit" in mwindows.program_stems(item) and "文本编辑" in mwindows.program_stems(item)


def test_windows_and_linux_aliases_unchanged():
    from musegadget import winalias
    assert winalias.matches("记事本", "无标题 - Notepad", "notepad.exe")
    assert not winalias.matches("记事本", "x - Notepad++", "notepad++.exe")
    assert not winalias.matches("Edge", "Edge cases - Google Chrome", "chrome.exe")
    assert winalias.matches("浏览器", "x", "firefox")
    assert not winalias.matches("微信", "企业微信", "WXWork.exe")
    assert winalias.matches("Terminal", "bash", "gnome-terminal-server")


def test_indicator_capture_guards_nest(mac):
    from musegadget.platforms.macos import mindicator
    sent = []

    class Proc:
        stdout = ()

        def __init__(self):
            self.stdin = types.SimpleNamespace(write=sent.append, flush=lambda: None)

        def poll(self):
            return None
    backend = mindicator.MacIndicator(spawn=lambda a: Proc())
    backend.show("one")
    outer = backend.hidden()
    outer.__enter__()                       # the ack never comes: waits ACK_WAIT_S at most
    with backend.hidden():
        backend.show("two")                 # during a capture: text only
    cmds = [json.loads(line) for line in sent]
    assert [c["cmd"] for c in cmds] == ["show", "hide_now", "show"]
    assert cmds[-1].get("quiet") is True
    outer.__exit__(None, None, None)
    assert [json.loads(line)["cmd"] for line in sent][-1] == "restore"
    assert backend.guards == 0
    with backend.hidden():
        pass
    assert [json.loads(line)["cmd"] for line in sent][-2:] == ["hide_now", "restore"]


def test_indicator_joins_full_screen_spaces():
    src = (ROOT / "musegadget" / "platforms" / "macos" / "mindicator.py").read_text(encoding="utf-8")
    assert "NSWindowCollectionBehaviorFullScreenAuxiliary" in src


def test_typing_refused_while_secure_input_is_on(mac, monkeypatch):
    from musegadget import outcome
    from musegadget.platforms.macos import minput
    monkeypatch.setattr(minput, "secure_input", lambda: True)
    mac.flags_held = 0x20000                # a held shift would be let go: not even that is sent
    with pytest.raises(minput.MacError, match="secure input") as err:
        minput.keyboard({"text": "secret", "check_foreground": False})
    assert mac.posted == [] and outcome.reason_for(err.value) == outcome.REFUSED
    with pytest.raises(minput.MacError, match="secure input"):
        minput.type_text("x")
    minput.keyboard({"keys": "cmd+s", "check_foreground": False})   # keys still go
    assert mac.posted


def test_sequence_type_refused_while_secure_input_is_on(mac, monkeypatch):
    from musegadget import sequence
    from musegadget.platforms.macos import minput, msteps
    monkeypatch.setattr(minput, "secure_input", lambda: True)
    runner = msteps.MacRunner()
    with pytest.raises(Exception, match="secure input"):
        runner.run(sequence.parse_steps([{"do": "type", "text": "pw"}]))
    assert not [e for e in mac.posted if e.get("text")]


def test_secure_input_probe_is_false_without_carbon(monkeypatch):
    from musegadget.platforms.macos import minput
    monkeypatch.setattr(minput, "_CARBON", [])
    import ctypes
    monkeypatch.setattr(ctypes.cdll, "LoadLibrary", lambda path: (_ for _ in ()).throw(OSError("no Carbon")))
    assert minput.secure_input() is False
    monkeypatch.setattr(minput, "_CARBON", [lambda: True])
    assert minput.secure_input() is True
