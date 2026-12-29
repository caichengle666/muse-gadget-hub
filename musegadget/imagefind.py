"""``screen.find_image``: find a picture on screen.

Canvases, games and custom-drawn programs show no UI Automation tree, and
a compressed screenshot is a poor guide to exact pixels. A template (a
small picture of the thing: an icon, a button, a piece of a board) is
found by normalized cross-correlation on the PC, at full resolution, and
every match gets a ref ui.act and input.sequence take.

A template comes from the screen itself (``template_rect``: cut it out
now, ``save_as`` to keep it), from one saved before (``template`` = its
name) or from an image file on the PC (``template`` = its path).

Search: a coarse pass on a scaled-down copy finds candidates, a full
resolution pass around each one confirms it and places it to the pixel.
Matching is on brightness, so the same shape in another colour still
matches; ``score`` says how close it is. With OpenCV installed the
correlation runs in cv2.matchTemplate (much faster), else in numpy.

Scale: a template cut at 100% display scaling is smaller than the same
thing at 125% or 150%. When nothing matches at its own size, the
template is tried again resized (SCALES), and each match says the
``scale`` it was found at.
"""

from __future__ import annotations

import base64
import binascii
import io
import re
import time
from pathlib import Path

from musegadget import config, host, refs, screen
from musegadget.platforms.linux.xsession import XError

TEMPLATES_DIR = "templates"
DEFAULT_THRESHOLD = 0.85
DEFAULT_MATCHES = 10
MAX_MATCHES = 100
MIN_TEMPLATE_SIDE = 4
MAX_TEMPLATE_PIXELS = 250_000
COARSE_PIXELS = 300_000      # the coarse pass works on about this many pixels
COARSE_MIN_SIDE = 10         # ...but never shrinks the template below this
COARSE_SLACK = 0.15          # candidates may score this much lower when coarse
FLAT_STD = 2.0               # a template with less contrast than this is a plain colour
# Other sizes tried when the template's own size finds nothing: display scaling
# 100% <-> 125/150/175/200%, both ways.
SCALES = (1.25, 1.5, 1.75, 2.0, 0.8, 2 / 3, 0.5)
_NAME = re.compile(r"^[\w\-. \u4e00-\u9fff]{1,64}$")

_AREA = {
    "monitor": {"type": "integer", "description": "Search area: 0 = whole virtual desktop (default), 1..n = one monitor."},
    "window": {"type": "string", "description": "Search only this window (title substring or hwnd)."},
    "background": {"type": "boolean", "description": "Read the window even if covered (needs window)."},
    "x": {"type": "integer", "description": "Search area: left edge, virtual-desktop pixels (with y, width, height)."},
    "y": {"type": "integer", "description": "Search area: top edge."},
    "width": {"type": "integer", "description": "Search area: width."},
    "height": {"type": "integer", "description": "Search area: height."},
}

SPECS = {
    "screen.find_image": {
        "description": (
            "Find a picture on screen at full resolution. The template is cut from the "
            "screen now (template_rect, optionally kept with save_as), a saved one "
            "(template = its name) or an image file on the PC (template = path). "
            "Returns matches with ref, rect, center and score (0-1), best first."
        ),
        "required": {},
        "optional": {
            **_AREA,
            "template": {"type": "string", "description": "A saved template's name, or an image file path on the PC."},
            "template_rect": {"type": "object", "description": "Cut the template from the screen now: {x, y, width, height} in virtual-desktop pixels."},
            "save_as": {"type": "string", "description": "Keep the template_rect picture under this name (trigger image and later calls use it)."},
            "threshold": {"type": "number", "description": f"Least score to count as a match, 0-1. Default {DEFAULT_THRESHOLD}."},
            "max_matches": {"type": "integer", "description": f"Default {DEFAULT_MATCHES}, max {MAX_MATCHES}."},
            "list": {"type": "boolean", "description": "Only list the saved templates."},
            "scale": {"type": "number", "description": (
                "Resize the template by this factor before matching (e.g. 1.5 for a template cut at "
                "100% display scaling, searched at 150%). Default: its own size, and when that finds "
                "nothing, 1.25/1.5/1.75/2 and 0.8/0.67/0.5 in turn; each match says its scale.")},
        },
    },
}


