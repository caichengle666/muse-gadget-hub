"""What screen.capture draws on a screenshot so a point can be read off it.

``grid="points"`` (the default): a lattice of dots, each labelled with its own
x,y in ORIGINAL screen coordinates (capture origin included, picture scaling
undone), so a label is clicked as it reads. Fainter tick dots every 1/4 step
between the main dots let a point between them be read to a few pixels.
Python computes the whole plan (every dot, tick and placed label in picture
px); Windows/Linux draw it here with Pillow, Android's ShotGrid.kt draws the
same plan.

``grid="lines"``: the older labelled grid (rows A-Z, columns 1..). The cell
size follows the real screen, not the picture: about one button (48 px at the
system's own scaling) on a whole screen, finer on a small area, never under
``MIN_IMAGE`` picture pixels so the labels stay legible.
"""

from __future__ import annotations

import math
import string

# ---------------------------------------------------------------------------
# Parameters (shared by every platform's screen.capture spec)
# ---------------------------------------------------------------------------

MODES = ("points", "lines", "off")
DEFAULT_COLOR = "#FF0080"
DEFAULT_FORMAT = "x,y"
DEFAULT_ALPHA = 0.9
DEFAULT_LABEL_BG_ALPHA = 0.6
SHORT_SIDE_COLS = 6         # default: about this many points across the short side
NICE = (1, 2, 5)            # default steps are 1/2/5 x 10^n screen px: round labels
MIN_STEP_PX = 8             # main points never closer than this in the picture
MAX_POINTS = 1200           # main points; more is noise, not precision
MAX_LABEL = 32
HINT = "labels are screen coordinates; click them directly"

SPEC = {"type": "string", "description": (
    "Overlay: \"points\" (default; true also; dots labelled with their screen x,y, click a label's "
    "numbers directly, no scale/origin math; faint ticks every 1/4 step between them), "
    "\"lines\" (old A1 cell grid), \"off\"/false. Off when saving unless set. Tune with "
    "grid_* (all optional); result grid gives mode, step_x/step_y, origin, cols/rows.")}
SPECS = {
    "grid": SPEC,
    "grid_step": {"type": "number", "description": (
        "Point spacing in screen px (not with grid_cols/grid_rows). Default: a round 50/100/200/500 "
        "giving ~6 points across the short side, raised until labels don't overlap.")},
    "grid_cols": {"type": "integer", "description": "Points across (1-100); spacing = width/cols. Default from step."},
    "grid_rows": {"type": "integer", "description": "Points down (1-100); default: square spacing from grid_cols."},
    "grid_color": {"type": "string", "description": f"Dot colour #RRGGBB. Default {DEFAULT_COLOR}."},
    "grid_dot_size": {"type": "number", "description": "Dot diameter in picture px, 1-40. Default 4-10 by picture size."},
    "grid_alpha": {"type": "number", "description": f"Dot opacity 0.05-1. Default {DEFAULT_ALPHA}."},
    "grid_label_size": {"type": "number", "description": "Label text px, 6-64. Default 12-24 by picture size."},
    "grid_label_format": {"type": "string", "description": (
        "Label text: {x} {y} placeholders, or plain x and y letters (\"x,y\" = \"{x},{y}\", the default).")},
    "grid_label_bg_alpha": {"type": "number", "description": f"Label background opacity 0-1. Default {DEFAULT_LABEL_BG_ALPHA}."},
    "grid_ticks": {"type": "boolean", "description": "Unlabelled half-size dots every 1/4 step. Default true."},
}
POINT_KEYS = tuple(k for k in SPECS if k != "grid")


class GridError(ValueError):
    """A grid parameter is out of range or contradicts another."""


def mode_of(value, saving: bool = False) -> str:
    """points / lines / off from the ``grid`` parameter (None = default)."""
    if value is None:
        return "off" if saving else "points"
    if value is True:
        return "points"
    if value is False:
        return "off"
    if isinstance(value, str):
        text = value.strip().lower()
        if text in MODES:
            return text
        if text in ("true", "on", "yes", "1", "default"):
            return "points"
        if text in ("false", "none", "no", "0"):
            return "off"
    raise GridError(f"grid must be \"points\", \"lines\", \"off\", true or false, not {value!r}")


