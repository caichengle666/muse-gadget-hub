"""Windows in the background: see them and send them input without
bringing them to the front, moving the real mouse or taking the focus.

Capture: ``PrintWindow`` with PW_RENDERFULLCONTENT asks the window to draw
itself into a bitmap, so a window covered by others still shows. A
minimized window has nothing to draw. Some GPU-drawn windows come back
black; the reply says so.

Input (``input.post``): window messages posted straight to the control
under the point (mouse) or the window's focused control (keyboard). The
real mouse and keyboard are untouched, so the user can keep working.
Programs that read the real input state (most games, some custom
controls) ignore posted input; ``window_changed`` reports whether the
window looked any different afterwards.
"""

from __future__ import annotations

import os
import threading
import time

from musegadget import deadline, outcome, raw_input
from musegadget.platforms.windows import uia

WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN, WM_LBUTTONUP, WM_LBUTTONDBLCLK = 0x0201, 0x0202, 0x0203
WM_RBUTTONDOWN, WM_RBUTTONUP = 0x0204, 0x0205
WM_MBUTTONDOWN, WM_MBUTTONUP = 0x0207, 0x0208
WM_MOUSEWHEEL = 0x020A
WM_KEYDOWN, WM_KEYUP, WM_CHAR = 0x0100, 0x0101, 0x0102
WM_SYSKEYDOWN, WM_SYSKEYUP = 0x0104, 0x0105
MK_LBUTTON, MK_RBUTTON, MK_MBUTTON = 0x0001, 0x0002, 0x0010
MK_SHIFT, MK_CONTROL = 0x0004, 0x0008
PW_RENDERFULLCONTENT = 0x00000002
class Abandonable:
    """``fn`` for a deadline helper whose resources outlive a caller that gave
    up on it: after abandon(), ``free`` runs once ``fn`` returns (at once if it
    already has), so a call that was only slow does not leak them for good."""

    def __init__(self, fn, free) -> None:
        self.fn, self.free = fn, free
        self._lock = threading.Lock()
        self._finished = self._abandoned = False

    def __call__(self):
        try:
            return self.fn()
        finally:
            with self._lock:
                self._finished = True
                abandoned = self._abandoned
            if abandoned:
                self.free()

    def abandon(self) -> None:
        with self._lock:
            self._abandoned = True
            finished = self._finished
        if finished:
            self.free()


PRINT_TIMEOUT_S = 5.0       # PrintWindow on a busy window: give up after this
ACTIONS = ("click", "double", "right", "middle", "move", "down", "up", "scroll", "text", "keys")
_BUTTONS = {"click": (WM_LBUTTONDOWN, WM_LBUTTONUP, MK_LBUTTON),
            "double": (WM_LBUTTONDOWN, WM_LBUTTONUP, MK_LBUTTON),
            "right": (WM_RBUTTONDOWN, WM_RBUTTONUP, MK_RBUTTON),
            "middle": (WM_MBUTTONDOWN, WM_MBUTTONUP, MK_MBUTTON),
            "down": (WM_LBUTTONDOWN, None, MK_LBUTTON),
            "up": (None, WM_LBUTTONUP, 0)}
VERIFY_WAIT_S = 0.15
CHANGED_DIFF = 0.5          # mean brightness difference that counts as a change
MAX_SCROLL = 50

SPECS = {
    "input.post": {
        "description": (
            "Input to a window without bringing it to the front or moving the real "
            "mouse/keyboard: posts window messages. Actions: click, double, right, "
            "middle, move, down, up, scroll, text, keys. x/y are screen pixels (the "
            "window may be covered). Programs that read the real input state ignore "
            "it; window_changed tells whether the window changed."
        ),
        "required": {"action": {"type": "string", "description": "click/double/right/middle/move/down/up/scroll/text/keys."}},
        "optional": {
            "window": {"type": "string", "description": "Target window (title substring or hwnd). Required unless ref is given."},
            "x": {"type": "integer", "description": "Screen x (virtual-desktop pixels)."},
            "y": {"type": "integer", "description": "Screen y."},
            "ref": {"type": "integer", "description": "A ref from ui.find/ui.tree/screen.ocr/screen.find_image instead of x/y."},
            "text": {"type": "string", "description": "text: characters to send."},
            "keys": {"type": "string", "description": "keys: key or combo, e.g. enter, ctrl+s."},
            "notches": {"type": "integer", "description": "scroll: + up, - down. Default -3."},
            "verify": {"type": "boolean", "description": "Compare the window before and after (window_changed). Default true."},
            "scale": {"type": "number", "description": "screen.capture scale, if x/y are image pixels."},
            "origin_x": {"type": "integer", "description": "screen.capture origin.x."},
            "origin_y": {"type": "integer", "description": "screen.capture origin.y."},
        },
    },
}


