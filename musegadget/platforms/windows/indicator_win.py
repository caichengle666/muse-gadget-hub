"""The Windows indicator: a click-through overlay in its own child process.

Daemon side, ``WindowsIndicator`` (indicator.py's backend): starts
``python -m musegadget.platforms.windows.indicator_win --parent <pid>`` on the
first show, and talks to it with one JSON object per line on its stdin::

    {"cmd": "show", "title": "...", "text": "..."}   appear / change the text
    {"cmd": "hide"}                                    fade out (~0.2 s)
    {"cmd": "hide_now", "seq": n}                      hide at once, answer {"event": "ack", "seq": n}
    {"cmd": "restore"}                                 show again after a screenshot
    {"cmd": "quit"}

The child answers on stdout: ``{"event": "ready", "capture_excluded": bool,
"build": n}`` once its window exists, and acks. It quits when its stdin closes
or the parent process ends. A child that dies is started again (at most
``MAX_RESTARTS`` in ``RESTART_WINDOW_S``), then the indicator stays off and
device.health says ``degraded``: the daemon itself is never affected.

Child side, ``main()``: plain ctypes, no new dependency.

- Five WS_POPUP windows of the class ``CLASS_NAME``: four thin strips along the
  edges of the monitor (a rainbow glow that flows around the screen,
  ``edge_strips`` + ``rainbow_pixels``, repainted every ``ANIM_MS`` while shown)
  and the card at the bottom-right above them. All WS_EX_TOPMOST | LAYERED | TRANSPARENT | TOOLWINDOW |
  NOACTIVATE: always on top, never focused, clicks go through it, not in
  Alt-Tab. Shown with SWP_NOACTIVATE only; each show says HWND_TOPMOST again.
- While still hidden, SetWindowDisplayAffinity(WDA_EXCLUDEFROMCAPTURE) and read
  back: 0x11 means screenshots (screen.capture's DXGI/GDI/mss) never see it.
  Before Windows 10 2004 (build 19041), or when it does not read back, the
  daemon hides the overlay around each screen.capture instead (``degraded``).
- Drawn with GDI into a 32-bit DIB: white text on black gives the text's
  coverage, then ``compose`` (numpy) paints the rounded dark plate and the dot
  and premultiplies alpha; UpdateLayeredWindow(ULW_ALPHA) puts it on screen.
  The card is redrawn only when the text, the monitor or the DPI changes; only the
  thin edge strips animate.
- Per-Monitor DPI v2; bottom-right of the work area (clear of the taskbar) of
  the monitor holding the foreground window (primary when none); placed again
  on WM_DISPLAYCHANGE and work-area changes.
- Marked with the class name ``CLASS_NAME`` and the window property
  ``PROP_NAME``: winmgr/uia leave it out of window lists, the foreground and
  popup detection.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import subprocess
import sys
import threading
import time

log = logging.getLogger(__name__)

CLASS_NAME = "MuseGadgetIndicator"
PROP_NAME = "MuseGadgetIndicator"
MAX_RESTARTS = 3
RESTART_WINDOW_S = 600.0
ACK_TIMEOUT_S = 0.5
CAPTURE_SETTLE_S = 0.05         # after hiding, before the screenshot (DWM composes a frame)
MIN_CAPTURE_EXCLUDE_BUILD = 19041
WDA_EXCLUDEFROMCAPTURE = 0x11
_CREATE_NO_WINDOW = 0x08000000

# look (logical pixels at 96 dpi; scaled by the monitor's DPI)
BG_RGB = (24, 24, 28)
BG_ALPHA = 0.86
DOT_RGB = (64, 156, 255)
PAD, DOT, GAP, LINE_GAP, RADIUS, MARGIN = 14, 8, 8, 4, 12, 16
TITLE_PX, TEXT_PX = 13, 15
MIN_W, MAX_W = 200, 520
FADE_STEPS, FADE_MS = 8, 25
# the full-screen frame: a rainbow glow along every edge of the monitor, flowing around it
FRAME_SOLID, FRAME_GLOW, FRAME_ALPHA = 3, 18, 0.9
ANIM_MS = 50                    # 20 frames a second, only while shown
RAINBOW_PERIOD_S = 4.0          # one full turn of the colours around the screen
ANIM_TIMER = 2


# --- the picture (pure, tested off Windows) ----------------------------------------------

def compose(text_cov, radius: float, dot=None, bg_rgb=BG_RGB, bg_alpha=BG_ALPHA,
            dot_rgb=DOT_RGB):
    """Premultiplied BGRA (h, w, 4 uint8) for the overlay.

    ``text_cov`` is the text's coverage, 0..1 per pixel (h, w), from GDI white-on-black;
    the plate is a rounded rectangle with anti-aliased edges, ``dot`` (cx, cy, r) a
    filled circle. Outside the plate everything is fully transparent."""
    import numpy as np
    cov = np.clip(np.asarray(text_cov, dtype=np.float32), 0.0, 1.0)
    h, w = cov.shape
    ys, xs = np.mgrid[0:h, 0:w].astype(np.float32)
    px, py = xs + 0.5, ys + 0.5
    r = float(min(radius, w / 2, h / 2))
    qx = np.abs(px - w / 2) - (w / 2 - r)
    qy = np.abs(py - h / 2) - (h / 2 - r)
    outside = np.hypot(np.maximum(qx, 0), np.maximum(qy, 0))
    dist = outside + np.minimum(np.maximum(qx, qy), 0) - r
    shape = np.clip(0.5 - dist, 0.0, 1.0)

    a = shape * bg_alpha
    color = np.stack([a * c for c in bg_rgb], axis=-1)
    if dot is not None:
        cx, cy, dr = dot
        d = np.clip(dr - np.hypot(px - cx, py - cy) + 0.5, 0.0, 1.0) * shape
        color = np.stack([dot_rgb[i] * d for i in range(3)], axis=-1) + color * (1 - d)[..., None]
        a = d + a * (1 - d)
    t = cov * shape
    color = 255.0 * t[..., None] + color * (1 - t)[..., None]
    a = t + a * (1 - t)
    out = np.empty((h, w, 4), dtype=np.uint8)
    alpha = np.clip(np.rint(a * 255), 0, 255)
    for i, channel in enumerate((2, 1, 0)):        # BGR from RGB
        out[..., i] = np.minimum(np.clip(np.rint(color[..., channel]), 0, 255), alpha)
    out[..., 3] = alpha
    return out


def layout(title_size, text_size, scale: float) -> dict:
    """Window size and where things go, in device pixels, from the text extents."""
    s = max(scale, 0.5)
    pad, dot, gap, line_gap = (round(v * s) for v in (PAD, DOT, GAP, LINE_GAP))
    inner = max(dot + gap + title_size[0], text_size[0])
    width = max(round(MIN_W * s), min(round(MAX_W * s), pad * 2 + inner))
    height = pad * 2 + title_size[1] + line_gap + text_size[1]
    return {"width": width, "height": height, "pad": pad,
            "title_x": pad + dot + gap, "title_y": pad,
            "text_y": pad + title_size[1] + line_gap,
            "dot": (pad + dot / 2, pad + title_size[1] / 2, dot / 2),
            "radius": RADIUS * s}


def _edge_profile(scale: float, limit: int):
    import numpy as np
    s = max(scale, 0.5)
    solid = max(1, round(FRAME_SOLID * s))
    glow = max(solid + 1, round(FRAME_GLOW * s))
    glow = max(1, min(glow, limit))
    d = np.arange(glow, dtype=np.float32)
    profile = np.where(d < solid, 1.0, (1.0 - (d - solid) / max(1, glow - solid)) ** 2) * FRAME_ALPHA
    return profile.astype(np.float32)


def edge_strips(width: int, height: int, scale: float) -> list[dict]:
    """The four edge windows of a ``width`` x ``height`` monitor, relative to its corner.

    Each: ``x, y, w, h``, ``alpha`` (h, w) of the glow (solid at the edge, fading
    inwards, the corners covered once by the top and bottom strips), and ``u`` (h, w),
    where the pixel sits around the screen, 0..1 clockwise from the top-left."""
    import numpy as np
    profile = _edge_profile(scale, max(1, min(width, height) // 2))
    g = len(profile)
    perimeter = float(2 * (width + height))
    xs = np.arange(width, dtype=np.float32)
    side_h = max(0, height - 2 * g)
    ys = np.arange(g, g + side_h, dtype=np.float32)
    left_a = np.zeros(width, np.float32)
    left_a[:g] = profile
    right_a = left_a[::-1]
    across = np.maximum(left_a, right_a)                 # the glow of the left/right edges
    top_alpha = np.maximum(profile[:, None], across[None, :])
    bottom_alpha = top_alpha[::-1]
    strips = [
        {"x": 0, "y": 0, "w": width, "h": g, "alpha": top_alpha,
         "u": np.broadcast_to(xs[None, :] / perimeter, (g, width))},
        {"x": 0, "y": height - g, "w": width, "h": g, "alpha": bottom_alpha,
         "u": np.broadcast_to(((width + height) + (width - xs))[None, :] / perimeter, (g, width))},
    ]
    if side_h:
        side = np.broadcast_to(profile[None, :], (side_h, g))
        strips.append({"x": width - g, "y": g, "w": g, "h": side_h, "alpha": side[:, ::-1],
                       "u": np.broadcast_to(((width + ys) / perimeter)[:, None], (side_h, g))})
        strips.append({"x": 0, "y": g, "w": g, "h": side_h, "alpha": side,
                       "u": np.broadcast_to(((2 * width + height + (height - ys)) / perimeter)[:, None],
                                            (side_h, g))})
    return strips


def _hue_rgb(h):
    """Fully saturated colours for hues ``h`` (0..1 wraps): (..., 3) float RGB 0..1."""
    import numpy as np
    h6 = (np.asarray(h, dtype=np.float32) % 1.0) * 6.0
    return np.stack([np.clip(np.abs((h6 + k) % 6.0 - 3.0) - 1.0, 0.0, 1.0) for k in (0.0, 4.0, 2.0)],
                    axis=-1)


def rainbow_strip(strip: dict, phase: float, out=None):
    """``rainbow_pixels`` for one of ``edge_strips``, its hue worked out once per line."""
    import numpy as np
    alpha = strip["alpha"]
    u = strip["u"]
    line = u[0, :] if strip["w"] >= strip["h"] else u[:, 0]
    bgr = (_hue_rgb(line + phase)[:, ::-1] * 255.0).astype(np.float32)
    bgr = bgr[None, :, :] if strip["w"] >= strip["h"] else bgr[:, None, :]
    if out is None:
        out = np.empty(alpha.shape + (4,), dtype=np.uint8)
    np.multiply(alpha[..., None], bgr, out=strip.setdefault("_buf", np.empty(alpha.shape + (3,), np.float32)))
    out[..., :3] = strip["_buf"]
    out[..., 3] = strip.setdefault("_a8", np.rint(alpha * 255).astype(np.uint8))
    return out


def rainbow_pixels(alpha, u, phase: float):
    """Premultiplied BGRA (h, w, 4 uint8): fully saturated hue ``u + phase`` (0..1 wraps)."""
    import numpy as np
    a = np.asarray(alpha, dtype=np.float32)
    h6 = ((np.asarray(u, dtype=np.float32) + phase) % 1.0) * 6.0
    rgb = [np.clip(np.abs((h6 + k) % 6.0 - 3.0) - 1.0, 0.0, 1.0) for k in (0.0, 4.0, 2.0)]
    out = np.empty(a.shape + (4,), dtype=np.uint8)
    for i, c in enumerate((rgb[2], rgb[1], rgb[0])):      # BGR
        out[..., i] = np.rint(c * a * 255)
    out[..., 3] = np.rint(a * 255)
    return out


def place(size, work_area, scale: float) -> tuple[int, int]:
    """Bottom-right of the work area (left, top, right, bottom), ``MARGIN`` in."""
    margin = round(MARGIN * max(scale, 0.5))
    left, top, right, bottom = work_area
    x = max(left, right - size[0] - margin)
    y = max(top, bottom - size[1] - margin)
    return x, y


# --- daemon side ------------------------------------------------------------------------

def _python() -> str:
    """python.exe next to pythonw.exe (a console-less child still gets real pipes)."""
    exe = sys.executable or "python"
    folder, name = os.path.split(exe)
    if name.lower() == "pythonw.exe":
        candidate = os.path.join(folder, "python.exe")
        if os.path.exists(candidate):
            return candidate
    return exe


def child_argv(parent_pid: int | None = None) -> list[str]:
    return [_python(), "-m", "musegadget.platforms.windows.indicator_win",
            "--parent", str(parent_pid or os.getpid())]


def _spawn_child():
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
    env = dict(os.environ)
    env["PYTHONPATH"] = root + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.Popen(child_argv(), cwd=root, env=env, stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            creationflags=_CREATE_NO_WINDOW if os.name == "nt" else 0)


class WindowsIndicator:
    """indicator.py's backend on Windows: the child process and its pipe."""

    supported = True

    def __init__(self, spawn=None, clock=time.monotonic) -> None:
        self._spawn = spawn or _spawn_child
        self._clock = clock
        self._lock = threading.RLock()
        self._proc = None
        self._ready = threading.Event()
        self._excluded = None           # capture exclusion confirmed by the child
        self._build = None
        self._restarts: list[float] = []
        self._gave_up = ""
        self._acks: dict[int, threading.Event] = {}
        self._seq = 0
        self._visible = False
        self._last_show: dict | None = None
        self._closed = False
        self._start()

    # process
    def _start(self) -> None:
        self._ready.clear()
        self._excluded = None
        proc = self._spawn()
        self._proc = proc
        threading.Thread(target=self._read, args=(proc,), name="indicator-reader",
                         daemon=True).start()

    def _read(self, proc) -> None:
        try:
            for raw in proc.stdout:
                try:
                    message = json.loads(raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw)
                except ValueError:
                    continue
                event = message.get("event")
                if event == "ready":
                    self._excluded = bool(message.get("capture_excluded"))
                    self._build = message.get("build")
                    self._ready.set()
                elif event == "ack":
                    waiter = self._acks.pop(message.get("seq"), None)
                    if waiter is not None:
                        waiter.set()
                elif event == "error":
                    log.warning("indicator: %s", str(message.get("error"))[:300])
        except Exception:
            pass
        for waiter in list(self._acks.values()):
            waiter.set()

    def _alive(self) -> bool:
        proc = self._proc
        return proc is not None and proc.poll() is None

    def _restart(self) -> bool:
        if self._closed or self._gave_up:
            return False
        now = self._clock()
        self._restarts = [t for t in self._restarts if now - t < RESTART_WINDOW_S]
        if len(self._restarts) >= MAX_RESTARTS:
            self._gave_up = (f"the indicator stopped {MAX_RESTARTS} times in "
                             f"{int(RESTART_WINDOW_S / 60)} min; left off until the daemon restarts")
            log.warning("indicator: %s", self._gave_up)
            return False
        self._restarts.append(now)
        self._kill()
        log.info("indicator: starting its process again")
        try:
            self._start()
        except OSError as exc:
            self._gave_up = f"the indicator could not start: {exc}"
            return False
        if self._visible and self._last_show:
            self._write(self._last_show)
        return True

    def _kill(self) -> None:
        proc, self._proc = self._proc, None
        if proc is None:
            return
        with contextlib.suppress(Exception):
            proc.kill()

    def _write(self, message: dict) -> bool:
        proc = self._proc
        if proc is None or proc.stdin is None:
            return False
        try:
            proc.stdin.write((json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8"))
            proc.stdin.flush()
            return True
        except (OSError, ValueError):
            return False

    def _send(self, message: dict) -> bool:
        with self._lock:
            if self._gave_up or self._closed:
                return False
            if not self._alive() and not self._restart():
                return False
            if self._write(message):
                return True
            return self._restart() and self._write(message)

    # backend interface
    def show(self, text: str) -> None:
        from musegadget import indicator
        message = {"cmd": "show", "title": indicator.TITLE, "text": text}
        self._visible = True
        self._last_show = message
        self._send(message)

    def hide(self) -> None:
        self._visible = False
        self._send({"cmd": "hide"})

    def set_enabled(self, on: bool) -> None:
        if not on:
            self.close()

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._visible = False
            proc = self._proc
            if proc is not None:
                self._write({"cmd": "quit"})
                with contextlib.suppress(Exception):
                    proc.wait(timeout=1)
            self._kill()

    def state(self) -> str:
        from musegadget import indicator
        if self._gave_up:
            return indicator.DEGRADED
        if self._ready.is_set() and self._excluded is False:
            return indicator.DEGRADED
        return indicator.ON

    def details(self) -> dict:
        out: dict = {"capture": ("excluded" if self._excluded else
                                 "hidden_while_capturing" if self._excluded is False else "starting")}
        if self._build:
            out["windows_build"] = self._build
        if self._restarts:
            out["restarts"] = len(self._restarts)
        if self._gave_up:
            out["note"] = self._gave_up
        elif self._excluded is False:
            out["note"] = ("this Windows cannot keep the overlay out of screenshots "
                           "(needs Windows 10 2004+); it is hidden during each screen.capture")
        return out

    @contextlib.contextmanager
    def capture_guard(self):
        """No-op when capture exclusion holds; else hide (acknowledged) around the shot."""
        if self._excluded is True or not self._visible or not self._alive():
            yield
            return
        with self._lock:
            self._seq += 1
            seq = self._seq
            waiter = threading.Event()
            self._acks[seq] = waiter
        if self._send({"cmd": "hide_now", "seq": seq}):
            waiter.wait(ACK_TIMEOUT_S)
            time.sleep(CAPTURE_SETTLE_S)
        self._acks.pop(seq, None)
        try:
            yield
        finally:
            if self._visible:
                self._send({"cmd": "restore"})


# --- child side (runs only on Windows) -------------------------------------------------

def _win32():
    """ctypes bindings the child uses, with argtypes/restype set for 64-bit handles."""
    import ctypes
    from ctypes import wintypes as w
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    H = ctypes.c_void_p
    LRESULT = ctypes.c_ssize_t
    WNDPROC = ctypes.WINFUNCTYPE(LRESULT, w.HWND, w.UINT, w.WPARAM, w.LPARAM)

    class WNDCLASSEXW(ctypes.Structure):
        _fields_ = [("cbSize", w.UINT), ("style", w.UINT), ("lpfnWndProc", WNDPROC),
                    ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
                    ("hInstance", H), ("hIcon", H), ("hCursor", H), ("hbrBackground", H),
                    ("lpszMenuName", w.LPCWSTR), ("lpszClassName", w.LPCWSTR), ("hIconSm", H)]

    class MONITORINFO(ctypes.Structure):
        _fields_ = [("cbSize", w.DWORD), ("rcMonitor", w.RECT), ("rcWork", w.RECT),
                    ("dwFlags", w.DWORD)]

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [("biSize", w.DWORD), ("biWidth", w.LONG), ("biHeight", w.LONG),
                    ("biPlanes", w.WORD), ("biBitCount", w.WORD), ("biCompression", w.DWORD),
                    ("biSizeImage", w.DWORD), ("biXPelsPerMeter", w.LONG),
                    ("biYPelsPerMeter", w.LONG), ("biClrUsed", w.DWORD), ("biClrImportant", w.DWORD)]

    class BLENDFUNCTION(ctypes.Structure):
        _fields_ = [("BlendOp", ctypes.c_ubyte), ("BlendFlags", ctypes.c_ubyte),
                    ("SourceConstantAlpha", ctypes.c_ubyte), ("AlphaFormat", ctypes.c_ubyte)]

    class OSVERSIONINFOW(ctypes.Structure):
        _fields_ = [("dwOSVersionInfoSize", w.DWORD), ("dwMajorVersion", w.DWORD),
                    ("dwMinorVersion", w.DWORD), ("dwBuildNumber", w.DWORD),
                    ("dwPlatformId", w.DWORD), ("szCSDVersion", w.WCHAR * 128)]

    def sig(fn, restype, *argtypes):
        fn.restype = restype
        fn.argtypes = list(argtypes)

    sig(user32.RegisterClassExW, w.ATOM, ctypes.POINTER(WNDCLASSEXW))
    sig(user32.CreateWindowExW, w.HWND, w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD, ctypes.c_int,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, w.HWND, H, H, H)
    sig(user32.DefWindowProcW, LRESULT, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
    sig(user32.DestroyWindow, w.BOOL, w.HWND)
    sig(user32.PostMessageW, w.BOOL, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
    sig(user32.PostQuitMessage, None, ctypes.c_int)
    sig(user32.GetMessageW, w.BOOL, ctypes.POINTER(w.MSG), w.HWND, w.UINT, w.UINT)
    sig(user32.TranslateMessage, w.BOOL, ctypes.POINTER(w.MSG))
    sig(user32.DispatchMessageW, LRESULT, ctypes.POINTER(w.MSG))
    sig(user32.SetPropW, w.BOOL, w.HWND, w.LPCWSTR, H)
    sig(user32.ShowWindow, w.BOOL, w.HWND, ctypes.c_int)
    sig(user32.SetWindowPos, w.BOOL, w.HWND, w.HWND, ctypes.c_int, ctypes.c_int,
        ctypes.c_int, ctypes.c_int, w.UINT)
    sig(user32.UpdateLayeredWindow, w.BOOL, w.HWND, H, ctypes.POINTER(w.POINT),
        ctypes.POINTER(w.SIZE), H, ctypes.POINTER(w.POINT), w.DWORD,
        ctypes.POINTER(BLENDFUNCTION), w.DWORD)
    sig(user32.SetWindowDisplayAffinity, w.BOOL, w.HWND, w.DWORD)
    sig(user32.GetWindowDisplayAffinity, w.BOOL, w.HWND, ctypes.POINTER(w.DWORD))
    sig(user32.GetForegroundWindow, w.HWND)
    sig(user32.MonitorFromWindow, H, w.HWND, w.DWORD)
    sig(user32.MonitorFromPoint, H, w.POINT, w.DWORD)
    sig(user32.GetMonitorInfoW, w.BOOL, H, ctypes.POINTER(MONITORINFO))
    sig(user32.GetDC, H, w.HWND)
    sig(user32.ReleaseDC, ctypes.c_int, w.HWND, H)
    sig(user32.SetTimer, ctypes.c_size_t, w.HWND, ctypes.c_size_t, w.UINT, H)
    sig(user32.KillTimer, w.BOOL, w.HWND, ctypes.c_size_t)
    sig(user32.DrawTextW, ctypes.c_int, H, w.LPCWSTR, ctypes.c_int, ctypes.POINTER(w.RECT), w.UINT)
    sig(gdi32.CreateCompatibleDC, H, H)
    sig(gdi32.DeleteDC, w.BOOL, H)
    sig(gdi32.CreateDIBSection, H, H, ctypes.POINTER(BITMAPINFOHEADER), w.UINT,
        ctypes.POINTER(ctypes.c_void_p), H, w.DWORD)
    sig(gdi32.SelectObject, H, H, H)
    sig(gdi32.DeleteObject, w.BOOL, H)
    sig(gdi32.CreateFontW, H, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        w.DWORD, w.DWORD, w.DWORD, w.DWORD, w.DWORD, w.DWORD, w.DWORD, w.DWORD, w.LPCWSTR)
    sig(gdi32.SetBkMode, ctypes.c_int, H, ctypes.c_int)
    sig(gdi32.SetTextColor, w.DWORD, H, w.DWORD)
    sig(gdi32.GetTextExtentPoint32W, w.BOOL, H, w.LPCWSTR, ctypes.c_int, ctypes.POINTER(w.SIZE))
    sig(gdi32.GdiFlush, w.BOOL)
    sig(gdi32.GetDeviceCaps, ctypes.c_int, H, ctypes.c_int)
    sig(kernel32.GetModuleHandleW, H, w.LPCWSTR)
    sig(kernel32.OpenProcess, H, w.DWORD, w.BOOL, w.DWORD)
    sig(kernel32.WaitForSingleObject, w.DWORD, H, w.DWORD)
    sig(kernel32.CloseHandle, w.BOOL, H)
    return {"ctypes": ctypes, "w": w, "user32": user32, "gdi32": gdi32, "kernel32": kernel32,
            "WNDPROC": WNDPROC, "WNDCLASSEXW": WNDCLASSEXW, "MONITORINFO": MONITORINFO,
            "BITMAPINFOHEADER": BITMAPINFOHEADER, "BLENDFUNCTION": BLENDFUNCTION,
            "OSVERSIONINFOW": OSVERSIONINFOW}


WS_POPUP = 0x80000000
WS_EX_TOPMOST, WS_EX_TRANSPARENT, WS_EX_TOOLWINDOW = 0x00000008, 0x00000020, 0x00000080
WS_EX_LAYERED, WS_EX_NOACTIVATE = 0x00080000, 0x08000000
EX_STYLE = WS_EX_TOPMOST | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
SW_HIDE, SW_SHOWNOACTIVATE = 0, 4
HWND_TOPMOST = -1
SWP_NOSIZE, SWP_NOMOVE, SWP_NOACTIVATE, SWP_SHOWWINDOW, SWP_NOOWNERZORDER = 0x1, 0x2, 0x10, 0x40, 0x200
WM_DESTROY, WM_TIMER, WM_DISPLAYCHANGE, WM_SETTINGCHANGE = 0x0002, 0x0113, 0x007E, 0x001A
WM_NCHITTEST, WM_MOUSEACTIVATE, WM_DPICHANGED, WM_APP = 0x0084, 0x0021, 0x02E0, 0x8000
HTTRANSPARENT, MA_NOACTIVATE = -1, 3
ULW_ALPHA, AC_SRC_ALPHA = 0x2, 0x1
SPI_SETWORKAREA = 0x002F
DT_SINGLELINE, DT_END_ELLIPSIS, DT_NOPREFIX, DT_LEFT, DT_TOP = 0x20, 0x8000, 0x800, 0x0, 0x0
FADE_TIMER = 1


def windows_build() -> int:
    try:
        import ctypes
        api = _win32()
        info = api["OSVERSIONINFOW"]()
        info.dwOSVersionInfoSize = ctypes.sizeof(info)
        if ctypes.WinDLL("ntdll").RtlGetVersion(ctypes.byref(info)) == 0:
            return int(info.dwBuildNumber)
    except Exception:
        pass
    return 0


def _set_dpi_awareness() -> None:
    import ctypes
    try:        # Per-Monitor v2; fine if the process already chose one
        if ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return
    except Exception:
        pass
    with contextlib.suppress(Exception):
        ctypes.windll.shcore.SetProcessDpiAwareness(2)


class Overlay:
    """The child's window and what it shows."""

    def __init__(self, api, out) -> None:
        self.api = api
        self.out = out
        self.hwnd = None
        self.title = ""
        self.text = ""
        self.visible = False
        self.wanted = False             # shown, apart from a screenshot's hide_now
        self.drawn_key = None
        self.alpha = 255
        self.queue: list[dict] = []
        self.queue_lock = threading.Lock()
        self.surface = None             # (memdc, bitmap, old, width, height)
        self.frames: list = []          # the four edge windows
        self.strips: list = []          # per edge: (strip dict, memdc, bitmap, old, pixels view)
        self.frame_key = None
        self.frame_origin = (0, 0)
        self.anim_start = time.monotonic()
        self.position = (0, 0)
        self._proc = api["WNDPROC"](self._wndproc)

    # window
    def create(self) -> bool:
        api, ctypes = self.api, self.api["ctypes"]
        user32 = api["user32"]
        hinst = api["kernel32"].GetModuleHandleW(None)
        wc = api["WNDCLASSEXW"]()
        wc.cbSize = ctypes.sizeof(wc)
        wc.lpfnWndProc = self._proc
        wc.hInstance = hinst
        wc.lpszClassName = CLASS_NAME
        user32.RegisterClassExW(ctypes.byref(wc))
        # the edges first, the card after them: the card stays above the frame
        for _ in range(4):
            edge = user32.CreateWindowExW(EX_STYLE, CLASS_NAME, "", WS_POPUP, 0, 0, 1, 1,
                                          None, None, hinst, None)
            if edge:
                user32.SetPropW(edge, PROP_NAME, ctypes.c_void_p(1))
                self.frames.append(edge)
        self.hwnd = user32.CreateWindowExW(EX_STYLE, CLASS_NAME, "", WS_POPUP, 0, 0, 1, 1,
                                           None, None, hinst, None)
        if not self.hwnd:
            return False
        user32.SetPropW(self.hwnd, PROP_NAME, ctypes.c_void_p(1))
        return True

    def windows(self) -> list:
        return [h for h in (*self.frames, self.hwnd) if h]

    def exclude_from_capture(self, build: int) -> bool:
        """WDA_EXCLUDEFROMCAPTURE while hidden, confirmed by reading it back."""
        if build < MIN_CAPTURE_EXCLUDE_BUILD:
            return False
        ctypes, w, user32 = self.api["ctypes"], self.api["w"], self.api["user32"]
        for hwnd in self.windows():
            if not user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE):
                return False
            got = w.DWORD()
            if not (user32.GetWindowDisplayAffinity(hwnd, ctypes.byref(got))
                    and got.value == WDA_EXCLUDEFROMCAPTURE):
                return False
        return True

    def post(self, message: dict) -> None:
        with self.queue_lock:
            self.queue.append(message)
        self.api["user32"].PostMessageW(self.hwnd, WM_APP, 0, 0)

    def _wndproc(self, hwnd, msg, wparam, lparam):
        user32 = self.api["user32"]
        try:
            if msg == WM_APP:
                with self.queue_lock:
                    pending, self.queue = self.queue, []
                for message in pending:
                    self.handle(message)
                return 0
            if msg == WM_TIMER and wparam == FADE_TIMER:
                self._fade_step()
                return 0
            if msg == WM_TIMER and wparam == ANIM_TIMER:
                if self.visible:
                    self._paint_frame()
                return 0
            if msg == WM_NCHITTEST:
                return HTTRANSPARENT
            if msg == WM_MOUSEACTIVATE:
                return MA_NOACTIVATE
            if msg == WM_DPICHANGED:
                self.drawn_key = None
                self.frame_key = None
                if self.visible:
                    self.draw()
                return 0
            if msg == WM_DISPLAYCHANGE or (msg == WM_SETTINGCHANGE and wparam == SPI_SETWORKAREA):
                self.drawn_key = None
                self.frame_key = None
                if self.visible:
                    self.draw()
            if msg == WM_DESTROY and hwnd == self.hwnd:
                user32.PostQuitMessage(0)
                return 0
        except Exception as exc:        # a drawing error must not kill the loop
            self.report({"event": "error", "error": f"{type(exc).__name__}: {exc}"})
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def report(self, message: dict) -> None:
        with contextlib.suppress(Exception):
            self.out.write((json.dumps(message) + "\n").encode("utf-8"))
            self.out.flush()

    # commands
    def handle(self, message: dict) -> None:
        cmd = message.get("cmd")
        user32 = self.api["user32"]
        if cmd == "show":
            self.title = str(message.get("title") or "")
            self.text = str(message.get("text") or "")
            self.wanted = True
            self._stop_fade()
            self.draw()
            self._show()
        elif cmd == "hide":
            self.wanted = False
            if self.visible:
                self.alpha = 255
                user32.SetTimer(self.hwnd, FADE_TIMER, FADE_MS, None)
        elif cmd == "hide_now":
            self._stop_fade()
            user32.KillTimer(self.hwnd, ANIM_TIMER)
            for hwnd in self.windows():
                user32.ShowWindow(hwnd, SW_HIDE)
            self.visible = False
            with contextlib.suppress(Exception):
                self.api["ctypes"].windll.dwmapi.DwmFlush()
            self.report({"event": "ack", "seq": message.get("seq")})
        elif cmd == "restore":
            if self.wanted and not self.visible:
                self.draw()
                self._show()
                self._show()
        elif cmd == "quit":
            user32.KillTimer(self.hwnd, ANIM_TIMER)
            for edge in self.frames:
                user32.DestroyWindow(edge)
            user32.DestroyWindow(self.hwnd)

    def _show(self) -> None:
        # Again on every show: another topmost window may have come over it.
        # The frame first, then the card, so the card ends up above the frame.
        for hwnd in self.windows():
            self.api["user32"].SetWindowPos(
                hwnd, HWND_TOPMOST, 0, 0, 0, 0,
                SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_SHOWWINDOW | SWP_NOOWNERZORDER)
            if not self.visible:
                self.api["user32"].ShowWindow(hwnd, SW_SHOWNOACTIVATE)
        if self.frames and not self.visible:
            self.api["user32"].SetTimer(self.hwnd, ANIM_TIMER, ANIM_MS, None)
        self.visible = True

    def _stop_fade(self) -> None:
        self.api["user32"].KillTimer(self.hwnd, FADE_TIMER)
        if self.alpha != 255:
            self.alpha = 255
            self._blend_only()

    def _fade_step(self) -> None:
        self.alpha = max(0, self.alpha - 255 // FADE_STEPS - 1)
        if self.alpha <= 0:
            self.api["user32"].KillTimer(self.hwnd, FADE_TIMER)
            self.api["user32"].KillTimer(self.hwnd, ANIM_TIMER)
            for hwnd in self.windows():
                self.api["user32"].ShowWindow(hwnd, SW_HIDE)
            self.visible = False
            self.alpha = 255
            self._blend_only()
            return
        self._blend_only()

    def _blend(self):
        blend = self.api["BLENDFUNCTION"]()
        blend.BlendOp, blend.BlendFlags = 0, 0
        blend.SourceConstantAlpha, blend.AlphaFormat = self.alpha, AC_SRC_ALPHA
        return blend

    def _blend_only(self) -> None:
        ctypes = self.api["ctypes"]
        for hwnd in self.windows():
            self.api["user32"].UpdateLayeredWindow(hwnd, None, None, None, None, None, 0,
                                                   ctypes.byref(self._blend()), ULW_ALPHA)

    # monitor
    def monitor(self):
        """(work area, dpi scale) of the monitor with the foreground window, else primary.
        Also keeps that monitor's whole rectangle in ``self.monitor_rect`` for the frame."""
        api, ctypes, w = self.api, self.api["ctypes"], self.api["w"]
        user32 = api["user32"]
        foreground = user32.GetForegroundWindow()
        if foreground and foreground != self.hwnd:
            hmon = user32.MonitorFromWindow(foreground, 1)      # MONITOR_DEFAULTTOPRIMARY
        else:
            hmon = user32.MonitorFromPoint(w.POINT(0, 0), 1)
        info = api["MONITORINFO"]()
        info.cbSize = ctypes.sizeof(info)
        user32.GetMonitorInfoW(hmon, ctypes.byref(info))
        work = (info.rcWork.left, info.rcWork.top, info.rcWork.right, info.rcWork.bottom)
        self.monitor_rect = (info.rcMonitor.left, info.rcMonitor.top,
                             info.rcMonitor.right, info.rcMonitor.bottom)
        dpi = 96
        try:
            dx, dy = ctypes.c_uint(), ctypes.c_uint()
            if ctypes.windll.shcore.GetDpiForMonitor(ctypes.c_void_p(hmon), 0,
                                                     ctypes.byref(dx), ctypes.byref(dy)) == 0:
                dpi = dx.value or 96
        except Exception:
            pass
        return work, dpi / 96.0

    # drawing
    def draw(self) -> None:
        """Render if text, monitor or DPI changed; always (re)place on the work area."""
        work, scale = self.monitor()
        key = (self.title, self.text, scale)
        if key != self.drawn_key or self.surface is None:
            self._render(scale)
            self.drawn_key = key
        _memdc, _bitmap, _old, width, height = self.surface
        x, y = place((width, height), work, scale)
        self.position = (x, y)
        self._update()
        if self.frames:
            try:
                self._draw_frame(scale)
            except Exception as exc:        # the card still shows without its frame
                self.report({"event": "error", "error": f"frame: {type(exc).__name__}: {exc}"})

    def _draw_frame(self, scale: float) -> None:
        rect = getattr(self, "monitor_rect", None)
        if not rect:
            return
        key = (rect, scale)
        if key != self.frame_key or not self.strips:
            self._build_strips(rect, scale)
            self.frame_key = key
        self._paint_frame()

    def _build_strips(self, rect, scale: float) -> None:
        import numpy as np
        api, ctypes = self.api, self.api["ctypes"]
        gdi32 = api["gdi32"]
        self._free_frame()
        width, height = max(1, rect[2] - rect[0]), max(1, rect[3] - rect[1])
        self.frame_origin = (rect[0], rect[1])
        for strip in edge_strips(width, height, scale)[:len(self.frames)]:
            w_, h_ = strip["w"], strip["h"]
            memdc = gdi32.CreateCompatibleDC(None)
            header = api["BITMAPINFOHEADER"]()
            header.biSize = ctypes.sizeof(header)
            header.biWidth, header.biHeight = w_, -h_
            header.biPlanes, header.biBitCount, header.biCompression = 1, 32, 0
            bits = ctypes.c_void_p()
            bitmap = gdi32.CreateDIBSection(memdc, ctypes.byref(header), 0, ctypes.byref(bits), None, 0)
            if not bitmap or not bits.value:
                gdi32.DeleteDC(memdc)
                self._free_frame()
                raise OSError("CreateDIBSection failed")
            old = gdi32.SelectObject(memdc, bitmap)
            view = np.ctypeslib.as_array((ctypes.c_uint8 * (w_ * h_ * 4)).from_address(bits.value))
            self.strips.append((strip, memdc, bitmap, old, view.reshape(h_, w_, 4)))

    def _paint_frame(self) -> None:
        """One animation step: the colours move on around the screen."""
        if not self.strips:
            return
        api, ctypes, w = self.api, self.api["ctypes"], self.api["w"]
        phase = ((time.monotonic() - self.anim_start) / RAINBOW_PERIOD_S) % 1.0
        ox, oy = self.frame_origin
        blend = ctypes.byref(self._blend())
        screen = api["user32"].GetDC(None)
        try:
            for edge, (strip, memdc, _bitmap, _old, view) in zip(self.frames, self.strips):
                rainbow_strip(strip, -phase, out=view)
                api["user32"].UpdateLayeredWindow(
                    edge, screen, ctypes.byref(w.POINT(ox + strip["x"], oy + strip["y"])),
                    ctypes.byref(w.SIZE(strip["w"], strip["h"])), memdc,
                    ctypes.byref(w.POINT(0, 0)), 0, blend, ULW_ALPHA)
        finally:
            api["user32"].ReleaseDC(None, screen)

    def _free_frame(self) -> None:
        gdi32 = self.api["gdi32"]
        for _strip, memdc, bitmap, old, _view in self.strips:
            gdi32.SelectObject(memdc, old)
            gdi32.DeleteObject(bitmap)
            gdi32.DeleteDC(memdc)
        self.strips = []

    def _update(self) -> None:
        api, ctypes, w = self.api, self.api["ctypes"], self.api["w"]
        memdc, _bitmap, _old, width, height = self.surface
        screen = api["user32"].GetDC(None)
        try:
            api["user32"].UpdateLayeredWindow(
                self.hwnd, screen, ctypes.byref(w.POINT(*self.position)),
                ctypes.byref(w.SIZE(width, height)), memdc, ctypes.byref(w.POINT(0, 0)), 0,
                ctypes.byref(self._blend()), ULW_ALPHA)
        finally:
            api["user32"].ReleaseDC(None, screen)

    def _font(self, px: int, weight: int):
        return self.api["gdi32"].CreateFontW(-px, 0, 0, 0, weight, 0, 0, 0, 1, 0, 0, 4, 0,
                                             "Microsoft YaHei UI")       # ANTIALIASED_QUALITY

    def _extent(self, dc, text: str):
        ctypes, w = self.api["ctypes"], self.api["w"]
        size = w.SIZE()
        self.api["gdi32"].GetTextExtentPoint32W(dc, text or " ", len(text or " "), ctypes.byref(size))
        return size.cx, size.cy

    def _free_surface(self) -> None:
        if self.surface is None:
            return
        gdi32 = self.api["gdi32"]
        memdc, bitmap, old, _w, _h = self.surface
        gdi32.SelectObject(memdc, old)
        gdi32.DeleteObject(bitmap)
        gdi32.DeleteDC(memdc)
        self.surface = None

    def _render(self, scale: float) -> None:
        import numpy as np
        api, ctypes, w = self.api, self.api["ctypes"], self.api["w"]
        gdi32, user32 = api["gdi32"], api["user32"]
        self._free_surface()
        memdc = gdi32.CreateCompatibleDC(None)
        title_font = self._font(round(TITLE_PX * scale), 400)
        text_font = self._font(round(TEXT_PX * scale), 600)
        try:
            old_font = gdi32.SelectObject(memdc, title_font)
            title_size = self._extent(memdc, self.title)
            gdi32.SelectObject(memdc, text_font)
            text_size = self._extent(memdc, self.text)
            box = layout(title_size, text_size, scale)
            width, height = box["width"], box["height"]
            header = api["BITMAPINFOHEADER"]()
            header.biSize = ctypes.sizeof(header)
            header.biWidth, header.biHeight = width, -height      # top-down
            header.biPlanes, header.biBitCount, header.biCompression = 1, 32, 0
            bits = ctypes.c_void_p()
            bitmap = gdi32.CreateDIBSection(memdc, ctypes.byref(header), 0, ctypes.byref(bits), None, 0)
            if not bitmap or not bits.value:
                raise OSError("CreateDIBSection failed")
            old = gdi32.SelectObject(memdc, bitmap)
            pixels = np.ctypeslib.as_array((ctypes.c_uint8 * (width * height * 4)).from_address(bits.value))
            pixels[:] = 0
            gdi32.SetBkMode(memdc, 1)                              # TRANSPARENT
            pad = box["pad"]
            gdi32.SelectObject(memdc, title_font)
            gdi32.SetTextColor(memdc, 0x00C8C8C8)                  # dimmer: lower coverage
            rect = w.RECT(box["title_x"], box["title_y"], width - pad, box["text_y"])
            user32.DrawTextW(memdc, self.title, -1, ctypes.byref(rect),
                             DT_SINGLELINE | DT_END_ELLIPSIS | DT_NOPREFIX | DT_LEFT | DT_TOP)
            gdi32.SelectObject(memdc, text_font)
            gdi32.SetTextColor(memdc, 0x00FFFFFF)
            rect = w.RECT(pad, box["text_y"], width - pad, height - pad + 2)
            user32.DrawTextW(memdc, self.text, -1, ctypes.byref(rect),
                             DT_SINGLELINE | DT_END_ELLIPSIS | DT_NOPREFIX | DT_LEFT | DT_TOP)
            gdi32.GdiFlush()
            view = pixels.reshape(height, width, 4)
            coverage = view[..., :3].max(axis=2).astype(np.float32) / 255.0
            view[:] = compose(coverage, box["radius"], box["dot"])   # GDI left alpha 0: ours
            gdi32.SelectObject(memdc, old_font)
            self.surface = (memdc, bitmap, old, width, height)
        except Exception:
            gdi32.DeleteDC(memdc)
            raise
        finally:
            gdi32.DeleteObject(title_font)
            gdi32.DeleteObject(text_font)


def _std(name: str, fd: int, mode: str):
    stream = getattr(sys, name, None)
    if stream is not None and hasattr(stream, "buffer"):
        return stream.buffer
    return os.fdopen(fd, mode)


def _watch_parent(api, pid: int, on_exit) -> None:
    """Calls ``on_exit`` when the parent process ends (stdin EOF covers the rest)."""
    kernel32 = api["kernel32"]
    handle = kernel32.OpenProcess(0x00100000, False, pid)        # SYNCHRONIZE
    if not handle:
        return
    try:
        kernel32.WaitForSingleObject(handle, 0xFFFFFFFF)
    finally:
        kernel32.CloseHandle(handle)
    on_exit()


def main(argv: list[str] | None = None) -> int:
    import argparse
    parser = argparse.ArgumentParser(prog="indicator_win")
    parser.add_argument("--parent", type=int, required=True)
    args = parser.parse_args(argv)
    if os.name != "nt":
        print("the indicator runs only on Windows", file=sys.stderr)
        return 2
    stdin, stdout = _std("stdin", 0, "rb"), _std("stdout", 1, "wb")
    _set_dpi_awareness()
    api = _win32()
    overlay = Overlay(api, stdout)
    if not overlay.create():
        overlay.report({"event": "error", "error": "CreateWindowExW failed"})
        return 1
    build = windows_build()
    excluded = overlay.exclude_from_capture(build)      # before it is ever shown
    overlay.report({"event": "ready", "capture_excluded": excluded, "build": build})

    def quit_():
        overlay.post({"cmd": "quit"})

    def read_stdin():
        try:
            for raw in stdin:
                try:
                    message = json.loads(raw.decode("utf-8", "replace"))
                except ValueError:
                    continue
                if isinstance(message, dict):
                    overlay.post(message)
        except Exception:
            pass
        quit_()

    threading.Thread(target=read_stdin, name="stdin", daemon=True).start()
    threading.Thread(target=_watch_parent, args=(api, args.parent, quit_), name="parent",
                     daemon=True).start()
    ctypes, w = api["ctypes"], api["w"]
    msg = w.MSG()
    while api["user32"].GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        api["user32"].TranslateMessage(ctypes.byref(msg))
        api["user32"].DispatchMessageW(ctypes.byref(msg))
    overlay._free_surface()
    overlay._free_frame()
    return 0


if __name__ == "__main__":
    sys.exit(main())
