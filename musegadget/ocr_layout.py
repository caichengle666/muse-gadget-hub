"""Text Windows OCR cannot read as it stands: turned text and vertical text.

Windows OCR reads horizontal lines only. Turned text (a label written
sideways) is turned back before reading. Vertical text (upright
characters in top-to-bottom columns, Chinese and Japanese style) cannot
simply be turned, or every character would lie on its side: its columns
and characters are found from the ink, each column is laid out as one
horizontal row, that is read, and every word is mapped back to the
characters it came from. Columns come back right to left, the way they
are read. Pure Python + numpy + Pillow; ocr.py does the reading.
"""

from __future__ import annotations

ROTATIONS = (0, 90, 180, 270)
INK_DIFF = 48           # brightness away from the background that counts as ink
SPACING = 0.3           # gap between laid-out characters, in character widths
MAX_COLUMNS = 200


class LayoutError(Exception):
    """The picture could not be laid out for reading."""


def rotation_param(value) -> int:
    if value in (None, ""):
        return 0
    try:
        degrees = int(value) % 360
    except (TypeError, ValueError):
        raise LayoutError("rotate must be 0, 90, 180 or 270") from None
    if degrees not in ROTATIONS:
        raise LayoutError("rotate must be 0, 90, 180 or 270")
    return degrees


# ---------------------------------------------------------------------------
# Turned text
# ---------------------------------------------------------------------------

def turn_upright(image, degrees: int):
    """Undo text turned ``degrees`` clockwise (so it reads left to right)."""
    from PIL import Image
    if degrees == 90:
        return image.transpose(Image.ROTATE_90)      # counter-clockwise
    if degrees == 180:
        return image.transpose(Image.ROTATE_180)
    if degrees == 270:
        return image.transpose(Image.ROTATE_270)
    return image


def unturn_point(u: float, v: float, degrees: int, width: int, height: int) -> tuple[float, float]:
    """A point on the upright copy -> the same point on the original (width x height)."""
    if degrees == 90:
        return width - v, u
    if degrees == 180:
        return width - u, height - v
    if degrees == 270:
        return v, height - u
    return u, v


def unturn_rect(rect: dict, degrees: int, width: int, height: int, origin: dict) -> dict:
    corners = [unturn_point(rect["left"] + dx, rect["top"] + dy, degrees, width, height)
               for dx in (0, rect["width"]) for dy in (0, rect["height"])]
    left = min(x for x, _ in corners)
    top = min(y for _, y in corners)
    return {"left": origin["left"] + int(left), "top": origin["top"] + int(top),
            "width": max(1, round(max(x for x, _ in corners) - left)),
            "height": max(1, round(max(y for _, y in corners) - top))}


def unturn_lines(lines: list[dict], degrees: int, width: int, height: int,
                 origin: dict) -> list[dict]:
    """Lines read off the upright copy (origin 0, 0) -> screen rects."""
    from musegadget import ocr
    out = []
    for line in lines:
        words = [{**w, "rect": unturn_rect(w["rect"], degrees, width, height, origin)}
                 for w in line["words"]]
        out.append({"text": line["text"], "score": line.get("score", ocr.line_score(words)),
                    **ocr.with_center(ocr.union([w["rect"] for w in words])), "words": words})
    return out


# ---------------------------------------------------------------------------
# Vertical text
# ---------------------------------------------------------------------------

def _runs(mask) -> list[list[int]]:
    """[start, end) of each run of True."""
    runs, start = [], None
    for i, on in enumerate(list(mask) + [False]):
        if on and start is None:
            start = i
        elif not on and start is not None:
            runs.append([start, i])
            start = None
    return runs


def ink_of(gray):
    """True where a pixel differs clearly from the background (the commonest shade)."""
    import numpy as np
    background = float(np.median(gray))
    return np.abs(gray - background) > INK_DIFF, background


