"""``screen.ocr`` and ``screen.find_image`` on an Android phone.

The app does the pixel work (``Vision.kt``): text recognition with Google ML
Kit's Chinese model bundled in the APK (Chinese, English and digits, on the
phone, no download), and template search by normalized cross-correlation.
This module checks the parameters, keeps the saved templates and shapes the
answers the way the desktops do (``ocr.select`` filters lines and finds near
misses; matches carry rect and center in screen pixels, the space
``input.touch`` takes).

The same reads back the phone's ``text`` and ``image`` conditions (triggers,
``input.sequence`` expect, ``ui.wait ocr_text``).
"""

from __future__ import annotations

import os
import struct
import uuid
from pathlib import Path

from musegadget import imagefind, ocr, triggers
from musegadget.platforms.android import droid
from musegadget.platforms.android.droid import DroidError
from musegadget.triggers import TriggerError

MAX_LINES = ocr.MAX_LINES
DEFAULT_LINES = ocr.DEFAULT_LINES
FAST_SIDE = 1280            # fast=true: a bigger area is read shrunk to this long side
SMALL_SIDE = 480            # an area smaller than this is read enlarged (small text)
SMALL_TARGET = 720
DEFAULT_MATCHES = imagefind.DEFAULT_MATCHES
MAX_MATCHES = imagefind.MAX_MATCHES
TMP_PREFIX = ".trigger-"

_AREA = {
    "x": {"type": "integer", "description": "Area: left edge, screen pixels (with y, width, height)."},
    "y": {"type": "integer", "description": "Area: top edge."},
    "width": {"type": "integer", "description": "Area: width."},
    "height": {"type": "integer", "description": "Area: height."},
}

SPECS = {
    "screen.ocr": {
        "description": (
            "Read the text on the phone screen (on the phone, Chinese and English; Android 11+, or "
            "screen recording granted in the app). Returns lines with text, score (0-1), rect and "
            "center in screen pixels; score_source mlkit: ML Kit's own line confidence passed "
            "through (null when it gives none), a rough signal only (tap a center with input.touch); find/text keeps only lines "
            "containing that text (found true/false; near misses when nothing matches exactly). "
            "Reading an area (x/y/width/height or region) is faster than the whole screen."
        ),
        "required": {},
        "optional": {
            **_AREA,
            "region": {"type": "string", "description": "Area as one value: \"x,y,width,height\", [x, y, width, height] or {x, y, width, height}."},
            "find": {"type": "string", "description": "Only lines containing this text (case- and space-insensitive). Alias: text."},
            "text": {"type": "string", "description": "Same as find."},
            "fuzzy": {"type": "boolean", "description": "false: exact matches only. Default true."},
            "min_score": {"type": "number", "description": "Drop lines scored below this (0-1). Default 0."},
            "words": {"type": "boolean", "description": "Also return each word's rect and score. Default false."},
            "zoom": {"type": "number", "description": "Resize before reading, 0.25-4 (rects stay in screen pixels). Default 1; a small area is enlarged."},
            "fast": {"type": "boolean", "description": f"Quicker: a big area is read shrunk to {FAST_SIDE} px on its long side. Default false."},
            "max_lines": {"type": "integer", "description": f"Default {DEFAULT_LINES}, max {MAX_LINES}."},
        },
        "timeout_ms": 60_000,
    },
    "screen.find_image": {
        "description": (
            "Find a picture on the phone screen at full resolution. The template is cut from the screen "
            "now (template_rect, optionally kept with save_as), a saved one (template = its name) or a "
            "picture file on the phone (template = absolute path). Returns matches with rect, center "
            "(screen pixels, for input.touch), score (0-1) and scale, best first."
        ),
        "required": {},
        "optional": {
            **_AREA,
            "template": {"type": "string", "description": "A saved template's name, or a picture file path on the phone."},
            "template_rect": {"type": "object", "description": "Cut the template from the screen now: {x, y, width, height} in screen pixels."},
            "save_as": {"type": "string", "description": "Keep the template_rect picture under this name (triggers, expect and later calls use it)."},
            "threshold": {"type": "number", "description": f"Least score to count as a match, 0-1. Default {imagefind.DEFAULT_THRESHOLD}."},
            "max_matches": {"type": "integer", "description": f"Default {DEFAULT_MATCHES}, max {MAX_MATCHES}."},
            "scale": {"type": "number", "description": (
                "Resize the template by this factor first (a template from a phone with another screen "
                "density). Default: its own size, and when that finds nothing, 1.25/1.5/1.75/2 and "
                "0.8/0.67/0.5 in turn; each match says its scale.")},
            "list": {"type": "boolean", "description": "Only list the saved templates."},
            "delete": {"type": "string", "description": "Delete this saved template."},
        },
        "timeout_ms": 60_000,
    },
}