class BackgroundError(Exception):
    """A background-window operation could not be carried out."""


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------

def make_lparam(x: int, y: int) -> int:
    """MAKELPARAM with signed 16-bit coordinates (child windows can sit at -x)."""
    return ((int(y) & 0xFFFF) << 16) | (int(x) & 0xFFFF)


def key_lparam(scan: int, extended: bool, up: bool, alt: bool = False) -> int:
    """lParam of WM_KEYDOWN/UP: repeat 1, scan code, extended, context, transition."""
    value = 1 | ((scan & 0xFF) << 16)
    if extended:
        value |= 1 << 24
    if alt:
        value |= 1 << 29
    if up:
        value |= (1 << 30) | (1 << 31)
    return value


def mouse_messages(action: str, client: tuple[int, int], screen: tuple[int, int],
                   notches: int = -3) -> list[tuple[int, int, int]]:
    """(message, wParam, lParam) for a mouse action at a client point."""
    lp = make_lparam(*client)
    out = [(WM_MOUSEMOVE, 0, lp)]
    if action == "move":
        return out
    if action == "scroll":
        notches = max(-MAX_SCROLL, min(MAX_SCROLL, int(notches)))
        if not notches:
            raise BackgroundError("notches must not be 0")
        step = 120 if notches > 0 else -120
        wheel = make_lparam(*screen)        # WM_MOUSEWHEEL takes screen coordinates
        return out + [(WM_MOUSEWHEEL, (step & 0xFFFF) << 16, wheel) for _ in range(abs(notches))]
    down, up, mk = _BUTTONS[action]
    if down:
        out.append((down, mk, lp))
    if up:
        out.append((up, 0, lp))
    if action == "double":
        out += [(WM_LBUTTONDBLCLK, MK_LBUTTON, lp), (WM_LBUTTONUP, 0, lp)]
    return out


def char_messages(text: str) -> list[tuple[int, int, int]]:
    """WM_CHAR per UTF-16 unit; newlines as Enter (carriage return)."""
    out = []
    for char in text.replace("\r\n", "\n").replace("\r", "\n"):
        if char == "\n":
            out.append((WM_CHAR, 0x0D, 1))
            continue
        data = char.encode("utf-16-le")
        for i in range(0, len(data), 2):
            out.append((WM_CHAR, int.from_bytes(data[i:i + 2], "little"), 1))
    return out


def key_messages(combo: str, scan=lambda vk: 0) -> list[tuple[int, int, int]]:
    """Key downs (modifiers first), then ups in reverse. With alt the keys go
    as WM_SYSKEY*, which is what a window gets for alt combos."""
    try:
        vks = uia.parse_key_combo(combo)
    except uia.UiaError as exc:
        raise BackgroundError(str(exc)) from None
    alt = 0x12 in vks
    down_msg, up_msg = (WM_SYSKEYDOWN, WM_SYSKEYUP) if alt else (WM_KEYDOWN, WM_KEYUP)
    out = []
    for vk in vks:
        out.append((down_msg, vk, key_lparam(scan(vk), vk in uia.EXTENDED_VKS, False, alt and vk != 0x12)))
    for vk in reversed(vks):
        out.append((up_msg, vk, key_lparam(scan(vk), vk in uia.EXTENDED_VKS, True, alt and vk != 0x12)))
    return out


