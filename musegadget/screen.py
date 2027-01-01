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
screen rect (``origin``/``source_width``/``source_height`` in virtual
desktop pixels) and ``scale`` (image px per screen px), so a point
read off the image maps back with ``input.mouse``'s ``scale`` +
``origin_x``/``origin_y`` parameters. Unless ``grid="off"`` (or the picture
is saved to a file), dots labelled with their own screen x,y are drawn on it
(``grid.py``), so a label is clicked as it reads; ``grid="lines"`` draws the
older A1 cell grid.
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


def clip_rect(rect: dict, bounds: dict) -> dict:
    """The part of rect (left/top/width/height) inside bounds; ScreenError if none."""
    left = max(int(rect["left"]), bounds["left"])
    top = max(int(rect["top"]), bounds["top"])
    right = min(int(rect["left"]) + int(rect["width"]), bounds["left"] + bounds["width"])
    bottom = min(int(rect["top"]) + int(rect["height"]), bounds["top"] + bounds["height"])
    if right <= left or bottom <= top:
        raise ScreenError("that area is off screen")
    return {"left": left, "top": top, "width": right - left, "height": bottom - top}


def requested_rect(params: dict, find_window=None) -> dict | None:
    """The window's or x/y/width/height area a capture asks for, else None."""
    keys = ("x", "y", "width", "height")
    given = [k for k in keys if params.get(k) is not None]
    title = params.get("window")
    if given and title:
        raise ScreenError("give window or x/y/width/height, not both")
    if given:
        if len(given) != 4:
            raise ScreenError("an area needs all of x, y, width, height")
        try:
            x, y, width, height = (int(params[k]) for k in keys)
        except (TypeError, ValueError):
            raise ScreenError("x, y, width, height must be integers") from None
        if width <= 0 or height <= 0:
            raise ScreenError("width and height must be positive")
        return {"left": x, "top": y, "width": width, "height": height}
    if title:
        window = find_window({"title": title})
        if window["state"] == "minimized":
            raise ScreenError("window is minimized; ui.window restore it first")
        box = window["rect"]
        return {"left": box["left"], "top": box["top"],
                "width": box["right"] - box["left"], "height": box["bottom"] - box["top"]}
    return None


def grid_options(params: dict) -> dict:
    """The validated grid settings ({"mode": points/lines/off, ...}); ScreenError if bad.

    Points by default; off with grid="off"/false, or when the picture is saved to a
    file and grid is not given."""
    from musegadget import grid
    try:
        return grid.options(params, saving=bool(params.get("save_path")))
    except grid.GridError as exc:
        raise ScreenError(str(exc)) from None


def wants_grid(params: dict) -> bool:
    """Any overlay at all (points or lines)."""
    return grid_options(params)["mode"] != "off"


def shrink(image, max_width: int):
    """(image no wider than max_width, scale)."""
    width, height, scale = fit_dimensions(image.size[0], image.size[1], max_width)
    return (image if scale == 1.0 else image.resize((width, height))), scale


def add_grid(image, rect: dict, max_width: int, ui_scale: float, options: dict | None = None):
    """(shrunk image with the grid drawn, scale, grid plan) for a capture of rect.

    ``options`` is grid_options(params); None means the default (points)."""
    from musegadget import grid
    options = options or grid.options({})
    image, scale = shrink(image, max_width)
    if options["mode"] == "lines":
        plan = grid.plan(rect["width"], rect["height"], scale, ui_scale)
        grid.draw(image, plan["cell"] * scale, plan["cols"], plan["rows"])
        return image, scale, plan
    try:
        plan = grid.plan_points(rect["width"], rect["height"], rect["left"], rect["top"],
                                image.size[0], image.size[1], options)
    except grid.GridError as exc:
        raise ScreenError(str(exc)) from None
    grid.draw_points(image, plan)
    return image, scale, plan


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


def set_dpi_aware() -> None:
    """Per-monitor DPI awareness so capture/coords are physical pixels.

    Called once at daemon start (windaemon.py), before any ui.*, capture or
    input call, so every command sees the same physical-pixel coordinates.
    """
    try:
        import ctypes
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        pass