# ---------------------------------------------------------------------------
# Areas and OCR
# ---------------------------------------------------------------------------

def area_param(params: dict) -> dict | None:
    """The area as {x, y, width, height} screen pixels (x/y/width/height or region), or None."""
    keys = ("x", "y", "width", "height")
    given = [k for k in keys if params.get(k) is not None]
    try:
        region = ocr.region_param(params.get("region"))
    except ocr.OcrError as exc:
        raise DroidError(str(exc)) from None
    if region is not None:
        if given:
            raise DroidError("give region or x/y/width/height, not both")
        return {"x": region["left"], "y": region["top"],
                "width": region["width"], "height": region["height"]}
    if not given:
        return None
    if len(given) != 4:
        raise DroidError("an area needs x, y, width and height")
    out = {}
    for key in keys:
        value = params[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise DroidError(f"{key} must be a number")
        out[key] = int(value)
    if out["width"] <= 0 or out["height"] <= 0:
        raise DroidError("width and height must be positive")
    return out


def _rect(bounds) -> dict:
    left, top, right, bottom = (int(v) for v in bounds)
    return {"left": left, "top": top, "width": max(1, right - left), "height": max(1, bottom - top)}


def _score(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return round(number, 3) if number >= 0 else None


def to_lines(raw: list) -> list[dict]:
    """The app's lines -> the desktop's: text, score, rect, center and words (screen px)."""
    lines = []
    for item in raw or ():
        text = str(item.get("text") or "")
        bounds = item.get("bounds")
        if not text.strip() or not bounds or len(bounds) != 4:
            continue
        rect = _rect(bounds)
        score = _score(item.get("confidence"))
        words = []
        for word in item.get("words") or ():
            if str(word.get("text") or "").strip() and word.get("bounds") and len(word["bounds"]) == 4:
                words.append({"text": str(word["text"]), "rect": _rect(word["bounds"]),
                              "score": _score(word.get("confidence"))})
        # ocr.locate places a match by its words; they must spell the line.
        if not words or ocr._squash("".join(w["text"] for w in words)) != ocr._squash(text):
            words = [{"text": text, "rect": rect, "score": score}]
        lines.append({"text": text, "score": score, **ocr.with_center(rect), "words": words})
    # Reading order: top to bottom, then left to right within a row.
    lines.sort(key=lambda l: (l["rect"]["top"] + l["rect"]["height"] // 2) // 12 * 100_000 + l["rect"]["left"])
    return lines


def _chars(words: list[dict]) -> list[dict]:
    """Each word cut into its characters, each its share of the word's width (horizontal
    text): ML Kit gives a run of Chinese as one word, so a match inside it still lands on
    its own characters."""
    out = []
    for word in words:
        text, rect = ocr._squash(word["text"]), word["rect"]
        if len(text) < 2 or rect["width"] < rect["height"]:
            out.append(word)
            continue
        step = rect["width"] / len(text)
        for i, ch in enumerate(text):
            left = rect["left"] + int(round(i * step))
            right = rect["left"] + int(round((i + 1) * step))
            out.append({"text": ch, "rect": {"left": left, "top": rect["top"],
                                             "width": max(1, right - left), "height": rect["height"]}})
    return out


def narrow(result: dict, lines: list[dict], find: str | None) -> None:
    """Exact matches placed on the characters that spell ``find`` within their words."""
    if not find or result.get("fuzzy"):
        return
    by_key = {(l["text"], tuple(l["rect"].values())): l for l in lines}
    for entry in result.get("lines") or ():
        line = by_key.get((entry.get("text"), tuple((entry.get("rect") or {}).values())))
        if line is None or "match" not in entry:
            continue
        rect = ocr.locate(_chars(line["words"]), find)
        if rect is not None:
            entry["match"] = ocr.with_center(rect)


def zoom_for(area: dict | None, wanted, fast: bool, screen: tuple[int, int] | None = None) -> float | None:
    """The zoom to read at: given, else shrink (fast) or enlarge (a small area); None = as is."""
    if wanted is not None:
        try:
            return ocr.zoom_param(wanted)
        except ocr.OcrError as exc:
            raise DroidError(str(exc)) from None
    if area is not None:
        side = max(area["width"], area["height"])
    elif screen is not None:
        side = max(screen)
    else:
        side = None
    if side is None:
        return None
    if fast and side > FAST_SIDE:
        return round(FAST_SIDE / side, 3)
    if not fast and side < SMALL_SIDE:
        return round(min(2.0, SMALL_TARGET / side), 3)
    return None


def read(area: dict | None = None, zoom: float | None = None) -> tuple[list[dict], dict, dict]:
    """OCR the screen (or area): (lines, area rect {left, top, width, height}, timing)."""
    got = droid.call("ocr", area=area, zoom=zoom)
    shown = got.get("area") or {}
    rect = {"left": int(shown.get("x", 0)), "top": int(shown.get("y", 0)),
            "width": int(shown.get("width", 0)), "height": int(shown.get("height", 0))}
    timing = {k: got[k] for k in ("capture_ms", "ocr_ms") if got.get(k) is not None}
    if got.get("engine"):
        timing["engine"] = got["engine"]
    return to_lines(got.get("lines") or []), rect, timing


def screen_ocr(params: dict) -> dict:
    find = params.get("find")
    if find in (None, ""):
        find = params.get("text")
    elif params.get("text") not in (None, "") and params["text"] != find:
        raise DroidError("give find or text, not both")
    if find is not None and (not isinstance(find, str) or not find.strip()):
        raise DroidError("find must be non-empty text")
    try:
        max_lines = max(1, min(int(params.get("max_lines") or DEFAULT_LINES), MAX_LINES))
        min_score = ocr.score_param(params.get("min_score"))
    except (TypeError, ValueError):
        raise DroidError("max_lines must be a whole number") from None
    except ocr.OcrError as exc:
        raise DroidError(str(exc)) from None
    area = area_param(params)
    screen = None
    if area is None and params.get("zoom") is None and params.get("fast"):
        info = (droid.call("info").get("screen") or {})
        screen = (int(info.get("width") or 0), int(info.get("height") or 0))
    zoom = zoom_for(area, params.get("zoom"), bool(params.get("fast")), screen)
    lines, rect, timing = read(area, zoom)
    result = ocr.select(lines, find, bool(params.get("words")), max_lines,
                        fuzzy=params.get("fuzzy", True) is not False, min_score=min_score)
    narrow(result, lines, find)
    if find:
        result["found"] = bool(result["lines"]) and not result.get("fuzzy")
        if not lines:
            result["note"] = "no text on screen (a secure screen reads black)"
    else:
        result["text"] = "\n".join(line["text"] for line in result["lines"])
    result["area"] = rect
    result["score_source"] = ocr.SCORE_SOURCE_MLKIT
    if zoom is not None:
        result["zoom"] = zoom
    result.update(timing)
    return result


# ---------------------------------------------------------------------------
# Templates and image search
# ---------------------------------------------------------------------------

def templates_dir() -> Path:
    return imagefind.templates_dir()


def png_size(path: Path) -> tuple[int, int] | None:
    """A PNG's width and height from its header (no decoding)."""
    try:
        with open(path, "rb") as f:
            head = f.read(24)
    except OSError:
        return None
    if len(head) < 24 or head[:8] != b"\x89PNG\r\n\x1a\n" or head[12:16] != b"IHDR":
        return None
    return struct.unpack(">II", head[16:24])


def saved_templates(directory: Path | None = None) -> list[dict]:
    directory = directory or templates_dir()
    if not directory.is_dir():
        return []
    out = []
    for path in sorted(directory.glob("*.png")):
        if path.name.startswith("."):
            continue
        size = png_size(path)
        if size is None:
            continue
        out.append({"name": path.stem, "width": size[0], "height": size[1]})
    return out


def _template_path(value, directory: Path | None = None) -> tuple[str, str]:
    """(path, label) of a saved name or a picture file on the phone."""
    directory = directory or templates_dir()
    value = str(value or "").strip()
    if not value:
        raise DroidError("template is empty")
    if imagefind._NAME.match(value) and not value.startswith(".") and (directory / f"{value}.png").is_file():
        return str(directory / f"{value}.png"), value
    if os.path.isabs(value) and len(value) < 1024 and os.path.isfile(value):
        return value, os.path.basename(value)
    names = ", ".join(t["name"] for t in saved_templates(directory)) or "none"
    raise DroidError(f"no saved template or picture file {value!r}; saved: {names}")


def _rect_param(value) -> dict:
    try:
        rect = imagefind.rect_param(value)
    except imagefind.ImageError as exc:
        raise DroidError(str(exc)) from None
    if rect["x"] < 0 or rect["y"] < 0:
        raise DroidError("template_rect must lie on the screen (x, y >= 0)")
    return rect


def _threshold(value) -> float:
    try:
        return imagefind.threshold_param(value)
    except imagefind.ImageError as exc:
        raise DroidError(str(exc)) from None


def _scales(value) -> list[float]:
    try:
        scale = imagefind.scale_param(value)
    except imagefind.ImageError as exc:
        raise DroidError(str(exc)) from None
    return [scale] if scale else [1.0, *imagefind.SCALES]


def find_image(params: dict, directory: Path | None = None) -> dict:
    directory = directory or templates_dir()
    if params.get("list"):
        return {"templates": saved_templates(directory)}
    if params.get("delete") not in (None, ""):
        name = str(params["delete"]).strip()
        path = directory / f"{name}.png"
        if not imagefind._NAME.match(name) or name.startswith(".") or not path.is_file():
            names = ", ".join(t["name"] for t in saved_templates(directory)) or "none"
            raise DroidError(f"no saved template {name!r}; saved: {names}")
        path.unlink()
        return {"deleted": name}
    threshold = _threshold(params.get("threshold"))
    try:
        limit = max(1, min(int(params.get("max_matches") or DEFAULT_MATCHES), MAX_MATCHES))
    except (TypeError, ValueError):
        raise DroidError("max_matches must be a whole number") from None
    scales = _scales(params.get("scale"))
    area = area_param(params)
    request = {"area": area, "threshold": threshold, "max": limit, "scales": scales}
    saved = None
    if params.get("template_rect") is not None:
        if params.get("template"):
            raise DroidError("give template or template_rect, not both")
        request["template_rect"] = _rect_param(params["template_rect"])
        if params.get("save_as"):
            try:
                saved = imagefind.check_name(params["save_as"])
            except imagefind.ImageError as exc:
                raise DroidError(str(exc)) from None
            directory.mkdir(parents=True, exist_ok=True)
            request["save_path"] = str(directory / f"{saved}.png")
        label = saved or "template_rect"
    else:
        if params.get("save_as"):
            raise DroidError("save_as keeps a template_rect picture; give template_rect too")
        if not params.get("template"):
            raise DroidError("give template (a saved name or picture path) or template_rect")
        request["template_path"], label = _template_path(params["template"], directory)
    got = droid.call("find_image", **request)
    matches = [match_entry(m) for m in got.get("matches") or ()]
    template = got.get("template") or {}
    shown = got.get("area") or {}
    result = {"matches": matches, "count": len(matches), "found": bool(matches),
              "template": {"name": label, "width": template.get("width"), "height": template.get("height")},
              "area": {"left": shown.get("x", 0), "top": shown.get("y", 0),
                       "width": shown.get("width"), "height": shown.get("height")},
              "engine": got.get("engine", "ncc")}
    for key in ("capture_ms", "match_ms"):
        if got.get(key) is not None:
            result[key] = got[key]
    if saved:
        result["saved_as"] = saved
    if len(matches) >= limit:
        result["more"] = True
    return result


def match_entry(m: dict) -> dict:
    rect = {"left": int(m["x"]), "top": int(m["y"]), "width": int(m["width"]), "height": int(m["height"])}
    return {"rect": rect, "center": ocr.with_center(rect)["center"],
            "score": round(float(m.get("score") or 0), 3), "scale": round(float(m.get("scale") or 1), 3)}


OPERATIONS = {"screen.ocr": screen_ocr, "screen.find_image": find_image}


# ---------------------------------------------------------------------------
# Conditions: text (OCR) and image, for triggers, expect and ui.wait
# ---------------------------------------------------------------------------

def _no_window(_params):
    raise TriggerError("on the phone, give an area as x, y, width, height")


def text_condition(params: dict) -> triggers.Text:
    """when=text: OCR finds the text (in the area); gone: no longer finds it."""
    condition = triggers.Text(params, read=lambda: [], find_window=_no_window)
    area = condition.area
    request = ({"x": area["left"], "y": area["top"], "width": area["width"], "height": area["height"]}
               if area else None)
    zoom = condition.zoom
    if zoom is None and request is not None:
        zoom = zoom_for(request, None, False)

    def reader():
        try:
            lines = read(request, zoom)[0]
        except DroidError as exc:
            raise TriggerError(str(exc)) from None
        # A match lands on its own characters inside a longer word (see _chars).
        return [{**line, "words": _chars(line["words"])} for line in lines]
    condition.read = reader
    return condition


class Image:
    """when=image: a template shows on screen (in the area); gone: it no longer does."""

    rebases = False

    def __init__(self, params: dict, directory: Path | None = None, call=None) -> None:
        self.directory = directory or templates_dir()
        self.call = call or droid.call
        self.temp = None
        try:
            self.threshold = _threshold(params.get("threshold"))
            if params.get("template_rect") is not None:
                if params.get("template"):
                    raise DroidError("give template or template_rect, not both")
                rect = _rect_param(params["template_rect"])
                self.directory.mkdir(parents=True, exist_ok=True)
                self.temp = self.directory / f"{TMP_PREFIX}{uuid.uuid4().hex}.png"
                # Cut it now, once: every check compares the screen with this picture.
                self.call("find_image", template_rect=rect, save_path=str(self.temp),
                          threshold=1.0, max=1, scales=[1.0], area=rect)
                self.path, self.label = str(self.temp), "template_rect"
            elif params.get("template"):
                self.path, self.label = _template_path(params["template"], self.directory)
            else:
                raise DroidError("image needs template (a saved name) or template_rect")
            area = None
            if any(params.get(k) is not None for k in ("x", "y", "width", "height")):
                box = triggers.area_of(params, _no_window)
                area = {"x": box["left"], "y": box["top"], "width": box["width"], "height": box["height"]}
        except DroidError as exc:
            self.close()
            raise TriggerError(str(exc)) from None
        except BaseException:
            self.close()
            raise
        self.area = area
        self.gone = bool(params.get("gone"))
        self.size = None

    def check(self):
        try:
            got = self.call("find_image", template_path=self.path, area=self.area,
                            threshold=self.threshold, max=1, scales=[1.0])
        except DroidError as exc:
            raise TriggerError(str(exc)) from None
        template = got.get("template") or {}
        if template:
            self.size = (template.get("width"), template.get("height"))
        found = got.get("matches") or []
        if not found:
            return self.gone, None, {}
        entry = match_entry(found[0])
        center = entry["center"]
        return not self.gone, (center["x"], center["y"]), {"rect": entry["rect"], "score": entry["score"]}

    def close(self) -> None:
        if self.temp is not None:
            try:
                self.temp.unlink()
            except OSError:
                pass
            self.temp = None

    def summary(self) -> dict:
        out = {"template": {"name": self.label}}
        if self.size:
            out["template"].update(width=self.size[0], height=self.size[1])
        if self.area:
            out["area"] = {"left": self.area["x"], "top": self.area["y"],
                           "width": self.area["width"], "height": self.area["height"]}
        return out