def _number(params, key, low, high, integer=False):
    value = params.get(key)
    if value is None:
        return None
    if isinstance(value, bool):
        raise GridError(f"{key} must be a number")
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise GridError(f"{key} must be a number, not {value!r}") from None
    if integer and number != int(number):
        raise GridError(f"{key} must be a whole number")
    if not (low <= number <= high) or math.isnan(number):
        raise GridError(f"{key} must be {low} to {high}, not {value}")
    return int(number) if integer else number


def parse_color(value) -> tuple[int, int, int]:
    text = str(value).strip().lstrip("#")
    if len(text) == 3:
        text = "".join(c * 2 for c in text)
    if len(text) != 6 or any(c not in string.hexdigits for c in text):
        raise GridError(f"grid_color must be #RRGGBB (e.g. {DEFAULT_COLOR}), not {value!r}")
    return int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16)


def label_template(value) -> str:
    """A str.format template with {x} and {y}; plain "x,y" means "{x},{y}"."""
    text = DEFAULT_FORMAT if value is None else value
    if not isinstance(text, str) or not text.strip():
        raise GridError("grid_label_format must be text such as \"x,y\" or \"{x}:{y}\"")
    if "{" not in text and "}" not in text:
        text = text.replace("x", "{x}").replace("y", "{y}")
    try:
        sample = text.format(x=-12345, y=-12345)
    except (KeyError, IndexError, ValueError, AttributeError):
        raise GridError(f"grid_label_format {value!r}: only {{x}} and {{y}} placeholders are "
                        "allowed") from None
    if "{x" not in text or "{y" not in text:
        raise GridError(f"grid_label_format {value!r} must show both x and y")
    if len(sample) > MAX_LABEL:
        raise GridError(f"grid_label_format makes labels over {MAX_LABEL} characters")
    return text


def options(params: dict, saving: bool = False) -> dict:
    """The validated grid settings of a screen.capture call: {"mode": ...} plus point settings."""
    mode = mode_of(params.get("grid"), saving)
    if mode != "points":
        if mode == "lines":
            extra = [k for k in POINT_KEYS if params.get(k) is not None]
            if extra:
                raise GridError(f"{', '.join(extra)} only apply to grid=\"points\"")
        return {"mode": mode}
    step = _number(params, "grid_step", 4, 100000)
    cols = _number(params, "grid_cols", 1, 100, integer=True)
    rows = _number(params, "grid_rows", 1, 100, integer=True)
    if step is not None and (cols is not None or rows is not None):
        raise GridError("give grid_step or grid_cols/grid_rows, not both")
    ticks = params.get("grid_ticks")
    if ticks is not None and not isinstance(ticks, bool):
        if str(ticks).lower() in ("true", "false", "1", "0"):
            ticks = str(ticks).lower() in ("true", "1")
        else:
            raise GridError("grid_ticks must be true or false")
    alpha = _number(params, "grid_alpha", 0.05, 1)
    bg = _number(params, "grid_label_bg_alpha", 0, 1)
    color = params.get("grid_color")
    return {
        "mode": "points", "step": step, "cols": cols, "rows": rows,
        "color": parse_color(DEFAULT_COLOR if color is None else color),
        "dot_size": _number(params, "grid_dot_size", 1, 40),
        "alpha": DEFAULT_ALPHA if alpha is None else alpha,
        "label_size": _number(params, "grid_label_size", 6, 64),
        "label_format": label_template(params.get("grid_label_format")),
        "label_bg_alpha": DEFAULT_LABEL_BG_ALPHA if bg is None else bg,
        "ticks": True if ticks is None else ticks,
    }


# ---------------------------------------------------------------------------
# Points plan (pure math, shared by every platform)
# ---------------------------------------------------------------------------

def nice_step(raw: float) -> int:
    """The 1/2/5 x 10^n value nearest raw (in log terms), at least 1."""
    raw = max(1.0, raw)
    exp = 10 ** math.floor(math.log10(raw))
    choices = [n * exp * m for m in (0.1, 1, 10) for n in NICE if n * exp * m >= 1]
    return int(round(min(choices, key=lambda c: abs(math.log(c / raw)))))


def next_nice(step: float) -> int:
    exp = 10 ** math.floor(math.log10(step))
    for n in NICE + (10,):
        if n * exp > step + 1e-9:
            return int(round(n * exp))
    return int(round(10 * exp))


