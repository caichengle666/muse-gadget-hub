"""``trigger.*``: watch the screen on the PC and react in milliseconds.

Every step Muse takes costs a round trip of seconds, far too slow for a
reaction test, a game or a popup that flashes by. A trigger moves the
reflex onto the PC: Muse sends a condition and the steps to run when it
holds (the same steps ``input.sequence`` takes), and a background thread
checks it every few milliseconds until it has fired ``max_fires`` times,
``duration_ms`` runs out, or ``trigger.stop`` ends it. Muse stays the
brain: it reads ``trigger.list`` and starts, stops or replaces triggers.
``keep=true`` saves a trigger so it runs with no time limit, across
restarts (see ``kept``).

Conditions (``when``):

- pixel: one pixel is ``color`` (within ``tolerance``), or, with no
  color, changes from what it was
- change: an area's picture changes (mean difference over ``tolerance``)

pixel-without-color and change compare against a baseline taken once the
picture has held still for ``SETTLE_S`` (at most ``SETTLE_MAX_S``), at the
start and again after each fire's actions: what the actions themselves
changed, still rendering when they finish, never fires.
- element: a UI Automation element appears
- window: a window with that title appears
- text: OCR finds ``text`` in an area (slow: a few checks a second)
- image: a template picture (as for screen.find_image) shows in an area

Event conditions report what happened since the last check, so nothing
between two checks is lost, and every event fires (subject to cooldown):

- process: a process starts (``gone``: ends), by exe name
- file: something in a folder (or one file) is added, removed, modified
  or renamed
- clipboard: the clipboard changes (``text``: only when it contains that)
- foreground / shown: a window comes to the front / appears

``gone=true`` fires on the opposite (color not matching, element or
window or text gone). ``fire=edge`` (default) fires once each time the
condition becomes true; ``fire=level`` keeps firing while it holds,
every ``cooldown_ms``. Steps without x/y act on the matched point.
"""

from __future__ import annotations

import datetime
import itertools
import logging
import os
import threading
import time

from musegadget import config, control, host, inputlock, kept, notify, pixels, raw_input, sequence
from musegadget.platforms.windows import uia, winmgr
from musegadget.raw_input import InputError
from musegadget.platforms.linux.xsession import XError

log = logging.getLogger(__name__)

CONDITIONS = ("pixel", "change", "element", "window", "text", "image",
              "process", "file", "clipboard", "foreground", "shown")
DEFAULT_INTERVAL_MS = {"pixel": 5, "change": 30, "element": 200, "window": 100, "text": 500,
                       "image": 100, "process": 250, "file": 200, "clipboard": 100,
                       "foreground": 100, "shown": 100}
MIN_INTERVAL_MS = {"pixel": 1, "change": 1, "element": 50, "window": 20, "text": 200,
                   "image": 10, "process": 50, "file": 20, "clipboard": 20,
                   "foreground": 10, "shown": 10}
MAX_EVENTS = 20             # events kept in one fire's record
DEFAULT_TOLERANCE = {"pixel": 30, "change": 20}
SETTLE_S = 0.25         # a baseline is a picture that held still this long
SETTLE_MAX_S = 1.0      # ...or, if it never does (animation), what it is by then
DEFAULT_DURATION_MS = 60_000
MAX_DURATION_MS = 3_600_000
MAX_WAIT_MS = 600_000
MAX_RUNNING = 8
KEEP_FINISHED = 20
KEEP_FIRES = 5
MAX_CHECK_ERRORS = 20       # in a row: the screen is gone, give up
MAX_ACTION_ERRORS = 5
MAX_CHANGE_AREA = 4_000_000
MAX_FIRE_LINES = 40         # text fires keep the area's lines, this many
MAX_FIRE_CHARS = 2000
NOTIFY_GAP_S = 5
MAX_MESSAGE_CHARS = 3500    # message.send text; the sender's marks fit in notify.MAX_CHARS

SPECS = {
    "trigger.start": {
        "description": (
            "Watch the screen on the PC and run steps the moment a condition holds "
            "(ms reactions, no round trip). when = pixel (x, y, color; no color = "
            "any change), change (area x/y/width/height or window), element "
            "(name/automation_id/control_type), window (window), text (OCR text in "
            "an area), image (a template picture, as for screen.find_image, in an area); "
            "events: process (name starts; gone = ends), file (path changes), clipboard "
            "(changes), foreground / shown (a window comes to front / appears). steps = input.sequence steps; ones without x/y act on the "
            "matched point; no steps = just record. Runs in the background until "
            "max_fires, duration_ms or trigger.stop; wait=true returns when done; "
            "keep=true has no time limit and starts again with the daemon."
        ),
        "required": {
            "when": {"type": "string", "description": "pixel/change/element/window/text/image/process/file/clipboard/foreground/shown."},
        },
        "optional": {
            "steps": {"type": "array", "description": "Step objects as for input.sequence."},
            "notify": {"type": "string", "description": "Send this text, with the fire's details, to you as a chat message from this device each time it fires (at most every 5 s) and if it fails."},
            "notify_chat": {"type": "string", "description": "Chat session id the notify messages go to. Default: your main chat; with notify_account, that account's message.inbox chat, else its main chat."},
            "notify_account": {"type": "string", "description": "Send notify to another account paired on this device (its id, e.g. dev1, or the name it is shown as) instead of back to you; it lands in notify_chat, else that account's message.inbox chat, else its main chat. Unknown or offline: refused now, with the choices. Marked with who sent it; default at most every 30 s, and at most 60 an hour from you to that account."},
            "notify_gap_ms": {"type": "integer", "description": "Least time between notify messages. Default 5000, or 30000 with notify_account; at least 5000."},
            "x": {"type": "integer", "description": "pixel point, or area left edge (virtual-desktop px)."},
            "y": {"type": "integer", "description": "pixel point, or area top edge."},
            "width": {"type": "integer", "description": "Area width."},
            "height": {"type": "integer", "description": "Area height."},
            "window": {"type": "string", "description": "Title substring or hwnd: the window to wait for, or whose area/elements to watch; foreground/shown: only this window."},
            "exe": {"type": "string", "description": "process: exe name (substring or wildcard); foreground/shown: only windows of this exe."},
            "path": {"type": "string", "description": "file: folder or file to watch."},
            "recursive": {"type": "boolean", "description": "file: include subfolders. Default false."},
            "pattern": {"type": "string", "description": "file: file name wildcard, e.g. *.pdf."},
            "events": {"type": "string", "description": "file: comma list of added, removed, modified, renamed. Default all."},
            "color": {"type": "string", "description": "pixel: #RRGGBB or r,g,b."},
            "tolerance": {"type": "integer", "description": "pixel: max channel difference (default 30); change: mean difference (default 20)."},
            "name": {"type": "string", "description": "element: name substring."},
            "automation_id": {"type": "string", "description": "element: exact automation id."},
            "control_type": {"type": "string", "description": "element: e.g. Button."},
            "class_name": {"type": "string", "description": "element: class substring; foreground/shown: window class substring."},
            "inside_class": {"type": "string", "description": "element: its own or an ancestor's class substring."},
            "text": {"type": "string", "description": "text: what OCR must find; clipboard: what the new content must contain."},
            "zoom": {"type": "number", "description": "text: OCR zoom as for screen.ocr."},
            "rotate": {"type": "integer", "description": "text: as for screen.ocr."},
            "vertical": {"type": "boolean", "description": "text: as for screen.ocr."},
            "template": {"type": "string", "description": "image: a saved template's name or an image file path."},
            "template_rect": {"type": "object", "description": "image: cut the template from the screen now, {x, y, width, height}."},
            "threshold": {"type": "number", "description": "image: least match score, 0-1. Default 0.85."},
            "gone": {"type": "boolean", "description": "Fire on the opposite: color not matching, element/window/text/image gone, process ended."},
            "fire": {"type": "string", "description": "edge (default: once per time it becomes true) or level (repeatedly while true)."},
            "cooldown_ms": {"type": "integer", "description": "Least time between fires. Default 0 (edge) / 100 (level)."},
            "interval_ms": {"type": "integer", "description": "Time between checks. Default 5 pixel, 30 change, 100 window/image/clipboard/foreground/shown, 200 element/file, 250 process, 500 text."},
            "max_fires": {"type": "integer", "description": "Stop after this many fires. Default: no limit."},
            "duration_ms": {"type": "integer", "description": "Stop after this long. Default 60000, max 3600000."},
            "wait": {"type": "boolean", "description": "Return only when it ends (max 600000 ms). Default false."},
            "keep": {"type": "boolean", "description": "No time limit (duration_ms ignored); saved on the PC and started again with the daemon and after a reboot until trigger.stop or max_fires. Retried every 30 s to 10 min while it cannot start."},
            "scale": {"type": "number", "description": "screen.capture scale, if x/y/width/height are image pixels."},
            "origin_x": {"type": "integer", "description": "screen.capture origin.x."},
            "origin_y": {"type": "integer", "description": "screen.capture origin.y."},
        },
        "timeout_ms": MAX_WAIT_MS + 30_000,
    },
    "trigger.list": {
        "description": "Your running and recently ended triggers: state, checks, fires, check time, last fires and last_error.",
        "required": {},
        "optional": {
            "id": {"type": "string", "description": "Only this trigger."},
            "all_accounts": {"type": "boolean", "description": "Primary account only: every account's triggers, not just yours."},
        },
    },
    "message.send": {
        "description": ("Send a chat message now to another account's Muse paired on this "
                        "device (to_account: its id or the name it is shown as), marked with who "
                        "sent it. At most one every 5 s and 60 an hour to the same account."),
        "required": {
            "to_account": {"type": "string", "description": "Account id (e.g. dev1) or shown name (e.g. 小马哥)."},
            "text": {"type": "string", "description": "What to say."},
        },
        "optional": {
            "chat": {"type": "string", "description": "That account's chat session id. Default: its message.inbox chat, else its main chat."},
        },
    },
    "message.inbox": {
        "description": ("The default chat message.send and notify_account land in for an account "
                        "on this device (a device setting). chat = set it, clear = back to the "
                        "main chat, neither = show. No params at all: every account's. You may set or "
                        "clear only your own; any account's can be shown."),
        "required": {},
        "optional": {
            "account": {"type": "string", "description": "Whose inbox to show: id or shown name. Default: yours. chat/clear: only your own."},
            "chat": {"type": "string", "description": "Chat session id (in that account's Muse) to land in."},
            "clear": {"type": "boolean", "description": "Forget it: messages land in the main chat."},
        },
    },
    "trigger.stop": {
        "description": "Stop one of your triggers (id) or all of yours (all=true); returns their final state.",
        "required": {},
        "optional": {
            "id": {"type": "string", "description": "Trigger id from trigger.start."},
            "all": {"type": "boolean", "description": "Stop every running trigger of yours."},
            "all_accounts": {"type": "boolean", "description": "Primary account only: act on every account's triggers."},
        },
    },
}


