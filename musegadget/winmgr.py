"""``ui.window``: minimize, maximize, restore, close, move, resize, pin.

Plain Win32 (EnumWindows / ShowWindow / SetWindowPos), no UI Automation,
so it works without comtypes and on windows whose UIA tree is empty.
``find_windows`` is shared with ``screen.capture`` and ``ui.*``.
"""

from __future__ import annotations

import functools
import os
import time

STATES = {"minimize": 6, "maximize": 3, "restore": 9}   # SW_* for ShowWindow
ACTIONS = ("focus", "minimize", "maximize", "restore", "close", "move", "topmost", "untopmost")
_WM_CLOSE = 0x0010
_SWP_NOSIZE, _SWP_NOMOVE, _SWP_NOZORDER, _SWP_NOACTIVATE = 0x1, 0x2, 0x4, 0x10
_HWND_TOPMOST, _HWND_NOTOPMOST = -1, -2
_GWL_EXSTYLE, _WS_EX_TOPMOST = -20, 0x8

SPECS = {
    "ui.windows": {
        "description": "List visible app windows: hwnd, title, pid, exe, class_name, state, visible rect (null when minimized), topmost, foreground.",
        "required": {},
        "optional": {},
    },
    "ui.window": {
        "description": (
            "Change a top-level window found by title substring (or hwnd): "
            "focus (bring to front), minimize, maximize, restore, close (asks "
            "politely, like the X button), move (x/y and/or width/height of the "
            "visible frame, virtual-desktop pixels), topmost, untopmost."
        ),
        "required": {
            "action": {"type": "string", "description": "focus/minimize/maximize/restore/close/move/topmost/untopmost."},
        },
        "optional": {
            "title": {"type": "string", "description": "Window title substring (case-insensitive); "
                      "when no title contains it, the program's exe name (telegram = Telegram.exe)."},
            "exe": {"type": "string", "description": "Program exe name (Telegram.exe or telegram); "
                    "with title, the window of that program whose title contains it."},
            "hwnd": {"type": "integer", "description": "Exact window handle, e.g. from ui.windows."},
            "x": {"type": "integer", "description": "move: new left edge."},
            "y": {"type": "integer", "description": "move: new top edge."},
            "width": {"type": "integer", "description": "move: new width."},
            "height": {"type": "integer", "description": "move: new height."},
        },
    },
}


class WindowError(Exception):
    """A ui.window command could not be carried out."""


# Shell surfaces that are windows but not apps: taskbar, desktop.
SHELL_CLASSES = frozenset({"Shell_TrayWnd", "Shell_SecondaryTrayWnd", "Progman", "WorkerW"})


