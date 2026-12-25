"""``trigger.*`` on an Android phone: the conditions and steps the phone has.

The running trigger, its registry, ``keep`` and ``notify`` are the shared
ones in ``triggers``; this module gives the phone's conditions (read
through the app, ``droid``) and a runner that acts by gesture and key.

Conditions (``when``):

- element: an accessibility node matching text/desc/id/class appears
- window: a window whose title or app package matches is on screen
- pixel / change: as on the PC, read from screenshots (the system allows
  about three a second)
- foreground: an app or screen comes to the front (event)
- notification: a notification or toast is posted (event)
- file: something changes in a folder (inotify)
"""

from __future__ import annotations

import base64
import threading
import time

from musegadget import inputlock, pixels, sequence, triggers
from musegadget.platforms.android import droid, droidcmds
from musegadget.platforms.android.droid import DroidError
from musegadget.raw_input import InputError
from musegadget.triggers import TriggerError

CONDITIONS = ("element", "window", "pixel", "change", "foreground", "notification", "file")
SHOT_MS = 350           # the system refuses screenshots closer together than ~333 ms
DEFAULT_INTERVAL_MS = {"element": 200, "window": 200, "pixel": 500, "change": 500,
                       "foreground": 100, "notification": 100, "file": 200}
MIN_INTERVAL_MS = {"element": 50, "window": 50, "pixel": SHOT_MS, "change": SHOT_MS,
                   "foreground": 20, "notification": 20, "file": 20}
CHANGE_SIDE = 160       # change compares the area shrunk to at most this many px a side
STEP_KINDS = ("tap", "double", "long", "swipe", "drag", "key", "type", "wait")
_POINTER = ("tap", "double", "long", "swipe", "drag")
_STEP_FIELDS = {
    "tap": {"x", "y", "duration_ms"}, "double": {"x", "y", "duration_ms"},
    "long": {"x", "y", "duration_ms"},
    "swipe": {"x", "y", "end_x", "end_y", "duration_ms"},
    "drag": {"x", "y", "end_x", "end_y", "duration_ms"},
    "key": {"keys"}, "type": {"text"}, "wait": {"ms"},
}
_COMMON = {"do", "repeat", "gap_ms"}

_START = triggers.SPECS["trigger.start"]
SPECS = {
    "trigger.start": {
        "description": (
            "Watch the phone and react the moment a condition holds (no round trip). "
            "when = element (a node by text/desc/id/class_name appears), window (a window "
            "whose title or package matches is on screen), pixel (x, y, color; no color = "
            "any change), change (area x/y/width/height); events: foreground (an app or "
            "screen comes to front), notification (a notification or toast is posted), file "
            "(path changes). pixel/change read screenshots (Android 11+, at most ~3 a "
            "second). steps = tap/double/long/swipe/drag (x, y, end_x, end_y, "
            "duration_ms), key (keys as for input.keyboard), type (text), wait (ms), each "
            "with repeat and gap_ms; pointer steps without x/y act on the matched point; no "
            "steps = just record. Runs in the background until max_fires, duration_ms or "
            "trigger.stop; wait=true returns when done; keep=true has no time limit and "
            "starts again with the app."
        ),
        "required": {"when": {"type": "string", "description": "/".join(CONDITIONS) + "."}},
        "optional": {
            "steps": {"type": "array", "description": "Step objects: {do, x, y, end_x, end_y, duration_ms, keys, text, ms, repeat, gap_ms}."},
            **{k: _START["optional"][k] for k in ("notify", "notify_chat", "notify_account", "notify_gap_ms")},
            "x": {"type": "integer", "description": "pixel point, or area left edge (screen px)."},
            "y": {"type": "integer", "description": "pixel point, or area top edge."},
            "width": {"type": "integer", "description": "Area width."},
            "height": {"type": "integer", "description": "Area height."},
            "text": {"type": "string", "description": "element: text substring; notification: text the notification must contain."},
            "desc": {"type": "string", "description": "element: content description substring."},
            "id": {"type": "string", "description": "element: view id, e.g. com.app:id/send or send."},
            "class_name": {"type": "string", "description": "element: class substring; foreground: screen (activity) class substring."},
            "package": {"type": "string", "description": "element/foreground/notification: only this app (package substring)."},
            "clickable": {"type": "boolean", "description": "element: only nodes that can be clicked."},
            "window": {"type": "string", "description": "window: title or package substring."},
            "path": _START["optional"]["path"],
            "recursive": _START["optional"]["recursive"],
            "pattern": _START["optional"]["pattern"],
            "events": _START["optional"]["events"],
            "color": _START["optional"]["color"],
            "tolerance": _START["optional"]["tolerance"],
            "gone": {"type": "boolean", "description": "Fire on the opposite: element/window gone, color not matching."},
            **{k: _START["optional"][k] for k in ("fire", "cooldown_ms")},
            "interval_ms": {"type": "integer", "description": "Time between checks. Default 200 element/window/file, 500 pixel/change (min 350), 100 foreground/notification."},
            **{k: _START["optional"][k] for k in ("max_fires", "duration_ms", "wait")},
            "keep": {"type": "boolean", "description": "No time limit (duration_ms ignored); saved on the phone and started again with the app until trigger.stop or max_fires. Retried every 30 s to 10 min while it cannot start."},
            **{k: _START["optional"][k] for k in ("scale", "origin_x", "origin_y")},
        },
        "timeout_ms": _START["timeout_ms"],
    },
    "trigger.list": triggers.SPECS["trigger.list"],
    "trigger.stop": triggers.SPECS["trigger.stop"],
    "message.send": triggers.SPECS["message.send"],
    "message.inbox": triggers.SPECS["message.inbox"],
}