# UI Automation criteria AT-SPI has no counterpart for (class_name stays: on
# Linux it filters foreground/shown by window class).
_LINUX_ONLY_ON_WINDOWS = ("automation_id", "inside_class")
_LINUX_WHEN = "pixel/change/element/window/text/image/process/file/clipboard/foreground/shown"
LINUX_SPECS = {
    "trigger.start": {
        **SPECS["trigger.start"],
        "description": (
            "Watch this computer and react the moment a condition holds (ms "
            "reactions, no round trip). when = pixel (x, y, color; no color = any "
            "change), change (area x/y/width/height or window), element (AT-SPI "
            "name/role, as ui.find), window (window), text (OCR text in an area), "
            "image (a template picture, as for screen.find_image, in an area); events: process (name starts; "
            "gone = ends), file (path changes), clipboard (changes), foreground / "
            "shown (a window comes to front / appears). Screen and window "
            "conditions and steps need the X11 desktop; process and file work "
            "without one. steps = input.sequence steps; ones without x/y act on "
            "the matched point; no steps = just record. Runs in the background "
            "until max_fires, duration_ms or trigger.stop; wait=true returns when "
            "done; keep=true has no time limit and starts again with the daemon."
        ),
        "required": {"when": {"type": "string", "description": _LINUX_WHEN + "."}},
        "optional": {
            **{k: v for k, v in SPECS["trigger.start"]["optional"].items()
               if k not in _LINUX_ONLY_ON_WINDOWS},
            "window": {"type": "string", "description": "Title substring or window id: the window to wait for, or whose area to watch; element: the window to search (title, program name or alias; default the one in front); foreground/shown: only this window."},
            "exe": {"type": "string", "description": "process: program name (substring or wildcard); foreground/shown: only windows of this program."},
            "class_name": {"type": "string", "description": "foreground/shown: window class substring; element: AT-SPI class attribute (else role) substring."},
            "automation_id": {"type": "string", "description": "element: AT-SPI accessible id (or id/html-id attribute)."},
            "inside_class": {"type": "string", "description": "element: only inside an ancestor of this class/role."},
            "name": {"type": "string", "description": "element: name substring (AT-SPI)."},
            "exact": {"type": "boolean", "description": "element: the whole name must match."},
            "control_type": {"type": "string", "description": "element: AT-SPI role substring, e.g. push button (same as role)."},
            "role": {"type": "string", "description": "element: AT-SPI role substring, e.g. push button, text."},
            "gone": {"type": "boolean", "description": "Fire on the opposite: color not matching, element/window/text/image gone, process ended."},
            "keep": {"type": "boolean", "description": "No time limit (duration_ms ignored); saved on the computer and started again with the daemon and after a reboot until trigger.stop or max_fires. Retried every 30 s to 10 min while it cannot start."},
        },
    },
    "trigger.list": SPECS["trigger.list"],
    "trigger.stop": SPECS["trigger.stop"],
    "message.send": SPECS["message.send"],
    "message.inbox": SPECS["message.inbox"],
}


class TriggerError(Exception):
    """A trigger.* command could not be carried out."""


def now_iso() -> str:
    return datetime.datetime.now().astimezone().isoformat(timespec="milliseconds")


def _number(params: dict, key: str, low: int, high: int, default: int | None) -> int | None:
    value = params.get(key)
    if value in (None, ""):
        return default
    try:
        value = int(value)
    except (TypeError, ValueError):
        raise TriggerError(f"{key} must be a whole number") from None
    if not low <= value <= high:
        raise TriggerError(f"{key} must be {low}..{high}")
    return value


def _point(params: dict) -> tuple[int, int]:
    if params.get("x") is None or params.get("y") is None:
        raise TriggerError("pixel needs x and y")
    try:
        return raw_input.to_screen_point(params["x"], params["y"], params.get("scale"),
                                         params.get("origin_x") or 0, params.get("origin_y") or 0)
    except (InputError, TypeError, ValueError) as exc:
        raise TriggerError(f"bad x/y: {exc}") from None


def area_of(params: dict, find_window=None) -> dict | None:
    """The watched area in screen pixels: x/y/width/height, a window, or None."""
    keys = ("x", "y", "width", "height")
    given = [k for k in keys if params.get(k) is not None]
    if given and params.get("window"):
        raise TriggerError("give window or x/y/width/height, not both")
    if given:
        if len(given) != 4:
            raise TriggerError("an area needs all of x, y, width, height")
        left, top = _point(params)
        scale = float(params.get("scale") or 1) or 1
        try:
            width, height = round(int(params["width"]) / scale), round(int(params["height"]) / scale)
        except (TypeError, ValueError):
            raise TriggerError("width and height must be whole numbers") from None
        if width <= 0 or height <= 0:
            raise TriggerError("width and height must be positive")
        return {"left": left, "top": top, "width": width, "height": height}
    if params.get("window"):
        try:
            window = (find_window or _find_window)({"title": params["window"]})
        except (winmgr.WindowError, XError) as exc:
            raise TriggerError(str(exc)) from None
        if window.get("state") == "minimized":
            raise TriggerError("window is minimized; ui.window restore it first")
        box = window["rect"]
        return {"left": box["left"], "top": box["top"],
                "width": box["right"] - box["left"], "height": box["bottom"] - box["top"]}
    return None


def _find_window(params: dict) -> dict:
    if host.WINDOWS:
        return winmgr.find_window(params)
    xwatch = _watch()
    return xwatch.find_window(params)


def _area_reader(left: int, top: int, width: int, height: int):
    """Reads one screen area as BGRA: DXGI/GDI on Windows, X11 on Linux."""
    if host.WINDOWS:
        return pixels.AreaReader(left, top, width, height)
    xwatch = _watch()
    return xwatch.AreaReader(left, top, width, height)


def center(rect: dict) -> tuple[int, int]:
    return rect["left"] + rect["width"] // 2, rect["top"] + rect["height"] // 2


# ---------------------------------------------------------------------------
# Conditions: check() -> (hit, point or None, detail dict)
# ---------------------------------------------------------------------------