def as_hwnd(value) -> int | None:
    """An hwnd given as a number, or a title that is all digits; else None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _exe_stem(exe: str) -> str:
    name = (exe or "").strip().lower()
    return name[:-4] if name.endswith(".exe") else name


def match_windows(windows: list[dict], title=None, hwnd=None, exe=None) -> list[dict]:
    """Windows matching an exact hwnd, else an exe name, else a title substring; foreground first.

    A title that is all digits is taken as an hwnd, so callers can pass
    the hwnd from ui.windows anywhere a title goes. A title no window title
    contains also matches the program's exe name (Telegram's window is titled
    after the chat, its exe is Telegram.exe), so every ``window`` parameter
    takes either.
    """
    if exe:
        stem = _exe_stem(str(exe))
        found = [w for w in windows if _exe_stem(w.get("exe", "")) == stem]
        if title and isinstance(title, str) and title.strip():
            needle = title.strip().lower()
            found = [w for w in found if needle in w["title"].lower()]
        return sorted(found, key=lambda w: not w["foreground"])
    hwnd = hwnd or as_hwnd(title)
    if hwnd:
        try:
            hwnd = int(hwnd)
        except (TypeError, ValueError):
            raise WindowError("hwnd must be an integer") from None
        return [w for w in windows if w["hwnd"] == hwnd]
    if not isinstance(title, str) or not title.strip():
        raise WindowError("give title or hwnd")
    needle = title.strip().lower()
    found = [w for w in windows if needle in w["title"].lower()]
    if not found:
        stem = _exe_stem(needle)
        found = [w for w in windows if _exe_stem(w.get("exe", "")) == stem]
    return sorted(found, key=lambda w: not w["foreground"])


def visible_to_outer(x: int, y: int, width: int, height: int,
                     outer: dict, visible: dict) -> tuple[int, int, int, int]:
    """SetWindowPos args that put the visible frame at x/y/width/height.

    Windows 10/11 windows carry invisible resize borders (~7 px left,
    right, bottom); SetWindowPos takes the outer rect including them.
    """
    left = visible["left"] - outer["left"]
    top = visible["top"] - outer["top"]
    right = outer["right"] - visible["right"]
    bottom = outer["bottom"] - visible["bottom"]
    return x - left, y - top, width + left + right, height + top + bottom


def move_args(rect: dict, params: dict) -> tuple[int, int, int, int, int]:
    """(x, y, width, height, SWP flags) for SetWindowPos from a move request."""
    keys = ("x", "y", "width", "height")
    given = {k: int(params[k]) for k in keys if params.get(k) is not None}
    if not given:
        raise WindowError("move needs x/y and/or width/height")
    if given.get("width", 1) <= 0 or given.get("height", 1) <= 0:
        raise WindowError("width and height must be positive")
    flags = _SWP_NOZORDER | _SWP_NOACTIVATE
    if "x" not in given and "y" not in given:
        flags |= _SWP_NOMOVE
    if "width" not in given and "height" not in given:
        flags |= _SWP_NOSIZE
    return (given.get("x", rect["left"]), given.get("y", rect["top"]),
            given.get("width", rect["right"] - rect["left"]),
            given.get("height", rect["bottom"] - rect["top"]), flags)


@functools.lru_cache(maxsize=1)
def _user32():
    if os.name != "nt":
        raise WindowError("ui.window needs Windows; this daemon is not running on Windows")
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    hwnd = wintypes.HWND
    user32.GetWindowTextLengthW.argtypes = [hwnd]
    user32.GetWindowTextW.argtypes = [hwnd, wintypes.LPWSTR, ctypes.c_int]
    user32.IsWindowVisible.argtypes = [hwnd]
    user32.IsIconic.argtypes = [hwnd]
    user32.IsZoomed.argtypes = [hwnd]
    user32.GetWindowRect.argtypes = [hwnd, ctypes.POINTER(wintypes.RECT)]
    user32.GetWindowThreadProcessId.argtypes = [hwnd, ctypes.POINTER(wintypes.DWORD)]
    user32.GetForegroundWindow.restype = hwnd
    user32.ShowWindow.argtypes = [hwnd, ctypes.c_int]
    user32.PostMessageW.argtypes = [hwnd, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.SetWindowPos.argtypes = [hwnd, hwnd, ctypes.c_int, ctypes.c_int,
                                    ctypes.c_int, ctypes.c_int, wintypes.UINT]
    user32.GetWindowLongW.argtypes = [hwnd, ctypes.c_int]
    user32.IsWindow.argtypes = [hwnd]
    user32.GetClassNameW.argtypes = [hwnd, wintypes.LPWSTR, ctypes.c_int]
    user32.GetAncestor.argtypes = [hwnd, wintypes.UINT]
    user32.GetAncestor.restype = hwnd
    return ctypes, wintypes, user32


def _exe_name(ctypes, wintypes, pid: int) -> str:
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    handle = kernel32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
    if not handle:
        return ""
    try:
        size = wintypes.DWORD(1024)
        buffer = ctypes.create_unicode_buffer(size.value)
        if not kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
            return ""
        return os.path.basename(buffer.value)
    finally:
        kernel32.CloseHandle(handle)


def exe_running(name: str) -> bool:
    """Whether a process with this exe name (with or without .exe) is running."""
    import ctypes
    from ctypes import wintypes
    stem = _exe_stem(name)
    pids = (wintypes.DWORD * 4096)()
    needed = wintypes.DWORD()
    try:
        if not ctypes.WinDLL("psapi").EnumProcesses(pids, ctypes.sizeof(pids), ctypes.byref(needed)):
            return False
    except (OSError, AttributeError):
        return False
    count = needed.value // ctypes.sizeof(wintypes.DWORD)
    return any(pid and _exe_stem(_exe_name(ctypes, wintypes, pid)) == stem for pid in pids[:count])


def _not_found(title, exe=None) -> str:
    """Why no window matched: no such title, and is the program running at all?"""
    name = exe or title
    try:
        running = exe_running(str(name))
    except Exception:
        running = None
    stem = _exe_stem(str(name))
    if exe:
        base = f"no visible window of {stem}.exe" + (f" with a title containing {title!r}" if title else "")
    else:
        base = f"no visible window has a title containing {title!r}, and no window belongs to {stem}.exe"
    if running is True:
        return base + f" ({stem}.exe is running but shows no window: minimized to the tray, or on another desktop)"
    if running is False:
        return base + f" ({stem}.exe is not running)"
    return base


def _outer_rect(ctypes, wintypes, user32, hwnd: int) -> dict:
    rect = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    return {"left": rect.left, "top": rect.top, "right": rect.right, "bottom": rect.bottom}


def visible_rect(hwnd: int) -> dict | None:
    """A top-level window's visible frame, or None if hwnd is not top-level."""
    ctypes, wintypes, user32 = _user32()
    if not hwnd or user32.GetAncestor(hwnd, 2) != hwnd:   # GA_ROOT
        return None
    rect = wintypes.RECT()
    if not _dwm_attr(ctypes, hwnd, 9, rect):
        return None
    return {"left": rect.left, "top": rect.top, "right": rect.right, "bottom": rect.bottom}


