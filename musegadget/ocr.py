"""``screen.ocr``: read the text on screen with PaddleOCR.

Games, custom-drawn programs, pictures and remote-desktop windows show no
UI Automation tree; OCR turns their pixels into lines of text with screen
coordinates and a confidence score, so Muse can read them and click a word
without guessing from a compressed screenshot.

The PaddleOCR models (PP-OCR, Chinese + English) run on onnxruntime through
the ``rapidocr`` package. It is about 240 MB installed, so it is optional:
nothing imports it until the first read, which loads the models once and
keeps them in memory. Without it, screen.ocr says how to install it.
Windows and Linux (X desktop) read the same way.
"""

from __future__ import annotations

import concurrent.futures
import contextlib
import importlib.util
import logging
import os
import subprocess
import sys
import threading
import time

from musegadget import deadline, host, ocr_layout, refs, screen

log = logging.getLogger(__name__)

PACKAGES = ("rapidocr", "onnxruntime", "openvino")   # one install: both engines
# Inference engines, fastest first: OpenVINO when installed and memory allows (about
# 3.7x as fast on an x86 CPU, measured 2026-12-19), else onnxruntime. MUSEGADGET_OCR_ENGINE=onnxruntime|openvino forces one.
ENGINES = ("openvino", "onnxruntime")
ENGINE_ENV = "MUSEGADGET_OCR_ENGINE"
# OpenVINO may keep memory after big images (openvino#11939). Its first reads take
# a working set once (measured: about 0.8 GB on a 1280 px screen, then flat), so the
# baseline is the size after WARMUP_READS reads; when the daemon grows this much
# beyond it, the engine is built again; after MAX_REBUILDS such rebuilds the
# steady onnxruntime takes over.
WARMUP_READS = 3
# Tuning (measured 2026-12-19, see the README): the detector's input is capped at
# DET_SIDE on its long side instead of being blown up to 736 px on its SHORT side
# (a 1000x300 area became 2453x736) - a third less memory, same text found; the
# direction classifier is off (screens are upright; rotate= handles turned text);
# OpenVINO runs one stream with at most OV_THREADS threads (2 on a small machine).
DET_SIDE = 1280
REC_BATCH = 3
OV_THREADS = 4
MIN_FREE_GB = 1.5           # available RAM at load below this: onnxruntime (about 0.2 GB)
IDLE_ENV = "MUSEGADGET_OCR_IDLE_S"
IDLE_UNLOAD_S = 300         # unload the models after this long unused (0: never)
RSS_GROWTH_MB = 400
MAX_REBUILDS = 3
MAX_LINES = 500
DEFAULT_LINES = 200
TIMEOUT_S = 60
# By default the image is resized so its long side is about this (a whole
# screen shrinks, a small area grows up to MAX_DEFAULT_ZOOM); results are
# scaled back to screen pixels. Fewer pixels: much faster on a weak CPU.
TARGET_SIDE = 1280
MAX_DEFAULT_ZOOM = 2.0
# Longest side handed to the models; RapidOCR's own default (2000) would
# shrink a 4K screen and lose small text.
MAX_SIDE = 4096
# What a line's score is (score_source, the same key on every platform): the PaddleOCR
# recognizer's confidence through RapidOCR, or Apple Vision's on a Mac (coarse steps).
# Android's is ML Kit's ("mlkit"), the iOS app's Vision's ("vision").
SCORE_SOURCE_RAPIDOCR, SCORE_SOURCE_VISION, SCORE_SOURCE_MLKIT = "rapidocr", "vision", "mlkit"
# Lines the models score below this are dropped; min_score filters above it.
ENGINE_MIN_SCORE = 0.3

_AREA = {
    "monitor": {"type": "integer", "description": "0 = whole virtual desktop (default), 1..n = one monitor."},
    "window": {"type": "string", "description": "Only this window's area (title substring or hwnd)."},
    "background": {"type": "boolean", "description": "Read the window even if covered (needs window)."},
    "x": {"type": "integer", "description": "Area: left edge, virtual-desktop pixels (with y, width, height)."},
    "y": {"type": "integer", "description": "Area: top edge."},
    "width": {"type": "integer", "description": "Area: width."},
    "height": {"type": "integer", "description": "Area: height."},
    "region": {"type": "string", "description": (
        "Area as one value: \"x,y,width,height\", [x, y, width, height] or {x, y, width, height}. "
        "With window it is relative to the window's top-left corner (a part of that window); "
        "without, virtual-desktop pixels. Rects in the reply are always screen pixels.")},
}

_SPEC = {
    "description": (
        "Read the text on screen with PaddleOCR (Chinese and English). Returns lines with "
        "ref, text, score (0-1 confidence), rect and center in screen pixels; find keeps only "
        "lines containing that text. score_source names what the score is: rapidocr (Windows, "
        "Linux: the PaddleOCR recognizer's own confidence, fine-grained; lines under 0.3 dropped) "
        "or vision (macOS: Apple Vision's confidence passed through; accurate mode gives coarse "
        "steps such as 0.3/0.5/1.0): a rough signal only, never proof the text is right. Reading only a window (window=) or a part of the screen "
        "(region=) is much faster than the whole screen. Turned text needs rotate; vertical columns of upright "
        "characters need vertical=true. Optional component: without it the error says how to install."
    ),
    "required": {},
    "optional": {
        **_AREA,
        "find": {"type": "string", "description": (
            "Only lines containing this text (case- and space-insensitive). With no exact hit, "
            "near misses come back (fuzzy, read_as, edits): OCR misreads like 接囗 for 接口.")},
        "fuzzy": {"type": "boolean", "description": "false: exact matches only. Default true."},
        "min_score": {"type": "number", "description": (
            f"Drop lines scored below this (0-1). Default 0: every line the models kept (score >= {ENGINE_MIN_SCORE}).")},
        "cache": {"type": "boolean", "description": (
            "Default true: an area whose pixels have not changed since a recent read is "
            "answered from memory (cached=true, no recognition); when only part of the same "
            "area changed, only that part is read again (partial=the re-read rect) and the "
            "other lines are kept. false: always recognize the whole area.")},
        "words": {"type": "boolean", "description": "Also return each word's rect and score. Default false."},
        "zoom": {"type": "number", "description": "Resize before reading, 0.5-4 (rects stay in screen pixels). Default: long side to about 1280 px (a small area at most 2x); give 1 or more for tiny text on a big area."},
        "rotate": {"type": "integer", "description": "The text is turned this many degrees clockwise: 90, 180 or 270."},
        "vertical": {"type": "boolean", "description": "Upright characters in top-to-bottom columns; lines come back one per column, right to left."},
        "max_lines": {"type": "integer", "description": "Default 200, max 500."},
    },
    "timeout_ms": (TIMEOUT_S + 15) * 1000,
}

