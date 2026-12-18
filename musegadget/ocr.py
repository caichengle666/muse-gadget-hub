"""``screen.ocr``: read the text on screen with Windows' built-in OCR.

Games, custom-drawn programs, pictures and remote-desktop windows show no
UI Automation tree; OCR turns their pixels into lines of text with screen
coordinates, so Muse can read them and click a word without guessing from
a compressed screenshot.

Uses Windows.Media.Ocr (offline, part of Windows 10/11) through the
``winrt`` Python packages, imported lazily. WinRT runs in its own
apartment, which must not clash with the comtypes apartment of the UI
Automation threads, so every recognition runs on one dedicated thread.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import logging
import threading
import time

from musegadget import ocr_layout, refs, screen

log = logging.getLogger(__name__)

PACKAGES = ("winrt-runtime winrt-Windows.Media.Ocr winrt-Windows.Globalization "
            "winrt-Windows.Graphics.Imaging winrt-Windows.Storage.Streams "
            "winrt-Windows.Foundation winrt-Windows.Foundation.Collections")
MAX_LINES = 500
DEFAULT_LINES = 200
TIMEOUT_S = 30
# Small text reads far better enlarged; areas up to this many pixels get 2x.
ZOOM_MAX_PIXELS = 1_000_000

_AREA = {
    "monitor": {"type": "integer", "description": "0 = whole virtual desktop (default), 1..n = one monitor."},
    "window": {"type": "string", "description": "Only this window's area (title substring or hwnd)."},
    "background": {"type": "boolean", "description": "Read the window even if covered (needs window)."},
    "x": {"type": "integer", "description": "Area: left edge, virtual-desktop pixels (with y, width, height)."},
    "y": {"type": "integer", "description": "Area: top edge."},
    "width": {"type": "integer", "description": "Area: width."},
    "height": {"type": "integer", "description": "Area: height."},
}

SPECS = {
    "screen.ocr": {
        "description": (
            "Read the text on screen with Windows' built-in OCR. Returns lines with "
            "ref, text, rect and center in screen pixels; find keeps only lines "
            "containing that text. Turned text needs rotate; vertical columns of upright "
            "characters need vertical=true."
        ),
        "required": {},
        "optional": {
            **_AREA,
            "find": {"type": "string", "description": (
                "Only lines containing this text (case- and space-insensitive). With no exact hit, "
                "near misses come back (fuzzy, read_as, edits): OCR misreads like 接囗 for 接口.")},
            "fuzzy": {"type": "boolean", "description": "false: exact matches only. Default true."},
            "cache": {"type": "boolean", "description": (
                "Default true: an area whose pixels have not changed since a recent read is "
                "answered from memory (cached=true, no 0.5 s recognition). false: always recognize.")},
            "language": {"type": "string", "description": "BCP-47 tag such as zh-Hans-CN or en-US. Default: the user's languages."},
            "words": {"type": "boolean", "description": "Also return each word's rect. Default false."},
            "zoom": {"type": "number", "description": "Enlarge before reading, 0.5-4. Default 2 for areas up to 1 Mpx, else 1."},
            "rotate": {"type": "integer", "description": "The text is turned this many degrees clockwise: 90, 180 or 270."},
            "vertical": {"type": "boolean", "description": "Upright characters in top-to-bottom columns; lines come back one per column, right to left."},
            "max_lines": {"type": "integer", "description": "Default 200, max 500."},
        },
        "timeout_ms": (TIMEOUT_S + 15) * 1000,
    },
}


class OcrError(Exception):
    """screen.ocr could not be carried out."""


# ---------------------------------------------------------------------------
# Pure helpers (unit-tested off Windows)
# ---------------------------------------------------------------------------

def is_cjk(char: str) -> bool:
    """Characters written without spaces between them (Chinese, Japanese)."""
    code = ord(char)
    return (0x2E80 <= code <= 0x9FFF or 0xF900 <= code <= 0xFAFF
            or 0xFF00 <= code <= 0xFFEF or 0x20000 <= code <= 0x3FFFF)


def is_wide_punct(char: str) -> bool:
    """CJK and full-width punctuation, which never takes a space next to it."""
    code = ord(char)
    return 0x3000 <= code <= 0x303F or 0xFF00 <= code <= 0xFF65


def join_words(words: list[str]) -> str:
    """Line text from OCR words: spaces only where the script uses them.

    Windows OCR returns Chinese one character per word, so a plain join
    would read 中 文 字.
    """
    text = ""
    for word in words:
        if not word:
            continue
        left, right = text[-1:], word[0]
        if text and not ((is_cjk(left) and is_cjk(right))
                         or is_wide_punct(left) or is_wide_punct(right)):
            text += " "
        text += word
    return text


def _squash(text: str) -> str:
    return "".join(text.split()).casefold()


def locate(words: list[dict], needle: str) -> dict | None:
    """Rect around the words that spell ``needle`` (space/case-insensitive), else None."""
    target = _squash(needle)
    if not target:
        return None
    spans, joined = [], ""
    for word in words:
        piece = _squash(word["text"])
        spans.append((len(joined), len(joined) + len(piece)))
        joined += piece
    start = joined.find(target)
    if start < 0:
        return None
    end = start + len(target)
    hit = [w["rect"] for w, (a, b) in zip(words, spans) if a < end and b > start]
    return union(hit)


# Characters OCR mixes up; folded alike only for the near-miss search.
CONFUSABLE = str.maketrans({"囗": "口", "〇": "0", "o": "0", "O": "0", "l": "1", "I": "1",
                            "|": "1", "丨": "1", "—": "-", "–": "-", "：": ":", "，": ",",
                            "。": ".", "（": "(", "）": ")"})


def _fold(text: str) -> str:
    return _squash(text).translate(CONFUSABLE)


def _distance(a: str, b: str) -> int:
    """Levenshtein distance (short strings: an OCR line against a needle)."""
    previous = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        current = [i]
        for j, cb in enumerate(b, 1):
            current.append(min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (ca != cb)))
        previous = current
    return previous[-1]


def max_edits(needle: str) -> int:
    """How many characters a near miss may get wrong: 1 up to 6 characters, then a quarter."""
    return max(1, len(_squash(needle)) // 4) if len(_squash(needle)) > 1 else 0


def locate_near(words: list[dict], needle: str) -> tuple[dict, str, int] | None:
    """The closest spelling of ``needle`` in these words when no exact one is there:
    (rect, the text OCR read, edits). Confusable characters (囗/口, O/0, l/1) cost nothing."""
    target = _fold(needle)
    limit = max_edits(needle)
    if not target or not limit:
        return None
    spans, joined, raw = [], "", ""
    for word in words:
        piece = _squash(word["text"])
        spans.append((len(joined), len(joined) + len(piece)))
        joined += piece.translate(CONFUSABLE)
        raw += piece
    best = None
    n = len(target)
    for size in range(max(1, n - limit), n + limit + 1):
        for start in range(0, max(0, len(joined) - size) + 1):
            d = _distance(joined[start:start + size], target)
            if d <= limit and (best is None or d < best[0]):
                best = (d, start, start + size)
    if best is None:
        return None
    d, start, end = best
    hit = [w["rect"] for w, (a, b) in zip(words, spans) if a < end and b > start]
    return union(hit), raw[start:end], d


def union(rects: list[dict]) -> dict:
    left = min(r["left"] for r in rects)
    top = min(r["top"] for r in rects)
    right = max(r["left"] + r["width"] for r in rects)
    bottom = max(r["top"] + r["height"] for r in rects)
    return {"left": left, "top": top, "width": right - left, "height": bottom - top}


def with_center(rect: dict) -> dict:
    return {"rect": rect, "center": {"x": rect["left"] + rect["width"] // 2,
                                     "y": rect["top"] + rect["height"] // 2}}


def zoom_for(width: int, height: int, limit: int, wanted: float | None = None) -> float:
    """Resize factor for OCR: ``wanted`` (else 2x for small areas), shrunk to fit ``limit``."""
    if width <= 0 or height <= 0:
        raise OcrError(f"bad area size {width}x{height}")
    biggest = max(width, height)
    if wanted is None:
        wanted = 2.0 if width * height <= ZOOM_MAX_PIXELS else 1.0
    return min(float(wanted), limit / biggest)


def capability_hint(tag: str) -> str:
    """The Windows capability that adds OCR for a language tag (zh-Hans-CN -> zh-CN)."""
    parts = tag.split("-")
    if len(parts) == 3:                 # language-Script-REGION
        parts = [parts[0], parts[2]]
    if len(parts) == 2 and len(parts[1]) == 4:      # zh-Hans / zh-Hant, no region
        parts = [parts[0], {"hans": "CN", "hant": "TW"}.get(parts[1].lower(), parts[1])]
    if len(parts) == 1:
        return ("Get-WindowsCapability -Online -Name 'Language.OCR*' lists them; add one "
                "(admin) with Add-WindowsCapability -Online -Name <its Name>")
    name = f"Language.OCR~~~{parts[0].lower()}-{parts[1].upper()}~0.0.1.0"
    return f"Add it (admin): Add-WindowsCapability -Online -Name '{name}'"


def to_screen(box: tuple[float, float, float, float], factor: float, origin: dict) -> dict:
    """An OCR box on the resized image -> screen pixels."""
    x, y, w, h = box
    left = origin["left"] + int(x / factor)
    top = origin["top"] + int(y / factor)
    return {"left": left, "top": top,
            "width": max(1, round(w / factor)), "height": max(1, round(h / factor))}


def build_lines(raw_lines: list[list[tuple[str, tuple]]], factor: float, origin: dict) -> list[dict]:
    """[[(word, box), ...] per line] -> lines with text, rect, center and words."""
    lines = []
    for raw in raw_lines:
        words = [{"text": text, "rect": to_screen(box, factor, origin)}
                 for text, box in raw if text]
        if not words:
            continue
        line = {"text": join_words([w["text"] for w in words]),
                **with_center(union([w["rect"] for w in words]))}
        line["words"] = words
        lines.append(line)
    return lines


def select(lines: list[dict], find: str | None, words: bool, max_lines: int,
           fuzzy: bool = True) -> dict:
    """The reply: lines (filtered by ``find``), each with or without its words. When
    no line holds ``find`` exactly, the near misses (OCR misread a character or two)
    come back instead, closest first, each marked fuzzy with what OCR read."""
    out = []
    for line in lines:
        entry = {k: v for k, v in line.items() if k != "words"}
        if find:
            rect = locate(line["words"], find)
            if rect is None:
                continue
            entry["match"] = with_center(rect)
        if words:
            entry["words"] = line["words"]
        out.append(entry)
    result = {"lines": out[:max_lines], "count": len(out), "truncated": len(out) > max_lines}
    if find and not out and fuzzy:
        near = []
        for line in lines:
            found = locate_near(line["words"], find)
            if found is None:
                continue
            rect, read_as, edits = found
            entry = {k: v for k, v in line.items() if k != "words"}
            entry.update({"match": with_center(rect), "fuzzy": True, "read_as": read_as, "edits": edits})
            if words:
                entry["words"] = line["words"]
            near.append(entry)
        near.sort(key=lambda e: e["edits"])
        if near:
            result = {"lines": near[:max_lines], "count": len(near), "truncated": len(near) > max_lines,
                      "fuzzy": True,
                      "note": f"no exact {find!r}; these are near misses (read_as is what OCR saw), "
                              "check one before acting"}
    return result


def add_refs(lines: list[dict], find: str | None, table=None) -> None:
    """Give each line (or its ``find`` match) a ref ui.act and input.sequence take:
    the control it sits on when ui.find/ui.tree just reported one there."""
    table = table or refs.TABLE
    for line in lines:
        if find:
            line["ref"] = table.add_text(line.get("read_as") or find, line["match"]["rect"])
        else:
            line["ref"] = table.add_text(line["text"], line["rect"])


# ---------------------------------------------------------------------------
# Windows layer
# ---------------------------------------------------------------------------

_pool: concurrent.futures.ThreadPoolExecutor | None = None
_pool_lock = threading.Lock()


def _init_thread() -> None:
    import ctypes
    try:    # RO_INIT_MULTITHREADED; S_FALSE (already) is fine
        ctypes.windll.combase.RoInitialize(1)
    except Exception:
        pass


def _worker() -> concurrent.futures.ThreadPoolExecutor:
    global _pool
    with _pool_lock:
        if _pool is None:
            _pool = concurrent.futures.ThreadPoolExecutor(
                max_workers=1, thread_name_prefix="ocr", initializer=_init_thread)
        return _pool


def _modules():
    try:
        from winrt.windows.globalization import Language
        from winrt.windows.graphics.imaging import (BitmapAlphaMode, BitmapPixelFormat,
                                                    SoftwareBitmap)
        from winrt.windows.media.ocr import OcrEngine
        from winrt.windows.storage.streams import DataWriter
    except ImportError:
        raise OcrError("Windows OCR needs the winrt packages; run: python -m pip install "
                       + PACKAGES) from None
    return Language, BitmapAlphaMode, BitmapPixelFormat, SoftwareBitmap, OcrEngine, DataWriter


def _available(OcrEngine) -> list[str]:
    try:
        return [lang.language_tag for lang in OcrEngine.available_recognizer_languages]
    except Exception:
        return []


_engines: dict = {}     # language -> OcrEngine, only touched on the OCR thread


def _engine(language: str | None):
    """The engine for ``language``; one with no pack installed falls back to
    the user's languages (any installed engine reads Latin letters and
    digits), and ocr() says so in its note."""
    if language in _engines:
        return _engines[language]
    Language, _a, _f, _s, OcrEngine, _w = _modules()
    engine = None
    if language:
        try:
            lang = Language(language)
        except Exception:
            raise OcrError(f"not a language tag: {language!r} (e.g. zh-Hans-CN, en-US)") from None
        if OcrEngine.is_language_supported(lang):
            engine = OcrEngine.try_create_from_language(lang)
    if engine is None:
        engine = OcrEngine.try_create_from_user_profile_languages()
    if engine is None:
        for tag in _available(OcrEngine):
            engine = OcrEngine.try_create_from_language(Language(tag))
            if engine is not None:
                break
    if engine is None:
        raise OcrError("Windows has no OCR language pack installed. "
                       + capability_hint(language or "en-US"))
    if not language or same_language(language, engine.recognizer_language.language_tag):
        _engines[language] = engine     # a fallback is looked up again: the pack may arrive
    return engine


def same_language(wanted: str, used: str) -> bool:
    """en-US asked, en-US used; zh asked, zh-Hans-CN used: the same."""
    wanted, used = wanted.lower(), (used or "").lower()
    return used == wanted or used.startswith(wanted + "-") or wanted.startswith(used + "-")


def fallback_note(wanted: str | None, used: str) -> str | None:
    if not wanted or same_language(wanted, used):
        return None
    return (f"no OCR language pack for {wanted}; read with {used} instead, which "
            f"reads Latin letters and digits too. " + capability_hint(wanted))


def max_dimension() -> int:
    OcrEngine = _modules()[4]
    try:
        return int(OcrEngine.max_image_dimension) or 2600
    except Exception:
        return 2600


async def _recognize(bgra: bytes, width: int, height: int, language: str | None):
    _l, BitmapAlphaMode, BitmapPixelFormat, SoftwareBitmap, _o, DataWriter = _modules()
    engine = _engine(language)
    writer = DataWriter()
    try:
        writer.write_bytes(bgra)
    except TypeError:       # older projections want a sequence, not a buffer
        writer.write_bytes(list(bgra))
    bitmap = SoftwareBitmap.create_copy_from_buffer(
        writer.detach_buffer(), BitmapPixelFormat.BGRA8, width, height,
        BitmapAlphaMode.PREMULTIPLIED)
    result = await engine.recognize_async(bitmap)
    lines = []
    for line in result.lines:
        words = []
        for word in line.words:
            box = word.bounding_rect
            words.append((word.text, (box.x, box.y, box.width, box.height)))
        lines.append(words)
    return lines, engine.recognizer_language.language_tag


def languages(timeout_s: float = 3) -> list[str] | None:
    """Installed OCR language tags; None when Windows OCR is unavailable."""
    def read():
        try:
            OcrEngine = _modules()[4]
        except OcrError:
            return None
        return _available(OcrEngine)
    try:
        return _worker().submit(read).result(timeout=timeout_s)
    except concurrent.futures.TimeoutError:
        return None


def recognize(image, origin: dict, language: str | None = None,
              zoom: float | None = None) -> tuple[list[dict], str]:
    """OCR a Pillow image of the screen area at ``origin``; (lines, language used)."""
    width, height = image.size
    future = _worker().submit(_run, image, width, height, language, zoom)
    try:
        raw, used, factor = future.result(timeout=TIMEOUT_S)
    except concurrent.futures.TimeoutError:
        raise OcrError(f"OCR took longer than {TIMEOUT_S} s") from None
    return build_lines(raw, factor, origin), used


def _run(image, width: int, height: int, language: str | None, zoom: float | None):
    factor = zoom_for(width, height, max_dimension(), zoom)
    if factor != 1.0:
        from PIL import Image
        image = image.resize((max(1, round(width * factor)), max(1, round(height * factor))),
                             Image.LANCZOS)
    w, h = image.size
    bgra = image.convert("RGBA").tobytes("raw", "BGRA")
    try:
        raw, used = asyncio.run(_recognize(bgra, w, h, language))
    except OcrError:
        raise
    except Exception as exc:
        raise OcrError(f"Windows OCR failed: {type(exc).__name__}: {exc}") from None
    return raw, used, factor


def zoom_param(value) -> float | None:
    if value in (None, ""):
        return None
    try:
        zoom = float(value)
    except (TypeError, ValueError):
        raise OcrError("zoom must be a number from 0.5 to 4") from None
    if not 0.5 <= zoom <= 4:
        raise OcrError("zoom must be a number from 0.5 to 4")
    return zoom


CACHE_SIZE = 8
_cache: "collections.OrderedDict" = None      # (pixels hash, how) -> (lines, rect, language)
_cache_lock = threading.Lock()


def _cached_read(key, compute):
    """Recognition is ~0.5 s for a screen; the same pixels read the same way give the
    same lines, so a repeat (a wait loop, a second find on an unchanged screen) is
    answered from memory. (lines, rect, language, from_cache)."""
    import collections
    import copy
    global _cache
    with _cache_lock:
        if _cache is None:
            _cache = collections.OrderedDict()
        hit = _cache.get(key)
        if hit is not None:
            _cache.move_to_end(key)
            return (*copy.deepcopy(hit), True)
    value = compute()
    with _cache_lock:
        _cache[key] = copy.deepcopy(value)
        while len(_cache) > CACHE_SIZE:
            _cache.popitem(last=False)
    return (*value, False)


def pixels_key(image) -> str:
    import hashlib
    return hashlib.blake2b(image.tobytes(), digest_size=16).hexdigest() + f"{image.size}{image.mode}"


def read_area(params: dict, timing: dict | None = None) -> tuple[list[dict], dict, str]:
    """OCR the screen area the params name; (lines, rect, language)."""
    zoom = zoom_param(params.get("zoom"))
    try:
        degrees = ocr_layout.rotation_param(params.get("rotate"))
    except ocr_layout.LayoutError as exc:
        raise OcrError(str(exc)) from None
    vertical = bool(params.get("vertical"))
    if vertical and degrees:
        raise OcrError("give rotate or vertical, not both")
    area = {k: v for k, v in params.items() if k not in ("rotate", "vertical")}
    started = time.perf_counter()
    try:
        image, rect, _backend, _monitor = screen.grab_image(area)
    except screen.ScreenError as exc:
        raise OcrError(str(exc)) from None
    if timing is not None:
        timing["capture_ms"] = int((time.perf_counter() - started) * 1000)
    language = params.get("language") or None
    if params.get("cache", True) is False:
        return _recognize_area(image, rect, language, zoom, degrees, vertical)
    key = (pixels_key(image), tuple(sorted(rect.items())), language, zoom, degrees, vertical)
    lines, rect, used, hit = _cached_read(
        key, lambda: _recognize_area(image, rect, language, zoom, degrees, vertical))
    if timing is not None and hit:
        timing["cached"] = True
    return lines, rect, used


def _recognize_area(image, rect, language, zoom, degrees, vertical):
    if vertical:
        import numpy
        try:
            rows, slots, row_h = ocr_layout.vertical_layout(
                numpy.asarray(image.convert("L"), dtype=numpy.float32))
        except ocr_layout.LayoutError as exc:
            raise OcrError(str(exc)) from None
        lines, used = recognize(rows, {"left": 0, "top": 0}, language, zoom)
        return ocr_layout.map_vertical(lines, slots, row_h, rect), rect, used
    if degrees:
        upright = ocr_layout.turn_upright(image, degrees)
        lines, used = recognize(upright, {"left": 0, "top": 0}, language, zoom)
        return (ocr_layout.unturn_lines(lines, degrees, image.size[0], image.size[1], rect),
                rect, used)
    lines, used = recognize(image, rect, language, zoom)
    return lines, rect, used


def ocr(params: dict) -> dict:
    find = params.get("find")
    if find is not None and (not isinstance(find, str) or not find.strip()):
        raise OcrError("find must be non-empty text")
    max_lines = max(1, min(int(params.get("max_lines") or DEFAULT_LINES), MAX_LINES))
    timing: dict = {}
    lines, rect, used = read_area(params, timing)
    result = select(lines, find, bool(params.get("words")), max_lines,
                    fuzzy=params.get("fuzzy", True) is not False)
    add_refs(result["lines"], find)
    result["language"] = used
    note = fallback_note(params.get("language") or None, used)
    if note:
        result["note"] = note
    result["area"] = rect
    result.update(timing)
    return result


OPERATIONS = {"screen.ocr": ocr}
