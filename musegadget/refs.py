"""Short numbers ("refs") for what ui.find, ui.tree, ui.element_at and
screen.ocr report, so Muse can act on a thing by its number.

The table lives in the daemon. A control keeps the same ref for as long
as UI Automation reports it with the same runtime id, so finding it twice
gives the same number; refs are never reused for something else. COM
objects are bound to the thread that made them, so an entry stores how to
find the element again (its window, runtime id, type, id and name), never
the object itself. OCR text gets a ref too: its screen box, or the ref of
the control it sits on when that control was reported moments before.

Pure Python: the UI Automation side (resolving a ref) is in ``uia``.
"""

from __future__ import annotations

import contextlib
import threading
import time
from collections import OrderedDict

MAX_ENTRIES = 5000
TEXT_ON_CONTROL_S = 60      # OCR text joins a control reported this recently
MIN_IOU = 0.5


_QUIET = threading.local()


@contextlib.contextmanager
def quiet():
    """Tree reads on this thread hand out nothing: a ref already known keeps its number
    and what it looked like when it was handed out (its stale check is untouched), an
    element seen for the first time gets no ref (0). ui.act settle=true reads the screen
    this way, so the refs Muse holds and their stale checks stay as they were."""
    before = getattr(_QUIET, "on", False)
    _QUIET.on = True
    try:
        yield
    finally:
        _QUIET.on = before


def is_quiet() -> bool:
    return bool(getattr(_QUIET, "on", False))


def ref_param(value) -> int | None:
    """The ``ref`` parameter as an int, None when absent; ValueError if bad."""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ValueError("ref must be a number from ui.find, ui.tree or screen.ocr")
    try:
        number = int(str(value).strip().lstrip("#"))
    except ValueError:
        raise ValueError("ref must be a number from ui.find, ui.tree or screen.ocr") from None
    if number <= 0:
        raise ValueError("ref must be a number from ui.find, ui.tree or screen.ocr")
    return number


def box(rect: dict) -> tuple[int, int, int, int]:
    """left, top, right, bottom of a rect given with right/bottom or width/height."""
    left, top = int(rect.get("left", 0)), int(rect.get("top", 0))
    right = rect.get("right")
    bottom = rect.get("bottom")
    right = int(right) if right is not None else left + int(rect.get("width", 0))
    bottom = int(bottom) if bottom is not None else top + int(rect.get("height", 0))
    return left, top, right, bottom


def overlap(a: dict, b: dict) -> tuple[float, float]:
    """(IoU of the two rects, share of ``a`` that lies inside ``b``)."""
    al, at, ar, ab = box(a)
    bl, bt, br, bb = box(b)
    width = max(0, min(ar, br) - max(al, bl))
    height = max(0, min(ab, bb) - max(at, bt))
    inter = width * height
    area_a = max(0, ar - al) * max(0, ab - at)
    area_b = max(0, br - bl) * max(0, bb - bt)
    union = area_a + area_b - inter
    return (inter / union if union else 0.0), (inter / area_a if area_a else 0.0)


def squash(text: str) -> str:
    return "".join((text or "").split()).lower()


def text_matches_control(text: str, name: str) -> bool:
    """OCR of a control shows its name, give or take spaces and truncation."""
    text, name = squash(text), squash(name)
    return bool(text and name) and (text in name or name in text)


