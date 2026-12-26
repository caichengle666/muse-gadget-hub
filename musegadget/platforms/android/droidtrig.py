"""``trigger.*`` on an Android phone: the conditions and steps the phone has.

The running trigger, its registry, ``keep`` and ``notify`` are the shared
ones in ``triggers``; this module gives the phone's conditions (read
through the app, ``droid``) and a runner that acts by gesture and key.

Conditions (``when``):

- element: an accessibility node matching text/desc/id/class appears
- window: a window whose title or app package matches is on screen
- pixel / change: as on the PC, read from screenshots (the system allows
  about three a second)
- text: OCR of the screen (or an area) finds a text (droidvision)
- image: a saved template (or a piece cut from the screen) shows
- foreground: an app or screen comes to the front (event)
- notification: a notification or toast is posted (event)
- file: something changes in a folder (inotify)
"""

from __future__ import annotations

import base64
import threading

from musegadget import pixels, triggers
from musegadget.platforms.android import droid
from musegadget.platforms.android.droid import DroidError
from musegadget.raw_input import InputError
from musegadget.triggers import TriggerError

CONDITIONS = ("element", "window", "pixel", "change", "text", "image", "foreground", "notification", "file")
SHOT_MS = 350           # the system refuses screenshots closer together than ~333 ms
DEFAULT_INTERVAL_MS = {"element": 200, "window": 200, "pixel": 500, "change": 500,
                       "text": 1000, "image": 500, "foreground": 100, "notification": 100, "file": 200}
MIN_INTERVAL_MS = {"element": 50, "window": 50, "pixel": SHOT_MS, "change": SHOT_MS,
                   "text": SHOT_MS, "image": SHOT_MS, "foreground": 20, "notification": 20, "file": 20}
CHANGE_SIDE = 160       # change compares the area shrunk to at most this many px a side
_START = triggers.SPECS["trigger.start"]
SPECS = {
    "trigger.start": {
        "description": (
            "Watch the phone and react the moment a condition holds (no round trip). "
            "when = element (a node by text/desc/id/class_name appears), window (a window "
            "whose title or package matches is on screen), pixel (x, y, color; no color = "
            "any change), change (area x/y/width/height), text (OCR finds text, optionally in an "
            "area), image (a saved template, or template_rect cut now, shows); events: foreground "
            "(an app or screen comes to front), notification (a notification or toast is posted), "
            "file (path changes). pixel/change/text/image read screenshots (Android 11+, at most "
            "~3 a second). steps as for input.sequence on the phone: tap/double/long/swipe/drag "
            "(x, y or ref, end_x, end_y, duration_ms), key (keys), type (text), wait (ms), launch "
            "(package/name/uri), act (find_text/ref, action, text), each with repeat, gap_ms, "
            "window and expect; pointer steps without x/y act on the matched point; no "
            "steps = just record. Runs in the background until max_fires, duration_ms or "
            "trigger.stop; wait=true returns when done; keep=true has no time limit and "
            "starts again with the app."
        ),
        "required": {"when": {"type": "string", "description": "/".join(CONDITIONS) + "."}},
        "optional": {
            "steps": {"type": "array", "description": "Step objects as for input.sequence: {do, x, y, ref, end_x, end_y, duration_ms, keys, text, ms, package, find_text, action, repeat, gap_ms, window, expect}."},
            **{k: _START["optional"][k] for k in ("notify", "notify_chat", "notify_account", "notify_gap_ms")},
            "x": {"type": "integer", "description": "pixel point, or area left edge (change/text/image, screen px)."},
            "y": {"type": "integer", "description": "pixel point, or area top edge."},
            "width": {"type": "integer", "description": "Area width."},
            "height": {"type": "integer", "description": "Area height."},
            "text": {"type": "string", "description": "element: text substring; text: what OCR must find; notification: text the notification must contain."},
            "template": {"type": "string", "description": "image: a saved template's name (screen.find_image save_as) or a picture path on the phone."},
            "template_rect": {"type": "object", "description": "image: cut the template from the screen now: {x, y, width, height}."},
            "threshold": {"type": "number", "description": "image: least score to count, 0-1. Default 0.85."},
            "zoom": {"type": "number", "description": "text: OCR zoom, as screen.ocr."},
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
            "gone": {"type": "boolean", "description": "Fire on the opposite: element/window/text/image gone, color not matching."},
            **{k: _START["optional"][k] for k in ("fire", "cooldown_ms")},
            "interval_ms": {"type": "integer", "description": "Time between checks. Default 200 element/window/file, 500 pixel/change/image (min 350), 1000 text (min 350), 100 foreground/notification."},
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
        if when in ("text", "image"):
            from musegadget.platforms.android import droidvision
            return droidvision.text_condition(params) if when == "text" else droidvision.Image(params)
        return {"element": Element, "window": Window, "pixel": pixel, "change": change,
                "file": triggers.File}[when](params)
    except pixels.PixelError as exc:
        raise TriggerError(str(exc)) from None


# ---------------------------------------------------------------------------
# Steps
# ---------------------------------------------------------------------------

def parse_steps(raw, scale=None, origin_x=0, origin_y=0) -> list[dict]:
    """The steps a trigger runs: input.sequence's on the phone (droidsteps), where a
    pointer step without x/y acts on the matched point."""
    from musegadget.platforms.android import droidsteps
    try:
        return droidsteps.parse_steps(raw, scale, origin_x, origin_y, allow_match=True)
    except InputError as exc:
        raise TriggerError(str(exc)) from None


def _runner_base():
    from musegadget.platforms.android import droidsteps
    return droidsteps.Runner


class Runner:
    """Runs a trigger's steps with input.sequence's runner; a failed step ends the fire
    with a TriggerError naming it."""

    def __init__(self, touch=None, keyboard=None, **adapters) -> None:
        self.inner = _runner_base()(touch=touch, keyboard=keyboard, **adapters)

    @property
    def released(self) -> list[str]:
        return self.inner.released

    def run(self, steps: list[dict], match=None, stop=None) -> int:
        try:
            return self.inner.run(steps, match, stop or threading.Event())
        except (InputError, DroidError) as exc:
            raise TriggerError(str(exc)) from None

    def release(self) -> list[str]:
        return []