def _call(op: str, **args) -> dict:
    try:
        return droid.call(op, **args)
    except DroidError as exc:
        raise TriggerError(str(exc)) from None


def _center(bounds) -> tuple[int, int] | None:
    if not bounds or len(bounds) != 4:
        return None
    left, top, right, bottom = bounds
    return (left + right) // 2, (top + bottom) // 2


def _has(haystack, needle) -> bool:
    return str(needle).casefold() in str(haystack or "").casefold()


# ---------------------------------------------------------------------------
# Conditions
# ---------------------------------------------------------------------------

class Element:
    rebases = False
    KEYS = ("text", "desc", "id", "class_name")

    def __init__(self, params: dict, find=None) -> None:
        self.criteria = {k: params[k] for k in self.KEYS + ("package", "clickable")
                         if params.get(k) not in (None, "")}
        if not any(k in self.criteria for k in self.KEYS):
            raise TriggerError("element needs text, desc, id and/or class_name")
        self.gone = bool(params.get("gone"))
        self.find = find or self._find

    def _find(self):
        # keep=False: a check must not replace the refs Muse got from ui.tree/ui.find.
        nodes = _call("find", max=1, keep=False, **self.criteria).get("nodes") or []
        return nodes[0] if nodes else None

    def check(self):
        node = self.find()
        if node is None:
            return self.gone, None, {}
        detail = {k: node[k] for k in ("text", "desc", "id", "class") if node.get(k)}
        return not self.gone, _center(node.get("bounds")), detail

    def summary(self) -> dict:
        return dict(self.criteria)


class Window:
    rebases = False

    def __init__(self, params: dict, windows=None) -> None:
        self.match = str(params.get("window") or "").strip()
        if not self.match:
            raise TriggerError("window needs window (title or package substring)")
        self.gone = bool(params.get("gone"))
        self.windows = windows or (lambda: _call("windows").get("windows") or [])

    def check(self):
        for window in self.windows():
            if _has(window.get("title"), self.match) or _has(window.get("package"), self.match):
                return not self.gone, _center(window.get("bounds")), {
                    k: window[k] for k in ("id", "title", "package", "type") if window.get(k) is not None}
        return self.gone, None, {}

    def summary(self) -> dict:
        return {"window": self.match}


def read_area(left: int, top: int, width: int, height: int, side: int | None = None) -> bytes:
    """A screen area as BGRA bytes (shrunk to ``side`` px a side when given)."""
    got = _call("pixels", area={"x": left, "y": top, "width": width, "height": height},
                max_side=side or max(width, height))
    return base64.b64decode(got["data_b64"])


def _no_window(_params):
    raise TriggerError("on the phone, watch an area: give x, y, width, height")