def _dwm_attr(ctypes, hwnd: int, attribute: int, out) -> bool:
    try:
        dwm = ctypes.WinDLL("dwmapi")
    except OSError:
        return False
    return dwm.DwmGetWindowAttribute(ctypes.c_void_p(hwnd), attribute,
                                     ctypes.byref(out), ctypes.sizeof(out)) == 0


def _is_cloaked(ctypes, wintypes, hwnd: int) -> bool:
    """Suspended UWP windows and other desktops' windows are 'visible' but cloaked."""
    cloaked = wintypes.DWORD()
    return _dwm_attr(ctypes, hwnd, 14, cloaked) and bool(cloaked.value)  # DWMWA_CLOAKED


def _describe(ctypes, wintypes, user32, hwnd: int, foreground: int) -> dict:
    length = user32.GetWindowTextLengthW(hwnd)
    buffer = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buffer, length + 1)
    class_name = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, class_name, 256)
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    state = ("minimized" if user32.IsIconic(hwnd)
             else "maximized" if user32.IsZoomed(hwnd) else "normal")
    box = None
    if state != "minimized":            # a minimized window sits at -32000
        rect = wintypes.RECT()
        # The visible frame, without Windows 10/11's invisible resize borders
        # (which make a maximized window start at -8 or -11).
        if _dwm_attr(ctypes, hwnd, 9, rect):   # DWMWA_EXTENDED_FRAME_BOUNDS
            box = {"left": rect.left, "top": rect.top, "right": rect.right, "bottom": rect.bottom}
        else:
            box = _outer_rect(ctypes, wintypes, user32, hwnd)
    return {"hwnd": hwnd, "title": buffer.value, "pid": pid.value,
            "exe": _exe_name(ctypes, wintypes, pid.value),
            "class_name": class_name.value, "state": state, "rect": box,
            "topmost": bool(user32.GetWindowLongW(hwnd, _GWL_EXSTYLE) & _WS_EX_TOPMOST),
            "foreground": hwnd == foreground}


