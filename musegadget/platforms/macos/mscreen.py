"""screen.capture on macOS: mss (CoreGraphics) grabs the area in global points;
a Retina picture (2x pixels) is scaled to points first, so scale + origin from the
result feed input.mouse unchanged, as on Windows and Linux.

Without the Screen Recording permission macOS returns only the wallpaper and the
menu bar; the result then says how to allow it."""

from __future__ import annotations

from musegadget import grid, screen
from musegadget.platforms.macos import macsession, mwindows
from musegadget.platforms.macos.macsession import MacError

SPECS = {
    "screen.capture": {
        "description": (
            "Screenshot of the Mac desktop, a display, a window or an area. " + screen.SAVED_DOC +
            "Coordinates are points (a Retina screen's pixels halved). Returns width/height, "
            "scale (image px per point), origin and source_width/source_height; pass "
            "scale+origin to input.mouse to click image coordinates."
        ),
        "required": {},
        "optional": {
            "monitor": {"type": "integer", "description": "0 = whole desktop (default), 1..n = one display (1 = main)."},
            "window": {"type": "string", "description": "Only this window's area (title substring, program or id); it should be in front."},
            "x": {"type": "integer", "description": "Area: left edge, points (with y, width, height)."},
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
        },
    },
}


def target(params: dict, displays=None, find_window=None) -> tuple[dict, int]:
    """(rect in points to grab, monitor number) for what params ask."""
    monitor, *_ = screen.clamp_params(params)
    monitors = displays if displays is not None else macsession.displays()
    bounds = macsession.union(monitors)
    if monitor:
        if not 1 <= monitor <= len(monitors):
            raise MacError(f"monitor {monitor} does not exist ({len(monitors)} found)")
        bounds = {k: monitors[monitor - 1][k] for k in ("left", "top", "width", "height")}
    rect = None
    if params.get("window") not in (None, ""):
        item = (find_window or mwindows.find_window)({"title": str(params["window"])})
        rect = item["rect"]
    elif any(params.get(k) is not None for k in ("x", "y", "width", "height")):
        try:
            rect = {"left": int(params.get("x") or 0), "top": int(params.get("y") or 0),
                    "width": int(params["width"]), "height": int(params["height"])}
        except (KeyError, TypeError, ValueError):
            raise MacError("an area needs x, y, width and height") from None
    if rect is None:
        return bounds, monitor
    try:
        return screen.clip_rect(rect, bounds), monitor
    except screen.ScreenError as exc:
        raise MacError(str(exc)) from None


def to_points(image, rect: dict):
    """A Retina grab (more pixels than points) scaled down to one pixel per point."""
    size = (int(rect["width"]), int(rect["height"]))
    if image.size == size or size[0] < 1 or size[1] < 1:
        return image
    from PIL import Image
    return image.resize(size, Image.LANCZOS)


@macsession.pooled
def _grab(rect: dict):
    try:
        import mss
        from PIL import Image
    except ModuleNotFoundError as exc:
        raise MacError(f"screen.capture needs mss and Pillow, and {exc.name} is not installed: "
                       "pip install mss Pillow") from None
    except ImportError as exc:      # present but a library inside failed to load (a broken build)
        raise MacError(f"mss/Pillow are there but did not load ({exc}); reinstall the app or "
                       "the packages. This is not a permission problem: Screen Recording off "
                       "gives a capture with a warning instead") from None
    from musegadget import indicator
    area = {k: int(rect[k]) for k in ("left", "top", "width", "height")}
    try:
        # the overlay never in the shot: a no-op up to macOS 14 (NSWindowSharingNone),
        # hidden for the moment of the grab from macOS 15 (mindicator.capture_guard)
        with indicator.capture_guard(), mss.mss() as grabber:
            shot = grabber.grab(area)
    except Exception as exc:
        raise MacError(f"screen capture failed: {exc}") from None
    image = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
    return to_points(image, rect)


def grab_image(params: dict):
    """(Pillow image, rect) for the area params name, bare pixels (no grid)."""
    rect, _monitor = target(params)
    return _grab(rect), rect


def capture(params: dict, grab=None) -> dict:
    if params.get("image_id"):
        try:
            return screen.recall(params)
        except screen.ScreenError as exc:
            raise MacError(str(exc)) from None
    params = screen.with_grid_default(params)
    try:
        _monitor, max_width, quality, max_bytes = screen.clamp_params(params)
        grid_opts = screen.grid_options(params)
    except screen.ScreenError as exc:
        raise MacError(str(exc)) from None
    rect, monitor = target(params)
    allowed = macsession.screen_recording()
    if allowed is False:
        macsession.prompt_screen_recording()
    image = (grab or _grab)(rect)
    plan, pre = None, 1.0
    if grid_opts["mode"] != "off":
        try:
            image, pre, plan = screen.add_grid(image, rect, max_width, 1.0, grid_opts)
        except screen.ScreenError as exc:
            raise MacError(str(exc)) from None
    jpeg, width, height, scale, quality_used = screen.encode_jpeg_capped(image, max_width, quality, max_bytes)
    scale *= pre
    result = {
        "format": "jpeg",
        "bytes": len(jpeg),
        "width": width,
        "height": height,
        "scale": round(scale, 6),
        "quality": quality_used,
        "backend": "mss-quartz",
        **({"warning": "Screen Recording is off for " + macsession.permission_owner() +
                       ": other programs' windows come out blank (only the desktop and menu bar). "
                       + macsession.PERMISSION_HINT} if allowed is False else {}),
        "monitor": monitor,
        "origin": {"x": rect["left"], "y": rect["top"]},
        "source_width": rect["width"],
        "source_height": rect["height"],
    }
    if plan is not None:
        result["grid"] = grid.describe(plan, scale)
    if allowed is False:
        result["note"] = ("other programs' windows are blank until Screen Recording is allowed: "
                          + macsession.SCREEN_HINT)
    try:
        return screen.deliver(result, jpeg, params)
    except (screen.ScreenError, OSError) as exc:
        raise MacError(str(exc)) from None


OPERATIONS = {"screen.capture": capture}