class Baseline:
    """The picture to compare against, taken once the area holds still."""

    def __init__(self, distance, tolerance: float, clock=time.monotonic) -> None:
        self.distance, self.tolerance, self.clock = distance, tolerance, clock
        self.reset()

    def reset(self) -> None:
        self.value = self.candidate = None
        self.since = self.began = 0.0

    def offer(self, reading):
        """The baseline, or None while the picture is still settling."""
        if self.value is not None:
            return self.value
        now = self.clock()
        if self.candidate is None:
            self.candidate, self.since, self.began = reading, now, now
        elif self.distance(reading, self.candidate) > self.tolerance:
            self.candidate, self.since = reading, now
        if now - self.since >= SETTLE_S or now - self.began >= SETTLE_MAX_S:
            self.value = self.candidate
        return self.value


class Pixel:
    rebases = False

    def __init__(self, params: dict, read=None) -> None:
        self.point = _point(params)
        # The watch loop reads through DXGI or a cached DC, made on its own thread.
        self.reader = None if read else _area_reader(*self.point, 1, 1)
        self.read = read or (lambda x, y: pixels.pixel_at(self.reader.read(), 1, 0, 0))
        self.tolerance = _number(params, "tolerance", 0, 255, DEFAULT_TOLERANCE["pixel"])
        self.gone = bool(params.get("gone"))
        try:
            self.color = pixels.parse_color(params["color"]) if params.get("color") else None
        except pixels.PixelError as exc:
            raise TriggerError(str(exc)) from None
        if self.color is None:
            if self.gone:
                raise TriggerError("gone needs a color (without one the pixel fires on any change)")
            self.rebases = True
            self.baseline = Baseline(pixels.color_distance, self.tolerance)

    def close(self) -> None:
        if self.reader is not None:
            self.reader.close()

    def check(self):
        now = self.read(*self.point)
        if self.color is None:
            base = self.baseline.offer(now)
            hit = base is not None and pixels.color_distance(now, base) > self.tolerance
        else:
            hit = (pixels.color_distance(now, self.color) <= self.tolerance) != self.gone
        return hit, self.point, {"color": pixels.hex_color(now)}

    def rebase(self) -> None:
        # After the fire's actions ran: settle on a fresh baseline, so what the
        # actions themselves changed does not fire again.
        self.baseline.reset()

    def summary(self) -> dict:
        out = {"x": self.point[0], "y": self.point[1], "tolerance": self.tolerance}
        if self.color is not None:
            out["color"] = pixels.hex_color(self.color)
        return out


class Change:
    rebases = True

    def __init__(self, params: dict, grab=None, find_window=None) -> None:
        self.grab, self.reader = grab, None
        self.area = area_of(params, find_window)
        if self.area is None:
            raise TriggerError("change needs an area (x, y, width, height) or a window")
        if self.area["width"] * self.area["height"] > MAX_CHANGE_AREA:
            raise TriggerError("area too large to watch (max 4,000,000 pixels); watch a smaller part")
        self.tolerance = _number(params, "tolerance", 0, 255, DEFAULT_TOLERANCE["change"])
        # Taken by the checks themselves, read the same way as every later
        # one: a baseline from another capture path (GDI vs DXGI) can differ.
        self.baseline = Baseline(pixels.mean_difference, self.tolerance)

    def _shot(self) -> bytes:
        a = self.area
        if self.grab:
            return self.grab(a["left"], a["top"], a["width"], a["height"])
        if self.reader is None:
            self.reader = _area_reader(a["left"], a["top"], a["width"], a["height"])
        return self.reader.read()

    def close(self) -> None:
        if self.reader is not None:
            self.reader.close()

    def check(self):
        shot = self._shot()
        base = self.baseline.offer(shot)
        if base is None:
            return False, center(self.area), {}
        diff = pixels.mean_difference(shot, base)
        return diff > self.tolerance, center(self.area), {"difference": round(diff, 1)}

    def rebase(self) -> None:
        # After the fire's actions ran: settle on a fresh baseline, so what the
        # actions themselves changed does not fire again.
        self.baseline.reset()

    def summary(self) -> dict:
        return {"area": self.area, "tolerance": self.tolerance}


class Element:
    rebases = False

    def __init__(self, params: dict, find=None) -> None:
        if not host.WINDOWS:
            self._init_linux(params, find)
            return
        keys = ("name", "automation_id", "control_type", "class_name")
        self.criteria = {k: params[k] for k in keys + ("window", "inside_class") if params.get(k)}
        if not any(k in self.criteria for k in keys):
            raise TriggerError("element needs name, automation_id, control_type and/or class_name")
        ctype = self.criteria.get("control_type")
        if ctype and uia.control_type_id(ctype) is None:
            raise TriggerError(f"unknown control_type: {ctype!r}")
        self.gone = bool(params.get("gone"))
        self.find = find or self._find

    def _find(self):
        try:
            found = uia._find_elements(self.criteria, 1, visible_only=True)
        except uia.UiaError as exc:
            if "no visible window" in str(exc):
                return None
            raise
        return uia.serialize_element(found[0][1]) if found else None

    def _init_linux(self, params: dict, find) -> None:
        """Linux X11 desktop: an AT-SPI element, matched as ui.find matches it."""
        role = params.get("role") or params.get("control_type")
        self.criteria = {k: v for k, v in (("name", params.get("name")), ("role", role),
                                           ("automation_id", params.get("automation_id")),
                                           ("class_name", params.get("class_name")),
                                           ("inside_class", params.get("inside_class")),
                                           ("window", params.get("window"))) if v}
        if params.get("exact"):
            self.criteria["exact"] = True
        if not any(k in self.criteria for k in ("name", "role", "automation_id", "class_name")):
            raise TriggerError("element needs name, control_type/role, automation_id or class_name")
        self.gone = bool(params.get("gone"))
        if find is None and host.MACOS:
            from musegadget.platforms.macos import maccess
            find = maccess.ElementFinder(self.criteria)
        if find is None:
            from musegadget.platforms.linux import xatspi
            state = xatspi.availability()
            if not state.get("available"):
                raise TriggerError(f"element needs AT-SPI: {state.get('reason')}")
            find = AtspiFinder(self.criteria)
        self.find = find

    def check(self):
        element = self.find()
        if element is None:
            return self.gone, None, {}
        point = None if element.get("center") is None else (element["center"]["x"], element["center"]["y"])
        return not self.gone, point, {"name": element["name"], "control_type": element["control_type"]}

    def summary(self) -> dict:
        return dict(self.criteria)


# Element criteria UI Automation has and AT-SPI does not.


class AtspiFinder:
    """The first visible AT-SPI element matching the criteria (name substring or
    exact, role substring, in window or the foreground window), in the shape
    Element.check reads; None when there is none or its window is not open."""

    def __init__(self, criteria: dict) -> None:
        self.params = dict(criteria)

    def __call__(self):
        from musegadget.platforms.linux import xatspi
        with xatspi._LOCK:          # pyatspi is not thread-safe; held per check only
            try:
                _pyatspi, found, _more = xatspi._matches(self.params, 1)
            except XError as exc:
                if self.params.get("window") and "no AT-SPI window" in str(exc):
                    return None     # its window is not open (yet / any more)
                raise
        if not found:
            return None
        props = found[0][2]
        rect = props.get("rect") or {}
        center = props.get("center") if rect.get("width") and rect.get("height") else None
        return {"name": props.get("name", ""), "control_type": props.get("role", ""),
                "center": center}