def list_windows() -> list[dict]:
    """Visible, uncloaked top-level app windows with a title, in Z order."""
    ctypes, wintypes, user32 = _user32()
    foreground = user32.GetForegroundWindow() or 0
    handles: list[int] = []
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def collect(hwnd, _lparam):
        if hwnd and user32.IsWindowVisible(hwnd) and user32.GetWindowTextLengthW(hwnd):
            handles.append(hwnd)
        return True

    user32.EnumWindows(callback_type(collect), 0)
    windows = [_describe(ctypes, wintypes, user32, h, foreground) for h in handles
               if not _is_cloaked(ctypes, wintypes, h)]
    return [w for w in windows if w["class_name"] not in SHELL_CLASSES]


def visible_top_levels() -> set[int]:
    """Every visible, uncloaked top-level window, titled or not (menus and popups too)."""
    ctypes, wintypes, user32 = _user32()
    handles: set[int] = set()
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def collect(hwnd, _lparam):
        if hwnd and user32.IsWindowVisible(hwnd) and not _is_cloaked(ctypes, wintypes, hwnd):
            handles.add(int(hwnd))
        return True

    user32.EnumWindows(callback_type(collect), 0)
    return handles


def describe(hwnd: int) -> dict | None:
    """One window's current description, or None if it is gone."""
    ctypes, wintypes, user32 = _user32()
    if not user32.IsWindow(hwnd):
        return None
    return _describe(ctypes, wintypes, user32, hwnd, user32.GetForegroundWindow() or 0)


def root_window(hwnd: int) -> int:
    """The top-level window ``hwnd`` belongs to (itself when top-level)."""
    _ctypes, _wintypes, user32 = _user32()
    return int(user32.GetAncestor(hwnd, 2) or hwnd)    # GA_ROOT


def is_window(hwnd: int) -> bool:
    _ctypes, _wintypes, user32 = _user32()
    return bool(user32.IsWindow(hwnd))


def check_in_front(title) -> None:
    """WindowError unless the window named by title/hwnd is the foreground one."""
    _ctypes, _wintypes, user32 = _user32()
    wanted = find_window({"title": title})
    hwnd = user32.GetForegroundWindow()
    foreground = root_window(hwnd) if hwnd else 0
    if wanted["hwnd"] != foreground:
        now = describe(foreground) if foreground else None
        shown = f" (in front: {now['title']!r})" if now else ""
        raise WindowError(f"window {wanted['title']!r} is not in front{shown}")


def ui_windows(params: dict) -> dict:
    return {"windows": list_windows()}


def focus(window: dict) -> dict:
    """Restore if minimized and bring to the foreground; the fresh
    description, with ``foreground`` saying whether it really came forward."""
    ctypes, wintypes, user32 = _user32()
    hwnd = window["hwnd"]
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, STATES["restore"])
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    in_front = lambda: root_window(user32.GetForegroundWindow() or 0) == hwnd  # noqa: E731
    for attempt in FOCUS_ATTEMPTS:
        attempt(ctypes, user32, hwnd)
        time.sleep(0.1)
        if in_front():
            break
    time.sleep(0.1)
    out = dict(describe(hwnd) or window)
    out["foreground"] = in_front()
    if not out["foreground"]:
        out["note"] = ("Windows kept another window in front (foreground lock); "
                       "clicking on this window brings it forward")
    return out


def _plain(ctypes, user32, hwnd) -> None:
    user32.SetForegroundWindow(hwnd)


def _after_alt(ctypes, user32, hwnd) -> None:
    # Foreground lock: the process that last got input may take the
    # foreground, so send input (an Alt tap) and try again.
    user32.keybd_event(0x12, 0, 0, 0)
    user32.keybd_event(0x12, 0, 2, 0)
    user32.SetForegroundWindow(hwnd)