# Linux X11 desktop: the same command and result; X has no PrintWindow, so no
# background, and a window is a title substring or an X window id.
_LINUX_AREA = {
    **{k: v for k, v in _AREA.items() if k != "background"},
    "window": {"type": "string", "description": "Search only this window (title substring or window id); it should be in front."},
    "x": {"type": "integer", "description": "Search area: left edge, desktop pixels (with y, width, height)."},
}
LINUX_SPECS = {
    "screen.find_image": {
        **SPECS["screen.find_image"],
        "description": SPECS["screen.find_image"]["description"].replace("on the PC", "on the computer"),
        "optional": {
            **{k: v for k, v in SPECS["screen.find_image"]["optional"].items() if k != "background"},
            **_LINUX_AREA,
            "template": {"type": "string", "description": "A saved template's name, or an image file path on the computer."},
            "template_rect": {"type": "object", "description": "Cut the template from the screen now: {x, y, width, height} in desktop pixels."},
        },
    },
}


class ImageError(Exception):
    """screen.find_image could not be carried out."""


# ---------------------------------------------------------------------------
# Matching (numpy; pure)
# ---------------------------------------------------------------------------

def _np():
    try:
        import numpy
    except ImportError:
        raise ImageError("numpy is not installed; run: python -m pip install numpy") from None
    return numpy


def gray(image):
    """A Pillow image -> float32 brightness array."""
    np = _np()
    return np.asarray(image.convert("L"), dtype=np.float32)


def gray_bgra(data: bytes, width: int, height: int):
    """Top-down BGRA bytes (pixels.AreaReader) -> float32 brightness array."""
    np = _np()
    pixels = np.frombuffer(data, dtype=np.uint8).reshape(height, width, 4).astype(np.float32)
    return pixels[..., 2] * 0.299 + pixels[..., 1] * 0.587 + pixels[..., 0] * 0.114


def check_template(tmpl) -> None:
    h, w = tmpl.shape
    if min(h, w) < MIN_TEMPLATE_SIDE:
        raise ImageError(f"template too small ({w}x{h}); at least {MIN_TEMPLATE_SIDE} px a side")
    if h * w > MAX_TEMPLATE_PIXELS:
        raise ImageError(f"template too large ({w}x{h}); at most {MAX_TEMPLATE_PIXELS} pixels")
    if float(tmpl.std()) < FLAT_STD:
        raise ImageError("template is a plain colour: nothing to match on (a pixel trigger "
                         "or screen.capture fits better)")


def _cv2():
    try:
        import cv2
        return cv2
    except Exception:       # not installed, or a broken wheel: numpy does it
        return None


def backend() -> str:
    return "opencv" if _cv2() is not None else "numpy"


def ncc_map(image, tmpl):
    """Normalized cross-correlation of tmpl at every position where it fits
    inside image: an (H-h+1, W-w+1) array of scores in -1..1."""
    np = _np()
    H, W = image.shape
    h, w = tmpl.shape
    if h > H or w > W:
        return np.zeros((0, 0), dtype=np.float32)
    cv2 = _cv2()
    if cv2 is not None:
        return _ncc_cv2(cv2, np, image, tmpl)
    n = h * w
    t = tmpl.astype(np.float64) - float(tmpl.mean())
    t_energy = float((t * t).sum())
    img = image.astype(np.float64)
    shape = (H + h - 1, W + w - 1)
    corr = np.fft.irfft2(np.fft.rfft2(img, shape) * np.fft.rfft2(t[::-1, ::-1], shape), shape)
    corr = corr[h - 1:H, w - 1:W]
    s1 = _window_sums(img, h, w)
    s2 = _window_sums(img * img, h, w)
    var = np.maximum(s2 - s1 * s1 / n, 0.0)
    denom = np.sqrt(var * t_energy)
    out = np.zeros_like(corr)
    ok = denom > 1e-6 * max(t_energy, 1.0)
    out[ok] = corr[ok] / denom[ok]
    return np.clip(out, -1.0, 1.0).astype(np.float32)


def _ncc_cv2(cv2, np, image, tmpl):
    """cv2.matchTemplate (TM_CCOEFF_NORMED), with flat windows (no contrast) at 0
    as the numpy version has them, not the noise OpenCV leaves there."""
    h, w = tmpl.shape
    img = np.ascontiguousarray(image, dtype=np.float32)
    out = cv2.matchTemplate(img, np.ascontiguousarray(tmpl, dtype=np.float32), cv2.TM_CCOEFF_NORMED)
    n = h * w
    total, squares = cv2.integral2(img, sdepth=cv2.CV_64F, sqdepth=cv2.CV_64F)
    s1 = total[h:, w:] - total[:-h, w:] - total[h:, :-w] + total[:-h, :-w]
    s2 = squares[h:, w:] - squares[:-h, w:] - squares[h:, :-w] + squares[:-h, :-w]
    var = np.maximum(s2 - s1 * s1 / n, 0.0)
    out[var < 1e-3 * n] = 0.0
    out[~np.isfinite(out)] = 0.0
    return np.clip(out, -1.0, 1.0).astype(np.float32)


