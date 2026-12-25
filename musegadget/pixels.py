"""Raw screen pixels: colors, area grabs and change measures.

``grab`` copies a screen area with GDI BitBlt into top-down BGRA bytes,
with no Pillow round trip, so ``trigger.start`` can look at a pixel or
an area every few milliseconds. ``screen.capture`` uses it as its
fallback when mss is missing.
"""

from __future__ import annotations

import os
import threading

SRCCOPY = 0x00CC0020
# Includes layered windows on pre-DWM Windows, but makes the cursor flicker
# when used in a tight loop; with DWM (Windows 8+) plain SRCCOPY sees them.
CAPTUREBLT = 0x40000000
MAX_SAMPLES = 4_000         # pixels per change comparison: ~1 ms in pure Python


class PixelError(Exception):
    """A pixel read could not be carried out."""


# ---------------------------------------------------------------------------
# Pure helpers (unit-tested off Windows)
# ---------------------------------------------------------------------------

def parse_color(value) -> tuple[int, int, int]:
    """'#RRGGBB', 'RRGGBB', '#RGB' or 'r,g,b' -> (r, g, b)."""
    if not isinstance(value, str) or not value.strip():
        raise PixelError("color must be like #00FF00 or 0,255,0")
    text = value.strip().lstrip("#")
    try:
        if "," in text:
            parts = [int(p) for p in text.split(",")]
            if len(parts) == 3 and all(0 <= p <= 255 for p in parts):
                return parts[0], parts[1], parts[2]
        elif len(text) == 3:
            return tuple(int(c * 2, 16) for c in text)
        elif len(text) == 6:
            return tuple(int(text[i:i + 2], 16) for i in (0, 2, 4))
    except ValueError:
        pass
    raise PixelError(f"color must be like #00FF00 or 0,255,0, not {value!r}")


def hex_color(rgb) -> str:
    return "#{:02X}{:02X}{:02X}".format(*rgb)


def color_distance(a, b) -> int:
    """Largest per-channel difference, 0..255."""
    return max(abs(a[0] - b[0]), abs(a[1] - b[1]), abs(a[2] - b[2]))


def mean_difference(a: bytes, b: bytes) -> float:
    """Mean per-channel difference (0..255) between two BGRA buffers.

    Large areas are sampled on a stride (at most MAX_SAMPLES pixels), which
    keeps one comparison to a few milliseconds.
    """
    if len(a) != len(b):
        return 255.0        # the area changed size: treat as all different
    if a == b:
        return 0.0
    pixels = len(a) // 4
    if not pixels:
        return 0.0
    stride = max(1, pixels // MAX_SAMPLES)
    total = count = 0
    for i in range(0, pixels * 4, stride * 4):
        total += abs(a[i] - b[i]) + abs(a[i + 1] - b[i + 1]) + abs(a[i + 2] - b[i + 2])
        count += 3
    return total / count


def pixel_at(buffer: bytes, width: int, x: int, y: int) -> tuple[int, int, int]:
    """(r, g, b) of pixel (x, y) in a top-down BGRA buffer."""
    i = (y * width + x) * 4
    return buffer[i + 2], buffer[i + 1], buffer[i]


# ---------------------------------------------------------------------------
# Windows layer
# ---------------------------------------------------------------------------

_gdi = threading.local()


def _api():
    if os.name != "nt":
        raise PixelError("reading screen pixels needs Windows")
    if getattr(_gdi, "api", None) is None:
        import ctypes
        from ctypes import wintypes

        class Header(ctypes.Structure):
            _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG),
                        ("biHeight", wintypes.LONG), ("biPlanes", wintypes.WORD),
                        ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                        ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                        ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD),
                        ("biClrImportant", wintypes.DWORD)]

        user32, gdi32 = ctypes.windll.user32, ctypes.windll.gdi32
        handle = ctypes.c_void_p
        user32.GetDC.restype = handle
        user32.GetDC.argtypes = [handle]
        user32.ReleaseDC.argtypes = [handle, handle]
        gdi32.CreateCompatibleDC.restype = handle
        gdi32.CreateCompatibleDC.argtypes = [handle]
        gdi32.CreateCompatibleBitmap.restype = handle
        gdi32.CreateCompatibleBitmap.argtypes = [handle, ctypes.c_int, ctypes.c_int]
        gdi32.SelectObject.restype = handle
        gdi32.SelectObject.argtypes = [handle, handle]
        gdi32.DeleteObject.argtypes = [handle]
        gdi32.DeleteDC.argtypes = [handle]
        gdi32.BitBlt.argtypes = [handle, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                 handle, ctypes.c_int, ctypes.c_int, wintypes.DWORD]
        gdi32.GetDIBits.argtypes = [handle, handle, wintypes.UINT, wintypes.UINT,
                                    ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT]
        _gdi.api = (ctypes, user32, gdi32, Header)
    return _gdi.api


def grab(left: int, top: int, width: int, height: int, layered: bool = False) -> bytes:
    """Top-down BGRA bytes of a screen area (virtual-desktop pixels), one shot."""
    with Grabber(width, height, layered) as grabber:
        return grabber.grab(left, top)