def text_width(text: str, size: float) -> float:
    """Rendered width estimate in px (digits ~0.6 em; Pillow's and Android's fonts are narrower)."""
    narrow = ",.:;!|'()[] -"
    return size * sum(0.36 if c in narrow else 0.62 for c in text)


def style(pic_w: int, pic_h: int, opts: dict) -> dict:
    """Dot, tick and label sizes in picture px: scaled with the picture, within bounds."""
    long_side = max(pic_w, pic_h)
    dot = opts.get("dot_size") or min(10, max(4, round(long_side / 300)))
    size = opts.get("label_size") or min(24, max(12, round(long_side / 96)))
    r, g, b = opts.get("color") or parse_color(DEFAULT_COLOR)
    alpha = opts.get("alpha", DEFAULT_ALPHA)
    halo = max(1.0, round(dot / 4, 1))
    pad = max(2, round(size * 0.22))
    return {"color": f"#{r:02X}{g:02X}{b:02X}", "alpha": alpha, "dot": dot, "halo": halo,
            "tick_dot": max(1.5, dot / 2), "tick_alpha": round(alpha * 0.55, 3),
            "label_size": size, "label_pad": pad, "label_h": round(size + 2 * pad),
            "label_bg_alpha": opts.get("label_bg_alpha", DEFAULT_LABEL_BG_ALPHA),
            "gap": 2}


def _axis_step(start: float, length: float, step: float) -> list[float]:
    """Multiples of step strictly inside (start, start+length): absolute round coordinates."""
    first = math.floor(start / step) + 1
    out, k = [], first
    while k * step < start + length - 1e-9:
        out.append(k * step)
        k += 1
    return out


def _axis_count(start: float, length: float, count: int) -> list[float]:
    """count points centred in count equal slices."""
    return [start + (i + 0.5) * length / count for i in range(count)]


def _ticks(start: float, length: float, mains: list[float], step: float) -> list[float]:
    """Every step/4 inside (start, start+length), the main points excluded."""
    if not mains:
        return []
    quarter = step / 4
    base = mains[0]
    low = math.ceil((start - base) / quarter - 1e-9)
    high = math.floor((start + length - base) / quarter + 1e-9)
    return [base + m * quarter for m in range(low, high + 1)
            if m % 4 and start < base + m * quarter < start + length]


def to_picture(coord: float, origin: float, scale: float) -> float:
    """Screen px -> picture px, pixel centres aligned (screen px x covers picture (x+.5)*s-.5)."""
    return (coord - origin + 0.5) * scale - 0.5


def to_screen(px: float, origin: float, scale: float) -> float:
    return (px + 0.5) / scale - 0.5 + origin


def _label_text(template: str, x: float, y: float) -> str:
    return template.format(x=int(round(x)), y=int(round(y)))