def mean_change(before, after) -> float:
    """Mean brightness difference of two same-size Pillow images (0-255)."""
    if before is None or after is None or before.size != after.size:
        return 255.0
    from PIL import ImageChops, ImageStat
    return float(ImageStat.Stat(ImageChops.difference(before.convert("L"), after.convert("L"))).mean[0])


# ---------------------------------------------------------------------------
# Windows layer
# ---------------------------------------------------------------------------

def _api():
    if os.name != "nt":
        raise BackgroundError("background windows need Windows")
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    HWND = wintypes.HWND
    user32.PrintWindow.argtypes = [HWND, wintypes.HDC, wintypes.UINT]
    user32.GetWindowDC.argtypes = [HWND]
    user32.GetWindowDC.restype = wintypes.HDC
    user32.ReleaseDC.argtypes = [HWND, wintypes.HDC]
    user32.GetWindowRect.argtypes = [HWND, ctypes.POINTER(wintypes.RECT)]
    user32.IsIconic.argtypes = [HWND]
    user32.IsHungAppWindow.argtypes = [HWND]
    user32.IsWindow.argtypes = [HWND]
    user32.ScreenToClient.argtypes = [HWND, ctypes.POINTER(wintypes.POINT)]
    user32.ChildWindowFromPointEx.argtypes = [HWND, wintypes.POINT, wintypes.UINT]
    user32.ChildWindowFromPointEx.restype = HWND
    user32.PostMessageW.argtypes = [HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.SendMessageTimeoutW.argtypes = [HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
                                           wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t)]
    user32.SendMessageTimeoutW.restype = ctypes.c_size_t
    user32.GetWindowThreadProcessId.argtypes = [HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetAncestor.argtypes = [HWND, wintypes.UINT]
    user32.GetAncestor.restype = HWND
    user32.WindowFromPoint.argtypes = [wintypes.POINT]
    user32.WindowFromPoint.restype = HWND
    gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    gdi32.CreateCompatibleDC.restype = wintypes.HDC
    gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
    gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
    gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    gdi32.SelectObject.restype = wintypes.HGDIOBJ
    gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    gdi32.DeleteDC.argtypes = [wintypes.HDC]
    gdi32.GetDIBits.argtypes = [wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT,
                                ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT]
    return ctypes, wintypes, user32, gdi32


def _window(params: dict) -> dict:
    from musegadget.platforms.windows import winmgr
    try:
        return winmgr.find_window({"title": params.get("window")})
    except winmgr.WindowError as exc:
        raise BackgroundError(str(exc)) from None


def print_window(hwnd: int):
    """(Pillow image of the window's visible frame, its screen rect, note)."""
    from musegadget.platforms.windows import winmgr
    ctypes, wintypes, user32, gdi32 = _api()
    if not user32.IsWindow(hwnd):
        raise BackgroundError("that window is gone")
    if user32.IsIconic(hwnd):
        raise BackgroundError("window is minimized: it has nothing to draw; ui.window restore "
                              "it first (it may stay behind other windows)")
    outer = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(outer))
    width, height = outer.right - outer.left, outer.bottom - outer.top
    if width <= 0 or height <= 0:
        raise BackgroundError("window has no size")
    if user32.IsHungAppWindow(hwnd):
        raise BackgroundError("the window is not responding (hung): it cannot draw itself; "
                              "wait for it, or capture the screen instead")
    window_dc = user32.GetWindowDC(hwnd)
    memory_dc = gdi32.CreateCompatibleDC(window_dc)
    bitmap = gdi32.CreateCompatibleBitmap(window_dc, width, height)
    old = gdi32.SelectObject(memory_dc, bitmap)
    left_behind = False

    def free():
        gdi32.SelectObject(memory_dc, old)
        gdi32.DeleteObject(bitmap)
        gdi32.DeleteDC(memory_dc)
        user32.ReleaseDC(hwnd, window_dc)

    def draw():
        return (user32.PrintWindow(hwnd, memory_dc, PW_RENDERFULLCONTENT)
                or user32.PrintWindow(hwnd, memory_dc, 0))
    try:
        # PrintWindow waits for the window's own thread to paint: a window that
        # stops responding mid-call would hold this command (and its slot) forever.
        call = Abandonable(draw, free)
        try:
            drawn = deadline.call(call, PRINT_TIMEOUT_S, "PrintWindow")
        except deadline.Stuck:
            # the stuck call still draws into them: freed when it returns, not now
            left_behind = True
            call.abandon()
            raise BackgroundError(f"the window did not draw itself within {PRINT_TIMEOUT_S:g} s "
                                  "(it is busy or hung); capture the screen instead") from None
        if not drawn:
            raise BackgroundError("the window would not draw itself (PrintWindow failed)")

        class BITMAPINFOHEADER(ctypes.Structure):
            _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG),
                        ("biHeight", wintypes.LONG), ("biPlanes", wintypes.WORD),
                        ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                        ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                        ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD),
                        ("biClrImportant", wintypes.DWORD)]
        header = BITMAPINFOHEADER(ctypes.sizeof(BITMAPINFOHEADER), width, -height, 1, 32, 0,
                                  0, 0, 0, 0, 0)
        buffer = ctypes.create_string_buffer(width * height * 4)
        if not gdi32.GetDIBits(memory_dc, bitmap, 0, height, buffer, ctypes.byref(header), 0):
            raise BackgroundError("could not read the window picture (GetDIBits failed)")
    finally:
        if not left_behind:
            free()
    from PIL import Image
    image = Image.frombuffer("RGB", (width, height), buffer.raw, "raw", "BGRX", 0, 1).copy()
    # Crop Windows 10/11's invisible resize borders: report the visible frame.
    frame = winmgr.visible_rect(hwnd) or {"left": outer.left, "top": outer.top,
                                          "right": outer.right, "bottom": outer.bottom}
    box = (max(0, frame["left"] - outer.left), max(0, frame["top"] - outer.top),
           min(width, frame["right"] - outer.left), min(height, frame["bottom"] - outer.top))
    if box[2] > box[0] and box[3] > box[1]:
        image = image.crop(box)
    else:
        frame = {"left": outer.left, "top": outer.top, "right": outer.right, "bottom": outer.bottom}
    rect = {"left": frame["left"], "top": frame["top"],
            "width": image.size[0], "height": image.size[1]}
    note = None
    if image.convert("L").getextrema()[1] < 8:
        note = ("the window drew itself black: it is GPU-drawn and does not support "
                "background capture; bring it to the front and capture the screen")
    return image, rect, note


