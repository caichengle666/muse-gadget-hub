"""A labelled grid drawn on screenshots, so a point is read off as a cell (H6).

The cell size follows the real screen, not the picture: about one button
(48 px at the system's own scaling) on a whole screen, finer on a small
area, never under ``MIN_IMAGE`` picture pixels so the labels stay legible.
Rows are letters A-Z from the top, columns numbers from 1 at the left.
"""

from __future__ import annotations

import math
import string

LOGICAL = 48        # one cell on a whole screen: about a button, in scaled px
AREA_SPLIT = 8      # a small area still gets about this many cells on its short side
MIN_IMAGE = 28      # smallest cell in picture px
MAX_ROWS = 26       # letters A-Z
MAX_COLS = 99
SPEC = {"type": "boolean", "description": (
    "Labelled grid, on unless saving: rows A-Z, columns 1..; result grid.cell is the cell "
    "size in image px, so H6's centre is (5.5*cell, 7.5*cell). Capture a smaller area "
    "for a finer grid.")}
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