SPECS = {"screen.ocr": _SPEC}
# Linux X desktop: no PrintWindow, so no background reads.
LINUX_SPECS = {"screen.ocr": {**_SPEC, "optional": {
    k: v for k, v in _SPEC["optional"].items() if k != "background"}}}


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

    OCR returns Chinese one character per word, so a plain join would
    read 中 文 字.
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
    """Resize factor for OCR: ``wanted``, else long side to TARGET_SIDE (at most 2x); within ``limit``."""
    if width <= 0 or height <= 0:
        raise OcrError(f"bad area size {width}x{height}")
    biggest = max(width, height)
    if wanted is None:
        wanted = min(MAX_DEFAULT_ZOOM, TARGET_SIDE / biggest)
    return min(float(wanted), limit / biggest)


def to_screen(box: tuple[float, float, float, float], factor: float, origin: dict) -> dict:
    """An OCR box on the resized image -> screen pixels."""
    x, y, w, h = box
    left = origin["left"] + int(x / factor)
    top = origin["top"] + int(y / factor)
    return {"left": left, "top": top,
            "width": max(1, round(w / factor)), "height": max(1, round(h / factor))}


def quad_box(points) -> tuple[float, float, float, float]:
    """A detector's four corners -> (x, y, w, h) around them."""
    xs = [float(p[0]) for p in points]
    ys = [float(p[1]) for p in points]
    return min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys)


def line_score(words: list[dict]) -> float | None:
    """A line rebuilt from words (turned or vertical text) scores as its weakest word."""
    scores = [w["score"] for w in words if w.get("score") is not None]
    return min(scores) if scores else None


def build_lines(raw_lines: list[tuple], factor: float, origin: dict) -> list[dict]:
    """[(line text, score, [(word, box, score), ...]), ...] -> lines with text, score,
    rect, center and words, in screen pixels."""
    lines = []
    for text, score, raw in raw_lines:
        words = [{"text": word, "rect": to_screen(box, factor, origin), "score": round(float(s), 3)}
                 for word, box, s in raw if word]
        if not words:
            continue
        lines.append({"text": text or join_words([w["text"] for w in words]),
                      "score": round(float(score), 3),
                      **with_center(union([w["rect"] for w in words])), "words": words})
    return lines


def from_output(out) -> list[tuple]:
    """RapidOCR's result -> build_lines input. Word boxes are used when they spell
    the line; otherwise the line is one word over its own box."""
    texts = list(getattr(out, "txts", None) or ())
    scores = list(getattr(out, "scores", None) or ())
    boxes = list(getattr(out, "boxes", None) if getattr(out, "boxes", None) is not None else ())
    words = list(getattr(out, "word_results", None) or ())
    if len(words) != len(texts):
        words = [()] * len(texts)
    raw = []
    for text, score, box, parts in zip(texts, scores, boxes, words):
        items = [(w[0], quad_box(w[2]), w[1]) for w in (parts or ()) if w and w[0]]
        if _squash("".join(w[0] for w in items)) != _squash(text):
            items = [(text, quad_box(box), score)]
        raw.append((text, score, items))
    return raw


def score_param(value) -> float:
    if value in (None, ""):
        return 0.0
    try:
        score = float(value)
    except (TypeError, ValueError):
        raise OcrError("min_score must be a number from 0 to 1") from None
    if not 0 <= score <= 1:
        raise OcrError("min_score must be a number from 0 to 1")
    return score


def select(lines: list[dict], find: str | None, words: bool, max_lines: int,
           fuzzy: bool = True, min_score: float = 0.0) -> dict:
    """The reply: lines (filtered by ``find``), each with or without its words. When
    no line holds ``find`` exactly, the near misses (OCR misread a character or two)
    come back instead, closest first, each marked fuzzy with what OCR read."""
    if min_score:
        lines = [line for line in lines if (line.get("score") or 0) >= min_score]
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
# The engine: loaded on first use, then kept
# ---------------------------------------------------------------------------

_engine = None
_engine_lock = threading.Lock()     # loading, and one recognition at a time
_engine_info: dict = {}
_load_error: str | None = None
# One screen.ocr (or trigger check) has READ_BUDGET_S in all, model load, the wait
# for the engine and every recognition included: less than the command's own
# timeout_ms, so the caller hears a clear error, not a timed-out command.
READ_BUDGET_S = TIMEOUT_S + 10
MIN_RECOGNIZE_S = 5.0       # left for a recognition, or the read is refused as busy
_read = threading.local()   # .until: this thread's read deadline (time.monotonic)


def _remaining() -> float:
    until = getattr(_read, "until", None)
    if until is None:
        capped = getattr(_read, "capped", None)
        return READ_BUDGET_S if capped is None else min(READ_BUDGET_S, capped - time.monotonic())
    return until - time.monotonic()


class _read_deadline:
    """Sets this thread's read deadline unless an outer read already did."""

    def __enter__(self):
        self.outer = getattr(_read, "until", None) is not None
        if not self.outer:
            _read.until = time.monotonic() + READ_BUDGET_S
            capped = getattr(_read, "capped", None)
            if capped is not None:
                _read.until = min(_read.until, capped)
        return self

    def __exit__(self, *exc):
        if not self.outer:
            _read.until = None
        return False


def _busy(what: str) -> OcrError:
    return OcrError(f"OCR engine busy ({what}); the read ran out of its {READ_BUDGET_S:g} s; "
                    "try again")


def install_command() -> str:
    """pip for the Python this daemon runs on (python.exe, not the windowless pythonw.exe)."""
    python = sys.executable
    folder, name = os.path.split(python)
    if name.lower() == "pythonw.exe" and os.path.exists(os.path.join(folder, "python.exe")):
        python = os.path.join(folder, "python.exe")
    return f'"{python}" -m pip install ' + " ".join(PACKAGES)


def _has(name: str) -> bool:
    return importlib.util.find_spec(name) is not None


def native_mac() -> bool:
    """A Mac reads with Apple's Vision (built in: no models to install), unless
    MUSEGADGET_OCR_ENGINE names a RapidOCR engine and RapidOCR is installed."""
    if not host.MACOS:
        return False
    forced = os.environ.get(ENGINE_ENV, "").strip().lower()
    if forced in ENGINES and _has("rapidocr"):
        return False
    from musegadget.platforms.macos import mvision
    return mvision.available()