def _attached(ctypes, user32, hwnd) -> None:
    # Share input state with the foreground window's thread for the call.
    kernel32 = ctypes.windll.kernel32
    mine = kernel32.GetCurrentThreadId()
    theirs = user32.GetWindowThreadProcessId(user32.GetForegroundWindow(), None)
    attached = bool(theirs and theirs != mine and user32.AttachThreadInput(mine, theirs, True))
    try:
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
    finally:
        if attached:
            user32.AttachThreadInput(mine, theirs, False)


FOCUS_ATTEMPTS = (_plain, _after_alt, _attached)


def find_windows(title=None, hwnd=None, exe=None) -> list[dict]:
    return match_windows(list_windows(), title, hwnd, exe)


def find_window(params: dict) -> dict:
    title = params.get("title") or params.get("window") or params.get("name")
    found = find_windows(title, params.get("hwnd"), params.get("exe"))
    if not found:
        if params.get("hwnd") or as_hwnd(title):
            raise WindowError(f"no visible window with hwnd {params.get('hwnd') or title}")
        raise WindowError(_not_found(title, params.get("exe")))
    return found[0]


# The window the controller last acted on (focused, clicked into, or named as a
# command's window): input.keyboard checks it is still in front before typing, so
# text never lands in a window that popped up or took focus meanwhile.
_last_target: dict = {}


def remember_target(hwnd: int) -> None:
    """Record ``hwnd``'s top-level window as the one being worked on."""
    try:
        root = root_window(int(hwnd)) if hwnd else 0
        info = describe(root) if root else None
    except Exception:
        return
    if info:
        _last_target.clear()
        _last_target.update({"hwnd": info["hwnd"], "title": info["title"], "exe": info.get("exe", "")})


def window_at(x: int, y: int) -> int:
    """The top-level window under a screen point (0 when none)."""
    ctypes, wintypes, user32 = _user32()
    user32.WindowFromPoint.restype = wintypes.HWND
    hwnd = user32.WindowFromPoint(wintypes.POINT(int(x), int(y))) or 0
    return root_window(hwnd) if hwnd else 0


def foreground_info() -> dict | None:
    _ctypes, _wintypes, user32 = _user32()
    hwnd = user32.GetForegroundWindow()
    return describe(root_window(hwnd)) if hwnd else None


def _same_program(a: dict | None, b: dict | None) -> bool:
    return bool(a and b and (a["hwnd"] == b["hwnd"] or (a.get("exe") and a.get("exe") == b.get("exe"))))


def owner_root(hwnd: int) -> int:
    """The window that owns ``hwnd``'s popups and dialogs (itself when it has no owner)."""
    _ctypes, _wintypes, user32 = _user32()
    return int(user32.GetAncestor(hwnd, 3) or hwnd)     # GA_ROOTOWNER


def _same_window(a: dict | None, b: dict | None) -> bool:
    """The same window, or one's popup/dialog/menu: never just the same program (a
    browser's picture-in-picture is the same exe but not the page being worked on)."""
    if not (a and b):
        return False
    if a["hwnd"] == b["hwnd"]:
        return True
    try:
        return owner_root(a["hwnd"]) == owner_root(b["hwnd"])
    except Exception:
        return False


def check_click_target(x: int, y: int, window=None) -> dict | None:
    """Before clicking at (x, y), like input.keyboard's check: the window under the point
    must be the window being worked on (the one last focused or clicked into, or
    ``window``), or a popup/dialog it owns. Otherwise WindowError naming what is there
    and what is in front, nothing clicked. With no window being worked on yet the click
    goes through (and the clicked window becomes it). The window under the point."""
    try:
        under_hwnd = window_at(x, y)
        under = describe(under_hwnd) if under_hwnd else None
    except Exception:           # cannot look (no desktop): no check rather than no click
        if window:
            raise
        return None
    where = repr(under["title"]) + f" ({under.get('exe') or '?'})" if under else "no window"
    if window:
        wanted = find_window({"title": window})
        if not _same_window(under, wanted):
            raise WindowError(f"at ({x}, {y}) is {where}, not {wanted['title']!r}")
        return under
    target = describe(_last_target["hwnd"]) if _last_target.get("hwnd") else None
    if not target or not is_window(target["hwnd"]) or _same_window(under, target):
        return under
    try:
        front = foreground_info()
    except Exception:
        front = None
    in_front = ""
    if front and not _same_window(front, target):
        in_front = f"; {front['title']!r} ({front.get('exe') or '?'}) is in front"
    raise WindowError(
        f"at ({x}, {y}) is {where}, not {target['title']!r} you were working in{in_front}. "
        f"Pass window=... to click there on purpose (focus it first to work in it), or "
        f"check_foreground=false to click anyway")


