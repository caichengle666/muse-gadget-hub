# Copyright (c) Meta Platforms, Inc. and affiliates.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""``screen.capture``: screenshot as base64 JPEG.

Capture uses ``mss`` when installed, else a ctypes GDI ``BitBlt``
fallback; Pillow resizes and JPEG-encodes either way. Both are lazy
imports, so the daemon starts without them and only this command
reports the missing dependency.

The result must fit one 256 KiB device control message, so the JPEG
is capped (default ~180 KB raw, ~240 KB base64) by stepping quality
and then width down. The reply carries the image size, the captured
screen rect (``origin``/``screen_width``/``screen_height`` in virtual
desktop pixels) and ``scale`` (image px per screen px), so a point
read off the image maps back with ``input.mouse``'s ``scale`` +
``origin_x``/``origin_y`` parameters.
"""

from __future__ import annotations

import base64
import io
import logging
import os

log = logging.getLogger(__name__)

DEFAULT_MAX_WIDTH = 1280
MAX_MAX_WIDTH = 3840
DEFAULT_QUALITY = 70
# 256 KiB control-message budget minus JSON envelope; base64 inflates 4/3.
DEFAULT_MAX_BYTES = 180_000
HARD_MAX_BYTES = 190_000


class ScreenError(Exception):
    """screen.capture could not be carried out."""


# ---------------------------------------------------------------------------
# Pure helpers (unit-tested off Windows)
# ---------------------------------------------------------------------------

def fit_dimensions(width: int, height: int, max_width: int) -> tuple[int, int, float]:
    """(new_width, new_height, scale) shrinking to max_width, never growing."""
    if width <= 0 or height <= 0:
        raise ScreenError(f"bad capture size {width}x{height}")
    max_width = max(64, min(int(max_width or DEFAULT_MAX_WIDTH), MAX_MAX_WIDTH))
    if width <= max_width:
        return width, height, 1.0
    scale = max_width / width
    return max_width, max(1, round(height * scale)), scale


def clamp_params(params: dict) -> tuple[int, int, int, int]:
    """(monitor, max_width, quality, max_bytes) from user params, clamped."""
    monitor = int(params.get("monitor") or 0)
    if monitor < 0:
        raise ScreenError("monitor must be >= 0 (0 = whole virtual desktop)")
    max_width = max(64, min(int(params.get("max_width") or DEFAULT_MAX_WIDTH),
                            MAX_MAX_WIDTH))
    quality = max(10, min(int(params.get("quality") or DEFAULT_QUALITY), 95))
    max_bytes = max(10_000, min(int(params.get("max_bytes") or DEFAULT_MAX_BYTES),
                                HARD_MAX_BYTES))
    return monitor, max_width, quality, max_bytes


def encode_jpeg_capped(image, max_width: int, quality: int,
                       max_bytes: int) -> tuple[bytes, int, int, float, int]:
    """Resize + JPEG-encode a Pillow image under max_bytes.

    Returns (jpeg, width, height, scale_vs_original, quality_used).
    Steps quality down first, then width, until it fits.
    """
    orig_w, orig_h = image.size
    width, height, _ = fit_dimensions(orig_w, orig_h, max_width)
    current = image if (width, height) == (orig_w, orig_h) else \
        image.resize((width, height))
    q = quality
    while True:
        buf = io.BytesIO()
        current.convert("RGB").save(buf, "JPEG", quality=q)
        data = buf.getvalue()
        if len(data) <= max_bytes:
            return data, current.size[0], current.size[1], \
                current.size[0] / orig_w, q
        if q > 25:
            q = max(25, q - 15)
        elif current.size[0] > 320:
            new_w = int(current.size[0] * 0.75)
            new_h = max(1, round(current.size[1] * new_w / current.size[0]))
            current = current.resize((new_w, new_h))
            q = quality
        else:
            # Smallest we go; return it even if over (caller reports size).
            return data, current.size[0], current.size[1], \
                current.size[0] / orig_w, q


# ---------------------------------------------------------------------------
# Capture backends (Windows)
# ---------------------------------------------------------------------------

def _load_pillow():
    try:
        from PIL import Image
    except ImportError:
        raise ScreenError("Pillow is not installed; run: "
                          "python -m pip install mss Pillow")
    return Image


def _dpi_aware() -> None:
    """Per-monitor DPI awareness so capture/coords are physical pixels."""
    try:
        import ctypes
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        pass


def _capture_mss(monitor: int):
    """(Pillow image, rect dict) via mss, or None if mss is missing."""
    try:
        import mss
    except ImportError:
        return None
    Image = _load_pillow()
    with mss.mss() as sct:
        monitors = sct.monitors  # [0] = whole virtual desktop
        if monitor >= len(monitors):
            raise ScreenError(
                f"monitor {monitor} not present; {len(monitors) - 1} "
                f"monitor(s) plus 0 = all")
        rect = monitors[monitor]
        shot = sct.grab(rect)
    image = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
    return image, {"left": rect["left"], "top": rect["top"],
                   "width": rect["width"], "height": rect["height"]}


def _virtual_screen_rect() -> dict:
    import ctypes
    user32 = ctypes.windll.user32
    # SM_XVIRTUALSCREEN/Y/CXVIRTUALSCREEN/CYVIRTUALSCREEN = 76..79
    return {"left": user32.GetSystemMetrics(76),
            "top": user32.GetSystemMetrics(77),
            "width": user32.GetSystemMetrics(78),
            "height": user32.GetSystemMetrics(79)}


def _capture_gdi(monitor: int):
    """(Pillow image, rect) via GDI BitBlt of the virtual desktop.

    Per-monitor selection needs mss; the fallback captures everything.
    """
    if monitor:
        raise ScreenError("monitor selection needs mss; run: "
                          "python -m pip install mss Pillow "
                          "(or use monitor=0 for the whole desktop)")
    Image = _load_pillow()
    import ctypes
    from ctypes import wintypes
    user32, gdi32 = ctypes.windll.user32, ctypes.windll.gdi32
    rect = _virtual_screen_rect()
    width, height = rect["width"], rect["height"]
    if width <= 0 or height <= 0:
        raise ScreenError("no display found (locked/headless session?)")
    screen_dc = user32.GetDC(0)
    mem_dc = gdi32.CreateCompatibleDC(screen_dc)
    bitmap = gdi32.CreateCompatibleBitmap(screen_dc, width, height)
    old = gdi32.SelectObject(mem_dc, bitmap)
    try:
        # SRCCOPY | CAPTUREBLT
        if not gdi32.BitBlt(mem_dc, 0, 0, width, height,
                            screen_dc, rect["left"], rect["top"],
                            0x00CC0020 | 0x40000000):
            raise ScreenError("BitBlt failed (screen locked?)")

        class _BitmapInfoHeader(ctypes.Structure):
            _fields_ = [("biSize", wintypes.DWORD),
                        ("biWidth", wintypes.LONG),
                        ("biHeight", wintypes.LONG),
                        ("biPlanes", wintypes.WORD),
                        ("biBitCount", wintypes.WORD),
                        ("biCompression", wintypes.DWORD),
                        ("biSizeImage", wintypes.DWORD),
                        ("biXPelsPerMeter", wintypes.LONG),
                        ("biYPelsPerMeter", wintypes.LONG),
                        ("biClrUsed", wintypes.DWORD),
                        ("biClrImportant", wintypes.DWORD)]

        header = _BitmapInfoHeader(
            biSize=ctypes.sizeof(_BitmapInfoHeader), biWidth=width,
            biHeight=-height, biPlanes=1, biBitCount=32, biCompression=0)
        buffer = ctypes.create_string_buffer(width * height * 4)
        if not gdi32.GetDIBits(mem_dc, bitmap, 0, height, buffer,
                               ctypes.byref(header), 0):
            raise ScreenError("GetDIBits failed")
        image = Image.frombuffer("RGB", (width, height), buffer.raw,
                                 "raw", "BGRX", 0, 1)
        return image.copy(), rect
    finally:
        gdi32.SelectObject(mem_dc, old)
        gdi32.DeleteObject(bitmap)
        gdi32.DeleteDC(mem_dc)
        user32.ReleaseDC(0, screen_dc)


def capture(params: dict) -> dict:
    if os.name != "nt":
        raise ScreenError("screen.capture needs Windows; this daemon is "
                          "not running on Windows")
    monitor, max_width, quality, max_bytes = clamp_params(params)
    _dpi_aware()
    got = _capture_mss(monitor)
    backend = "mss"
    if got is None:
        got = _capture_gdi(monitor)
        backend = "gdi"
    image, rect = got
    jpeg, width, height, scale, quality_used = encode_jpeg_capped(
        image, max_width, quality, max_bytes)
    log.info("screen.capture %s %dx%d -> %dx%d jpeg %d bytes q%d",
             backend, rect["width"], rect["height"], width, height,
             len(jpeg), quality_used)
    return {
        "format": "jpeg",
        "data_b64": base64.b64encode(jpeg).decode("ascii"),
        "bytes": len(jpeg),
        "width": width,
        "height": height,
        "scale": round(scale, 6),
        "quality": quality_used,
        "backend": backend,
        "monitor": monitor,
        "origin": {"x": rect["left"], "y": rect["top"]},
        "screen_width": rect["width"],
        "screen_height": rect["height"],
    }


OPERATIONS = {"screen.capture": capture}