def capture_window(params: dict, area: dict | None = None):
    """(image, rect, note) of a window in the background, cut to ``area`` if given."""
    window = _window(params)
    image, rect, note = print_window(window["hwnd"])
    if area:
        left = max(area["left"], rect["left"])
        top = max(area["top"], rect["top"])
        right = min(area["left"] + area["width"], rect["left"] + rect["width"])
        bottom = min(area["top"] + area["height"], rect["top"] + rect["height"])
        if right <= left or bottom <= top:
            raise BackgroundError("that area is outside the window")
        image = image.crop((left - rect["left"], top - rect["top"],
                            right - rect["left"], bottom - rect["top"]))
        rect = {"left": left, "top": top, "width": right - left, "height": bottom - top}
    return image, rect, note


def child_at(hwnd: int, x: int, y: int) -> tuple[int, tuple[int, int]]:
    """The deepest visible, enabled child of hwnd under screen point (x, y),
    and the point in that child's client coordinates."""
    ctypes, wintypes, user32, _gdi = _api()
    target = hwnd
    for _ in range(32):
        point = wintypes.POINT(x, y)
        user32.ScreenToClient(target, ctypes.byref(point))
        # CWP_SKIPINVISIBLE | CWP_SKIPDISABLED | CWP_SKIPTRANSPARENT
        child = user32.ChildWindowFromPointEx(target, point, 0x0001 | 0x0002 | 0x0004)
        if not child or child == target:
            break
        target = child
    point = wintypes.POINT(x, y)
    user32.ScreenToClient(target, ctypes.byref(point))
    return target, (point.x, point.y)