def plan_points(width: int, height: int, origin_x: int, origin_y: int,
                pic_w: int, pic_h: int, opts: dict) -> dict:
    """Everything to draw for a width x height screen area at origin, shown pic_w x pic_h."""
    if width <= 0 or height <= 0 or pic_w <= 0 or pic_h <= 0:
        raise GridError("bad grid area")
    opts = {**{"label_format": label_template(None), "ticks": True}, **opts}
    sx, sy = pic_w / width, pic_h / height
    st = style(pic_w, pic_h, opts)
    template = opts["label_format"]
    r = st["dot"] / 2 + st["halo"]
    off = r + st["gap"]
    label_h = st["label_h"]
    need_y = off + label_h + r + 2        # a label below its dot clears the next row's dots

    def widest(xs, ys):
        if not xs or not ys:
            return 0.0
        xs_t = {str(int(round(v))) for v in (xs[0], xs[-1])}
        ys_t = {str(int(round(v))) for v in (ys[0], ys[-1])}
        return max(text_width(template.format(x=a, y=b), st["label_size"])
                   for a in xs_t for b in ys_t) + 2 * st["label_pad"]

    cols, rows, step = opts.get("cols"), opts.get("rows"), opts.get("step")
    if cols or rows:
        step_x = width / cols if cols else height / rows
        step_y = height / rows if rows else step_x
        cols = cols or max(1, round(width / step_x))
        rows = rows or max(1, round(height / step_y))
        step_x, step_y = width / cols, height / rows
        xs = [float(round(v)) for v in _axis_count(origin_x, width, cols)]
        ys = [float(round(v)) for v in _axis_count(origin_y, height, rows)]
        chosen = "cols/rows"
    else:
        if step is None:
            step = nice_step(min(width, height) / SHORT_SIDE_COLS)
            while True:
                xs = _axis_step(origin_x, width, step)
                ys = _axis_step(origin_y, height, step)
                if step * sx >= widest(xs, ys) + 4 and step * sy >= need_y:
                    break
                if step >= max(width, height):
                    break
                step = next_nice(step)
            chosen = "auto"
        else:
            chosen = "step"
        if step * min(sx, sy) < MIN_STEP_PX:
            raise GridError(f"grid_step {step:g} is {step * min(sx, sy):.1f} px apart in the "
                            f"picture; at least {MIN_STEP_PX} (use a larger grid_step or max_width)")
        xs = _axis_step(origin_x, width, step)
        ys = _axis_step(origin_y, height, step)
        step_x = step_y = float(step)
        if not xs or not ys:
            if chosen == "auto":          # area smaller than any round step: centre one point
                xs, ys = xs or [float(round(origin_x + width / 2))], ys or [float(round(origin_y + height / 2))]
            else:
                raise GridError(f"grid_step {step:g} leaves no point inside this "
                                f"{width}x{height} capture; use a smaller grid_step")
    if chosen == "cols/rows" and min(step_x * sx, step_y * sy) < MIN_STEP_PX:
        raise GridError(f"too many grid_cols/grid_rows: points would be under {MIN_STEP_PX} px "
                        "apart in the picture")
    if len(xs) * len(ys) > MAX_POINTS:
        raise GridError(f"grid would have {len(xs) * len(ys)} points (max {MAX_POINTS}); "
                        "use a larger grid_step or fewer grid_cols/grid_rows")

    # Thin the labels (never the dots) when they cannot all fit.
    every_x = max(1, math.ceil((widest(xs, ys) + 4) / (step_x * sx)))
    every_y = max(1, math.ceil(need_y / (step_y * sy)))

    points, labels, placed = [], [], []
    dots = [(to_picture(x, origin_x, sx), to_picture(y, origin_y, sy)) for y in ys for x in xs]
    for j, y in enumerate(ys):
        for i, x in enumerate(xs):
            px, py = to_picture(x, origin_x, sx), to_picture(y, origin_y, sy)
            points.append([round(px, 2), round(py, 2)])
            if i % every_x or j % every_y:
                continue
            text = _label_text(template, x, y)
            w = text_width(text, st["label_size"]) + 2 * st["label_pad"]
            box = _place(px, py, w, label_h, off, pic_w, pic_h, placed, dots, r)
            placed.append(box)
            labels.append([round(box[0], 2), round(box[1], 2), round(w, 2), label_h, text])

    ticks = []
    tick_spacing = min(step_x * sx, step_y * sy) / 4
    ticks_on = bool(opts.get("ticks")) and tick_spacing >= st["tick_dot"] + 2
    if ticks_on:
        tx = _ticks(origin_x, width, xs, step_x)
        ty = _ticks(origin_y, height, ys, step_y)
        for y in ys:
            py = to_picture(y, origin_y, sy)
            ticks.extend([round(to_picture(x, origin_x, sx), 2), round(py, 2)] for x in tx)
        for x in xs:
            px = to_picture(x, origin_x, sx)
            ticks.extend([round(px, 2), round(to_picture(y, origin_y, sy), 2)] for y in ty)
    return {
        "mode": "points", "width": pic_w, "height": pic_h,
        "origin": {"x": origin_x, "y": origin_y}, "source_width": width, "source_height": height,
        "step_x": round(step_x, 2), "step_y": round(step_y, 2), "cols": len(xs), "rows": len(ys),
        "xs": [int(v) for v in xs], "ys": [int(v) for v in ys],
        "label_format": template, "labels_every": [every_x, every_y],
        "ticks_on": ticks_on, "style": st, "points": points, "labels": labels, "ticks": ticks,
    }


def _hits(a, b, pad=1.0) -> bool:
    return a[0] < b[0] + b[2] + pad and b[0] < a[0] + a[2] + pad and \
        a[1] < b[1] + b[3] + pad and b[1] < a[1] + a[3] + pad