def check_typing_target(window=None) -> dict | None:
    """Before typing: WindowError unless ``window`` (or, without it, the window last
    acted on) is the foreground one. Returns the foreground window's description."""
    if window:
        check_in_front(window)
        remember_target(find_window({"title": window})["hwnd"])
        return foreground_info()
    now = foreground_info()
    target = dict(_last_target)
    if target and now and not _same_program(now, target) and is_window(target["hwnd"]):
        # Another window of the same program (its dialog, a second window) is fine.
        raise WindowError(
            f"the window in front is {now['title']!r} ({now.get('exe') or '?'}), not "
            f"{target['title']!r} that was being worked on; bring it to front "
            "(ui.window action=focus), pass window=..., or check_foreground=false to type anyway")
    return now


def wait_closed(hwnd: int, pid: int, seconds: float = 3.0) -> tuple[bool, dict | None]:
    """(closed, the program's other window such as 'Save changes?' if open)."""
    ctypes, _wintypes, user32 = _user32()
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if not user32.IsWindow(hwnd):
            return True, None
        time.sleep(0.2)
    others = [w for w in list_windows() if w["pid"] == pid and w["hwnd"] != hwnd]
    return False, (others[0] if others else None)


def ui_window(params: dict) -> dict:
    action = (params.get("action") or "").lower()
    if action not in ACTIONS:
        raise WindowError(f"action must be one of {', '.join(ACTIONS)}")
    window = find_window(params)
    ctypes, wintypes, user32 = _user32()
    hwnd = window["hwnd"]
    if action == "focus":
        result = focus(window)
        if result.get("foreground"):
            remember_target(hwnd)
        return {"window": result, "action": action}
    if action in STATES:
        user32.ShowWindow(hwnd, STATES[action])
    elif action == "close":
        if not user32.PostMessageW(hwnd, _WM_CLOSE, 0, 0):
            raise WindowError(f"could not close window (error {ctypes.get_last_error()})")
        closed, dialog = wait_closed(hwnd, window["pid"])
        result = {"window": window, "action": action, "closed": closed}
        if dialog is not None:
            result["dialog"] = dialog       # e.g. "Save changes?"
        return result
    elif action == "move":
        if window["state"] != "normal":
            user32.ShowWindow(hwnd, STATES["restore"])
            window = _describe(ctypes, wintypes, user32, hwnd, 0)
        x, y, width, height, flags = move_args(window["rect"], params)
        x, y, width, height = visible_to_outer(
            x, y, width, height, _outer_rect(ctypes, wintypes, user32, hwnd), window["rect"])
        if not user32.SetWindowPos(hwnd, None, x, y, width, height, flags):
            raise WindowError(f"SetWindowPos failed (error {ctypes.get_last_error()}); "
                              "elevated windows need an elevated daemon")
    else:
        after = _HWND_TOPMOST if action == "topmost" else _HWND_NOTOPMOST
        if not user32.SetWindowPos(hwnd, after, 0, 0, 0, 0,
                                   _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOACTIVATE):
            raise WindowError(f"SetWindowPos failed (error {ctypes.get_last_error()})")
    time.sleep(0.15)
    foreground = user32.GetForegroundWindow() or 0
    return {"window": _describe(ctypes, wintypes, user32, hwnd, foreground), "action": action}


OPERATIONS = {"ui.window": ui_window, "ui.windows": ui_windows}