def pixel(params: dict) -> triggers.Pixel:
    return triggers.Pixel(params, read=lambda x, y: pixels.pixel_at(read_area(x, y, 1, 1), 1, 0, 0))


def change(params: dict) -> triggers.Change:
    return triggers.Change(params, find_window=_no_window,
                           grab=lambda left, top, w, h: read_area(left, top, w, h, CHANGE_SIDE))


class Events(triggers._Event):
    """foreground / notification: the app's accessibility events since the last check."""

    def __init__(self, params: dict, kind: str, source=None) -> None:
        self._no_gone(params, kind)
        self.kind = kind
        self.package = params.get("package") or None
        self.class_name = params.get("class_name") or None if kind == "foreground" else None
        self.text = params.get("text") or None if kind == "notification" else None
        self.source = source or (lambda after: _call("events", after=after))
        self.seq = int(self.source(-1).get("seq") or 0)    # only what happens from now on
        self.front = None

    def _matches(self, event: dict) -> bool:
        if self.package and not _has(event.get("package"), self.package):
            return False
        if self.class_name and not _has(event.get("class"), self.class_name):
            return False
        if self.text and not any(_has(event.get(k), self.text) for k in ("text", "title", "body")):
            return False
        return True

    def check(self):
        got = self.source(self.seq)
        self.seq = int(got.get("seq") or self.seq)
        hits = []
        for event in got.get("events") or ():
            if self.kind == "foreground":
                if event.get("kind") != "window":
                    continue
                front = (event.get("package"), event.get("class"))
                if front == self.front:
                    continue            # the same screen again (it redraws)
                self.front = front
            elif event.get("kind") != "notification":
                continue
            if self._matches(event):
                hits.append(event)
        if not hits:
            return False, None, {}
        detail = {"events": hits[-triggers.MAX_EVENTS:]}
        if got.get("lost"):
            detail["lost"] = got["lost"]
        return True, None, detail

    def summary(self) -> dict:
        return {k: v for k, v in (("package", self.package), ("class_name", self.class_name),
                                  ("text", self.text)) if v}


def make_condition(params: dict):
    when = str(params.get("when") or "").lower()
    if when not in CONDITIONS:
        raise TriggerError(f"when must be one of {', '.join(CONDITIONS)} on the phone")
    try:
        if when in ("foreground", "notification"):
            return Events(params, when)
        return {"element": Element, "window": Window, "pixel": pixel, "change": change,
                "file": triggers.File}[when](params)
    except pixels.PixelError as exc:
        raise TriggerError(str(exc)) from None


# ---------------------------------------------------------------------------
# Steps
# ---------------------------------------------------------------------------

def _whole(step: dict, key: str, low: int, high: int, default, where: str):
    value = step.get(key, default)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != int(value):
        raise TriggerError(f"{where}: {key} must be a whole number")
    if not low <= int(value) <= high:
        raise TriggerError(f"{where}: {key} must be {low}..{high}")
    return int(value)


def _xy(step: dict, prefix: str, scale, origin_x, origin_y, where: str):
    x, y = step.get(prefix + "x"), step.get(prefix + "y")
    if x is None and y is None:
        return None
    if x is None or y is None or any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in (x, y)):
        raise TriggerError(f"{where}: give both {prefix}x and {prefix}y as numbers")
    try:
        return droidcmds.raw_input.to_screen_point(x, y, scale, origin_x or 0, origin_y or 0)
    except InputError as exc:
        raise TriggerError(f"{where}: {exc}") from None


