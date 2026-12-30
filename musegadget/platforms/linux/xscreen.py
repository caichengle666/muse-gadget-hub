"""screen.capture on a Linux X11 desktop: mss (XShm, fast) when it can
open the display, else a plain X GetImage. Same result shape as on
Windows, so scale + origin feed input.mouse unchanged.

On Wayland the picture comes from the desktop's own screenshot route
(wayland/capture.py) and is cropped here the same way."""

from __future__ import annotations

import logging
import os

from musegadget import grid, screen
from musegadget.platforms.linux import xsession, xwindows
from musegadget.platforms.linux.xsession import XError

log = logging.getLogger(__name__)

SPECS = {
    "screen.capture": {
        "description": (
            "Screenshot of the desktop, a monitor, a window or an area. " + screen.SAVED_DOC +
            "Returns width/height, scale "
            "(image px per screen px), origin and source_width/source_height; pass "
            "scale+origin to input.mouse to click image coordinates."
        ),
        "required": {},
        "optional": {
            "monitor": {"type": "integer", "description": "0 = whole desktop (default), 1..n = one monitor."},
            "window": {"type": "string", "description": "Only this window's area (title substring or id); it should be in front."},
            "x": {"type": "integer", "description": "Area: left edge, desktop pixels (with y, width, height)."},
            "y": {"type": "integer", "description": "Area: top edge."},
            "width": {"type": "integer", "description": "Area: width."},
            "height": {"type": "integer", "description": "Area: height."},
            "max_width": {"type": "integer", "description": "Max image width. Default 1280."},
            "quality": {"type": "integer", "description": "JPEG quality 10-95. Default 70."},
            **grid.SPECS,
            "save_path": {"type": "string", "description": "Save the JPEG on the computer at this absolute path and return the path instead of the image."},
            "inline": screen.INLINE_SPEC,
            "image_id": screen.IMAGE_ID_SPEC,
            "keep": screen.KEEP_SPEC,
            "marks": {"type": "boolean", "description": "Box and number the controls you can act on (foreground window, or window) by their ref; marks lists ref, name, control_type."},
        },
    },
}


def _monitors(d) -> list[dict]:
    """Monitor rects from RandR, in its order; empty when it is missing."""
    try:
        reply = d.screen().root.xrandr_get_monitors(is_active=True)
    except Exception:
        return []
    return [{"left": m.x, "top": m.y, "width": m.width_in_pixels, "height": m.height_in_pixels}
            for m in reply.monitors]


def _whole(d) -> dict:
    s = d.screen()
    return {"left": 0, "top": 0, "width": s.width_in_pixels, "height": s.height_in_pixels}


def _grab_xlib(d, rect: dict):
    from PIL import Image
    from Xlib import X
    raw = d.screen().root.get_image(rect["left"], rect["top"], rect["width"], rect["height"],
                                    X.ZPixmap, 0xFFFFFFFF)
    depth = d.screen().root_depth
    if depth not in (24, 32):
        raise XError(f"unsupported screen depth {depth}")
    return Image.frombytes("RGB", (rect["width"], rect["height"]), raw.data, "raw", "BGRX")


def _grab_mss(rect: dict):
    try:
        import mss
        from PIL import Image
    except ImportError:
        return None
    try:
        with mss.mss(display=os.environ.get("DISPLAY")) as sct:
            shot = sct.grab({"left": rect["left"], "top": rect["top"],
                             "width": rect["width"], "height": rect["height"]})
    except Exception as exc:      # no libX11, no XShm over this connection...
        log.debug("mss capture failed (%s); using GetImage", exc)
        return None
    return Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")


def ui_scale(d) -> float:
    """Desktop scaling from Xft.dpi (96 = 1.0), else GDK_SCALE, else 1.0."""
    try:
        from Xlib import Xatom
        prop = d.screen().root.get_full_property(d.intern_atom("RESOURCE_MANAGER"), Xatom.STRING)
        text = prop.value.decode("utf-8", "replace") if prop and isinstance(prop.value, bytes) else ""
        for line in text.splitlines():
            key, _, value = line.partition(":")
            if key.strip() == "Xft.dpi" and float(value) > 0:
                return float(value) / 96
    except Exception:
        pass
    try:
        return max(1.0, float(os.environ.get("GDK_SCALE") or 1))
    except ValueError:
        return 1.0


def target(d, params: dict) -> tuple[dict, int]:
    """(screen rect to grab, monitor number) for what params ask."""
    monitor, *_ = screen.clamp_params(params)
    whole = _whole(d)
    bounds = whole
    if monitor:
        monitors = _monitors(d)
        if not 1 <= monitor <= max(len(monitors), 1):
            raise XError(f"monitor {monitor} does not exist ({len(monitors) or 1} found)")
        bounds = monitors[monitor - 1] if monitors else whole
    rect = None
    if params.get("window") not in (None, ""):
        item = xwindows.pick(xwindows._list(d), {"title": str(params["window"])})
        if item["rect"] is None:
            raise XError(f"window {item['title']!r} is minimized")
        rect = item["rect"]
    elif any(params.get(k) is not None for k in ("x", "y", "width", "height")):
        try:
            rect = {"left": int(params.get("x") or 0), "top": int(params.get("y") or 0),
                    "width": int(params["width"]), "height": int(params["height"])}
        except (KeyError, TypeError, ValueError):
            raise XError("an area needs x, y, width and height") from None
    if rect is None:
        return bounds, monitor
    try:
        return screen.clip_rect(rect, bounds), monitor
    except screen.ScreenError as exc:
        raise XError(str(exc)) from None