def ui_scale(rect: dict) -> float:
    """Windows display scaling (1.0 = 100 %) of the monitor under rect's centre."""
    try:
        import ctypes
        from ctypes import wintypes
        point = wintypes.POINT(int(rect["left"] + rect["width"] // 2),
                               int(rect["top"] + rect["height"] // 2))
        monitor = ctypes.windll.user32.MonitorFromPoint(point, 2)   # MONITOR_DEFAULTTONEAREST
        dpi_x, dpi_y = wintypes.UINT(), wintypes.UINT()
        if ctypes.windll.shcore.GetDpiForMonitor(monitor, 0, ctypes.byref(dpi_x),
                                                 ctypes.byref(dpi_y)) == 0 and dpi_x.value:
            return dpi_x.value / 96
    except Exception:
        pass
    return 1.0


def _capture_mss(monitor: int, area: dict | None = None):
    """(Pillow image, rect dict) via mss, or None if mss is missing."""
    try:
        import mss
    except ImportError:
        return None
    Image = _load_pillow()
    with mss.mss() as sct:
        monitors = sct.monitors  # [0] = whole virtual desktop
        if area is not None:
            monitor = 0
        if monitor >= len(monitors):
            raise ScreenError(
                f"monitor {monitor} not present; {len(monitors) - 1} "
                f"monitor(s) plus 0 = all")
        rect = area or monitors[monitor]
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


def _capture_gdi(monitor: int, area: dict | None = None):
    """(Pillow image, rect) via GDI BitBlt of the virtual desktop or an area.

    Per-monitor selection needs mss; the fallback captures everything.
    """
    if monitor and area is None:
        raise ScreenError("monitor selection needs mss; run: "
                          "python -m pip install mss Pillow "
                          "(or use monitor=0 for the whole desktop)")
    Image = _load_pillow()
    from musegadget import pixels
    rect = area or _virtual_screen_rect()
    try:
        data = pixels.grab(rect["left"], rect["top"], rect["width"], rect["height"],
                           layered=True)
    except pixels.PixelError as exc:
        raise ScreenError(str(exc)) from None
    image = Image.frombuffer("RGB", (rect["width"], rect["height"]), data,
                             "raw", "BGRX", 0, 1)
    return image.copy(), rect


def grab_image(params: dict):
    """(Pillow image, screen rect, backend, monitor) for the area params name."""
    if os.name != "nt":
        raise ScreenError("screen commands need Windows; this daemon is "
                          "not running on Windows")
    monitor = clamp_params(params)[0]
    if params.get("background"):
        return _grab_background(params)
    area = requested_rect(params, _find_window)
    if area is not None:
        area = clip_rect(area, _virtual_screen_rect())
    from musegadget import indicator
    with indicator.capture_guard():     # the overlay never in the shot (hidden if it must be)
        got = _capture_mss(monitor, area)
        backend = "mss"
        if got is None:
            got = _capture_gdi(monitor, area)
            backend = "gdi"
    image, rect = got
    return image, rect, backend, (None if area else monitor)


def _grab_background(params: dict):
    """A window drawn into a bitmap (it may be covered), cut to x/y/width/height."""
    from musegadget.platforms.windows import background
    if not params.get("window"):
        raise ScreenError("background needs window")
    area = None
    if any(params.get(k) is not None for k in ("x", "y", "width", "height")):
        area = requested_rect({k: params.get(k) for k in ("x", "y", "width", "height")})
    try:
        image, rect, note = background.capture_window(params, area)
    except background.BackgroundError as exc:
        raise ScreenError(str(exc)) from None
    if note:
        log.info("background capture: %s", note)
    return image, rect, "printwindow" + (" (black)" if note else ""), None


# Shared by every platform's screen.capture (Windows, Linux desktop, Android).
KEEP_IMAGES = 8             # captures held in memory; the oldest goes first
IMAGE_TTL_S = 600           # and none outlives this
SAVED_DOC = ("By default the JPEG stays in the daemon's memory (never written to disk) and "
             "only image_id, bytes, size and grid come back; screen.capture image_id=... "
             "returns that picture as data_b64 and frees it (keep=true holds it). The newest "
             f"{KEEP_IMAGES} are held for {IMAGE_TTL_S // 60} minutes at most, and a restart "
             "drops them. inline=true returns the picture at once; save_path writes a file. ")
INLINE_SPEC = {"type": "boolean", "description": (
    "true: return the picture as data_b64 now. Default false: hold it in memory and return image_id.")}
IMAGE_ID_SPEC = {"type": "string", "description": (
    "Return this held capture as data_b64 (with its size, scale and origin) instead of "
    "taking a new one; it is freed afterwards unless keep=true.")}
KEEP_SPEC = {"type": "boolean", "description": "With image_id: keep holding the picture after returning it."}


class ImageStore:
    """Recent captures in memory: temporary data, never a file to remember to delete."""

    def __init__(self, keep: int = KEEP_IMAGES, ttl: float = IMAGE_TTL_S, clock=None) -> None:
        import collections
        import threading
        import time
        self.keep, self.ttl, self._clock = keep, ttl, clock or time.monotonic
        self._items: "collections.OrderedDict[str, tuple]" = collections.OrderedDict()
        self._lock = threading.Lock()
        self._next = 0

    def _expire(self) -> None:
        now = self._clock()
        for key in [k for k, (_j, _m, t) in self._items.items() if now - t > self.ttl]:
            del self._items[key]

    def put(self, jpeg: bytes, meta: dict) -> str:
        with self._lock:
            self._expire()
            self._next += 1
            key = f"cap-{self._next}"
            self._items[key] = (jpeg, dict(meta), self._clock())
            while len(self._items) > self.keep:
                self._items.popitem(last=False)
            return key

    def take(self, key: str, keep: bool = False) -> tuple[bytes, dict]:
        with self._lock:
            self._expire()
            item = self._items.get(str(key))
            if item is None:
                held = ", ".join(self._items) or "none"
                raise ScreenError(f"no held capture {key!r} (freed after use, after "
                                  f"{self.ttl // 60:.0f} minutes, beyond the newest {self.keep}, "
                                  f"or by a restart); held now: {held}")
            if not keep:
                del self._items[str(key)]
            return item[0], item[1]

    def ids(self) -> list[str]:
        with self._lock:
            self._expire()
            return list(self._items)


IMAGES = ImageStore()


def auto_holds(params: dict) -> bool:
    return params.get("inline") is not True and not params.get("save_path")


def with_grid_default(params: dict) -> dict:
    """A held capture keeps its grid unless turned off (save_path alone turns it off)."""
    return {**params, "grid": params.get("grid", True)} if auto_holds(params) else params


_META = ("format", "width", "height", "scale", "origin", "source_width", "source_height",
         "monitor", "grid", "marks")


def deliver(result: dict, jpeg: bytes, params: dict) -> dict:
    """Put the JPEG in the result: held in memory (default), written to save_path, or data_b64."""
    if params.get("save_path"):
        result["saved"] = save_jpeg(params["save_path"], jpeg)
        result["bytes"] = len(jpeg)
    elif auto_holds(params):
        result["image_id"] = IMAGES.put(jpeg, {k: result[k] for k in _META if k in result})
        result["bytes"] = len(jpeg)
        result["held_s"] = IMAGE_TTL_S
    else:
        result["data_b64"] = base64.b64encode(jpeg).decode("ascii")
    return result


def recall(params: dict) -> dict:
    """screen.capture image_id=...: the held picture as data_b64, then freed unless keep."""
    jpeg, meta = IMAGES.take(params["image_id"], keep=bool(params.get("keep")))
    out = {"image_id": str(params["image_id"]), **meta, "bytes": len(jpeg),
           "data_b64": base64.b64encode(jpeg).decode("ascii")}
    if params.get("keep"):
        out["kept"] = True
    return out


def capture(params: dict) -> dict:
    if params.get("image_id"):
        return recall(params)
    params = with_grid_default(params)
    _monitor, max_width, quality, max_bytes = clamp_params(params)
    grid_opts = grid_options(params)
    image, rect, backend, monitor = grab_image(params)
    legend, marks_note = None, ""
    if params.get("marks"):
        from musegadget import marks
        legend, marks_note = marks.mark(image, rect, params)
    plan, pre = None, 1.0
    if grid_opts["mode"] != "off":
        image, pre, plan = add_grid(image, rect, max_width, ui_scale(rect), grid_opts)
    jpeg, width, height, scale, quality_used = encode_jpeg_capped(
        image, max_width, quality, max_bytes)
    scale *= pre
    log.info("screen.capture %s %dx%d -> %dx%d jpeg %d bytes q%d",
             backend, rect["width"], rect["height"], width, height,
             len(jpeg), quality_used)
    result = {
        "format": "jpeg",
        "bytes": len(jpeg),
        "width": width,
        "height": height,
        "scale": round(scale, 6),
        "quality": quality_used,
        "backend": backend,
        "monitor": monitor,
        "origin": {"x": rect["left"], "y": rect["top"]},
        "source_width": rect["width"],
        "source_height": rect["height"],
    }
    if backend == "printwindow (black)":
        result["note"] = ("the window drew itself black: it is GPU-drawn and does not support "
                          "background capture; bring it to the front and capture the screen")
    if legend is not None:
        result["marks"] = legend
    if plan is not None:
        from musegadget import grid
        result["grid"] = grid.describe(plan, scale)
    if marks_note:
        result["note"] = "; ".join(filter(None, [result.get("note"), marks_note]))
    return deliver(result, jpeg, params)


SAVE_EXAMPLES = {"windows": "C:\\shots\\a.jpg", "macos": "/Users/{user}/Desktop/a.jpg",
                 "linux": "/home/{user}/a.jpg", "android": "/sdcard/Pictures/a.jpg"}


def save_path_example(platform: str | None = None) -> str:
    """An absolute path that fits this platform, with this user's name where it goes."""
    from musegadget import host
    platform = platform or host.name()
    user = os.path.basename(os.path.expanduser("~")) or "name"
    if platform == "linux" and user == "root":
        return "/root/a.jpg"
    return SAVE_EXAMPLES.get(platform, SAVE_EXAMPLES["linux"]).format(user=user)


def save_path_error(platform: str | None = None) -> str:
    """Why a relative save_path is refused, the same words on every platform (the iOS
    app's Media.swift says the same with its own example)."""
    return (f"save_path must be an absolute path such as {save_path_example(platform)}: a relative "
            "path has no fixed base here (the daemon's working folder is not defined)")


def save_jpeg(path, jpeg: bytes) -> str:
    """Write the JPEG on this device instead of returning it; the full path."""
    if not isinstance(path, str) or not os.path.isabs(path):
        raise ScreenError(save_path_error())
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "wb") as f:
        f.write(jpeg)
    return os.path.abspath(path)


def _find_window(params: dict) -> dict:
    from musegadget.platforms.windows import winmgr
    try:
        return winmgr.find_window(params)
    except winmgr.WindowError as exc:
        raise ScreenError(str(exc)) from None


OPERATIONS = {"screen.capture": capture}