class Grabber:
    """Reads one area size over and over, keeping its DCs and bitmap.

    Creating a DC and bitmap per read costs more than the read itself, so a
    trigger that looks hundreds of times a second keeps one Grabber. A
    Grabber belongs to the thread that made it; close() it when done.
    """

    def __init__(self, width: int, height: int, layered: bool = False) -> None:
        if width <= 0 or height <= 0:
            raise PixelError(f"bad area size {width}x{height}")
        self.width, self.height = width, height
        self.flags = SRCCOPY | (CAPTUREBLT if layered else 0)
        ctypes, user32, gdi32, Header = self.api = _api()
        self.screen_dc = user32.GetDC(None)
        if not self.screen_dc:
            raise PixelError("no screen to read (locked or disconnected session?)")
        self.mem_dc = gdi32.CreateCompatibleDC(self.screen_dc)
        self.bitmap = gdi32.CreateCompatibleBitmap(self.screen_dc, width, height)
        if not self.mem_dc or not self.bitmap:
            self.close()
            raise PixelError("could not allocate a bitmap for the screen area")
        self.old = gdi32.SelectObject(self.mem_dc, self.bitmap)
        self.header = Header(biSize=ctypes.sizeof(Header), biWidth=width, biHeight=-height,
                             biPlanes=1, biBitCount=32, biCompression=0)
        self.buffer = ctypes.create_string_buffer(width * height * 4)

    def grab(self, left: int, top: int) -> bytes:
        ctypes, _user32, gdi32, _h = self.api
        if not gdi32.BitBlt(self.mem_dc, 0, 0, self.width, self.height,
                            self.screen_dc, left, top, self.flags):
            raise PixelError("BitBlt failed (screen locked?)")
        if not gdi32.GetDIBits(self.mem_dc, self.bitmap, 0, self.height, self.buffer,
                               ctypes.byref(self.header), 0):
            raise PixelError("GetDIBits failed")
        return self.buffer.raw

    def close(self) -> None:
        _c, user32, gdi32, _h = self.api
        if getattr(self, "old", None):
            gdi32.SelectObject(self.mem_dc, self.old)
            self.old = None
        if getattr(self, "bitmap", None):
            gdi32.DeleteObject(self.bitmap)
            self.bitmap = None
        if getattr(self, "mem_dc", None):
            gdi32.DeleteDC(self.mem_dc)
            self.mem_dc = None
        if self.screen_dc:
            user32.ReleaseDC(None, self.screen_dc)
            self.screen_dc = None

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        self.close()


class AreaReader:
    """One fixed screen area, read fast and repeatedly (for triggers).

    Uses DXGI Desktop Duplication when the machine allows it (a read with
    nothing new on screen costs microseconds), else a cached GDI Grabber.
    ``backend`` says which one is in use and ``note`` why GDI was chosen.
    Set MUSE_GADGET_CAPTURE=gdi to skip DXGI. Belongs to the thread that
    first reads.
    """

    def __init__(self, left: int, top: int, width: int, height: int, duplicate=None) -> None:
        if width <= 0 or height <= 0:
            raise PixelError(f"bad area size {width}x{height}")
        self.area = (left, top, width, height)
        self.backend: str | None = None
        self.note = ""
        self._duplicate = duplicate
        self._dxgi = None
        self._gdi: Grabber | None = None

    def read(self) -> bytes:
        if self.backend is None:
            self._start()
        if self._dxgi is not None:
            from musegadget.platforms.windows.dxgi import DxgiError, NoImageYet
            try:
                return self._dxgi.grab()
            except NoImageYet:
                image = self._gdi_read()    # static screen: no frame until it changes
                self._dxgi.seed(image)
                return image
            except DxgiError as exc:
                self._to_gdi(str(exc))
        return self._gdi_read()

    def _gdi_read(self) -> bytes:
        if self._gdi is None:
            self._gdi = Grabber(self.area[2], self.area[3])
        try:
            return self._gdi.grab(self.area[0], self.area[1])
        except PixelError:
            self._gdi.close()   # e.g. after a lock/unlock the DC can go stale
            self._gdi = None
            raise

    def _start(self) -> None:
        if os.environ.get("MUSE_GADGET_CAPTURE", "").lower() == "gdi":
            self._to_gdi("MUSE_GADGET_CAPTURE=gdi")
            return
        try:
            if self._duplicate is None:
                from musegadget.platforms.windows.dxgi import Duplicator as make
            else:
                make = self._duplicate
            self._dxgi = make(*self.area)
            self.backend = "dxgi"
        except Exception as exc:        # DxgiError, or any ctypes/COM surprise
            self._to_gdi(str(exc) or type(exc).__name__)

    def _to_gdi(self, why: str) -> None:
        if self._dxgi is not None:
            try:
                self._dxgi.close()
            except Exception:
                pass
            self._dxgi = None
        self.backend, self.note = "gdi", why

    def close(self) -> None:
        if self._dxgi is not None:
            self._dxgi.close()
            self._dxgi = None
        if self._gdi is not None:
            self._gdi.close()
            self._gdi = None


def color(x: int, y: int) -> tuple[int, int, int]:
    """(r, g, b) of one screen pixel."""
    return pixel_at(grab(x, y, 1, 1), 1, 0, 0)