def _wayland():
    from musegadget.platforms.linux import wayland
    return wayland if wayland.active() else None


def wayland_target(wl, params: dict, whole: dict) -> tuple[dict, int]:
    """target() for a Wayland desktop: monitors and windows from the compositor."""
    monitor, *_ = screen.clamp_params(params)
    bounds = whole
    if monitor:
        monitors = wl.monitor_rects()
        if not 1 <= monitor <= max(len(monitors), 1):
            raise XError(f"monitor {monitor} does not exist ({len(monitors) or 1} found)")
        if monitors:
            m = monitors[monitor - 1]
            bounds = {k: m[k] for k in ("left", "top", "width", "height")}
    rect = None
    if params.get("window") not in (None, ""):
        item = xwindows.pick(wl.windows(), {"title": str(params["window"])})
        if item["rect"] is None:
            raise XError(f"window {item['title']!r} is minimized or on another workspace")
        rect = item["rect"]
    elif any(params.get(k) is not None for k in ("x", "y", "width", "height")):
        try:
            rect = {"left": int(params.get("x") or 0), "top": int(params.get("y") or 0),
                    "width": int(params["width"]), "height": int(params["height"])}
        except (KeyError, TypeError, ValueError):
            raise XError("an area needs x, y, width and height") from None
    if rect is None:
        return bounds, monitor
    try:
        return screen.clip_rect(rect, bounds), monitor
    except screen.ScreenError as exc:
        raise XError(str(exc)) from None


def _wayland_grab(wl, params: dict):
    """(picture of the area params name, its rect, monitor, route) on Wayland."""
    from musegadget.platforms.linux.wayland import capture as wcapture
    image, whole, route = wl.grab_desktop()
    rect, monitor = wayland_target(wl, params, whole)
    return wcapture.crop(image, whole, rect), rect, monitor, route


def grab_image(params: dict):
    """(Pillow image, screen rect) for the area params name, bare pixels (no grid)."""
    wl = _wayland()
    if wl is not None:
        image, rect, _monitor, _route = _wayland_grab(wl, params)
        return image, rect

    def grab(d):
        rect, _monitor = target(d, params)
        image = _grab_mss(rect)
        return (image if image is not None else _grab_xlib(d, rect)), rect
    from musegadget import indicator
    with indicator.capture_guard():     # X cannot exclude the overlay: hidden around the shot
        return xsession.run(grab)


def capture(params: dict) -> dict:
    if params.get("image_id"):
        try:
            return screen.recall(params)
        except screen.ScreenError as exc:
            raise XError(str(exc)) from None
    params = screen.with_grid_default(params)
    try:
        _monitor, max_width, quality, max_bytes = screen.clamp_params(params)
        grid_opts = screen.grid_options(params)
    except screen.ScreenError as exc:
        raise XError(str(exc)) from None

    def grab(d):
        rect, monitor = target(d, params)
        image = _grab_mss(rect)
        backend = "mss"
        if image is None:
            image, backend = _grab_xlib(d, rect), "xgetimage"
        return image, rect, monitor, backend, ui_scale(d)

    wl = _wayland()
    if wl is not None:
        image, rect, monitor, backend = _wayland_grab(wl, params)
        ui = 1.0                    # logical pixels: the desktop's scaling is already applied
    else:
        from musegadget import indicator
        with indicator.capture_guard():     # X cannot exclude the overlay: hidden around the shot
            image, rect, monitor, backend, ui = xsession.run(grab)
    legend, marks_note = None, ""
    if params.get("marks"):
        from musegadget import marks
        from musegadget.platforms.linux import xatspi
        legend, marks_note = marks.mark(image, rect, params, source=xatspi.mark_source)
    plan, pre = None, 1.0
    if grid_opts["mode"] != "off":
        try:
            image, pre, plan = screen.add_grid(image, rect, max_width, ui, grid_opts)
        except screen.ScreenError as exc:
            raise XError(str(exc)) from None
    jpeg, width, height, scale, quality_used = screen.encode_jpeg_capped(
        image, max_width, quality, max_bytes)
    scale *= pre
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
    if legend is not None:
        result["marks"] = legend
    if plan is not None:
        result["grid"] = grid.describe(plan, scale)
    if marks_note:
        result["note"] = marks_note
    try:
        return screen.deliver(result, jpeg, params)
    except (screen.ScreenError, OSError) as exc:
        raise XError(str(exc)) from None


OPERATIONS = {"screen.capture": capture}
