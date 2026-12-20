"""``screen.capture marks=true``: the controls you can act on, boxed and numbered by ref.

The numbers are the same refs ui.find hands out, so a control seen on the
picture is acted on by its number, with no coordinates read off the image.
"""

from __future__ import annotations

INTERACTIVE_TYPES = frozenset({
    "Button", "CheckBox", "ComboBox", "Edit", "Hyperlink", "ListItem", "MenuItem",
    "RadioButton", "Slider", "Spinner", "TabItem", "TreeItem", "DataItem", "SplitButton",
    "HeaderItem", "Document",
})
MAX_MARKS = 100
COLOR = (255, 0, 160)


def actionable(entry: dict) -> bool:
    return (entry.get("control_type") in INTERACTIVE_TYPES
            or any(a not in ("click", "focus") for a in entry.get("actions") or ()))


def pick(entries: list[dict], rect: dict) -> list[dict]:
    """Enabled actionable controls whose centre lies inside the captured rect."""
    right, bottom = rect["left"] + rect["width"], rect["top"] + rect["height"]
    chosen = []
    for entry in entries:
        box, center = entry.get("rect") or {}, entry.get("center") or {}
        if not entry.get("enabled", True) or not actionable(entry):
            continue
        if box.get("width", 0) < 4 or box.get("height", 0) < 4:
            continue
        if rect["left"] <= center.get("x", -1) < right and rect["top"] <= center.get("y", -1) < bottom:
            chosen.append(entry)
    return chosen[:MAX_MARKS]


def draw(image, rect: dict, entries: list[dict]) -> list[dict]:
    """Box and number each entry on the image (screen pixels of ``rect``); the legend."""
    from PIL import ImageDraw, ImageFont
    pen = ImageDraw.Draw(image)
    try:
        font = ImageFont.load_default(size=max(12, image.size[0] // 110))
    except TypeError:               # Pillow before 10.1: one size only
        font = ImageFont.load_default()
    legend = []
    for entry in entries:
        box = entry["rect"]
        left, top = box["left"] - rect["left"], box["top"] - rect["top"]
        right, bottom = left + box["width"], top + box["height"]
        pen.rectangle((left, top, right, bottom), outline=COLOR, width=2)
        label = str(entry["ref"])
        x0, y0, x1, y1 = pen.textbbox((0, 0), label, font=font)
        tag_w, tag_h = x1 - x0 + 4, y1 - y0 + 2
        tag_top = top - tag_h if top - tag_h >= 0 else top
        pen.rectangle((left, tag_top, left + tag_w, tag_top + tag_h), fill=COLOR)
        pen.text((left + 2 - x0, tag_top + 1 - y0), label, fill=(255, 255, 255), font=font)
        legend.append({"ref": entry["ref"], "name": entry.get("name", "")[:60],
                       "control_type": entry.get("control_type", "")})
    return legend


SCAN_LIMIT = 400


def mark(image, rect: dict, params: dict) -> tuple[list[dict], str]:
    """(legend, note): the window's controls (ui.find's search), drawn with fresh refs."""
    from musegadget import uia
    query = {"window": params["window"]} if params.get("window") else {}
    notes: list = []
    try:
        found = uia._find_elements(query, SCAN_LIMIT, visible_only=True, require_criteria=False,
                                   notes=notes, prune_noise=True)
        window = uia._window_hwnd(query)
    except uia.UiaError as exc:
        return [], f"no marks: {exc}"
    entries = []
    for _element, props in found:
        entry = uia.describe(props)
        entry["_props"] = props
        entries.append(entry)
    chosen = pick(entries, rect)
    if chosen:
        uia.new_snapshot()      # the refs drawn belong to this capture, not an earlier command
    for entry in chosen:
        props = entry.pop("_props")
        entry["ref"] = uia.remember(props, props.get("popup_hwnd") or window)
    return draw(image, rect, chosen), "; ".join(notes)