def parse_steps(raw, scale=None, origin_x=0, origin_y=0) -> list[dict]:
    """Validate the phone's steps; coordinates come back as screen pixels."""
    if not isinstance(raw, list) or not raw:
        raise TriggerError("steps must be a non-empty array of step objects")
    if len(raw) > sequence.MAX_STEPS:
        raise TriggerError(f"too many steps ({len(raw)}, max {sequence.MAX_STEPS})")
    steps, actions, waited, typed = [], 0, 0, 0
    for index, step in enumerate(raw):
        where = f"step {index}"
        if not isinstance(step, dict):
            raise TriggerError(f"{where}: must be an object like {{\"do\": \"tap\"}}")
        kind = str(step.get("do") or "").lower()
        if kind not in STEP_KINDS:
            raise TriggerError(f"{where}: do must be one of {', '.join(STEP_KINDS)}")
        unknown = set(step) - _COMMON - _STEP_FIELDS[kind]
        if unknown:
            raise TriggerError(f"{where}: {kind} does not take {', '.join(sorted(unknown))}")
        out = {"do": kind,
               "repeat": _whole(step, "repeat", 1, sequence.MAX_REPEAT, 1, where),
               "gap_ms": _whole(step, "gap_ms", 0, sequence.MAX_TOTAL_WAIT_MS, 0, where)}
        if kind in _POINTER:
            out["point"] = _xy(step, "", scale, origin_x, origin_y, where)
            out["duration_ms"] = _whole(step, "duration_ms", 1, droidcmds.MAX_GESTURE_MS, None, where)
            if kind in ("swipe", "drag"):
                out["end"] = _xy(step, "end_", scale, origin_x, origin_y, where)
                if out["end"] is None:
                    raise TriggerError(f"{where}: {kind} needs end_x and end_y")
        elif kind == "key":
            key = str(step.get("keys") or "").strip().lower()
            if key not in droidcmds._KEYS:
                raise TriggerError(f"{where}: keys must be one of {', '.join(droidcmds._KEYS)}")
            out["keys"] = key
        elif kind == "type":
            if not isinstance(step.get("text"), str) or not step["text"]:
                raise TriggerError(f"{where}: type needs text")
            if len(step["text"]) > sequence.uia.MAX_TEXT_CHARS:
                raise TriggerError(f"{where}: text too long (max {sequence.uia.MAX_TEXT_CHARS} chars)")
            out["text"] = step["text"]
            typed += len(step["text"]) * out["repeat"]
            waited += sequence.typing_ms(step["text"], windows=False, android=True) * out["repeat"]
        else:
            out["ms"] = _whole(step, "ms", 0, sequence.MAX_TOTAL_WAIT_MS, 0, where)
            waited += out["ms"] * out["repeat"]
        actions += out["repeat"]
        waited += out["gap_ms"] * (out["repeat"] - 1)
        steps.append(out)
    if actions > sequence.MAX_ACTIONS:
        raise TriggerError(f"too many actions in total ({actions}, max {sequence.MAX_ACTIONS})")
    try:
        sequence.check_budget(typed, waited)
    except InputError as exc:
        raise TriggerError(str(exc)) from None
    return steps


class Runner:
    """Runs parsed steps by gesture and key; a gesture holds nothing afterwards."""

    def __init__(self, touch=None, keyboard=None) -> None:
        self.touch = touch or droidcmds.touch
        self.keyboard = keyboard or droidcmds.keyboard
        self.released: list[str] = []

    def run(self, steps: list[dict], match=None, stop=None) -> int:
        stop = stop or threading.Event()
        sent = 0
        limit = time.monotonic() + sequence.RUN_LIMIT_S
        with inputlock.stop_when(limit, stop):
            for index, step in enumerate(steps):
                for turn in range(step["repeat"]):
                    if stop.is_set():
                        return sent
                    if turn and step["gap_ms"] and stop.wait(step["gap_ms"] / 1000):
                        return sent
                    try:
                        if time.monotonic() >= limit:
                            raise TriggerError(f"stopped: the steps ran past {sequence.RUN_LIMIT_S:g} s")
                        self._one(step, match, stop)
                    except (DroidError, TriggerError) as exc:
                        raise TriggerError(f"step {index} ({step['do']}): {exc}") from None
                    sent += 1
        return sent

    def _one(self, step: dict, match, stop) -> None:
        kind = step["do"]
        if kind == "wait":
            stop.wait(step["ms"] / 1000)
        elif kind == "key":
            self.keyboard({"keys": step["keys"]})
        elif kind == "type":
            self.keyboard({"text": step["text"]})
        else:
            point = step["point"] or match
            if point is None:
                raise TriggerError("no x/y and nothing matched to act on")
            params = {"action": kind, "x": point[0], "y": point[1], "duration_ms": step["duration_ms"]}
            if step.get("end"):
                params.update(end_x=step["end"][0], end_y=step["end"][1])
            self.touch({k: v for k, v in params.items() if v is not None})

    def release(self) -> list[str]:
        return []