def columns(ink) -> tuple[list[list[int]], float]:
    """Column [x0, x1) ranges, left to right, and the character size."""
    import numpy as np
    runs = _runs(ink.any(axis=0))
    if not runs:
        return [], 0.0
    merged = [runs[0][:]]                   # strokes a pixel or two apart
    for start, end in runs[1:]:
        if start - merged[-1][1] <= 2:
            merged[-1][1] = end
        else:
            merged.append([start, end])
    size = float(np.percentile([e - s for s, e in merged], 90))
    out = [merged[0][:]]                    # 川, 小: parts of one character
    for start, end in merged[1:]:
        if start - out[-1][1] < 0.35 * size and end - out[-1][0] <= 1.3 * size:
            out[-1][1] = end
        else:
            out.append([start, end])
    return out, size


def characters(ink_column, size: float) -> list[list[int]]:
    """Character [y0, y1) ranges down one column: pieces of a character (三, 二)
    join while the whole stays about square."""
    runs = _runs(ink_column.any(axis=1))
    out: list[list[int]] = []
    for start, end in runs:
        if out and start - out[-1][1] < 0.5 * size and end - out[-1][0] <= 1.15 * size:
            out[-1][1] = end
        else:
            out.append([start, end])
    return out


def vertical_layout(gray):
    """(row image, slots, row height) for vertical text in a brightness array:
    one row per column, right to left; slots[row] = [(x0, x1 on the row
    image, rect on gray)]."""
    from PIL import Image
    ink, background = ink_of(gray)
    cols, size = columns(ink)
    if not cols:
        raise LayoutError("no text found in that area")
    if len(cols) > MAX_COLUMNS:
        raise LayoutError("too many columns: give a smaller area around the vertical text")
    size = max(size, 4.0)
    gap = max(4, round(size * SPACING))
    row_h = round(size * 1.6) + 2 * gap
    rows = []
    for x0, x1 in reversed(cols):
        chars = []
        for y0, y1 in characters(ink[:, x0:x1], size):
            sub = ink[y0:y1, x0:x1]
            xs = sub.any(axis=0).nonzero()[0]
            chars.append((x0 + int(xs[0]), y0, x0 + int(xs[-1]) + 1, y1))
        if chars:
            rows.append(chars)
    width = max(sum(c[2] - c[0] + gap for c in chars) + gap for chars in rows)
    canvas = Image.new("L", (int(width), row_h * len(rows)), int(background))
    source = Image.fromarray(gray.clip(0, 255).astype("uint8"))
    slots = []
    for r, chars in enumerate(rows):
        x, row_slots = gap, []
        for left, top, right, bottom in chars:
            piece = source.crop((left, top, right, bottom))
            y = r * row_h + (row_h - (bottom - top)) // 2
            canvas.paste(piece, (x, y))
            row_slots.append((x, x + right - left,
                              {"left": left, "top": top, "width": right - left,
                               "height": bottom - top}))
            x += right - left + gap
        slots.append(row_slots)
    return canvas.convert("RGB"), slots, row_h


def map_vertical(lines: list[dict], slots: list, row_h: int, origin: dict) -> list[dict]:
    """Lines read off the row image (origin 0, 0) -> one line per column, in
    screen pixels, each word over the characters it covers."""
    from musegadget import ocr
    per_row: dict[int, list[dict]] = {}
    for line in lines:
        for word in line["words"]:
            rect = word["rect"]
            row = (rect["top"] + rect["height"] // 2) // row_h
            if not 0 <= row < len(slots):
                continue
            a, b = rect["left"], rect["left"] + rect["width"]
            covered = [box for x0, x1, box in slots[row]
                       if min(b, x1) - max(a, x0) > 0.3 * (x1 - x0)]
            if not covered:
                continue
            box = ocr.union(covered)
            per_row.setdefault(row, []).append(
                (a, {**word, "rect": {**box, "left": box["left"] + origin["left"],
                                      "top": box["top"] + origin["top"]}}))
    out = []
    for row in sorted(per_row):
        words = [w for _a, w in sorted(per_row[row], key=lambda item: item[0])]
        out.append({"text": ocr.join_words([w["text"] for w in words]),
                    "score": ocr.line_score(words), **ocr.with_center(ocr.union([w["rect"] for w in words])), "words": words})
    return out