def focused_child(hwnd: int) -> int:
    """The control with the keyboard focus in hwnd's thread (works in the
    background), else hwnd itself."""
    ctypes, wintypes, user32, _gdi = _api()

    class GUITHREADINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("flags", wintypes.DWORD),
                    ("hwndActive", wintypes.HWND), ("hwndFocus", wintypes.HWND),
                    ("hwndCapture", wintypes.HWND), ("hwndMenuOwner", wintypes.HWND),
                    ("hwndMoveSize", wintypes.HWND), ("hwndCaret", wintypes.HWND),
                    ("rcCaret", wintypes.RECT)]
    info = GUITHREADINFO(cbSize=ctypes.sizeof(GUITHREADINFO))
    thread = user32.GetWindowThreadProcessId(hwnd, None)
    if thread and user32.GetGUIThreadInfo(thread, ctypes.byref(info)) and info.hwndFocus:
        if user32.GetAncestor(info.hwndFocus, 2) == hwnd:      # GA_ROOT
            return info.hwndFocus
    return hwnd


def post_failed(error: int, after: str = "") -> BackgroundError:
    """Why PostMessage failed, by its error code."""
    why = ("the target window's message queue is full (it is not taking messages fast "
           "enough); wait and try again" if error == ERROR_NOT_ENOUGH_QUOTA
           else "the window may belong to a more privileged process")
    return BackgroundError(f"PostMessage failed (error {error}){after}; {why}")


def _post(target: int, messages: list[tuple[int, int, int]], gap: float = 0.0) -> None:
    ctypes, _wintypes, user32, _gdi = _api()
    outcome.sending()
    for message, wparam, lparam in messages:
        if not user32.PostMessageW(target, message, wparam, lparam):
            raise post_failed(ctypes.get_last_error())
        if gap:
            time.sleep(gap)


TEXT_CHUNK = 200            # WM_CHARs posted before waiting for the window to take them
DRAIN_TIMEOUT_MS = 5000     # SendMessageTimeout(WM_NULL): returns once the queue is worked off
TEXT_CHUNK_GAP_S = 0.02
QUOTA_RETRIES = 20
QUOTA_WAIT_S = 0.05
ERROR_NOT_ENOUGH_QUOTA = 1816
WM_NULL = 0x0000


def _drain(target: int, send_timeout=None) -> bool:
    """Wait until the window's thread is taking messages again: a sent WM_NULL
    is answered at its next GetMessage, so a hung or flooded window holds us
    here instead of being posted more. False when it did not answer within
    DRAIN_TIMEOUT_MS."""
    if send_timeout is None:
        ctypes, wintypes, user32, _gdi = _api()
        result = ctypes.c_size_t(0)

        def send_timeout(hwnd):
            return bool(user32.SendMessageTimeoutW(hwnd, WM_NULL, 0, 0, 0x0002,  # SMTO_ABORTIFHUNG
                                                   DRAIN_TIMEOUT_MS, ctypes.byref(result)))
    return send_timeout(target)


def post_text(target: int, messages: list[tuple[int, int, int]], post=None, drain=None,
              sleep=time.sleep, last_error=None) -> None:
    """Post WM_CHARs in chunks, waiting for the window to work off each chunk:
    a window's queue holds about 10000 messages, so a long text posted in one
    go loses its end. A full queue (ERROR_NOT_ENOUGH_QUOTA) is retried."""
    if post is None or last_error is None:
        ctypes, _wintypes, user32, _gdi = _api()
        post = post or (lambda m, w, l: bool(user32.PostMessageW(target, m, w, l)))
        last_error = last_error or ctypes.get_last_error
    drain = drain or (lambda: _drain(target))
    outcome.sending()
    for start in range(0, len(messages), TEXT_CHUNK):
        if start:
            if not drain():
                raise BackgroundError(f"the window stopped taking the text after {start} "
                                      f"characters (no answer within {DRAIN_TIMEOUT_MS} ms)")
            sleep(TEXT_CHUNK_GAP_S)
        for sent, (message, wparam, lparam) in enumerate(messages[start:start + TEXT_CHUNK], start):
            for attempt in range(QUOTA_RETRIES + 1):
                if post(message, wparam, lparam):
                    break
                error = last_error()
                if error != ERROR_NOT_ENOUGH_QUOTA or attempt == QUOTA_RETRIES:
                    raise post_failed(error, f" after {sent} characters")
                drain()
                sleep(QUOTA_WAIT_S)