def missing() -> list[str]:
    """What is lacking: rapidocr, and one engine (onnxruntime or openvino)."""
    importlib.invalidate_caches()       # installed while the daemon runs: no restart needed
    if native_mac():
        return []
    out = [] if _has("rapidocr") else ["rapidocr"]
    if not any(_has(name) for name in ENGINES):
        out.append("onnxruntime")
    return out


AUTO_ENV = "MUSEGADGET_OCR_AUTOINSTALL"   # 0: never; 1: also on Linux (default: Windows)
AUTO_RETRY_S = 3600                         # a failed install is tried again after this
AUTO_TIMEOUT_S = 1800
AUTO_STALE_S = 2700                         # an "installing" marker older than this is left over
AUTO_LOCK_WAIT_S = 900                      # waiting for another pip (an update's) to finish
AUTO_FILE = "ocr-install.json"
_auto = {}                                  # what the last check did (shown in status)


def auto_install_wanted() -> bool:
    value = os.environ.get(AUTO_ENV, "").strip()
    if value in ("0", "1"):
        return value == "1"
    return os.name == "nt"


def lacking_packages() -> list[str]:
    """Which of PACKAGES are not installed (find_spec only: milliseconds)."""
    importlib.invalidate_caches()
    return [name for name in PACKAGES if not _has(name)]


