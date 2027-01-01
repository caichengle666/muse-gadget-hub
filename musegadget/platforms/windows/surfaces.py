"""Which windows a ui.* search reads.

An app's open menu, dropdown or dialog is often a top-level window of its
own, outside the main window's tree; ``popups`` finds those (same process,
owned by the main window or a captionless popup, never a hover tooltip).

Windows that draw their own UI (game engines, GL canvases) expose no
accessibility tree, and walking them only costs time; some even lose focus
when walked. ``self_drawn`` knows the common engine classes and learns the
rest: a window class of a process whose tree came back empty twice while
in front is skipped for a few minutes, then read again.
"""

from __future__ import annotations

import os
import threading
import time

ENGINE_CLASSES = frozenset({
    "UnrealWindow", "UnityWndClass", "GHOST_WindowClass",   # Unreal, Unity, Blender
    "SDL_app", "GLFW30",
})
SHELL_CLASSES = frozenset({"Shell_TrayWnd", "Shell_SecondaryTrayWnd", "Progman", "WorkerW"})
EMPTY_READS_TO_LEARN = 2
RECHECK_S = 300             # a learned window is read again after this long
MIN_POPUP_PX = 12
MAX_POPUPS = 8

WS_POPUP = 0x80000000
WS_CAPTION = 0x00C00000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000
GWL_STYLE, GWL_EXSTYLE = -16, -20
GW_OWNER = 4
DWMWA_CLOAKED = 14


def is_tooltip(class_name: str, ex_style: int, title: str) -> bool:
    """A hover tooltip or click-through overlay: shown, but nothing to act on."""
    if "tooltip" in (class_name or "").lower():
        return True
    if ex_style & WS_EX_TRANSPARENT:
        return True
    return bool(ex_style & WS_EX_TOOLWINDOW and ex_style & WS_EX_NOACTIVATE
                and not (title or "").strip())


MENU_CLASS = "#32768"     # an open Win32 menu (context or drop-down) of the program: always
                          # searched, even where it hangs past the window's edge


def is_popup_of(main: int, owners: list[int], style: int, area: int, main_area: int,
                touches: bool) -> bool:
    """Belongs to the main window: owned by it, or a captionless popup smaller than it
    that overlaps it (menus and dropdowns), not another of the app's own windows."""
    if main in owners:
        return True
    return bool(style & WS_POPUP and not (style & WS_CAPTION) and area < main_area and touches)


def overlaps(a: tuple, b: tuple) -> bool:
    """Two (left, top, right, bottom) rects share a point or an edge."""
    return a[0] <= b[2] and b[0] <= a[2] and a[1] <= b[3] and b[1] <= a[3]


# ---------------------------------------------------------------------------
# self-drawn windows
# ---------------------------------------------------------------------------

class _Learned:
    def __init__(self, clock=time.monotonic) -> None:
        self.lock = threading.Lock()
        self.clock = clock
        self.streaks: dict[tuple, int] = {}
        self.skip: dict[tuple, float] = {}      # key -> when the skip ends

    def record(self, key: tuple, found: int) -> None:
        with self.lock:
            if found:
                self.streaks.pop(key, None)
                self.skip.pop(key, None)
                return
            self.streaks[key] = self.streaks.get(key, 0) + 1
            if self.streaks[key] >= EMPTY_READS_TO_LEARN:
                self.skip[key] = self.clock() + RECHECK_S

    def has(self, key: tuple) -> bool:
        with self.lock:
            until = self.skip.get(key)
            if until is None:
                return False
            if self.clock() < until:
                return True
            del self.skip[key]          # read it once more; one more empty read skips again
            self.streaks[key] = EMPTY_READS_TO_LEARN - 1
            return False


LEARNED = _Learned()


def self_drawn(hwnd: int) -> str:
    """Why this window's tree is not worth reading ('' when it is)."""
    if not hwnd:
        return ""
    key = window_key(hwnd)
    if not key:
        return ""
    if key[1] in ENGINE_CLASSES:
        return f"window class {key[1]} draws its own UI and has no accessibility tree"
    if LEARNED.has(key):
        return f"window class {key[1]} came back empty {EMPTY_READS_TO_LEARN} times in a row"
    return ""


def record(hwnd: int, found: int) -> None:
    """Learn from one read of a window in front: how many elements it had under it."""
    key = window_key(hwnd) if hwnd else None
    if key and key[1] not in ("#32770", "Progman", "WorkerW") \
            and _user32().GetForegroundWindow() == hwnd:
        LEARNED.record(key, found)


# ---------------------------------------------------------------------------
# Win32 (Windows only; tests replace these)
# ---------------------------------------------------------------------------

def _user32():
    import ctypes
    return ctypes.windll.user32


def window_key(hwnd: int) -> tuple | None:
    """(process id, window class) of a window."""
    if os.name != "nt":
        return None
    import ctypes
    from ctypes import wintypes
    user32 = _user32()
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, 256)
    return (int(pid.value), buf.value) if pid.value else None


def popups(main: int) -> list[int]:
    """The main window's own visible popups, topmost first."""
    if not main or os.name != "nt":
        return []
    import ctypes
    from ctypes import wintypes
    user32 = _user32()
    key = window_key(main)
    if not key:
        return []
    pid = key[0]
    main_rect = _rect(main)
    main_area = max(0, main_rect[2] - main_rect[0]) * max(0, main_rect[3] - main_rect[1])
    found: list[int] = []

    def visit(hwnd, _lparam):
        if hwnd == main or len(found) >= MAX_POPUPS:
            return True
        owner_pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner_pid))
        if owner_pid.value != pid or not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
            return True
        if _cloaked(hwnd):
            return True
        rect = _rect(hwnd)
        width, height = rect[2] - rect[0], rect[3] - rect[1]
        if width < MIN_POPUP_PX or height < MIN_POPUP_PX:
            return True
        cls = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(hwnd, cls, 256)
        if cls.value in SHELL_CLASSES:
            return True
        title = ctypes.create_unicode_buffer(256)
        user32.GetWindowTextW(hwnd, title, 256)
        ex_style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE) & 0xFFFFFFFF
        if is_tooltip(cls.value, ex_style, title.value):
            return True
        style = user32.GetWindowLongW(hwnd, GWL_STYLE) & 0xFFFFFFFF
        if cls.value == MENU_CLASS or is_popup_of(main, _owners(hwnd), style, width * height,
                                                   main_area, overlaps(rect, main_rect)):
            found.append(int(hwnd))
        return True

    callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)(visit)
    user32.EnumWindows(callback, 0)
    return found


def _owners(hwnd: int, levels: int = 4) -> list[int]:
    user32 = _user32()
    chain = []
    for _ in range(levels):
        hwnd = user32.GetWindow(hwnd, GW_OWNER)
        if not hwnd:
            break
        chain.append(int(hwnd))
    return chain


def _rect(hwnd: int) -> tuple:
    import ctypes
    from ctypes import wintypes
    rect = wintypes.RECT()
    _user32().GetWindowRect(hwnd, ctypes.byref(rect))
    return rect.left, rect.top, rect.right, rect.bottom


def _cloaked(hwnd: int) -> bool:
    """Hidden by the system (other virtual desktop, suspended UWP) though 'visible'."""
    import ctypes
    from ctypes import wintypes
    value = wintypes.DWORD()
    try:
        ctypes.windll.dwmapi.DwmGetWindowAttribute(hwnd, DWMWA_CLOAKED, ctypes.byref(value),
                                                  ctypes.sizeof(value))
    except Exception:
        return False
    return bool(value.value)
