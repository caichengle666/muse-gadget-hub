"""macOS desktop (musegadget/platforms/macos) against fake Quartz/AppKit modules:
what is posted, listed and run, without a Mac."""

from __future__ import annotations

import ast
import os
import sys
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
    from musegadget.platforms.macos import macsession, minput, mwindows
    monkeypatch.setattr(macsession, "accessibility", lambda: True)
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
    assert "ui.find" not in desktop and "input.post" not in desktop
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
    assert calls == [[200, "Apple", "focus", "", "", "", ""]]
    assert result["window"]["title"] == "Apple"


def test_window_maximize_fills_visible_frame(mac):
    from musegadget.platforms.macos import mwindows
    calls = []
    mwindows.window({"action": "maximize", "title": "notes"},
                    osascript=lambda script, args: calls.append(args) or "ok")
    assert calls == [[100, "notes.txt", "move", 0, 25, 1440, 805]]   # below the menu bar, above the Dock


def test_window_move_and_topmost(mac):
    from musegadget.platforms.macos import mwindows
    calls = []
    mwindows.window({"action": "move", "title": "notes", "x": 5, "width": 700},
                    osascript=lambda script, args: calls.append(args) or "ok")
    assert calls == [[100, "notes.txt", "move", 5, "", 700, ""]]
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


def test_app_start_reports_new_front_window(mac):
    from musegadget.platforms.macos import mapps, mwindows
    fronts = iter([{"id": 11, "title": "notes.txt", "exe": "TextEdit", "pid": 100},
                   {"id": 50, "title": "Untitled", "exe": "TextEdit", "pid": 100},
                   {"id": 50, "title": "Untitled", "exe": "TextEdit", "pid": 100}])
    launched = []
    clock = iter(range(100))
    result = mapps.app_start({"name": "TextEdit"}, launch=launched.append, front=lambda: next(fronts),
                             sleep=lambda s: None, clock=lambda: next(clock) * 0.1)
    assert launched and launched[0][:2] == ["open", "-a"]
    assert result["new_window"] and result["foreground"]["hwnd"] == 50
    assert mwindows.TARGET.get()["id"] == 50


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