class Window:
    rebases = False

    def __init__(self, params: dict, find=None) -> None:
        if not params.get("window"):
            raise TriggerError("window needs window (title substring or hwnd)")
        self.title = str(params["window"])
        self.gone = bool(params.get("gone"))
        if find is None and not host.WINDOWS:
            xwatch = _watch()
            find = xwatch.WindowFinder()
            self.close = find.close
        self.find = find or winmgr.find_windows

    def check(self):
        found = self.find(self.title)
        if not found:
            return self.gone, None, {}
        box = found[0]["rect"]       # None: minimized (Linux lists those too)
        point = None if box is None else ((box["left"] + box["right"]) // 2,
                                          (box["top"] + box["bottom"]) // 2)
        return not self.gone, point, {"title": found[0].get("title", ""), "hwnd": found[0].get("hwnd")}

    def summary(self) -> dict:
        return {"window": self.title}


class Text:
    rebases = False

    def __init__(self, params: dict, read=None, find_window=None) -> None:
        if read is None and not host.WINDOWS and not _x_desktop():
            raise TriggerError("text needs the X11 desktop (OCR of the screen), and this "
                               "computer has none")
        needle = params.get("text")
        if not isinstance(needle, str) or not needle.strip():
            raise TriggerError("text needs text (what OCR must find)")
        self.needle = needle
        self.area = area_of(params, find_window)
        self.layout = {k: params[k] for k in ("rotate", "vertical") if params.get(k)}
        from musegadget import ocr_layout
        try:
            ocr_layout.rotation_param(self.layout.get("rotate"))
        except ocr_layout.LayoutError as exc:
            raise TriggerError(str(exc)) from None
        self.gone = bool(params.get("gone"))
        from musegadget import ocr
        try:
            self.zoom = ocr.zoom_param(params.get("zoom"))
            if read is None:
                ocr.engine()            # fail now (not installed), not on every check
        except ocr.OcrError as exc:
            raise TriggerError(str(exc)) from None
        self.read = read or self._read

    def _read(self):
        from musegadget import ocr
        area = {}
        if self.area:
            area = {"x": self.area["left"], "y": self.area["top"],
                    "width": self.area["width"], "height": self.area["height"]}
        lines, _rect = ocr.read_area({**area, **self.layout, "zoom": self.zoom})
        return lines

    def check(self):
        from musegadget import ocr
        lines = self.read()
        for line in lines:
            rect = ocr.locate(line["words"], self.needle)
            if rect is not None:
                return not self.gone, center(rect), {"line": line["text"], "lines": texts(lines)}
        return self.gone, None, {"lines": texts(lines)} if lines else {}

    def summary(self) -> dict:
        out = {"text": self.needle}
        if self.area:
            out["area"] = self.area
        return out


class Image:
    rebases = False

    def __init__(self, params: dict, grab=None, find_window=None, template=None) -> None:
        from musegadget import imagefind
        try:
            if template is None:
                picture, self.label, _saved = imagefind.template_from(
                    {k: params.get(k) for k in ("template", "template_rect")}, _picture_grab())
                template = imagefind.gray(picture)
            imagefind.check_template(template)
            self.threshold = imagefind.threshold_param(params.get("threshold"))
        except imagefind.ImageError as exc:
            raise TriggerError(str(exc)) from None
        self.template = template
        self.label = getattr(self, "label", "template")
        self.area = area_of(params, find_window) or self._screen()
        if self.area["width"] * self.area["height"] > MAX_CHANGE_AREA:
            raise TriggerError("area too large to watch (max 4,000,000 pixels); watch a smaller part")
        h, w = template.shape
        if h > self.area["height"] or w > self.area["width"]:
            raise TriggerError("the template is bigger than the watched area")
        self.gone = bool(params.get("gone"))
        self.grab, self.reader = grab, None

    @staticmethod
    def _screen() -> dict:
        if not host.WINDOWS:
            xwatch = _watch()
            return xwatch.screen_rect()
        rect = raw_input._virtual_rect()
        return {"left": rect["left"], "top": rect["top"],
                "width": rect["width"], "height": rect["height"]}

    def _shot(self):
        from musegadget import imagefind
        a = self.area
        if self.grab:
            data = self.grab(a["left"], a["top"], a["width"], a["height"])
        else:
            if self.reader is None:
                self.reader = _area_reader(a["left"], a["top"], a["width"], a["height"])
            data = self.reader.read()
        return imagefind.gray_bgra(data, a["width"], a["height"])

    def close(self) -> None:
        if self.reader is not None:
            self.reader.close()

    def check(self):
        from musegadget import imagefind
        found = imagefind.find(self._shot(), self.template, self.threshold, 1)
        if not found:
            return self.gone, None, {}
        x, y, score = found[0]
        h, w = self.template.shape
        rect = {"left": self.area["left"] + x, "top": self.area["top"] + y, "width": w, "height": h}
        return not self.gone, center(rect), {"rect": rect, "score": round(score, 3)}

    def summary(self) -> dict:
        h, w = self.template.shape
        return {"template": {"name": self.label, "width": w, "height": h},
                "threshold": self.threshold, "area": self.area}


def _picture_grab():
    """How image cuts template_rect from the screen (None: imagefind's own)."""
    if host.WINDOWS:
        return None
    xwatch = _watch()
    return xwatch.grab_picture


WAIT_SLICE_S = 0.2      # an event check waits in slices this long, so stop is quick


class _Event:
    """Base of event conditions: each check takes what happened since the last."""
    rebases = False
    events = True
    wait_s = 0.0            # set by build: a check may wait this long for an event
    stop_event: threading.Event | None = None   # set by Trigger: ends a wait early

    def _drain(self, drain) -> list:
        """``drain(wait)`` until something comes, wait_s runs out or the trigger
        is stopped; never blocks longer than WAIT_SLICE_S at a time."""
        deadline = time.monotonic() + self.wait_s
        while True:
            left = deadline - time.monotonic()
            stopping = self.stop_event is not None and self.stop_event.is_set()
            got = drain(min(left, WAIT_SLICE_S) if left > 0 and not stopping else 0.0)
            if got or stopping or left <= WAIT_SLICE_S:
                return got

    @staticmethod
    def _no_gone(params: dict, when: str) -> None:
        if params.get("gone"):
            raise TriggerError(f"gone does not apply to {when}")


class Process(_Event):
    def __init__(self, params: dict, watch=None) -> None:
        self.name = params.get("exe") or params.get("name")
        if not self.name:
            raise TriggerError("process needs exe (exe name, substring or wildcard)")
        self.gone = bool(params.get("gone"))
        from musegadget import events
        try:
            self.watch = watch or events.ProcessWatch()
        except events.EventError as exc:
            raise TriggerError(str(exc)) from None

    def check(self):
        from musegadget import events
        started, exited = self.watch.drain()
        hits = [p for p in (exited if self.gone else started) if events.name_matches(p["name"], self.name)]
        if not hits:
            return False, None, {}
        return True, None, {"exited" if self.gone else "started": hits[:MAX_EVENTS]}

    def summary(self) -> dict:
        return {"exe": self.name, "on": "exit" if self.gone else "start"}


class File(_Event):
    KINDS = ("added", "removed", "modified", "renamed")

    def __init__(self, params: dict, watch=None) -> None:
        from musegadget import events
        self._no_gone(params, "file")
        path = params.get("path")
        if not isinstance(path, str) or not path.strip():
            raise TriggerError("file needs path (a folder or a file)")
        path = os.path.abspath(os.path.expandvars(os.path.expanduser(path.strip())))
        only = None
        if watch is None and not os.path.isdir(path):
            if not os.path.isdir(os.path.dirname(path)):
                raise TriggerError(f"no such folder: {os.path.dirname(path)}")
            path, only = os.path.dirname(path), os.path.basename(path)
        elif watch is not None and params.get("only"):
            only = params["only"]
        kinds = params.get("events")
        if isinstance(kinds, str):
            kinds = [k.strip().lower() for k in kinds.split(",") if k.strip()]
        if kinds:
            bad = [k for k in kinds if k not in self.KINDS]
            if bad:
                raise TriggerError(f"events must be from {', '.join(self.KINDS)}")
        self.root, self.only = path, only
        self.recursive = bool(params.get("recursive"))
        self.pattern = params.get("pattern") or None
        self.wanted = events.file_filter(path, self.pattern, set(kinds) if kinds else None, only)
        self.kinds = kinds
        try:
            self.watch = watch or events.file_watch(path, self.recursive)
        except events.EventError as exc:
            raise TriggerError(str(exc)) from None

    def close(self) -> None:
        self.watch.close()

    def check(self):
        from musegadget import events
        raw = self._drain(self.watch.drain)
        for action, message in raw:
            if action == "error":
                raise TriggerError(message)
        if getattr(self.watch, "error", None):
            raise TriggerError(self.watch.error)     # the watch thread has stopped
        overflow = any(action == "overflow" for action, _ in raw)
        hits = events.merge_file_events(
            [(a, rel) for a, rel in raw if a not in ("overflow", "error") and self.wanted(a, rel)],
            self.root)
        if not hits and not overflow:
            return False, None, {}
        detail = {"changes": hits[:MAX_EVENTS]}
        if len(hits) > MAX_EVENTS:
            detail["more_changes"] = len(hits) - MAX_EVENTS
        if overflow:
            detail["overflow"] = "too many changes at once; some were not reported"
        return True, None, detail

    def summary(self) -> dict:
        out = {"path": os.path.join(self.root, self.only) if self.only else self.root,
               "recursive": self.recursive}
        if self.pattern:
            out["pattern"] = self.pattern
        if self.kinds:
            out["events"] = self.kinds
        return out


class Clipboard(_Event):
    def __init__(self, params: dict, watch=None) -> None:
        from musegadget import events
        self._no_gone(params, "clipboard")
        self.needle = params.get("text") or None
        try:
            if watch is None and not host.WINDOWS:
                xwatch = _watch()
                watch = xwatch.ClipboardWatch()
                self.close = watch.close
            self.watch = watch or events.ClipboardWatch()
        except events.EventError as exc:
            raise TriggerError(str(exc)) from None

    def check(self):
        content = self.watch.drain()
        if content is None:
            return False, None, {}
        if self.needle and self.needle.casefold() not in (content.get("text") or "").casefold():
            return False, None, {}
        return True, None, {"clipboard": content}

    def summary(self) -> dict:
        return {"text": self.needle} if self.needle else {}


class WindowEvent(_Event):
    def __init__(self, params: dict, kind: str, hub=None, describe=None) -> None:
        from musegadget import events
        self._no_gone(params, kind)
        self.kind = kind
        self.title = str(params["window"]) if params.get("window") else None
        self.exe = params.get("exe") or None
        self.class_name = params.get("class_name") or None
        if hub is None and not host.WINDOWS:
            xwatch = _watch()
            hub = xwatch.WindowEvents()
            describe = describe or hub.describe
        self.describe = describe or winmgr.describe
        self.hub = hub or events.HUB
        try:
            self.queue = self.hub.subscribe()
        except events.EventError as exc:
            raise TriggerError(str(exc)) from None

    def close(self) -> None:
        self.hub.unsubscribe(self.queue)

    def _matches(self, window: dict) -> bool:
        from musegadget import events
        if self.title and not winmgr.match_windows([window], self.title):
            return False
        if self.exe and not events.name_matches(window.get("exe") or "", self.exe):
            return False
        if self.class_name and self.class_name.casefold() not in (window.get("class_name") or "").casefold():
            return False
        return True

    def check(self):
        hits, seen = [], set()
        for kind, hwnd, _when in self._drain(self.queue.drain):
            if kind != self.kind or hwnd in seen:
                continue
            seen.add(hwnd)
            window = self.describe(hwnd)
            if window and self._matches(window):
                hits.append(window)
        if not hits:
            return False, None, {}
        point = None
        box = hits[-1].get("rect")
        if box:
            point = ((box["left"] + box["right"]) // 2, (box["top"] + box["bottom"]) // 2)
        windows = [{k: w.get(k) for k in ("hwnd", "title", "exe", "class_name")} for w in hits]
        return True, point, {"windows": windows[-MAX_EVENTS:]}

    def summary(self) -> dict:
        return {k: v for k, v in (("window", self.title), ("exe", self.exe),
                                  ("class_name", self.class_name)) if v}


def texts(lines: list[dict]) -> list[str]:
    """Every OCR line of the area, so a fire keeps what it saw (e.g. a whole toast)."""
    out, size = [], 0
    for line in lines[:MAX_FIRE_LINES]:
        size += len(line["text"])
        if size > MAX_FIRE_CHARS:
            break
        out.append(line["text"])
    return out


def make_condition(params: dict):
    if host.ANDROID:
        from musegadget.platforms.android import droidtrig
        return droidtrig.make_condition(params)
    when = str(params.get("when") or "").lower()
    if when not in CONDITIONS:
        raise TriggerError(f"when must be one of {', '.join(CONDITIONS)}")
    try:
        if when in ("foreground", "shown"):
            return WindowEvent(params, when)
        return {"pixel": Pixel, "change": Change, "element": Element, "window": Window,
                "text": Text, "image": Image, "process": Process, "file": File,
                "clipboard": Clipboard}[when](params)
    except (pixels.PixelError, XError) as exc:
        raise TriggerError(str(exc)) from None


# ---------------------------------------------------------------------------
# The running trigger
# ---------------------------------------------------------------------------

class Trigger:
    def __init__(self, trigger_id: str, when: str, condition, steps: list | None, *,
                 interval_s: float, fire: str, cooldown_s: float,
                 max_fires: int | None, duration_s: float, runner=None,
                 notify_text: str | None = None, notify_chat: str | None = None,
                 notify_account: str | None = None, notify_gap_s: float | None = None,
                 kept_: bool = False, clock=time.perf_counter) -> None:
        self.id, self.when, self.condition, self.steps = trigger_id, when, condition, steps
        self.interval_s, self.fire, self.cooldown_s = interval_s, fire, cooldown_s
        self.max_fires, self.duration_s = max_fires, duration_s
        self.runner = runner or sequence.make_runner()
        self.clock = clock
        self.stop_event = threading.Event()
        self._end_lock = threading.Lock()       # one _end wins: stop() vs the loop
        self.state, self.reason, self.error = "running", None, None
        self.started_at, self.started = now_iso(), clock()
        self.ended = None
        self.checks = self.fires = 0
        self.check_total = self.check_max = 0.0
        self.last_fires: list[dict] = []
        self.thread: threading.Thread | None = None
        self.notify_text, self.notify_chat = notify_text, notify_chat
        self.notified = self.notify_held = 0
        self.last_notify: float | None = None
        self.account = control.current()     # whose Muse started it
        self.notify_account = notify_account if notify_account != self.account else None
        self.notify_gap_s = notify_gap_s if notify_gap_s is not None else (
            notify.CROSS_GAP_S if self.notify_account else NOTIFY_GAP_S)
        self.target_down = False                # told the creator its target is unreachable
        self.kept = kept_
        self.announce_failure = True
        if getattr(condition, "events", False):
            try:
                condition.stop_event = self.stop_event
            except AttributeError:
                pass

    def start(self) -> None:
        self.thread = threading.Thread(target=self.loop, name=f"trigger-{self.id}", daemon=True)
        self.thread.start()

    def loop(self) -> None:
        hires = _fine_timer(True)
        try:
            self._watch()
        except Exception as exc:        # never let a trigger die silently
            log.exception("trigger %s crashed", self.id)
            self._end("failed", "crashed", f"{type(exc).__name__}: {exc}")
        finally:
            self.runner.release()
            sequence.close_steps(self.steps)
            close = getattr(self.condition, "close", None)
            if close:
                try:
                    close()
                except Exception:
                    log.exception("trigger %s: closing its condition failed", self.id)
            if hires:
                _fine_timer(False)
            if self.state == "running":
                self._end("done", "ended")

    def _watch(self) -> None:
        deadline = self.started + self.duration_s if self.duration_s else float("inf")
        armed, last_fire = True, None
        check_errors = action_errors = 0
        while not self.stop_event.is_set() and self.state == "running":
            began = self.clock()
            if began >= deadline:
                self._end("done", "duration")
                return
            try:
                hit, point, detail = self.condition.check()
                check_errors = 0
            except Exception as exc:
                check_errors += 1
                self.error = f"check failed: {type(exc).__name__}: {exc}"
                if check_errors >= MAX_CHECK_ERRORS:
                    self._end("failed", "check errors", self.error)
                    return
                self.stop_event.wait(max(self.interval_s, 0.05))
                continue
            checked = self.clock()
            spent = checked - began
            self.checks += 1
            self.check_total += spent
            self.check_max = max(self.check_max, spent)
            cooled = last_fire is None or checked - last_fire >= self.cooldown_s
            go = hit and cooled and (armed or self.fire == "level")
            if self.fire == "edge" and not (self.condition.rebases
                                            or getattr(self.condition, "events", False)):
                if go:
                    armed = False       # wait for it to go false again
                elif not hit:
                    armed = True
            if go:
                last_fire = checked
                ok = self._fire(point, detail, began, checked)
                action_errors = 0 if ok else action_errors + 1
                if action_errors >= MAX_ACTION_ERRORS:
                    self._end("failed", "action errors", self.error)
                    return
                if self.condition.rebases:
                    self.condition.rebase()
                if self.max_fires and self.fires >= self.max_fires:
                    self._end("done", "max_fires")
                    return
            rest = self.interval_s - (self.clock() - began)
            if rest > 0:
                self.stop_event.wait(rest)
        self._end("stopped", "trigger.stop")

    def _fire(self, point, detail: dict, began: float, checked: float) -> bool:
        record = {"at": now_iso(), "check_ms": round((checked - began) * 1000, 1), **detail}
        if point is not None:
            record["point"] = {"x": point[0], "y": point[1]}
        ok = True
        held = control.claim(self.account) if self.steps else ""
        if held:
            record["skipped"] = held
        elif self.steps:
            try:
                # One input at a time: a fire waits for a command that is typing or
                # clicking (and skips this fire when it does not finish in time).
                with inputlock.held(f"trigger {self.id}"):
                    record["actions"] = self.runner.run(self.steps, point, self.stop_event)
            except inputlock.InputBusy as exc:
                record["skipped"] = str(exc)
            except Exception as exc:
                ok = False
                self.error = record["error"] = f"{type(exc).__name__}: {exc}"
            record["action_ms"] = round((self.clock() - checked) * 1000, 1)
        self.fires += 1
        if self.notify_text:
            record["notified"] = self._notify_fire(record)
        self.last_fires = (self.last_fires + [record])[-KEEP_FIRES:]
        log.info("trigger %s fired (%d)", self.id, self.fires)
        return ok

    def _notify_fire(self, record: dict) -> bool:
        """Tell Muse about this fire, unless one went out less than NOTIFY_GAP_S ago."""
        now = self.clock()
        if self.last_notify is not None and now - self.last_notify < self.notify_gap_s:
            self.notify_held += 1
            return False
        target = self.notify_account
        detail = {"trigger": self.id, "when": self.when, "fire": self.fires, **record}
        if target:
            detail = {"from_account": self.account, "from": control.label(self.account),
                      "device": _device_name(),
                      "reply_with": f"message.send to_account={self.account}", **detail}
            stop = notify.blocked()
            if "*" in stop or target in stop:
                return self._target_failed(f"notify: account {target} takes no messages "
                                           "from other accounts")
            connected = control.connected()
            if target not in connected and _account_deleted(target):
                return self._target_gone(target)        # deleted: nothing to wait for
            if not connected.get(target):       # offline: spend no hourly slot on it
                return self._target_failed(self._unreachable(target, connected))
            slot = notify.pair_slot(self.account, target)
            if slot is None:
                self.notify_held += 1
                self.error = f"notify: hourly cap to account {target} reached"
                notify.log_message(self.account, target, False, self.error, via="notify_account",
                                   body=self.notify_text)
                return False
        if self.notify_held:
            detail["fires_not_sent"] = self.notify_held
        on_error = self._notify_failed
        extra = {}
        if target:
            def on_error(text, slot=slot):
                notify.refund_pair(self.account, target, slot)
                notify.log_message(self.account, target, False, text, via="notify_account",
                                   body=self.notify_text)
                self._notify_failed(text)

            extra["on_ok"] = lambda: notify.log_message(self.account, target, True,
                                                        via="notify_account", body=self.notify_text)
        chat = self.notify_chat or (notify.inbox(target) if target else None)
        sent = notify.send(notify.compose(self.notify_text, detail), on_error,
                           chat, target or self.account, **extra)
        if sent:
            self.last_notify, self.notify_held = now, 0
            self.notified += 1
            self.target_down = False
            return True
        if target:
            notify.refund_pair(self.account, target, slot)
            return self._target_failed(self._unreachable(target, control.connected()))
        self.notify_held += 1       # mentioned in the next one that goes out
        self.error = "notify: not connected to Muse"
        return False

    @staticmethod
    def _unreachable(target: str, connected: dict) -> str:
        return f"notify: account {target} " + (
            "is no longer on this device" if target not in connected else "is not connected")

    def _target_failed(self, error: str) -> bool:
        """Another account could not be reached: note it and tell the creator once."""
        self.notify_held += 1
        self.error = error
        notify.log_message(getattr(self, "account", None), getattr(self, "notify_account", None), False, error, via="notify_account",
                           body=getattr(self, "notify_text", None))
        if not self.target_down:
            self.target_down = True
            notify.send(notify.compose(self.notify_text, {
                "trigger": self.id, "when": self.when, "fire": self.fires,
                "not_delivered_to": self.notify_account, "error": error}),
                account=self.account)
        return False

    def _target_gone(self, target: str) -> bool:
        """The account it notifies was deleted: end now (a kept one is forgotten) and say so."""
        error = f"notify: account {target} was deleted from this device; trigger ended"
        notify.log_message(getattr(self, "account", None), target, False, error, via="notify_account",
                           body=getattr(self, "notify_text", None))
        self._end("failed", "account_gone", error)
        if self.kept:
            kept.forget(self.id)
        return False

    def _notify_failed(self, text: str) -> None:
        self.error = text

    def _end(self, state: str, reason: str, error: str | None = None) -> None:
        with self._end_lock:
            if self.state != "running":
                return
            self.state, self.reason, self.ended = state, reason, self.clock()
            if error:
                self.error = error
        self.stop_event.set()       # ended: its loop must not check or fire again
        if state == "failed" and self.notify_text and self.announce_failure:
            notify.send(notify.compose(self.notify_text, {
                "trigger": self.id, "when": self.when, "state": state,
                "ended_because": reason, "error": self.error, "fires": self.fires}),
                chat=None if self.notify_account else self.notify_chat, account=self.account)
        if self.kept:
            kept.ended(self)

    def status(self) -> dict:
        end = self.ended if self.ended is not None else self.clock()
        out = {
            "id": self.id, "when": self.when, **self.condition.summary(),
            "state": self.state, "started_at": self.started_at,
            "ran_ms": int((end - self.started) * 1000),
            "checks": self.checks, "fires": self.fires,
            "avg_check_ms": round(self.check_total / self.checks * 1000, 2) if self.checks else None,
            "max_check_ms": round(self.check_max * 1000, 2),
            "last_fires": self.last_fires,
        }
        if self.reason:
            out["ended_because"] = self.reason
        if self.error:      # the latest one, even if later checks went fine
            out["last_error"] = self.error
        if self.kept:
            out["kept"] = True
        if self.runner.released:
            out["released"] = self.runner.released
        if self.notify_text:
            out["notified"] = self.notified
            inbox = None if self.notify_chat else notify.inbox(self.notify_account)
            out["notify_to"] = self.notify_chat or inbox or "main chat"
            if self.notify_account:
                out["notify_chat_from"] = ("given" if self.notify_chat
                                           else "inbox" if inbox else "main")
                out["notify_account"] = self.notify_account
                out["notify_account_label"] = control.label(self.notify_account)
        if self.account is not None and control.health():
            out["account"] = self.account
        reader = getattr(self.condition, "reader", None)
        if reader is not None and getattr(reader, "backend", None):
            out["capture"] = reader.backend      # dxgi, or gdi with the reason
            if reader.note:
                out["capture_note"] = reader.note
        return out


def _fine_timer(on: bool) -> bool:
    """1 ms Windows timer resolution while a trigger runs (default sleeps are ~15.6 ms)."""
    if os.name != "nt":
        return False
    try:
        import ctypes
        winmm = ctypes.windll.winmm
        return (winmm.timeBeginPeriod if on else winmm.timeEndPeriod)(1) == 0
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Registry and commands
# ---------------------------------------------------------------------------

_lock = threading.Lock()
_triggers: dict[str, Trigger] = {}
_ids = itertools.count(1)


def _prune() -> None:
    ended = [t for t in _triggers.values() if t.state != "running"]
    for old in ended[:max(0, len(ended) - KEEP_FINISHED)]:
        del _triggers[old.id]


def build(params: dict, condition=None, trigger_id: str | None = None,
          restoring: bool = False) -> Trigger:
    """Check every parameter and make the trigger (not yet started).

    Every plain parameter is checked before the condition and the steps are
    made (they hold watches, readers and threads), and whatever was made is
    closed again if the trigger cannot be built after all.
    """
    when = str(params.get("when") or "").lower()
    defaults, lowest = DEFAULT_INTERVAL_MS, MIN_INTERVAL_MS
    if host.ANDROID:
        from musegadget.platforms.android import droidtrig
        defaults, lowest = droidtrig.DEFAULT_INTERVAL_MS, droidtrig.MIN_INTERVAL_MS
    fire = str(params.get("fire") or "edge").lower()
    if fire not in ("edge", "level"):
        raise TriggerError("fire must be edge or level")
    # An unknown when is refused by make_condition below, with the choices.
    interval = _number(params, "interval_ms", lowest.get(when, 1), 60_000,
                       defaults.get(when, 100))
    cooldown = _number(params, "cooldown_ms", 0, MAX_DURATION_MS, 100 if fire == "level" else 0)
    max_fires = _number(params, "max_fires", 1, 1_000_000, None)
    keep = bool(params.get("keep"))
    if keep and params.get("wait"):
        raise TriggerError("keep=true runs until trigger.stop; leave wait off")
    duration = 0 if keep else _number(params, "duration_ms", 100, MAX_DURATION_MS,
                                      DEFAULT_DURATION_MS)
    if params.get("wait") and duration > MAX_WAIT_MS:
        raise TriggerError(f"wait=true allows duration_ms up to {MAX_WAIT_MS}; "
                           "leave wait off and read trigger.list instead")
    notify_text = params.get("notify")
    if notify_text is not None and (not isinstance(notify_text, str) or not notify_text.strip()):
        raise TriggerError("notify must be the text to send")
    notify_chat = params.get("notify_chat")
    if notify_chat is not None:
        if not isinstance(notify_chat, str) or not notify_chat.strip():
            raise TriggerError("notify_chat must be a chat session id")
        if not notify_text:
            raise TriggerError("notify_chat needs notify")
    if restoring:
        # A kept trigger runs as the account that made it: once that account is
        # deleted from this device it must never click, type or notify again.
        creator = control.current()
        if creator is not None and (control.deleted(creator) or (
                _account_deleted(creator) and creator not in control.connected())):
            raise AccountGone(f"account {creator}, which started it, is no longer on this device",
                              creator=True)
    notify_account = params.get("notify_account")
    if notify_account not in (None, ""):
        if not notify_text:
            raise TriggerError("notify_account needs notify")
        if restoring:   # the account must still be paired; online is checked at each fire
            notify_account = str(notify_account).strip()
            if notify_account not in _paired_accounts():
                raise AccountGone(f"notify_account {notify_account} is no longer on this device")
        else:
            try:
                notify_account = notify.resolve_account(notify_account, control.current())
            except notify.AccountError as exc:
                raise TriggerError(str(exc)) from None
    else:
        notify_account = None
    gap = _number(params, "notify_gap_ms", int(notify.MIN_GAP_S * 1000), MAX_DURATION_MS, None)
    notify_gap = gap / 1000 if gap else None
    has_steps = params.get("steps") not in (None, "", "[]", [])
    if has_steps and not host.ANDROID and not host.WINDOWS and not _x_desktop():
        raise TriggerError("steps need a desktop (X11), and this computer has none; "
                           "leave steps out and use notify")

    reserved = None
    if trigger_id is None:
        if keep:
            trigger_id = reserved = kept.reserve_id()
        else:
            with _lock:
                trigger_id = f"t{next(_ids)}"
    steps = runner = None
    try:
        condition = condition or make_condition(params)
        if host.ANDROID:
            from musegadget.platforms.android import droidtrig
            runner = droidtrig.Runner()
            if has_steps:
                steps = droidtrig.parse_steps(params["steps"], params.get("scale"),
                                              params.get("origin_x") or 0,
                                              params.get("origin_y") or 0)
        elif has_steps:
            try:
                steps = sequence.parse_steps(params["steps"], params.get("scale"),
                                             params.get("origin_x") or 0,
                                             params.get("origin_y") or 0, allow_match=True)
            except InputError as exc:
                raise TriggerError(str(exc)) from None
        if getattr(condition, "events", False):
            condition.wait_s = interval / 1000
        return Trigger(trigger_id, when, condition, steps, interval_s=interval / 1000, fire=fire,
                       cooldown_s=cooldown / 1000, max_fires=max_fires,
                       duration_s=duration / 1000, runner=runner,
                       notify_text=notify_text or None,
                       notify_chat=notify_chat.strip() if notify_chat else None,
                       notify_account=notify_account, notify_gap_s=notify_gap, kept_=keep)
    except BaseException:
        if reserved:
            kept.release(reserved)
        _close_parts(condition, steps)
        raise


def _close_parts(condition, steps) -> None:
    """Free what a trigger that will not run holds: its steps and its condition's
    watch, readers or subscription."""
    try:
        sequence.close_steps(steps)
    except Exception:
        log.exception("closing a trigger's steps failed")
    close = getattr(condition, "close", None)
    if close:
        try:
            close()
        except Exception:
            log.exception("closing a trigger's condition failed")


def discard(trigger: "Trigger") -> None:
    """A built trigger that will not be started: free it (and its reserved id)."""
    if trigger.kept:
        kept.release(trigger.id)
    _close_parts(trigger.condition, trigger.steps)


class AccountGone(TriggerError):
    """A kept trigger's notify_account, or the account that started it, was
    deleted: it ends for good."""

    def __init__(self, message: str, creator: bool = False) -> None:
        super().__init__(message)
        self.creator = creator


def _account_deleted(name: str) -> bool:
    """True only when the paired accounts were read and ``name`` is not among them."""
    from musegadget import config
    try:
        return name not in {n for n, _ in config.accounts()}
    except (OSError, ValueError):
        return False


def _paired_accounts() -> set:
    from musegadget import config
    try:
        found = {name for name, _ in config.accounts()}
    except (OSError, ValueError):
        found = set()
    return found | set(control.connected())


def _device_name() -> str:
    import socket
    try:
        return socket.gethostname()
    except OSError:
        return ""


def _x_desktop() -> bool:
    """A desktop to read and act on: X11/Wayland on Linux, the GUI session on a Mac."""
    if host.MACOS:
        from musegadget.platforms.macos import macsession
        return macsession.desktop()
    from musegadget.platforms.linux import xsession
    return xsession.desktop()


def _watch():
    """The screen/window/clipboard readers of this computer (Linux xwatch, Mac mwatch)."""
    if host.MACOS:
        from musegadget.platforms.macos import mwatch
        return mwatch
    from musegadget.platforms.linux import xwatch
    return xwatch


def _launch(trigger: Trigger) -> None:
    with _lock:
        running = sum(t.state == "running" for t in _triggers.values())
        if running >= MAX_RUNNING:
            _close_parts(trigger.condition, trigger.steps)
            raise TriggerError(f"{running} triggers already running (max {MAX_RUNNING}); "
                               "trigger.stop one first")
        _prune()
        _triggers[trigger.id] = trigger
    try:
        trigger.start()
    except BaseException:       # no thread: nothing will ever close its parts
        with _lock:
            if _triggers.get(trigger.id) is trigger:
                del _triggers[trigger.id]
        _close_parts(trigger.condition, trigger.steps)
        raise


def _saved_params(trigger: Trigger, params: dict) -> dict:
    """What a kept trigger starts again from; a picture cut now is kept as a file."""
    saved = {k: v for k, v in params.items() if k not in ("wait", "save_as")}
    if saved.get("template_rect") is not None:
        from PIL import Image as Picture
        path = kept.picture_path(trigger.id)
        path.parent.mkdir(parents=True, exist_ok=True)
        Picture.fromarray(trigger.condition.template.clip(0, 255).astype("uint8")).save(path)
        saved.pop("template_rect")
        saved["template"] = str(path)
    return saved


def start(params: dict) -> dict:
    trigger = build(params)
    if trigger.notify_account:      # saved as the account id, not the name typed
        params = {**params, "notify_account": trigger.notify_account}
    try:
        if trigger.kept:        # saved first: it may end before start() returns
            kept.remember(trigger.id, _saved_params(trigger, params), trigger.account)
    except BaseException:
        discard(trigger)
        raise
    try:
        _launch(trigger)
    except BaseException:
        if trigger.kept:
            kept.forget(trigger.id)
        raise
    if params.get("wait"):
        trigger.thread.join(trigger.duration_s + 5)
    else:
        trigger.stop_event.wait(0.05)    # a bad first check shows up in the reply
    return trigger.status()


def start_kept(entry: dict, quiet: bool = False) -> Trigger:
    """Start a saved trigger again under its own id (kept.restore and retries)."""
    with _lock:
        if entry["id"] in _triggers and _triggers[entry["id"]].state == "running":
            return _triggers[entry["id"]]
    trigger = build({**entry["params"], "keep": True}, trigger_id=entry["id"], restoring=True)
    trigger.announce_failure = not quiet
    _launch(trigger)
    return trigger


def _visible(params: dict):
    """Which account's triggers the caller may see and stop: a test on the
    creator account. Each account sees only its own; the primary account (or
    a local caller with no account) sees every one with all_accounts=true."""
    caller = control.current()
    wide = params.get("all_accounts")
    if wide not in (None, False) and not isinstance(wide, bool):
        raise TriggerError("all_accounts must be true or false")
    if caller is None:
        return lambda owner: True
    if wide:
        if caller != control.primary():
            raise TriggerError("all_accounts=true is for the primary account only")
        return lambda owner: True
    return lambda owner: owner in (caller, None)


def list_triggers(params: dict) -> dict:
    mine = _visible(params)
    with _lock:
        found = [t for t in _triggers.values() if mine(t.account)]
    ended = kept.ended_at_restore(mine)
    if params.get("id"):
        found = [t for t in found if t.id == params["id"]]
        if not found and not any(e["id"] == params["id"] for e in ended):
            raise TriggerError(f"no trigger {params['id']!r}")
    out = {"triggers": [t.status() for t in found],
           "running": sum(t.state == "running" for t in found)}
    gone = [e for e in ended if not params.get("id") or e["id"] == params["id"]]
    if gone:
        out["ended_at_restart"] = gone
    pending = [w for w in kept.waiting(mine) if not params.get("id") or w["id"] == params["id"]]
    if pending:
        out["waiting"] = pending
    return out


def stop(params: dict, reason: str = "trigger.stop") -> dict:
    ending = reason == "trigger.stop"       # shutdown keeps kept triggers saved
    # trigger.stop acts only on the caller's own triggers; shutdown on every one.
    mine = _visible(params) if ending else (lambda owner: True)
    with _lock:
        found = [t for t in _triggers.values() if mine(t.account)]
    dropped, forgotten = [], []
    if params.get("all"):
        found = [t for t in found if t.state == "running"]
        if ending:
            dropped = [kept.drop(tid) for tid in kept.waiting_ids(mine)]
            # A kept trigger whose retry is starting right now is neither waiting
            # nor running yet: forget every saved one, so its start sees it gone
            # (kept._attempt) or the late check below stops it.
            done = {d["id"] for d in dropped if d}
            for entry in kept.load():
                if entry.get("id") and entry["id"] not in done and mine(entry.get("account")):
                    kept.forget(entry["id"])
                    forgotten.append(entry["id"])
    elif params.get("id"):
        tid = params["id"]
        found = [t for t in found if t.id == tid]
        if not found and ending and not mine(kept.owner(tid, default=None)):
            raise TriggerError(f"no trigger {tid!r}")   # another account's: not shown
        saved = kept.is_saved(tid)
        held = kept.drop(tid) if ending else None   # cancels a pending retry, forgets it
        if ending and (saved or held or any(t.kept for t in found)):
            # A kept trigger that failed and waits to retry is still listed but
            # not running: forget it here, or its retry would start it again.
            kept.forget(tid)
            forgotten.append(tid)
        if not found:
            if held is None and saved and ending:
                held = {"id": tid, "state": "stopped", "kept": True,
                        "ended_because": "trigger.stop"}
            if held is None:
                raise TriggerError(f"no trigger {tid!r}")
            dropped = [held]
    else:
        raise TriggerError("give id, or all=true")
    for trigger in found:
        trigger._end("stopped", reason)     # before the thread sees the stop
        trigger.stop_event.set()
    if forgotten or (ending and dropped):
        # A retry that was already starting when we forgot it: stop it too.
        gone = set(forgotten) | {d["id"] for d in dropped if d}
        with _lock:
            late = [t for t in _triggers.values()
                    if t.id in gone and t.state == "running" and t not in found]
        for trigger in late:
            trigger._end("stopped", reason)
            trigger.stop_event.set()
        found += late
    for trigger in found:
        if trigger.thread is not None:
            trigger.thread.join(2)
    return {"stopped": [t.status() for t in found] + [d for d in dropped if d]}


def stop_account(name: str) -> None:
    """Account ``name`` was deleted on this device: stop its triggers for good
    (kept ones are forgotten, so they never start again)."""
    with _lock:
        found = [t for t in _triggers.values() if t.account == name and t.state == "running"]
    for tid in kept.waiting_ids(lambda owner: owner == name):
        kept.drop(tid)
    for entry in kept.load():
        if entry.get("id") and entry.get("account") == name:
            kept.forget(entry["id"])
    for trigger in found:
        trigger._end("stopped", "account_gone")
        trigger.stop_event.set()
    for trigger in found:
        if trigger.thread is not None and trigger.thread is not threading.current_thread():
            trigger.thread.join(2)
    if found:
        log.info("account %s was deleted: %d trigger(s) stopped", name, len(found))


control.on_unregister(stop_account)


def stop_all() -> None:
    """Daemon shutdown: end every trigger; kept ones start again next time."""
    kept.close()
    stop({"all": True}, reason="shutdown")


def send_message(params: dict) -> dict:
    """message.send: a chat message now to another account on this device."""
    text = params.get("text")
    if not isinstance(text, str) or not text.strip():
        raise TriggerError("text must be what to say")
    chat = params.get("chat")
    if chat is not None and (not isinstance(chat, str) or not chat.strip()):
        raise TriggerError("chat must be a chat session id")
    source = control.current()
    asked = params.get("to_account")

    def refused(error: str, to=None) -> TriggerError:
        # A named target that could not be sent to is still a failed message (recent_messages).
        if to is None and isinstance(asked, str) and asked.strip():
            try:
                to = notify.find_account(asked)
            except notify.AccountError:
                to = asked.strip()
        if to is not None:
            notify.log_message(source, to, False, error, body=text)
        return TriggerError(error)

    try:
        target = notify.resolve_account(asked, source)
    except notify.AccountError as exc:
        raise refused(str(exc).replace("notify_account", "to_account")) from None
    if target == source:
        raise TriggerError("to_account is this account itself; name another one")
    if len(text) > MAX_MESSAGE_CHARS:
        raise refused(f"text is {len(text)} characters; at most {MAX_MESSAGE_CHARS}", target)
    wait = notify.message_room(source, target)
    if wait:
        raise refused(wait, target)
    detail = {"from_account": source, "from": control.label(source), "device": _device_name(),
              "reply_with": f"message.send to_account={source}"}
    if chat:
        chat, chat_from = chat.strip(), "given"
    else:
        chat = notify.inbox(target)
        chat_from = "inbox" if chat else "main"
    error = notify.send_wait(notify.compose(text, detail), chat, target)
    if error:
        notify.unsent(source, target)
        raise refused(f"account {target} ({control.label(target)}): {error}", target)
    notify.log_message(source, target, True, body=text)
    return {"sent": True, "to_account": target, "to": control.label(target),
            "chat": chat or "main", "chat_from": chat_from}


MAX_CHAT_ID = 200


def _inbox_entry(account: str) -> dict:
    chat = notify.inbox(account)
    return {"account": account, "label": control.label(account), "chat": chat or "main"}


def message_inbox(params: dict) -> dict:
    """message.inbox: set, clear or show an account's default chat on this device."""
    chat, clear, name = params.get("chat"), params.get("clear"), params.get("account")
    if chat is not None and (not isinstance(chat, str) or not chat.strip()
                             or len(chat.strip()) > MAX_CHAT_ID):
        raise TriggerError("chat must be a chat session id")
    if clear is not None and not isinstance(clear, bool):
        raise TriggerError("clear must be true or false")
    if chat is not None and clear:
        raise TriggerError("give chat or clear, not both")
    source = control.current() or control.primary() or config.MAIN_ACCOUNT
    if name in (None, ""):
        if chat is None and not clear:
            names = list(control.connected()) or [source]
            return {"inboxes": [_inbox_entry(n) for n in names]}
        target = source
    else:
        try:
            target = notify.find_account(name)
        except notify.AccountError as exc:
            raise TriggerError(str(exc).replace("notify_account", "account")) from None
    if (chat is not None or clear) and target != source:
        # A chat id belongs to the Muse of the account that set it: one account
        # must not point (or reset) another account's messages elsewhere.
        raise TriggerError(
            f"account {source} can only change its own inbox, not account {target}'s "
            f"({control.label(target)}); showing it is fine (account={target} alone)")
    try:
        if chat is not None:
            config.set_inbox_chat(target, chat.strip())
        elif clear:
            config.set_inbox_chat(target, None)
    except (OSError, ValueError) as exc:
        raise TriggerError(f"could not save the inbox of account {target}: {exc}") from None
    out = _inbox_entry(target)
    if chat is not None:
        out["set"] = True
    elif clear:
        out["cleared"] = True
    return out


OPERATIONS = {"trigger.start": start, "trigger.list": list_triggers, "trigger.stop": stop,
              "message.send": send_message, "message.inbox": message_inbox}