def resize_template(tmpl, scale: float):
    np = _np()
    if abs(scale - 1.0) < 1e-6:
        return tmpl
    from PIL import Image
    h, w = tmpl.shape
    size = (max(1, round(w * scale)), max(1, round(h * scale)))
    filt = Image.LANCZOS if scale < 1 else Image.BICUBIC
    return np.asarray(Image.fromarray(np.asarray(tmpl, dtype=np.float32)).resize(size, filt), dtype=np.float32)


def find_scaled(image, tmpl, threshold: float = DEFAULT_THRESHOLD, limit: int = DEFAULT_MATCHES,
                scale: float | None = None) -> list[tuple[int, int, float, float, int, int]]:
    """(x, y, score, scale, h, w) best first: at ``scale``, else the template's own
    size and, when that finds nothing, each of SCALES until one does."""
    scales = [scale] if scale else [1.0, *SCALES]
    H, W = image.shape
    for factor in scales:
        sized = resize_template(tmpl, factor)
        h, w = sized.shape
        if h < MIN_TEMPLATE_SIDE or w < MIN_TEMPLATE_SIDE or h > H or w > W:
            continue
        found = find(image, sized, threshold, limit)
        if found:
            return [(x, y, score, factor, h, w) for x, y, score in found]
    return []


def _window_sums(a, h, w):
    np = _np()
    c = np.zeros((a.shape[0] + 1, a.shape[1] + 1), dtype=np.float64)
    c[1:, 1:] = a.cumsum(0).cumsum(1)
    return c[h:, w:] - c[:-h, w:] - c[h:, :-w] + c[:-h, :-w]