def center(rect: dict) -> dict:
    left, top, right, bottom = box(rect)
    return {"x": (left + right) // 2, "y": (top + bottom) // 2}


class Table:
    """ref -> entry, oldest evicted first once MAX_ENTRIES is reached."""

    def __init__(self, max_entries: int = MAX_ENTRIES, clock=time.monotonic) -> None:
        self._entries: OrderedDict[int, dict] = OrderedDict()
        self._keys: dict[tuple, int] = {}
        self._next = 1
        self._max = max_entries
        self._clock = clock
        self._lock = threading.Lock()

    def _store(self, key: tuple | None, entry: dict) -> int:
        if is_quiet():
            with self._lock:
                return (self._keys.get(key) if key else None) or 0
        with self._lock:
            ref = self._keys.get(key) if key else None
            if ref is None:
                ref, self._next = self._next, self._next + 1
                if key:
                    self._keys[key] = ref
            entry["key"] = key
            entry["time"] = self._clock()
            self._entries[ref] = entry
            self._entries.move_to_end(ref)
            while len(self._entries) > self._max:
                _old, dropped = self._entries.popitem(last=False)
                if dropped.get("key"):
                    self._keys.pop(dropped["key"], None)
            return ref

    def add_element(self, props: dict, window: int, type_name: str = "") -> int:
        """The ref for a control (same runtime id in the same window: same ref)."""
        runtime_id = tuple(props.get("runtime_id") or ())
        key = ("element", int(window or 0), runtime_id) if runtime_id else None
        return self._store(key, {
            "kind": "element", "window": int(window or 0), "runtime_id": runtime_id,
            "name": props.get("name") or "", "control_type": props.get("control_type"),
            "automation_id": props.get("automation_id") or "", "type_name": type_name,
            "rect": dict(props.get("rect") or {}),
        })

    def add_text(self, text: str, rect: dict) -> int:
        """The ref for OCR text: the control it sits on if one was just
        reported (IoU >= MIN_IOU, or the text inside it and naming it),
        else a ref of its own."""
        now = self._clock()
        recent = []
        with self._lock:            # newest last: stop at the first one too old
            for ref, entry in reversed(self._entries.items()):
                if now - entry["time"] > TEXT_ON_CONTROL_S:
                    break
                if entry["kind"] == "element":
                    recent.append((ref, entry))
        best, best_score = None, 0.0
        for ref, entry in recent:
            iou, inside = overlap(rect, entry["rect"])
            named = text_matches_control(text, entry["name"])
            if iou >= MIN_IOU and (named or not entry["name"]):
                score = 1 + iou
            elif inside >= 0.9 and named:
                score = inside
            else:
                continue
            if score > best_score:
                best, best_score = ref, score
        if best is not None:
            return best
        left, top, right, bottom = box(rect)
        return self._store(("text", squash(text), left, top, right, bottom), {
            "kind": "text", "text": text,
            "rect": {"left": left, "top": top, "right": right, "bottom": bottom},
        })

    def get(self, ref: int) -> dict | None:
        with self._lock:
            entry = self._entries.get(ref)
            return dict(entry) if entry else None

    def touch(self, ref: int, props: dict) -> None:
        """Remember what an element ref resolved to now: its name and rect,
        and, when the app re-created it, its new runtime id and id, so the
        next lookup is direct and ui.find reports it under this same ref."""
        with self._lock:
            entry = self._entries.get(ref)
            if not entry or entry["kind"] != "element":
                return
            entry["name"] = props.get("name") or ""
            entry["rect"] = dict(props.get("rect") or {})
            entry["automation_id"] = props.get("automation_id") or ""
            runtime_id = tuple(props.get("runtime_id") or ())
            if runtime_id and runtime_id != entry["runtime_id"]:
                key = ("element", entry["window"], runtime_id)
                if key not in self._keys:
                    if entry.get("key"):
                        self._keys.pop(entry["key"], None)
                    self._keys[key] = ref
                    entry["key"], entry["runtime_id"] = key, runtime_id
            entry["time"] = self._clock()
            self._entries.move_to_end(ref)

    def recent(self, count: int = 10) -> list[str]:
        """Short labels of the newest refs, for error messages."""
        with self._lock:
            items = list(self._entries.items())[-count:]
        labels = []
        for ref, entry in reversed(items):
            if entry["kind"] == "text":
                labels.append(f"{ref} text {entry['text'][:20]!r}")
            else:
                labels.append(f"{ref} {entry.get('type_name') or 'element'} {entry['name'][:20]!r}")
        return labels


TABLE = Table()