def _place(px, py, w, h, off, pic_w, pic_h, placed, dots, r):
    """The label box (left, top, w, h): lower-right of the dot if it fits, else lower-left,
    upper-right, upper-left; always inside the picture and never over a dot."""
    candidates = [(px + off, py + off), (px - off - w, py + off),
                  (px + off, py - off - h), (px - off - w, py - off - h)]
    fallback = None
    for left, top in candidates:
        if left < 0 or top < 0 or left + w > pic_w or top + h > pic_h:
            continue
        box = (left, top, w, h)
        if any(_hits(box, (dx - r, dy - r, 2 * r, 2 * r), 0) for dx, dy in dots
               if abs(dx - px) < w + off + r + 2 and abs(dy - py) < h + off + r + 2):
            continue
        if fallback is None:
            fallback = box
        if not any(_hits(box, other) for other in placed):
            return box
    if fallback is not None:
        return fallback
    # Nothing fits cleanly (tiny picture): keep it inside, below or above the dot.
    left = min(max(0.0, px + off), max(0.0, pic_w - w))
    top = py + off if py + off + h <= pic_h else max(0.0, py - off - h)
    return (left, top, w, h)


def describe(plan: dict, image_scale: float) -> dict:
    """The result's ``grid``: what the caller needs to read the picture."""
    if plan.get("mode") != "points":
        return {"mode": "lines", **legend(plan, image_scale)}
    out = {"mode": "points", "step_x": plan["step_x"], "step_y": plan["step_y"],
           "origin": dict(plan["origin"]), "cols": plan["cols"], "rows": plan["rows"],
           "label_format": plan["label_format"],
           "ticks": round(min(plan["step_x"], plan["step_y"]) / 4, 2) if plan["ticks_on"] else 0}
    if plan["labels_every"] != [1, 1]:
        out["labels_every"] = plan["labels_every"]
    out["hint"] = HINT + ("; ticks are 1/4 step apart" if plan["ticks_on"] else "")
    return out


def android_plan(plan: dict) -> dict:
    """What ShotGrid.kt needs: picture size, style, dots, labels, ticks (no screen math)."""
    keep = ("mode", "width", "height", "style", "points", "labels", "ticks")
    return {k: plan[k] for k in keep}


def _rgba(color: str, alpha: float) -> tuple[int, int, int, int]:
    r, g, b = parse_color(color)
    return r, g, b, max(0, min(255, round(alpha * 255)))


def draw_points(image, plan: dict) -> None:
    """Draw a points plan on a Pillow image (scaled if the image is not plan width x height)."""
    from PIL import Image, ImageDraw, ImageFont
    fx, fy = image.size[0] / plan["width"], image.size[1] / plan["height"]
    f = min(fx, fy)
    st = plan["style"]
    overlay = Image.new("RGBA", image.size, (0, 0, 0, 0))
    pen = ImageDraw.Draw(overlay)
    tick = st["tick_dot"] * f / 2
    tick_fill = _rgba(st["color"], st["tick_alpha"])
    tick_halo = (255, 255, 255, round(255 * st["tick_alpha"] * 0.8))
    for px, py in plan["ticks"]:
        cx, cy = px * fx, py * fy
        pen.ellipse((cx - tick - 0.6, cy - tick - 0.6, cx + tick + 0.6, cy + tick + 0.6), fill=tick_halo)
        pen.ellipse((cx - tick, cy - tick, cx + tick, cy + tick), fill=tick_fill)
    rad, halo = st["dot"] * f / 2, st["halo"] * f
    fill = _rgba(st["color"], st["alpha"])
    white = (255, 255, 255, round(255 * min(1.0, st["alpha"] + 0.05)))
    for px, py in plan["points"]:
        cx, cy = px * fx, py * fy
        pen.ellipse((cx - rad - halo, cy - rad - halo, cx + rad + halo, cy + rad + halo), fill=white)
        pen.ellipse((cx - rad, cy - rad, cx + rad, cy + rad), fill=fill)
    size = max(6, round(st["label_size"] * f))
    try:
        font = ImageFont.load_default(size=size)
    except TypeError:               # Pillow before 10.1: one size only
        font = ImageFont.load_default()
    pad = st["label_pad"] * f
    back = (0, 0, 0, round(255 * st["label_bg_alpha"]))
    width, height = image.size
    for left, top, w, h, text in plan["labels"]:
        x0, y0, x1, y1 = pen.textbbox((0, 0), text, font=font)
        left, top, w, h = left * fx, top * fy, max(w * f, x1 - x0 + 2 * pad), h * f
        left = min(max(0, left), max(0, width - w))     # a wider real font still stays inside
        top = min(max(0, top), max(0, height - h))
        pen.rectangle((left, top, left + w - 1, top + h - 1), fill=back)
        pen.text((left + pad - x0, top + (h - (y1 - y0)) / 2 - y0), text,
                 fill=(255, 255, 255, 255), font=font)
    base = image.convert("RGBA")
    base.alpha_composite(overlay)
    image.paste(base.convert(image.mode))