def peaks(scores, threshold: float, limit: int, h: int, w: int) -> list[tuple[int, int, float]]:
    """(x, y, score) best first; each blanks the template-sized box around it."""
    np = _np()
    scores = scores.copy()
    out = []
    while len(out) < limit and scores.size:
        index = int(np.argmax(scores))
        y, x = divmod(index, scores.shape[1])
        best = float(scores[y, x])
        if best < threshold:
            break
        out.append((x, y, best))
        scores[max(0, y - h // 2):y + h // 2 + 1, max(0, x - w // 2):x + w // 2 + 1] = -2
    return out


def _shrink(a, factor: float):
    if factor >= 1.0:
        return a
    np = _np()
    from PIL import Image
    h, w = a.shape
    size = (max(1, round(w * factor)), max(1, round(h * factor)))
    return np.asarray(Image.fromarray(a).resize(size, Image.BILINEAR), dtype=np.float32)


def coarse_factor(image_shape, tmpl_shape) -> float:
    H, W = image_shape
    h, w = tmpl_shape
    factor = min(1.0, (COARSE_PIXELS / max(1, H * W)) ** 0.5)
    return min(1.0, max(factor, COARSE_MIN_SIDE / max(1, min(h, w))))


def find(image, tmpl, threshold: float = DEFAULT_THRESHOLD,
         limit: int = DEFAULT_MATCHES) -> list[tuple[int, int, float]]:
    """(x, y, score) of tmpl's top-left corner in image, best first."""
    h, w = tmpl.shape
    factor = coarse_factor(image.shape, tmpl.shape)
    if factor >= 1.0:
        return peaks(ncc_map(image, tmpl), threshold, limit, h, w)
    small = ncc_map(_shrink(image, factor), _shrink(tmpl, factor))
    sh, sw = max(1, round(h * factor)), max(1, round(w * factor))
    margin = int(2 / factor) + 2
    found: list[tuple[int, int, float]] = []
    for cx, cy, _score in peaks(small, max(0.0, threshold - COARSE_SLACK), limit * 3, sh, sw):
        x0 = max(0, int(cx / factor) - margin)
        y0 = max(0, int(cy / factor) - margin)
        window = image[y0:y0 + h + 2 * margin, x0:x0 + w + 2 * margin]
        best = peaks(ncc_map(window, tmpl), threshold, 1, h, w)
        if not best:
            continue
        bx, by, score = best[0]
        x, y = x0 + bx, y0 + by
        if all(abs(x - fx) > w // 2 or abs(y - fy) > h // 2 for fx, fy, _ in found):
            found.append((x, y, score))
    found.sort(key=lambda m: -m[2])
    return found[:limit]


# ---------------------------------------------------------------------------
# Templates
# ---------------------------------------------------------------------------

def templates_dir() -> Path:
    return config.state_dir() / TEMPLATES_DIR


def check_name(name: str) -> str:
    name = str(name or "").strip()
    if not _NAME.match(name) or name.startswith("."):
        raise ImageError("save_as must be 1-64 letters, digits, Chinese, space, . _ -")
    return name


def saved_templates(directory: Path | None = None) -> list[dict]:
    directory = directory or templates_dir()
    if not directory.is_dir():
        return []
    out = []
    for path in sorted(directory.glob("*.png")):
        try:
            from PIL import Image
            with Image.open(path) as im:
                width, height = im.size
        except Exception:
            continue
        out.append({"name": path.stem, "width": width, "height": height})
    return out


def _decoded(source, label: str):
    """Open ``source`` and check its size from the header before decoding the
    pixels: a huge (or decompression-bomb) picture is refused, not unpacked."""
    from PIL import Image
    try:
        image = Image.open(source)
    except Image.DecompressionBombError:
        raise ImageError(f"template {label} is far too large") from None
    width, height = image.size
    if width * height > MAX_TEMPLATE_PIXELS:
        image.close()
        raise ImageError(f"template too large ({width}x{height}); at most "
                         f"{MAX_TEMPLATE_PIXELS} pixels")
    return image.convert("RGB")


def load_template(value: str, directory: Path | None = None):
    """(Pillow image, label) for a saved name, a file path or base64 image data."""
    directory = directory or templates_dir()
    value = str(value or "").strip()
    if not value:
        raise ImageError("template is empty")
    if _NAME.match(value) and (directory / f"{value}.png").is_file():
        return _decoded(directory / f"{value}.png", value), value
    path = Path(value).expanduser()
    try:
        is_file = len(value) < 1024 and path.is_file()
    except OSError:
        is_file = False             # not a path (e.g. image data)
    if is_file:
        try:
            return _decoded(path, path.name), path.name
        except ImageError:
            raise
        except Exception as exc:
            raise ImageError(f"cannot read image {path}: {exc}") from None
    if len(value) > 64:
        try:
            raw = base64.b64decode(value.split(",", 1)[-1], validate=True)
            return _decoded(io.BytesIO(raw), "data"), "data"
        except (binascii.Error, ValueError, OSError):
            pass
    names = ", ".join(t["name"] for t in saved_templates(directory)) or "none"
    raise ImageError(f"no saved template or image file {value!r}; saved: {names}")


def rect_param(value) -> dict:
    if not isinstance(value, dict):
        raise ImageError("template_rect must be {x, y, width, height}")
    try:
        x, y, width, height = (int(value[k]) for k in ("x", "y", "width", "height"))
    except (KeyError, TypeError, ValueError):
        raise ImageError("template_rect needs whole numbers x, y, width, height") from None
    if width <= 0 or height <= 0:
        raise ImageError("template_rect width and height must be positive")
    return {"x": x, "y": y, "width": width, "height": height}


def template_from(params: dict, grab=None, directory: Path | None = None):
    """(Pillow image, label, saved name or None) the params name."""
    grab = grab or _grab
    if params.get("template_rect") is not None:
        if params.get("template"):
            raise ImageError("give template or template_rect, not both")
        image = grab(rect_param(params["template_rect"]))
        name = None
        if params.get("save_as"):
            name = check_name(params["save_as"])
            directory = directory or templates_dir()
            directory.mkdir(parents=True, exist_ok=True)
            image.save(directory / f"{name}.png")
        return image, name or "template_rect", name
    if params.get("save_as"):
        raise ImageError("save_as keeps a template_rect picture; give template_rect too")
    if not params.get("template"):
        raise ImageError("give template (a saved name or image path) or template_rect")
    image, label = load_template(params["template"], directory)
    return image, label, None


def _grab(rect: dict):
    try:
        image, _rect, _backend, _monitor = screen.grab_image(rect)
    except screen.ScreenError as exc:
        raise ImageError(str(exc)) from None
    return image


def _grab_area(params: dict):
    """(Pillow image, screen rect) of the search area (Windows: DXGI/GDI/PrintWindow)."""
    try:
        image, rect, _backend, _monitor = screen.grab_image(params)
    except screen.ScreenError as exc:
        raise ImageError(str(exc)) from None
    return image, rect


def x_grab(rect: dict):
    """template_rect on a Linux X11 desktop (or a Mac)."""
    if host.MACOS:
        from musegadget.platforms.macos import macsession, mwatch
        try:
            return mwatch.grab_picture(rect)
        except (macsession.MacError, screen.ScreenError) as exc:
            raise ImageError(str(exc)) from None
    from musegadget.platforms.linux import xwatch
    try:
        return xwatch.grab_picture(rect)
    except (XError, screen.ScreenError) as exc:
        raise ImageError(str(exc)) from None


def x_grab_area(params: dict):
    """The search area on a Linux X11 desktop (mss, else X GetImage), or a Mac."""
    if host.MACOS:
        from musegadget.platforms.macos import macsession, mwatch
        try:
            return mwatch.grab_area(params)
        except (macsession.MacError, screen.ScreenError) as exc:
            raise ImageError(str(exc)) from None
    from musegadget.platforms.linux import xscreen
    try:
        return xscreen.grab_image(params)
    except (XError, screen.ScreenError) as exc:
        raise ImageError(str(exc)) from None


# ---------------------------------------------------------------------------
# The command
# ---------------------------------------------------------------------------

def threshold_param(value) -> float:
    if value in (None, ""):
        return DEFAULT_THRESHOLD
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ImageError("threshold must be a number from 0 to 1") from None
    if not 0 < number <= 1:
        raise ImageError("threshold must be a number from 0 to 1")
    return number


def to_matches(found, origin: dict, h: int, w: int, label: str, table=None) -> list[dict]:
    """found: (x, y, score) at the template's size, or (x, y, score, scale, h, w)."""
    table = table or refs.TABLE
    out = []
    for item in found:
        x, y, score = item[:3]
        mh, mw = (item[4], item[5]) if len(item) >= 6 else (h, w)
        rect = {"left": origin["left"] + x, "top": origin["top"] + y, "width": mw, "height": mh}
        match = {"ref": table.add_text(label, rect), "rect": rect,
                 "center": refs.center(rect), "score": round(score, 3)}
        if len(item) >= 6:
            match["scale"] = round(item[3], 3)
        out.append(match)
    return out


def scale_param(value) -> float | None:
    if value in (None, ""):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ImageError("scale must be a number from 0.25 to 4") from None
    if not 0.25 <= number <= 4:
        raise ImageError("scale must be a number from 0.25 to 4")
    return number


def find_image(params: dict, grab=None, grab_area=None, area_keys=None) -> dict:
    """The command; ``grab`` cuts template_rect and ``grab_area`` reads the search
    area (default: Windows' screen module; Linux passes the X11 ones)."""
    if params.get("list"):
        return {"templates": saved_templates()}
    threshold = threshold_param(params.get("threshold"))
    limit = max(1, min(int(params.get("max_matches") or DEFAULT_MATCHES), MAX_MATCHES))
    template, label, saved = template_from(params, grab)
    tmpl = gray(template)
    check_template(tmpl)
    area_params = {k: params[k] for k in (area_keys or _AREA) if params.get(k) is not None}
    started = time.perf_counter()
    image, rect = (grab_area or _grab_area)(area_params)
    capture_ms = int((time.perf_counter() - started) * 1000)
    h, w = tmpl.shape
    scale = scale_param(params.get("scale"))
    started = time.perf_counter()
    found = find_scaled(gray(image), tmpl, threshold, limit, scale)
    result = {"matches": to_matches(found, rect, h, w, label), "count": len(found),
              "template": {"name": label, "width": w, "height": h}, "area": rect,
              "capture_ms": capture_ms, "match_ms": int((time.perf_counter() - started) * 1000),
              "engine": backend()}
    if saved:
        result["saved_as"] = saved
    if len(found) >= limit:
        result["more"] = True
    return result


def find_image_x(params: dict) -> dict:
    """screen.find_image on a Linux X11 desktop: same search, same result."""
    return find_image(params, grab=x_grab, grab_area=x_grab_area, area_keys=_LINUX_AREA)


OPERATIONS = {"screen.find_image": find_image}
LINUX_OPERATIONS = {"screen.find_image": find_image_x}