def _snapshot(hwnd: int):
    try:
        return print_window(hwnd)[0]
    except BackgroundError:
        return None


def post(params: dict) -> dict:
    """``input.post``: send input to a window in the background."""
    raw_input._require_windows()
    action = str(params.get("action") or "").lower()
    if action not in ACTIONS:
        raise BackgroundError(f"action must be one of {', '.join(ACTIONS)}")
    _api()
    ref = params.get("ref")
    point, ref_window = None, 0
    if ref not in (None, ""):
        if params.get("x") is not None or params.get("y") is not None:
            raise BackgroundError("give x/y or ref, not both")
        from musegadget import refs
        try:
            number = refs.ref_param(ref)
            point = uia.ref_point(number)
            ref_window = uia.ref_entry(number).get("window") or 0
        except (uia.UiaError, ValueError) as exc:
            raise BackgroundError(str(exc)) from None
    elif params.get("x") is not None or params.get("y") is not None:
        try:
            point = raw_input.to_screen_point(params.get("x"), params.get("y"), params.get("scale"),
                                              params.get("origin_x") or 0, params.get("origin_y") or 0)
        except (raw_input.InputError, TypeError, ValueError) as exc:
            raise BackgroundError(f"bad x/y: {exc}") from None
    if params.get("window"):
        hwnd = _window(params)["hwnd"]
    elif ref_window:
        hwnd = ref_window               # the window ui.find saw the control in
    elif point is not None:
        ctypes, wintypes, user32, _gdi = _api()
        under = user32.WindowFromPoint(wintypes.POINT(*point))
        hwnd = user32.GetAncestor(under, 2) if under else 0
        if not hwnd:
            raise BackgroundError("no window there; give window")
    else:
        raise BackgroundError("give window (and x/y or ref for mouse actions)")
    mouse = action not in ("text", "keys")
    if mouse and point is None:
        raise BackgroundError(f"{action} needs x/y or ref")
    verify = params.get("verify") is not False
    before = _snapshot(hwnd) if verify else None
    result = {"window": hwnd}
    if mouse:
        target, client = child_at(hwnd, *point)
        notches = params.get("notches")
        messages = mouse_messages(action, client, point, -3 if notches in (None, "") else int(notches))
        _post(target, messages[:1])
        time.sleep(0.02)                     # hover first, as a real pointer would
        _post(target, messages[1:], gap=0.03)
        result.update({"target": target, "client_point": {"x": client[0], "y": client[1]}})
    elif action == "text":
        text = params.get("text")
        if not isinstance(text, str) or not text:
            raise BackgroundError("text needs text")
        if len(text) > uia.MAX_TEXT_CHARS:
            raise BackgroundError(f"text too long (max {uia.MAX_TEXT_CHARS} chars)")
        target = focused_child(hwnd)
        post_text(target, char_messages(text))
        result.update({"target": target, "sent": len(text)})
    else:
        target = focused_child(hwnd)
        messages = key_messages(params.get("keys") or "", uia._scan_code)
        _post(target, messages, gap=0.01)
        result.update({"target": target, "pressed": params.get("keys")})
        if any(vk in (0x10, 0x11, 0x5B) for _m, vk, _l in messages):
            result["note"] = ("ctrl/shift/win combos sent as messages work only in programs "
                              "that read them from the message; others check the real keyboard")
    if verify:
        time.sleep(VERIFY_WAIT_S)
        after = _snapshot(hwnd)
        if before is not None and after is not None:
            result["window_changed"] = mean_change(before, after) > CHANGED_DIFF
    return result


OPERATIONS = {"input.post": post}