def _pip_run(argv: list[str], started=None) -> subprocess.CompletedProcess:
    """pip, telling ``started`` its pid first (the marker and pip.lock name it: it
    keeps running when the daemon restarts meanwhile)."""
    proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
                            creationflags=0x08000000 if os.name == "nt" else 0)
    if started is not None:
        started(proc.pid)
    try:
        out, err = proc.communicate(timeout=AUTO_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate()
        raise
    return subprocess.CompletedProcess(argv, proc.returncode, out, err)


def _write_marker(path: str, record: dict) -> None:
    import json
    try:
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(record, handle, ensure_ascii=False)
    except OSError:
        pass


def install_running(last: dict, now=time.time) -> bool:
    """The marker names a pip install (this or an earlier daemon's) still running."""
    from musegadget import update_helper
    pid = int(last.get("installing") or 0)
    try:
        age = now() - float(last.get("at") or 0)
    except (TypeError, ValueError):
        return False
    return bool(pid) and age < AUTO_STALE_S and update_helper.alive(pid)


def check_install(state_dir, run=None, now=time.time, sleep=time.sleep) -> dict:
    """Every daemon start: install the OCR packages that are missing, in the
    background. A failure is not retried for AUTO_RETRY_S (across restarts).

    One pip at a time across processes: ocr-install.json says {"installing": pid}
    before pip starts (a restart meanwhile does not start a second one while that
    pid lives and is younger than AUTO_STALE_S), and pip.lock in the state dir is
    shared with the update helper's dependency install."""
    import json
    from musegadget import update_helper
    _auto.clear()
    if not auto_install_wanted():
        _auto.update(state="off")
        return dict(_auto)
    lacking = lacking_packages()
    if not lacking:
        _auto.update(state="ok")
        return dict(_auto)
    marker = os.path.join(str(state_dir), AUTO_FILE)
    try:
        with open(marker, encoding="utf-8") as handle:
            last = json.load(handle)
    except (OSError, ValueError):
        last = {}
    if install_running(last, now):
        _auto.update(state="installing_elsewhere", missing=lacking, pid=int(last["installing"]))
        return dict(_auto)
    if last.get("ok") is False and now() - float(last.get("at") or 0) < AUTO_RETRY_S:
        _auto.update(state="failed_recently", missing=lacking, last=last)
        return dict(_auto)
    _auto.update(state="installing", missing=lacking, started=time.strftime("%Y-%m-%dT%H:%M:%S"))
    marking = {"installing": os.getpid(), "daemon": os.getpid(), "at": now(), "packages": lacking}
    _write_marker(marker, marking)          # before pip: a restart meanwhile sees it

    def install():
        if not update_helper.pip_lock_wait(state_dir, "ocr", AUTO_LOCK_WAIT_S, sleep):
            _write_marker(marker, last)     # nothing ran: as it was, tried at the next start
            _auto.update(state="pip_busy", holder=update_helper.pip_lock_holder(state_dir))
            log.info("OCR packages: another pip is running; trying at the next start")
            return
        python = install_command().split('" -m pip', 1)[0].strip('"')
        argv = [python, "-m", "pip", "install", "--disable-pip-version-check",
                "--no-warn-script-location", *lacking]

        def started(pid):
            _write_marker(marker, {**marking, "installing": pid})
            update_helper.pip_lock_note(state_dir, pid)
        try:
            try:
                done = _pip_run(argv, started)
                ok, detail = done.returncode == 0, (done.stderr or done.stdout)[-500:]
            except (OSError, subprocess.SubprocessError) as exc:
                ok, detail = False, f"{type(exc).__name__}: {exc}"[:500]
        finally:
            update_helper.pip_lock_release(state_dir)
        still = lacking_packages()
        ok = ok and not still
        record = {"ok": ok, "at": now(), "packages": lacking}
        if not ok:
            record["error"] = detail
        _write_marker(marker, record)
        _auto.update(state="installed" if ok else "failed", finished=time.strftime("%Y-%m-%dT%H:%M:%S"),
                     **({} if ok else {"error": detail, "missing": still}))
        (log.info if ok else log.warning)("OCR packages %s: %s", "installed" if ok else "install failed",
                                          ", ".join(lacking) if ok else detail)

    (run or (lambda fn: threading.Thread(target=fn, name="ocr-install", daemon=True).start()))(install)
    return dict(_auto)


def free_ram_gb() -> float | None:
    """Available RAM now (checked at every load: first use, after an idle unload)."""
    try:
        import psutil
        return psutil.virtual_memory().available / 1024 ** 3
    except Exception:
        return None


def physical_cores() -> int:
    try:
        import psutil
        return psutil.cpu_count(logical=False) or os.cpu_count() or 1
    except Exception:
        return os.cpu_count() or 1


def engine_choice() -> tuple[list[str], str]:
    """(engines to try, preferred first, among those installed; why the first)."""
    forced = os.environ.get(ENGINE_ENV, "").strip().lower()
    installed = [e for e in ENGINES if _has(e)]
    if _forced_onnx:
        return ([e for e in ("onnxruntime", "openvino") if e in installed],
                "openvino kept growing memory; onnxruntime until restart")
    if forced in ENGINES:
        order = [forced] + [e for e in ENGINES if e != forced]
        return [e for e in order if e in installed], f"{ENGINE_ENV}={forced}"
    if "openvino" not in installed:
        return installed, "openvino is not installed"
    free = free_ram_gb()
    if free is not None and free < MIN_FREE_GB and "onnxruntime" in installed:
        return (["onnxruntime", "openvino"],
                f"{free:.1f} GB RAM free is under {MIN_FREE_GB:g} GB: onnxruntime (about 0.2 GB) "
                f"rather than openvino (about 0.65 GB); {ENGINE_ENV}=openvino to use it anyway")
    free_text = f", {free:.1f} GB RAM free" if free is not None else ""
    return installed, f"openvino is installed{free_text}"


def engine_order() -> list[str]:
    return engine_choice()[0]


def ov_threads() -> int:
    return max(1, min(physical_cores(), OV_THREADS))


def idle_seconds() -> float:
    try:
        return max(0.0, float(os.environ.get(IDLE_ENV, IDLE_UNLOAD_S)))
    except ValueError:
        return float(IDLE_UNLOAD_S)


def rss_mb() -> float | None:
    try:
        import psutil
        return psutil.Process().memory_info().rss / 1048576
    except Exception:
        return None


def _models(cfg) -> dict:
    """{"Det": "PP-OCRv6 small", ...}; the loaded config holds enums, the file plain text."""
    def plain(value) -> str:
        return str(getattr(value, "value", value))
    return {part: f"{plain(cfg[part]['ocr_version'])} {plain(cfg[part]['model_type'])}"
            for part in ("Det", "Cls", "Rec") if part in cfg}


def _default_models() -> dict:
    """The models rapidocr will load, read off its config without importing it."""
    try:
        import yaml
        spec = importlib.util.find_spec("rapidocr")
        path = os.path.join(list(spec.submodule_search_locations)[0], "config.yaml")
        with open(path, encoding="utf-8") as f:
            return _models(yaml.safe_load(f))
    except Exception:
        return {}


def _version(name: str) -> str | None:
    from importlib import metadata
    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return None


def engine():
    """The RapidOCR engine, loading the models the first time (within the read's deadline)."""
    if native_mac():
        return _mac_vision
    if _engine is not None:
        return _engine
    if not _engine_lock.acquire(timeout=max(0.0, _remaining())):
        raise _busy("another read or a model load")
    try:
        return _load_locked()
    finally:
        _engine_lock.release()


def _load_locked():
    global _engine, _load_error
    if _engine is not None:
        return _engine
    lacking = missing()
    if lacking:
        raise OcrError(f"screen.ocr needs PaddleOCR (optional, about 240 MB; missing: "
                       f"{', '.join(lacking)}). Install it on this computer, then use "
                       f"screen.ocr again (no restart): {install_command()}")
    pending = dict(_pending_load)
    started = pending.get("started") or time.perf_counter()
    loaded, used, failures = None, None, list(pending.get("failures") or [])
    names = engine_order()
    if pending.get("name"):
        # an earlier read's load still running (or finished since): carry on from it
        names = names[names.index(pending["name"]):] if pending["name"] in names \
            else [pending["name"]]
    for name in names:
        future = pending.get("future") if pending.get("name") == name else None
        if future is None:
            future = _start_load(name)
            _pending_load.clear()
            _pending_load.update(name=name, future=future, started=started, failures=failures)
        pending = {}
        # bounded by the read's deadline: a load still running then is kept, not
        # abandoned; the next read waits on it (no second load beside it)
        concurrent.futures.wait([future], timeout=max(0.01, _remaining()))
        if not future.done():
            raise OcrError(f"the OCR models are still loading (first use can take a while); "
                           f"this read ran out of its {READ_BUDGET_S:g} s; the load carries on "
                           "and the next read uses it; try again shortly") from None
        _pending_load.clear()
        try:
            loaded = future.result()
            used = name
            break
        except Exception as exc:
            failures.append(f"{name}: {type(exc).__name__}: {exc}"[:300])
    if loaded is None:
        _load_error = "; ".join(failures) or "no engine"
        raise OcrError(f"PaddleOCR is installed but failed to load: {_load_error}. "
                       f"Reinstall: {install_command()} --force-reinstall") from None
    _engine_info["engine"] = used
    _engine_info["why"] = engine_choice()[1] if not failures else "fell back: " + failures[0][:120]
    _engine_info.pop("unloaded_at", None)
    _engine_info.pop("settings", None)
    if failures:
        _engine_info["fallback"] = failures      # e.g. openvino on a CPU without AVX2
    else:
        _engine_info.pop("fallback", None)
    try:
        models = _models({part: dict(getattr(loaded.cfg, part)) for part in ("Det", "Cls", "Rec")})
    except Exception:
        models = _default_models()
    _engine_info.update(models=models, load_ms=int((time.perf_counter() - started) * 1000))
    _engine_info["rss_after_load_mb"] = rss_mb()
    _engine_info["reads"] = 0
    _engine_info.pop("rss_baseline_mb", None)
    _engine_info.pop("ocr_growth_mb", None)
    _engine_info.pop("rss_before_read_mb", None)
    _load_error = None
    _engine = loaded
    return _engine


def build_params(name: str, kind) -> dict:
    params = {"Global.log_level": "error",
              "Global.text_score": ENGINE_MIN_SCORE,
              "Global.max_side_len": MAX_SIDE,
              "Global.use_cls": False,
              "Det.limit_type": "max", "Det.limit_side_len": DET_SIDE,
              "Rec.rec_batch_num": REC_BATCH,
              "Det.engine_type": kind, "Cls.engine_type": kind, "Rec.engine_type": kind}
    if name == "openvino":
        params.update({"EngineConfig.openvino.performance_hint": "LATENCY",
                       "EngineConfig.openvino.num_streams": 1,
                       "EngineConfig.openvino.inference_num_threads": ov_threads()})
    return params


_pending_load: dict = {}    # name, future, started, failures: a model load still running


def _start_load(name: str):
    """_build(name) on its own thread; a Future of the engine. Kept past a read's
    deadline, so a slow first load finishes and is used, not abandoned."""
    future = concurrent.futures.Future()

    def work():
        if not future.set_running_or_notify_cancel():
            return
        try:
            future.set_result(_build(name))
        except BaseException as exc:        # handed to whoever waits on it
            future.set_exception(exc)
    threading.Thread(target=work, name="OCR model load", daemon=True).start()
    return future


@contextlib.contextmanager
def read_until(until: float | None):
    """Reads on this thread end by ``until`` (time.monotonic) at the latest, and
    at most READ_BUDGET_S after each one starts (ui.wait: the command's own time)."""
    outer = getattr(_read, "until", None)
    if outer is not None or until is None:
        yield
        return
    _read.capped = until
    try:
        yield
    finally:
        _read.capped = None


def _build(name: str):
    from rapidocr import EngineType, RapidOCR
    kind = {"openvino": EngineType.OPENVINO, "onnxruntime": EngineType.ONNXRUNTIME}[name]
    return RapidOCR(params=build_params(name, kind))


def effective_settings(loaded) -> dict:
    """What the engine really runs with (OpenVINO's compiled model says; the models
    load on the first read, so this is filled after it)."""
    out = {"det_side": DET_SIDE, "rec_batch": REC_BATCH, "cls": False}
    try:
        compiled = loaded.text_det.session.session.get_compiled_model()
        for key, prop in (("performance_hint", "PERFORMANCE_HINT"), ("num_streams", "NUM_STREAMS"),
                          ("inference_num_threads", "INFERENCE_NUM_THREADS")):
            out[key] = str(compiled.get_property(prop))
    except Exception:
        pass
    return out


_last_used = 0.0
_idle_thread = None


def _watch_idle() -> None:
    """Unload the models after idle_seconds() unused: the memory goes back.
    Remembered reads (_previous, _cache) older than KEEP_READS_S go every pass,
    and all of them with the models."""
    global _engine
    while True:
        time.sleep(15)
        expire_reads()
        limit = idle_seconds()
        if not limit or _engine is None or time.monotonic() - _last_used < limit:
            continue
        import gc
        with _engine_lock:
            if _engine is None or time.monotonic() - _last_used < limit:
                continue
            before = rss_mb()
            _engine = None
            forget_reads()
            gc.collect()
            _engine_info["unloaded_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
            _engine_info["unloads"] = _engine_info.get("unloads", 0) + 1
            after = rss_mb()
            if before is not None and after is not None:
                _engine_info["last_unload"] = {"rss_before_mb": round(before), "rss_after_mb": round(after)}


def touch() -> None:
    """A read happened: keep the models; start the idle watcher once."""
    global _last_used, _idle_thread
    _last_used = time.monotonic()
    if _idle_thread is None:
        _idle_thread = threading.Thread(target=_watch_idle, name="ocr-idle", daemon=True)
        _idle_thread.start()


_forced_onnx = False       # OpenVINO kept growing after MAX_REBUILDS rebuilds


def check_memory() -> None:
    """After a read: rebuild an engine that grew RSS_GROWTH_MB since its warm-up;
    after MAX_REBUILDS, settle on onnxruntime. Only the growth measured across
    the recognitions themselves (RSS just before and just after each) counts:
    the rest of the daemon (browser, captures, other commands) grows too."""
    global _engine, _forced_onnx
    now = rss_mb()
    before = _engine_info.pop("rss_before_read_mb", None)
    if now is None:
        return
    reads = _engine_info.get("reads", 0) + 1
    _engine_info["reads"] = reads
    if reads <= WARMUP_READS:
        _engine_info["rss_baseline_mb"] = now       # the working set the first reads take
        _engine_info["ocr_growth_mb"] = 0.0
        return
    base = _engine_info.get("rss_baseline_mb")
    if base is None:
        return
    if before is None:          # not measured around a recognition: the whole process
        grown = now - base
    else:
        grown = max(0.0, _engine_info.get("ocr_growth_mb", 0.0) + now - before)
        _engine_info["ocr_growth_mb"] = grown
    if grown < RSS_GROWTH_MB:
        return
    import gc
    if not _engine_lock.acquire(timeout=max(0.0, min(ENGINE_WAIT_S, _remaining()))):
        return                  # busy: check again after the next read
    try:
        rebuilds = _engine_info.get("rebuilds", 0) + 1
        _engine_info["rebuilds"] = rebuilds
        _engine_info["last_rebuild"] = {"rss_mb": round(now), "base_mb": round(base),
                                        "ocr_growth_mb": round(grown),
                                        "at": time.strftime("%Y-%m-%dT%H:%M:%S")}
        if rebuilds >= MAX_REBUILDS and _engine_info.get("engine") == "openvino":
            _forced_onnx = True
            _engine_info["note"] = (f"openvino grew memory {rebuilds} times; onnxruntime is used "
                                    f"until the daemon restarts")
        _engine = None
    finally:
        _engine_lock.release()
    gc.collect()
    engine()


def mac_capture_warning() -> str | None:
    """On a Mac without Screen Recording, OCR only sees the menu bar: say so in the result."""
    if not host.MACOS:
        return None
    from musegadget.platforms.macos import macsession
    if macsession.screen_recording() is False:
        return ("Screen Recording is off for " + macsession.permission_owner() + ": windows read as "
                "blank, only the menu bar and desktop have text. " + macsession.PERMISSION_HINT)
    return None


def _mac_vision(rgb, return_word_box=True):
    """engine()'s stand-in on a Mac: Apple Vision on the picture the Gadget captured."""
    from musegadget.platforms.macos import mvision
    return mvision.read(rgb)


def status() -> dict:
    """For device.health and the guide's capabilities; never loads the models."""
    if native_mac():
        from musegadget.platforms.macos import mvision
        langs = mvision.languages()
        out = {"engine": "apple-vision", "available": True, "loaded": True,
               "inference": "Vision (VNRecognizeTextRequest)", "languages": langs,
               "capture": "the Gadget's own screen capture (same as screen.capture)"}
        if not any(lang.startswith("zh") for lang in langs):
            out["note"] = ("this macOS's Vision reads no Chinese (macOS 13+ does); install rapidocr and "
                           f"set {ENGINE_ENV}=onnxruntime for Chinese")
        return out
    out: dict = {"engine": "paddleocr", "available": False}
    if _auto:
        out["auto_install"] = dict(_auto)
    lacking = missing()
    if lacking:
        out.update(missing=lacking, install=install_command())
        return out
    order, why = engine_choice()
    out.update(available=True, loaded=_engine is not None,
               inference=_engine_info.get("engine") if _engine is not None else (order[0] if order else None),
               why=_engine_info.get("why") if _engine is not None else why,
               idle_unload_s=idle_seconds(),
               versions={name: _version(name) for name in ("rapidocr", *ENGINES) if _version(name)},
               models=_engine_info.get("models") or _default_models())
    if _pending_load.get("future") is not None and not _pending_load["future"].done():
        out["loading"] = {"engine": _pending_load.get("name"),
                          "seconds": round(time.perf_counter() - _pending_load.get("started", 0))}
    if not _has("openvino"):
        out["faster"] = (f"install OpenVINO for about 3.7x the speed (used when "
                         f"{MIN_FREE_GB:g} GB RAM is free): "
                         f"{install_command().rsplit(' install ', 1)[0]} install openvino")
    for key in ("load_ms", "fallback", "rebuilds", "last_rebuild", "note", "settings",
                "unloaded_at", "unloads", "last_unload", "stuck_reads", "last_stuck"):
        if key in _engine_info:
            out[key] = _engine_info[key]
    if _engine is not None:
        now, base = rss_mb(), _engine_info.get("rss_after_load_mb")
        if now is not None and base is not None:
            out["memory_mb"] = {"after_load": round(base), "now": round(now)}
            if _engine_info.get("rss_baseline_mb") is not None:
                out["memory_mb"]["after_warmup"] = round(_engine_info["rss_baseline_mb"])
            out["reads"] = _engine_info.get("reads", 0)
    if _load_error:
        out["error"] = _load_error
    return out


RECOGNIZE_TIMEOUT_S = 60.0      # one recognition; past it the engine is set aside
ENGINE_WAIT_S = RECOGNIZE_TIMEOUT_S + 15
MAX_STUCK_READS = 2             # set-aside engines still running before reads are refused
_stuck: list = []               # (thread, since) of recognitions that never returned


def _stuck_reads() -> list[dict]:
    now = time.monotonic()
    _stuck[:] = [(t, since) for t, since in _stuck if t.is_alive()]
    return [{"seconds": round(now - since)} for _t, since in _stuck]


def _set_aside(run, thread) -> None:
    """A recognition that never returned: drop its engine (the next read loads a
    fresh one) and keep count of the thread still stuck in it. Called holding
    _engine_lock."""
    global _engine
    if _engine is run:
        _engine = None
    _stuck.append((thread, time.monotonic()))
    _engine_info["stuck_reads"] = _engine_info.get("stuck_reads", 0) + 1
    _engine_info["last_stuck"] = time.strftime("%Y-%m-%dT%H:%M:%S")


def recognize(image, origin: dict, zoom: float | None = None) -> list[dict]:
    """OCR a Pillow image of the screen area at ``origin``: lines in screen pixels."""
    width, height = image.size
    if native_mac():
        return _recognize_vision(image, origin, zoom)
    factor = zoom_for(width, height, MAX_SIDE, zoom)
    if factor != 1.0:
        from PIL import Image
        image = image.resize((max(1, round(width * factor)), max(1, round(height * factor))),
                             Image.LANCZOS)
    stuck = _stuck_reads()
    if len(stuck) >= MAX_STUCK_READS:
        raise OcrError(f"OCR is stuck: {len(stuck)} earlier reads never returned (the longest "
                       f"{max(s['seconds'] for s in stuck):g} s); restart the daemon to free them")
    with _read_deadline():
        run = engine()
        touch()
        rgb = image.convert("RGB")
        if not _engine_lock.acquire(timeout=max(0.0, min(ENGINE_WAIT_S, _remaining()))):
            raise _busy("another read or a model load")
        try:
            limit = min(RECOGNIZE_TIMEOUT_S, _remaining())
            if limit < min(MIN_RECOGNIZE_S, RECOGNIZE_TIMEOUT_S):
                raise _busy("too little time left to recognize")
            # On a helper thread with a deadline: an engine that never returns would hold
            # the lock, and with it every later read, forever.
            before = rss_mb()
            try:
                out = deadline.call(lambda: run(rgb, return_word_box=True),
                                    limit, "OCR recognize")
            except deadline.Stuck as exc:
                _set_aside(run, exc.thread)
                raise OcrError(f"OCR did not finish within {limit:g} s; that engine "
                               "was set aside and the next read loads a fresh one") from None
            except Exception as exc:
                raise OcrError(f"OCR failed: {type(exc).__name__}: {exc}") from None
            if before is not None:
                _engine_info["rss_before_read_mb"] = before
            if "settings" not in _engine_info:
                _engine_info["settings"] = effective_settings(run)
        finally:
            _engine_lock.release()
        lines = build_lines(from_output(out), factor, origin)
        try:
            check_memory()
        except Exception:
            pass            # a failed rebuild shows on the next read
    return lines


def _recognize_vision(image, origin: dict, zoom: float | None) -> list[dict]:
    """recognize() on a Mac: Vision reads full resolution; zoom only enlarges small text."""
    factor = float(zoom) if zoom and zoom > 1 else 1.0
    if factor != 1.0:
        from PIL import Image
        width, height = image.size
        image = image.resize((max(1, round(width * factor)), max(1, round(height * factor))), Image.LANCZOS)
    with _read_deadline():
        limit = min(RECOGNIZE_TIMEOUT_S, _remaining())
        if limit < min(MIN_RECOGNIZE_S, RECOGNIZE_TIMEOUT_S):
            raise _busy("too little time left to recognize")
        rgb = image.convert("RGB")
        try:
            raw = deadline.call(lambda: _mac_vision(rgb), limit, "OCR recognize")
        except deadline.Stuck:
            raise OcrError(f"Vision OCR did not finish within {limit:g} s") from None
        except Exception as exc:
            raise OcrError(f"OCR failed: {type(exc).__name__}: {exc}") from None
    return build_lines(raw, factor, origin)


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
KEEP_READS_S = 120  # remembered reads (and their pixels) older than this are dropped
_cache = None       # OrderedDict: (pixels hash, how) -> (stored at, (lines, rect))
_cache_lock = threading.Lock()


def expire_reads(now: float | None = None) -> None:
    """Drop remembered reads older than KEEP_READS_S: _previous holds whole
    screen areas as pixel arrays, which should not stay for the daemon's life."""
    now = time.monotonic() if now is None else now
    with _cache_lock:
        for table in (_cache, _previous):
            if not table:
                continue
            for key in [k for k, v in table.items() if now - v[0] >= KEEP_READS_S]:
                del table[key]


def forget_reads() -> None:
    """Drop every remembered read (the models were unloaded)."""
    global _cache, _previous
    with _cache_lock:
        _cache, _previous = None, None


def _cached_read(key, compute):
    """The same pixels read the same way give the same lines, so a repeat (a wait
    loop, a second find on an unchanged screen) is answered from memory.
    (lines, rect, from_cache)."""
    import collections
    import copy
    global _cache
    with _cache_lock:
        if _cache is None:
            _cache = collections.OrderedDict()
        hit = _cache.get(key)
        if hit is not None and time.monotonic() - hit[0] < KEEP_READS_S:
            _cache.move_to_end(key)
            return (*copy.deepcopy(hit[1]), True)
    value = compute()
    with _cache_lock:
        if _cache is None:
            _cache = collections.OrderedDict()
        _cache[key] = (time.monotonic(), copy.deepcopy(value))
        _cache.move_to_end(key)
        while len(_cache) > CACHE_SIZE:
            _cache.popitem(last=False)
    return (*value, False)


def pixels_key(image) -> str:
    import hashlib
    return hashlib.blake2b(image.tobytes(), digest_size=16).hexdigest() + f"{image.size}{image.mode}"


def grab(area: dict):
    """(Pillow image, screen rect): the bare pixels, never the labelled grid
    screen.capture draws, which OCR would read as text."""
    if os.name == "nt":
        try:
            image, rect, _backend, _monitor = screen.grab_image(area)
        except screen.ScreenError as exc:
            raise OcrError(str(exc)) from None
        return image, rect
    if host.MACOS:
        from musegadget.platforms.macos import macsession, mscreen
        try:
            image, rect = mscreen.grab_image(area)
        except (macsession.MacError, screen.ScreenError) as exc:
            raise OcrError(str(exc)) from None
        return image, rect
    from musegadget.platforms.linux import xscreen, xsession
    try:
        return xscreen.grab_image(area)
    except (xsession.XError, screen.ScreenError) as exc:
        raise OcrError(str(exc)) from None


def region_param(value) -> dict | None:
    """region as {left, top, width, height}: "x,y,w,h", [x, y, w, h] or an object."""
    if value in (None, "", [], {}):
        return None
    try:
        if isinstance(value, str):
            parts = [int(float(p)) for p in value.replace(";", ",").replace(" ", ",").split(",") if p]
        elif isinstance(value, (list, tuple)):
            parts = [int(v) for v in value]
        elif isinstance(value, dict):
            parts = [int(value[a] if a in value else value[b]) for a, b in
                     (("x", "left"), ("y", "top"), ("width", "w"), ("height", "h"))]
        else:
            parts = []
    except (KeyError, TypeError, ValueError):
        parts = []
    if len(parts) != 4 or parts[2] <= 0 or parts[3] <= 0:
        raise OcrError('region must be x,y,width,height with a positive size, e.g. '
                       '"100,200,600,300", [100, 200, 600, 300] or {"x": 100, "y": 200, '
                       '"width": 600, "height": 300}')
    return {"left": parts[0], "top": parts[1], "width": parts[2], "height": parts[3]}


def crop_region(image, rect: dict, region: dict, relative: bool):
    """(image, rect) cut to ``region`` (relative to rect's corner, or screen pixels)."""
    left = region["left"] + (rect["left"] if relative else 0)
    top = region["top"] + (rect["top"] if relative else 0)
    x0, y0 = max(left, rect["left"]), max(top, rect["top"])
    x1 = min(left + region["width"], rect["left"] + rect["width"])
    y1 = min(top + region["height"], rect["top"] + rect["height"])
    if x1 <= x0 or y1 <= y0:
        where = "the window" if relative else "the screen"
        raise OcrError(f"region is outside {where} ({rect['width']}x{rect['height']} at "
                       f"{rect['left']},{rect['top']})")
    box = (x0 - rect["left"], y0 - rect["top"], x1 - rect["left"], y1 - rect["top"])
    return image.crop(box), {"left": x0, "top": y0, "width": x1 - x0, "height": y1 - y0}


def area_params(params: dict) -> tuple[dict, dict | None, bool]:
    """(what to grab, region to cut from it, region relative to a window)."""
    region = region_param(params.get("region"))
    area = {k: v for k, v in params.items() if k not in ("rotate", "vertical", "grid", "region")}
    if region is None:
        return area, None, False
    if any(params.get(k) is not None for k in ("x", "y", "width", "height")):
        raise OcrError("give region or x/y/width/height, not both")
    if params.get("window") not in (None, ""):
        return area, region, True
    # Plain screen pixels: grab just that rectangle.
    area.update({"x": region["left"], "y": region["top"],
                 "width": region["width"], "height": region["height"]})
    return area, None, False


# Partial re-reads: the last pixels and lines of each area, so a read where only
# part of the area changed recognizes just that part.
PARTIAL_KEEP = 3
PARTIAL_MAX_SHARE = 0.5     # re-read the whole area when more than this changed
CHANGE_LEVEL = 24           # a channel moving less than this is not a change
CHANGE_MARGIN = 8
_previous = None            # OrderedDict: (rect, zoom) -> (stored at, pixels array, lines)


def changed_box(before, after, level: int = CHANGE_LEVEL):
    """(x0, y0, x1, y1) around the pixels that changed between two same-size
    arrays (height x width x channels), or None when none did."""
    import numpy
    diff = numpy.abs(before.astype(numpy.int16) - after.astype(numpy.int16))
    if diff.ndim == 3:
        diff = diff.max(axis=2)
    mask = diff >= level
    rows = numpy.flatnonzero(mask.any(axis=1))
    if rows.size == 0:
        return None
    cols = numpy.flatnonzero(mask.any(axis=0))
    return int(cols[0]), int(rows[0]), int(cols[-1]) + 1, int(rows[-1]) + 1


def grow_box(box, lines: list[dict], rect: dict, margin: int = CHANGE_MARGIN):
    """The changed box (image pixels) grown by a margin and over every old line it
    touches, so a line is either kept whole or read again whole."""
    width, height = rect["width"], rect["height"]
    x0, y0, x1, y1 = (max(0, box[0] - margin), max(0, box[1] - margin),
                      min(width, box[2] + margin), min(height, box[3] + margin))
    while True:
        grown = (x0, y0, x1, y1)
        for line in lines:
            r = line["rect"]
            lx0, ly0 = r["left"] - rect["left"], r["top"] - rect["top"]
            lx1, ly1 = lx0 + r["width"], ly0 + r["height"]
            if lx0 < x1 and lx1 > x0 and ly0 < y1 and ly1 > y0:
                x0, y0 = max(0, min(x0, lx0 - margin)), max(0, min(y0, ly0 - margin))
                x1, y1 = min(width, max(x1, lx1 + margin)), min(height, max(y1, ly1 + margin))
        if (x0, y0, x1, y1) == grown:
            return grown


def outside(line: dict, box, rect: dict) -> bool:
    r = line["rect"]
    lx0, ly0 = r["left"] - rect["left"], r["top"] - rect["top"]
    return (lx0 + r["width"] <= box[0] or lx0 >= box[2]
            or ly0 + r["height"] <= box[1] or ly0 >= box[3])


def _partial_read(image, rect, zoom, timing):
    """Lines for this area, recognizing only what changed since its last read;
    None when there is no usable earlier read."""
    import collections
    import copy
    import numpy
    global _previous
    key = (tuple(sorted(rect.items())), zoom)
    pixels = numpy.asarray(image.convert("RGB"))
    with _cache_lock:
        if _previous is None:
            _previous = collections.OrderedDict()
        stored = _previous.get(key)
    before = None
    if stored is not None and time.monotonic() - stored[0] < KEEP_READS_S:
        before = stored[1:]
    lines = None
    if before is not None and before[0].shape == pixels.shape:
        box = changed_box(before[0], pixels)
        if box is None:
            lines = copy.deepcopy(before[1])
            timing["cached"] = True
        else:
            box = grow_box(box, before[1], rect)
            share = (box[2] - box[0]) * (box[3] - box[1]) / float(rect["width"] * rect["height"])
            if share <= PARTIAL_MAX_SHARE:
                # Same scale as the whole area would get, so text reads the same.
                factor = zoom_for(rect["width"], rect["height"], MAX_SIDE, zoom)
                part = recognize(image.crop(box), {"left": rect["left"] + box[0],
                                                   "top": rect["top"] + box[1]}, factor)
                kept = [line for line in copy.deepcopy(before[1]) if outside(line, box, rect)]
                lines = sorted(kept + part, key=lambda l: (l["rect"]["top"], l["rect"]["left"]))
                timing["partial"] = {"left": rect["left"] + box[0], "top": rect["top"] + box[1],
                                     "width": box[2] - box[0], "height": box[3] - box[1]}
                timing["lines_kept"] = len(kept)
    if lines is None:
        lines = recognize(image, rect, zoom)
    remember_read(key, pixels, lines)
    return lines


def remember_read(key, pixels, lines) -> None:
    import collections
    import copy
    global _previous
    with _cache_lock:
        if _previous is None:
            _previous = collections.OrderedDict()
        _previous[key] = (time.monotonic(), pixels, copy.deepcopy(lines))
        _previous.move_to_end(key)
        while len(_previous) > PARTIAL_KEEP:
            _previous.popitem(last=False)


def read_area(params: dict, timing: dict | None = None) -> tuple[list[dict], dict]:
    """OCR the screen area the params name; (lines, rect)."""
    zoom = zoom_param(params.get("zoom"))
    try:
        degrees = ocr_layout.rotation_param(params.get("rotate"))
    except ocr_layout.LayoutError as exc:
        raise OcrError(str(exc)) from None
    vertical = bool(params.get("vertical"))
    if vertical and degrees:
        raise OcrError("give rotate or vertical, not both")
    area, region, relative = area_params(params)
    with _read_deadline():
        return _read_area(params, timing, zoom, degrees, vertical, area, region, relative)


def _read_area(params, timing, zoom, degrees, vertical, area, region, relative):
    engine()            # not installed: say so before capturing anything
    started = time.perf_counter()
    image, rect = grab(area)
    if region is not None:
        image, rect = crop_region(image, rect, region, relative)
    if timing is not None:
        timing["capture_ms"] = int((time.perf_counter() - started) * 1000)
    if params.get("cache", True) is False:
        return _recognize_area(image, rect, zoom, degrees, vertical)
    key = (pixels_key(image), tuple(sorted(rect.items())), zoom, degrees, vertical)
    scratch: dict = {}
    if degrees or vertical:
        compute = lambda: _recognize_area(image, rect, zoom, degrees, vertical)  # noqa: E731
    else:
        compute = lambda: (_partial_read(image, rect, zoom, scratch), rect)      # noqa: E731
    lines, rect, hit = _cached_read(key, compute)
    if timing is not None:
        if hit:
            timing["cached"] = True
        else:
            timing.update(scratch)
    return lines, rect


def _recognize_area(image, rect, zoom, degrees, vertical):
    if vertical:
        import numpy
        try:
            rows, slots, row_h = ocr_layout.vertical_layout(
                numpy.asarray(image.convert("L"), dtype=numpy.float32))
        except ocr_layout.LayoutError as exc:
            raise OcrError(str(exc)) from None
        lines = recognize(rows, {"left": 0, "top": 0}, zoom)
        return ocr_layout.map_vertical(lines, slots, row_h, rect), rect
    if degrees:
        upright = ocr_layout.turn_upright(image, degrees)
        lines = recognize(upright, {"left": 0, "top": 0}, zoom)
        return ocr_layout.unturn_lines(lines, degrees, image.size[0], image.size[1], rect), rect
    return recognize(image, rect, zoom), rect


def ocr(params: dict) -> dict:
    find = params.get("find")
    if find is not None and (not isinstance(find, str) or not find.strip()):
        raise OcrError("find must be non-empty text")
    max_lines = max(1, min(int(params.get("max_lines") or DEFAULT_LINES), MAX_LINES))
    min_score = score_param(params.get("min_score"))
    timing: dict = {}
    started = time.perf_counter()
    lines, rect = read_area(params, timing)
    if not timing.get("cached"):
        timing["ocr_ms"] = int((time.perf_counter() - started) * 1000) - timing.get("capture_ms", 0)
    result = select(lines, find, bool(params.get("words")), max_lines,
                    fuzzy=params.get("fuzzy", True) is not False, min_score=min_score)
    add_refs(result["lines"], find)
    result["area"] = rect
    result["score_source"] = SCORE_SOURCE_VISION if native_mac() else SCORE_SOURCE_RAPIDOCR
    result.update(timing)
    if native_mac():
        result["inference"] = "apple-vision"
        warning = mac_capture_warning()
        if warning:
            result["warning"] = warning
    elif _engine_info.get("engine"):
        result["inference"] = _engine_info["engine"]
    return result


OPERATIONS = {"screen.ocr": ocr}