# ---------------------------------------------------------------------------
# Lines mode: the older A1 cell grid, unchanged
# ---------------------------------------------------------------------------

LOGICAL = 48        # one cell on a whole screen: about a button, in scaled px
AREA_SPLIT = 8      # a small area still gets about this many cells on its short side
MIN_IMAGE = 28      # smallest cell in picture px
MAX_ROWS = 26       # letters A-Z
MAX_COLS = 99
LINE = (255, 0, 96, 110)
LABEL_BG = (0, 0, 0, 150)


def plan(width: int, height: int, image_scale: float, ui_scale: float = 1.0) -> dict:
    """{cell, cols, rows} for a width x height screen area; cell is in screen px."""
    if width <= 0 or height <= 0 or image_scale <= 0:
        raise ValueError("bad grid area")
    ui_scale = ui_scale if ui_scale and ui_scale > 0 else 1.0
    cell = max(MIN_IMAGE / image_scale, min(LOGICAL * ui_scale, min(width, height) / AREA_SPLIT))
    cell = max(cell, height / MAX_ROWS, width / MAX_COLS)
    return {"cell": cell, "cols": math.ceil(width / cell - 1e-9),
            "rows": math.ceil(height / cell - 1e-9)}


def legend(grid: dict, image_scale: float) -> dict:
    """What the result tells the caller: cell size in picture px, and the label range."""
    rows, cols = grid["rows"], grid["cols"]
    return {"cell": round(grid["cell"] * image_scale, 2), "cols": cols, "rows": rows,
            "labels": f"A1-{row_label(rows - 1)}{cols}"}


def row_label(index: int) -> str:
    """0 -> A, 25 -> Z, 26 -> AA, 27 -> AB (Excel-style; MAX_ROWS keeps it to A-Z now)."""
    label, n = "", index + 1
    while n:
        n, rest = divmod(n - 1, 26)
        label = string.ascii_uppercase[rest] + label
    return label


def draw(image, cell: float, cols: int, rows: int) -> None:
    """Thin lines every ``cell`` picture px; row letters down the left, column numbers along the top."""
    from PIL import Image, ImageDraw, ImageFont
    overlay = Image.new("RGBA", image.size, (0, 0, 0, 0))
    pen = ImageDraw.Draw(overlay)
    width, height = image.size
    for c in range(1, cols):
        x = round(c * cell)
        pen.line((x, 0, x, height), fill=LINE, width=1)
    for r in range(1, rows):
        y = round(r * cell)
        pen.line((0, y, width, y), fill=LINE, width=1)
    size = max(10, min(16, int(cell * 0.4)))
    try:
        font = ImageFont.load_default(size=size)
    except TypeError:               # Pillow before 10.1: one size only
        font = ImageFont.load_default()

    def tag(text, cx, cy):
        x0, y0, x1, y1 = pen.textbbox((0, 0), text, font=font)
        w, h = x1 - x0 + 4, y1 - y0 + 2
        left = min(max(0, cx - w / 2), width - w)
        top = min(max(0, cy - h / 2), height - h)
        pen.rectangle((left, top, left + w, top + h), fill=LABEL_BG)
        pen.text((left + 2 - x0, top + 1 - y0), text, fill=(255, 255, 255, 230), font=font)

    for c in range(cols):
        tag(str(c + 1), (c + 0.5) * cell, size / 2 + 1)
    for r in range(rows):
        tag(row_label(r), size / 2 + 3, max((r + 0.5) * cell, size * 1.8))
    base = image.convert("RGBA")
    base.alpha_composite(overlay)
    image.paste(base.convert(image.mode))
