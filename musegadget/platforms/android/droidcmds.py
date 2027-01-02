"""Android phone commands: windows and nodes (accessibility), screenshots,
touch, keys and text, apps, the clipboard. The app does the work
(``droid``); this module checks parameters and shapes the answers the
way the desktop commands do, so screen.capture's scale and origin feed
input.touch unchanged.
"""

from __future__ import annotations

import base64
import logging
import time

from musegadget import focusguard, grid, inputlock, raw_input, screen, textlen, treemeasure, uibudget
from musegadget import treelines
from musegadget.platforms.android import droid, droidguard
from musegadget.platforms.android.droid import DroidError

log = logging.getLogger(__name__)

MAX_NODES = 2000
DEFAULT_TREE_NODES = 300
DEFAULT_FIND = 20
MAX_WAIT_MS = 120_000
WAIT_POLL_S = 0.25
MAX_GESTURE_MS = 60_000
_ACTIONS = ("click", "long_click", "set_text", "clear", "focus", "scroll_forward",
            "scroll_backward", "check", "expand", "collapse", "dismiss", "select",
            "copy", "paste", "cut", "show_on_screen")
_KEYS = ("back", "home", "recents", "notifications", "quick_settings", "enter",
         "backspace", "delete", "lock", "screenshot", "power", "split_screen") + focusguard.MEDIA_KEYS
_TOUCH = ("tap", "double", "long", "swipe", "drag", "pinch", "multi")

_SCALE = {
    "scale": {"type": "number", "description": "screen.capture scale, if x/y are image pixels."},
    "origin_x": {"type": "integer", "description": "screen.capture origin.x."},
    "origin_y": {"type": "integer", "description": "screen.capture origin.y."},
}
_MATCH = {
    "text": {"type": "string", "description": "Text substring (case-insensitive)."},
    "desc": {"type": "string", "description": "Content description substring."},
    "id": {"type": "string", "description": "View id, e.g. com.app:id/send or send."},
    "class_name": {"type": "string", "description": "Class substring, e.g. EditText."},
    "package": {"type": "string", "description": "Only this app's windows."},
    "window": {"type": "integer", "description": "Only this window (ui.windows id)."},
    "clickable": {"type": "boolean", "description": "Only nodes that can be clicked."},
}
_STALE_OK = {"type": "boolean", "description": (
    "Act even if the node changed since ui.tree/ui.find (other text; moved/resized > 8 px when "
    "the action touches its place on screen). Default false: such a ref is refused as stale. "
    "Text typed into an editable field never makes it stale.")}
MAX_CANDIDATES = 5

FRONT_STATE_DOC = (
    "front_state: app, home_screen (the default launcher), lock_screen, app_switcher (Recents / "
    "多任务界面 on screen, not an app: switcher_cards lists the cards' package names; tap a card "
    "or ui.app_switcher open=<package> to get back to an app) or springboard (the notification "
    "shade, quick settings or other system UI over an app; same value as the iPhone's); "
    "front_state_by says from what (tree, active_window, launcher, lock_state, self = Muse "
    "Gadget itself in front)."
)

SPECS = {
    "ui.app_switcher": {
        "description": (
            "Open Recents (多任务界面, the App Switcher) and read it: the system's Recents action "
            "(like the recents key; once more when nothing changed; none when it is already open), "
            "then what is in front as ui.windows reads it. Returns front_state (app_switcher when "
            "open), front_state_by, switcher_cards (package names of the cards), note, package, "
            "attempts (presses sent), elapsed_ms, via. open=<package> then taps that app's card: "
            "opened, front_state and package after the tap. Refused on the lock screen."
        ),
        "required": {},
        "optional": {
            "open": {"type": "string", "description": (
                "Package of a card to tap once Recents is open (e.g. com.android.settings); "
                "nothing is tapped when that card is not there.")},
        },
        "timeout_ms": 40000,
    },
    "ui.windows": {
        "description": (
            "Windows on the phone screen now (apps, dialogs, keyboard, system bars): "
            "id, type, package, title, bounds, focused/active. " + FRONT_STATE_DOC
        ),
        "required": {},
        "optional": {},
    },
    "ui.tree": {
        "description": (
            "The accessibility nodes of the active app window (or one window): ref, "
            "class, text, desc, id, bounds, and what each can do (click, long, edit, "
            "scroll, check). Refs last until the next ui.tree or ui.find (result snapshot). "
            "offscreen: true = not visible now; scroll: ref of the list around it (ui.act scroll_forward). "
            "front_state as in ui.windows (app_switcher + switcher_cards when Recents is on screen). "
            + treemeasure.SPEC
        ),
        "required": {},
        "optional": {
            "window": {"type": "integer", "description": "ui.windows id. Default: the active window."},
            "max_nodes": {"type": "integer", "description": f"Default {DEFAULT_TREE_NODES}, max {MAX_NODES}."},
            "all": {"type": "boolean", "description": "Also invisible and empty layout nodes. Default false."},
        },
    },
    "ui.find": {
        "description": ("Nodes matching text/desc/id/class in every window (or one; pop-ups and menus "
                        "are windows too), with refs and snapshot. No match: reason no_tree (the app draws "
                        "its own UI) or not_found, with a hint. " + uibudget.SPEC.strip()),
        "required": {},
        "optional": {**_MATCH, "max": {"type": "integer", "description": f"Default {DEFAULT_FIND}."},
                     "include_offscreen": {"type": "boolean", "description": (
                         "Also nodes not visible now (scrolled away), marked offscreen. Default false.")}},
    },
    "ui.act": {
        "description": (
            "Do an accessibility action on a node: " + "/".join(_ACTIONS) +
            " (set_text replaces the text with text). Give ref, or find_text to act on the one "
            "visible node with that text. A ref whose node changed since ui.find is refused as stale."
        ),
        "required": {},
        "optional": {
            "ref": {"type": "integer", "description": "Node ref from ui.tree or ui.find."},
            "find_text": {"type": "string", "description": (
                "Instead of ref: text/desc substring (case-insensitive, an exact match wins); "
                "must match exactly one visible node, else the candidates are listed.")},
            "role": {"type": "string", "description": "find_text: only this class, e.g. Button."},
            "window": {"type": "string", "description": "find_text: only this window (ui.windows id) or app (package/title)."},
            "action": {"type": "string", "description": "Action name. Default click."},
            "text": {"type": "string", "description": "set_text: the new text."},
            "stale_ok": _STALE_OK,
        },
    },
    "ui.wait": {
        "description": ("Wait until a node matching text/desc/id/class appears (or is gone), or, with "
                        "package alone, until that app is in front (or not), or, with window alone, until "
                        "that window is open (or closed), or with ocr_text until OCR finds that text on screen "
                        "(about once a second; x/y/width/height narrow it). Times out with an error."),
        "required": {},
        "optional": {
            **_MATCH,
            "package": {"type": "string", "description": (
                "With text/desc/id/class: only this app's windows. Alone: wait for this app in front.")},
            "window": {"type": "string", "description": (
                "ui.windows id, or an app by package/title. With text/desc/id/class: only that window. "
                "Alone: wait for that window.")},
            "ocr_text": {"type": "string", "description": "Wait for this text in OCR of the screen (case/space-insensitive)."},
            "x": {"type": "integer", "description": "ocr_text area: left, screen pixels (with y, width, height)."},
            "y": {"type": "integer", "description": "ocr_text area: top."},
            "width": {"type": "integer", "description": "ocr_text area: width."},
            "height": {"type": "integer", "description": "ocr_text area: height."},
            "gone": {"type": "boolean", "description": "Wait for it to disappear."},
            "timeout_ms": {"type": "integer", "description": f"Default 10000, max {MAX_WAIT_MS}."},
        },
    },
    "screen.capture": {
        "description": (
            "Screenshot (Android 11+) of the screen or an area. " + screen.SAVED_DOC +
            "Returns width/height, scale (image px per screen px) and origin; pass scale+origin "
            "to input.touch to tap image coordinates. Secure screens come out black."
        ),
        "required": {},
        "optional": {
            "x": {"type": "integer", "description": "Area: left edge, screen pixels (with y, width, height)."},
            "y": {"type": "integer", "description": "Area: top edge."},
            "width": {"type": "integer", "description": "Area: width."},
            "height": {"type": "integer", "description": "Area: height."},
            "max_width": {"type": "integer", "description": "Max image width. Default 1280."},
            "quality": {"type": "integer", "description": "JPEG quality 10-95. Default 70."},
            **grid.SPECS,
            "save_path": {"type": "string", "description": "Save the JPEG on the phone at this absolute path and return the path instead."},
            "inline": screen.INLINE_SPEC,
            "image_id": screen.IMAGE_ID_SPEC,
            "keep": screen.KEEP_SPEC,
        },
    },
    "input.touch": {
        "description": (
            "Touch the screen by gesture: " + "/".join(_TOUCH) + ". x/y are screen "
            "pixels, or image pixels with screen.capture's scale/origin, or ref."
        ),
        "required": {},
        "optional": {
            "action": {"type": "string", "description": (
                "tap (default)/double/long/swipe/drag/pinch/multi. pinch: two fingers around x/y, "
                "scale >1 zooms in, <1 zooms out. multi: draw the fingers yourself with fingers=.")},
            "scale_factor": {"type": "number", "description": "pinch: how far the fingers spread (2 = twice as far apart, 0.5 = half). Default 2. Alias: pinch_scale."},
            "distance": {"type": "number", "description": "pinch: starting distance between the fingers, in the same units as x/y. Default about 1/6 of the screen width (zoom in) or 1/2 (zoom out)."},
            "fingers": {"type": "array", "description": (
                "multi: one list per finger of points {x, y, t_ms} (or [x, y, t_ms]); the finger is down "
                "from its first point to its last and moves straight between them, a repeated point holds. "
                "Up to 10 fingers (the phone's limit), Android 8.0+.")},
            "x": {"type": "number", "description": "X coordinate."},
            "y": {"type": "number", "description": "Y coordinate."},
            "ref": {"type": "integer", "description": "Touch the center of this node instead of x/y (refused if stale)."},
            "stale_ok": _STALE_OK,
            "end_x": {"type": "number", "description": "swipe/drag end X."},
            "end_y": {"type": "number", "description": "swipe/drag end Y."},
            "duration_ms": {"type": "integer", "description": "Gesture length. Defaults: tap 50, long 800, swipe 300, drag 1500."},
            **_SCALE,
            "window": {"type": "string", "description": "Touch only if this app (package or title) is at the point."},
            "check_foreground": {"type": "boolean", "description": (
                "Default true, like input.keyboard: refuse a touch whose point is not on the app last "
                "touched or typed into (another app's window or a system dialog came over it). "
                "window=... touches another app on purpose; false touches anyway.")},
        },
    },
    "input.keyboard": {
        "description": (
            "Type text into the focused field at the cursor (any language), or press "
            "a key: " + "/".join(_KEYS) + "."
        ),
        "required": {},
        "optional": {
            "text": {"type": "string", "description": "Text to type."},
            "method": {"type": "string", "description": (
                "auto (default): set_text, then paste, then the accessibility input method (Android 13+), "
                "each read back (verified); set_text/paste/ime: only that one.")},
            "keys": {"type": "string", "description": "Key name; several in order with commas (\"back, home\") or as a list. volume_up/volume_down/mute/play_pause/next_track/prev_track/media_stop act on the whole phone (no foreground check)."},
            "window": {"type": "string", "description": "Type only if this app (package or title) is in front."},
            "check_foreground": {"type": "boolean", "description": (
                "Default true: refuse typing when the app in front is not the one last touched or "
                "typed into; back/home/recents switch on purpose. false: type anyway.")},
        },
    },
    "app.list": {
        "description": "Installed apps that can be opened: package, label, version.",
        "required": {},
        "optional": {"query": {"type": "string", "description": "Label or package substring."}},
    },
    "app.start": {
        "description": "Open an app by package or label, or open a link/intent uri (https:, tel:, ...).",
        "required": {},
        "optional": {
            "package": {"type": "string", "description": "Package name."},
            "name": {"type": "string", "description": "App label substring."},
            "uri": {"type": "string", "description": "Uri to open (the system picks the app, or package's)."},
        },
    },
    "clipboard.get": {
        "description": "Read the clipboard text.",
        "required": {},
        "optional": {},
    },
    "clipboard.set": {
        "description": "Put text on the clipboard.",
        "required": {"text": {"type": "string", "description": "Text."}},
        "optional": {},
    },
}
treelines.add_specs(SPECS)


def _int(params: dict, key: str, default: int, low: int, high: int) -> int:
    value = params.get(key)
    if value is None:
        return default
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise DroidError(f"{key} must be a whole number") from None
    return max(low, min(number, high))


def _match(params: dict) -> dict:
    out = {k: params.get(k) for k in ("text", "desc", "id", "class_name", "package", "window", "clickable")
           if params.get(k) not in (None, "")}
    if not any(k in out for k in ("text", "desc", "id", "class_name")):
        raise DroidError("give text, desc, id or class_name to match")
    return out


FRONT_KEYS = ("front_state", "front_state_by", "switcher_cards", "note")


def front_state(cards: bool = False) -> dict:
    """What is in front (the app's FrontState): front_state, front_state_by, switcher_cards,
    note, package (+ cards with bounds and screen when cards=True). {} when it cannot be read."""
    try:
        out = droid.call("front_state", cards=True if cards else None)
    except DroidError:
        return {}
    return out if isinstance(out, dict) else {}


def _with_front(out: dict) -> dict:
    """ui.windows / ui.tree: the front_state keys added (nothing when unknown)."""
    if not isinstance(out, dict):
        return out
    front = front_state()
    if front.get("front_state"):
        for k in FRONT_KEYS:
            if k in front:
                if k == "note" and out.get("note"):
                    out["note"] = f"{out['note']}; {front['note']}"
                else:
                    out[k] = front[k]
    return out


def windows(_params: dict) -> dict:
    return _with_front(droid.call("windows"))


def read_tree(params: dict, keep: bool = True, extras: bool = False, front: bool = True) -> dict:
    """ui.tree's reading. keep=False (ui.act settle=true): no refs handed out, the ones
    Muse holds stay; extras: screen_size and keyboard (format=lines / diff headers)."""
    args = {}
    if not keep:
        args["keep"] = False
    if extras:
        args["extras"] = True
    out = droid.call("tree", window=params.get("window"),
                     max_nodes=_int(params, "max_nodes", DEFAULT_TREE_NODES, 1, MAX_NODES),
                     all=bool(params.get("all")), budget_ms=uibudget.BUDGET_MS, **args)
    if isinstance(out, dict) and "scanned" in out:
        extra = uibudget.fields(len(out.get("nodes") or []) or 1, int(out.get("scanned") or 0),
                                bool(out.pop("timed_out", False)))
        uibudget.join_note(out, extra)
    return _with_front(out) if front else out


def tree(params: dict) -> dict:
    return read_tree(params, extras=params.get("format") == "lines")


class SwitcherError(DroidError):
    """ui.app_switcher did not open Recents: ok:false with reason and the keys read."""

    def __init__(self, message: str, fields: dict):
        super().__init__(message)
        self.fields = fields


SWITCHER_SETTLE_S = 2.5     # Recents' opening animation, then the read settles
SWITCHER_POLL_S = 0.25


def _settle(done, clock, sleep, seconds: float = SWITCHER_SETTLE_S) -> dict:
    """Read what is in front until done(front) or the time is up; the last read."""
    end = clock() + seconds
    while True:
        front = front_state()
        if done(front) or clock() >= end:
            return front
        sleep(SWITCHER_POLL_S)


def _public(front: dict) -> dict:
    return {k: front[k] for k in FRONT_KEYS if k in front}


@inputlock.guarded("ui.app_switcher")
def app_switcher(params: dict, clock=time.monotonic, sleep=time.sleep) -> dict:
    """Open Recents with the system's Recents action (GLOBAL_ACTION_RECENTS, the recents
    key) and read it; open=<package> then clicks that app's card."""
    start = clock()
    want = str(params.get("open") or "").strip()
    droidguard.check_input("input.keyboard", {"keys": "recents"})
    if want:
        droidguard.check_input("app.start", {"package": want})

    def elapsed() -> int:
        return int((clock() - start) * 1000)

    front = front_state()
    if front.get("front_state") == "lock_screen":
        raise SwitcherError("the phone is locked: Recents needs it unlocked; nothing was sent",
                            {"reason": "locked", "package": front.get("package", ""), "attempts": 0,
                             **_public(front), "elapsed_ms": elapsed()})
    attempts = 0

    def opened_or_locked(f: dict) -> bool:
        return f.get("front_state") in ("app_switcher", "lock_screen")

    if front.get("front_state") != "app_switcher":
        before = front.get("package")
        for _ in range(2):
            # A second press only when nothing changed at all: pressed in Recents, the
            # action switches back to the last app.
            if attempts and not (front.get("front_state") == "app" and front.get("package") == before):
                break
            droid.call("key", key="recents")
            attempts += 1
            TARGET.clear()          # the next touch or typing picks the new app
            front = _settle(opened_or_locked, clock, sleep)
            if opened_or_locked(front):
                break
    out = {"package": front.get("package", ""), "attempts": attempts, **_public(front)}
    if attempts:
        out["via"] = "global_action_recents"
    state = front.get("front_state")
    if state != "app_switcher":
        out["note"] = ("锁屏了，没有打开多任务界面" if state == "lock_screen" else
                       f"按多任务键 {attempts} 次后多任务界面仍没有打开（现在：{state or 'unknown'}）；"
                       "可以先 screen.capture 看看")
        out["elapsed_ms"] = elapsed()
        raise SwitcherError(
            f"Recents did not open after {attempts} press(es); in front: {state or 'unknown'} "
            f"({out['package']})", {"reason": "locked" if state == "lock_screen" else "not_opened", **out})
    if want:
        out.update(_open_card(want, clock, sleep))
    out["elapsed_ms"] = elapsed()
    return out


def _open_card(package: str, clock, sleep) -> dict:
    """Click the card of ``package`` in the open Recents; the keys to add to the result."""
    try:
        clicked = droid.call("switcher_open", package=package)
    except DroidError as exc:
        return {"opened": False, "open_error": str(exc)}
    if not clicked.get("clicked"):
        # The card's view refused its click action: tap the middle of its visible part.
        box = clicked.get("bounds") or []
        if len(box) != 4:
            return {"opened": False, "open_error": "the card gave no place to tap; nothing was tapped"}
        x, y = (box[0] + box[2]) // 2, (box[1] + box[3]) // 2
        try:
            droid.call("gesture", strokes=[{"points": [[x, y]], "start_ms": 0, "duration_ms": 50}])
        except DroidError as exc:
            return {"opened": False, "open_error": f"tap failed: {exc}"}
    front = _settle(lambda f: f.get("front_state") != "app_switcher" and f.get("package") == package,
                    clock, sleep)
    now = front.get("package", "")
    out = {"opened": now == package and front.get("front_state") != "app_switcher",
           "package": now, "tapped": clicked.get("tapped"), **_public(front)}
    if front.get("front_state") != "app_switcher":
        # Recents is gone: its cards and note no longer describe the screen.
        out["switcher_cards"] = None
        out["note"] = None
    if not out["opened"]:
        out["open_error"] = f"tapped the card of {package} but {now or 'unknown'} is in front"
    else:
        TARGET.clear()
    return out


def find(params: dict) -> dict:
    extra = {"include_offscreen": True} if params.get("include_offscreen") else {}
    out = droid.call("find", max=_int(params, "max", DEFAULT_FIND, 1, MAX_NODES),
                     budget_ms=uibudget.BUDGET_MS, **_match(params), **extra)
    if not isinstance(out, dict):
        return out
    return budget_fields(out, _why_nothing)


def budget_fields(out: dict, why_nothing=None) -> dict:
    """The app's scanned/timed_out as every platform's keys (uibudget): scanned, and
    truncated/note or reason time_budget when the time budget ran out."""
    timed_out = bool(out.pop("timed_out", False))
    scanned = int(out.get("scanned") or 0)
    found = len(out.get("nodes") or [])
    if not found and not timed_out and why_nothing is not None:
        try:
            out.update(why_nothing())
        except DroidError:
            pass
    return uibudget.join_note(out, uibudget.fields(found, scanned, timed_out))


THIN_TREE = 3
COUNT_CAP = 40


def _why_nothing() -> dict:
    """When ui.find matched nothing: not there, or the app in front has no accessibility
    tree to search (a game, a Flutter or WebGL view)? Same reason/hint as the desktops."""
    front = _front(guard_windows())
    if not front:
        return {}
    info = {"window": {"title": front["title"], "exe": front["exe"]}}
    tree = droid.call("tree", window=front["id"], max_nodes=COUNT_CAP, all=True)
    count = int(tree.get("count") or len(tree.get("nodes") or []))
    info["element_count"] = count if count < COUNT_CAP else f"{COUNT_CAP}+"
    label = repr(front["title"])
    if count <= THIN_TREE:
        info.update(reason="no_tree", hint=(
            f"{label} exposes only {count} accessibility nodes: it draws its own UI (a game, "
            "Flutter, a canvas); use screen.capture and input.touch by coordinates instead"))
    else:
        info.update(reason="not_found", hint=(
            f"{label} has an accessibility tree but nothing matched: text is a substring "
            "match, so check the spelling, look with ui.tree, or scroll and try again"))
    return info


def act(params: dict) -> dict:
    action = params.get("action") or "click"
    if action not in _ACTIONS:
        raise DroidError(f"action must be one of {', '.join(_ACTIONS)}")
    if action == "set_text" and not isinstance(params.get("text"), str):
        raise DroidError("set_text needs text")
    find_text = params.get("find_text")
    has_ref = params.get("ref") is not None
    if find_text not in (None, "") and has_ref:
        raise DroidError("give ref or find_text, not both")
    found = None
    if find_text not in (None, ""):
        found = _find_one(params)
        ref = found["ref"]
    elif has_ref:
        ref = _int(params, "ref", -1, -1, 1 << 30)
    else:
        raise DroidError("give ref (from ui.find/ui.tree) or find_text")
    stale_ok = True if params.get("stale_ok") is True else None
    droidguard.check_input("ui.act", params)
    out = droid.call("act", ref=ref, action=action, text=params.get("text"), stale_ok=stale_ok)
    if isinstance(out, dict):
        # Like Windows: the action and the element acted on (find_text: the node it found).
        out = {"action": action, **out, "ref": ref}
        if found is not None:
            out["node"] = found
            out["element"] = dict(found)
        else:
            out.setdefault("element", {"ref": ref})
    return out


def _window_id(window) -> int | None:
    """find_text's window: a ui.windows id, or an app by package/title."""
    if window in (None, ""):
        return None
    if isinstance(window, int) or (isinstance(window, str) and window.strip().isdigit()):
        return int(window)
    return _named(guard_windows(), window)["id"]


def _label(node: dict) -> str:
    return str(node.get("text") or node.get("desc") or node.get("hint") or "")


def _outermost(nodes: list) -> list:
    """Drop a match lying inside another match with the same label (a button's own text
    view), so the container is the one match."""
    def box(n):
        b = n.get("bounds") or [0, 0, 0, 0]
        return [int(v) for v in b] if len(b) == 4 else [0, 0, 0, 0]

    def inside(a, b):
        return a[0] >= b[0] - 2 and a[1] >= b[1] - 2 and a[2] <= b[2] + 2 and a[3] <= b[3] + 2

    labels = [" ".join(_label(n).split()).casefold() for n in nodes]
    boxes = [box(n) for n in nodes]
    keep = []
    for i, n in enumerate(nodes):
        if any(j != i and labels[j] == labels[i] and inside(boxes[i], boxes[j])
               and not (inside(boxes[j], boxes[i]) and j > i) for j in range(len(nodes))):
            continue
        keep.append(n)
    return keep


def _find_one(params: dict) -> dict:
    """ui.act find_text: the one visible node with this text (an exact match wins)."""
    needle = str(params["find_text"])
    # add: hand out refs without dropping the ones Muse already holds from ui.tree/ui.find.
    query = {"any_text": needle, "include_offscreen": True, "max": MAX_NODES, "add": True,
             "class_name": params.get("role") or None, "window": _window_id(params.get("window")),
             "budget_ms": uibudget.BUDGET_MS}
    answer = droid.call("find", **query)
    nodes = answer.get("nodes") or []
    visible = _outermost([n for n in nodes if not n.get("offscreen")])
    wanted = needle.strip().casefold()
    exact = [n for n in visible if wanted in (str(n.get("text") or "").strip().casefold(),
                                              str(n.get("desc") or "").strip().casefold())]
    if len(exact) > 1:      # a label beside its control: prefer the one that can be clicked
        acting = [n for n in exact if "click" in str(n.get("can") or "").split(",")]
        exact = acting if len(acting) == 1 else exact
    if len(exact) == 1:
        return exact[0]
    if len(visible) == 1:
        return visible[0]
    if not visible:
        hidden = len(nodes)
        hint = f"; {hidden} matches are offscreen; scroll first" if hidden else ""
        if answer.get("timed_out"):
            hint += (f"; the search stopped at its {uibudget.BUDGET_S:g} s time budget after "
                     f"{answer.get('scanned', 0)} elements")
        raise DroidError(f"no visible element with text {needle!r}{hint}")
    pick = exact or visible
    listed = "; ".join(f"ref {n.get('ref')} {n.get('class', '')} {_label(n)[:40]!r} {n.get('bounds')}"
                       for n in pick[:MAX_CANDIDATES])
    more = f" (+{len(pick) - MAX_CANDIDATES} more)" if len(pick) > MAX_CANDIDATES else ""
    raise DroidError(f"{len(pick)} visible elements match {needle!r}: {listed}{more}; "
                     "act on one by ref, or narrow with role/window")


def _wait_check(params: dict):
    """ui.wait's one condition -> (present, kind, what, final): present() is the thing seen
    now (or None); final(seen) hands out a ref for the hit; kind/what as on Windows."""
    if params.get("ocr_text") not in (None, ""):
        return _ocr_check(params)
    selector = any(params.get(k) not in (None, "") for k in ("text", "desc", "id", "class_name"))
    package = params.get("package")
    window = params.get("window")
    if not selector and package not in (None, ""):
        from musegadget.platforms.android.droidtrig import _has  # droidtrig imports this module

        def front_app():
            front = _front(guard_windows())
            if front and (front["exe"] == package or _has(front["exe"], package)):
                return {"package": front["exe"], "title": front["title"], "id": front["id"]}
            return None
        return front_app, "window", f"window {{'package': {package!r}}}", None
    if not selector and window not in (None, ""):
        def a_window():
            found = _window_like(guard_windows(), window)
            if found is None:
                return None
            return {"id": found["id"], "title": found["title"], "package": found["exe"],
                    "type": found["type"]}
        return a_window, "window", f"window {{'window': {window!r}}}", None
    criteria = _match(params)
    what = f"element {criteria}"

    def query() -> dict | None:
        if criteria.get("window") is None:
            return criteria
        try:        # an app's window by name: it may not be open yet (or any more)
            return {**criteria, "window": _window_id(criteria["window"])}
        except DroidError:
            return None

    def node():
        # keep=False: polling must not replace (or add to) the refs Muse holds.
        q = query()
        found = droid.call("find", max=1, keep=False, **q).get("nodes") or [] if q else []
        return found[0] if found else None

    def final(_seen):
        q = query()
        found = droid.call("find", max=1, add=True, **q).get("nodes") or [] if q else []
        return found[0] if found else None
    return node, "element", what, final


OCR_POLL_S = 1.0        # ui.wait ocr_text: at most about one screen read a second


def _ocr_check(params: dict):
    """ui.wait ocr_text: the text in OCR of the screen (or x/y/width/height), as on the desktops."""
    from musegadget.platforms.android import droidvision
    from musegadget.triggers import TriggerError
    text = params["ocr_text"]
    if not isinstance(text, str) or not text.strip():
        raise DroidError("ocr_text must be non-empty text")
    keys = ("x", "y", "width", "height", "scale", "origin_x", "origin_y", "zoom")
    try:
        condition = droidvision.text_condition(
            {**{k: params[k] for k in keys if params.get(k) is not None}, "text": text})
    except TriggerError as exc:
        raise DroidError(str(exc)) from None
    last = [0.0]

    def seen():
        wait = OCR_POLL_S - (time.monotonic() - last[0])
        if last[0] and wait > 0:
            time.sleep(wait)
        last[0] = time.monotonic()
        try:
            met, point, info = condition.check()
        except TriggerError as exc:
            raise DroidError(str(exc)) from None
        if not met:
            return None
        hit = {"text": info.get("line", "")}
        if point is not None:
            hit["center"] = {"x": point[0], "y": point[1]}
        return hit
    return seen, "text", f"text {text!r} (OCR)", None


def _window_like(windows: list[dict], window) -> dict | None:
    """ui.wait window alone: the window with this ui.windows id, or an app's window by
    package/title (not the keyboard)."""
    if isinstance(window, int) or (isinstance(window, str) and window.strip().isdigit()):
        return next((w for w in windows if w["id"] == int(window)), None)
    needle = str(window).strip().lower()
    return next((w for w in windows if w["type"] != "keyboard" and (
        needle in str(w["exe"]).lower() or needle in str(w["title"]).lower())), None)


def wait(params: dict, clock=time.monotonic, sleep=time.sleep) -> dict:
    check, kind, what, final = _wait_check(params)
    gone = bool(params.get("gone"))
    timeout = _int(params, "timeout_ms", 10_000, 0, MAX_WAIT_MS) / 1000
    began = clock()
    checks = 0
    was_present = None
    while True:
        found = check()
        checks += 1
        if gone and was_present is None:
            was_present = found is not None
        if found is not None and not gone and final is not None:
            found = final(found)            # the hit gets a ref (gone between: keep polling)
        if (found is not None) != gone:
            waited_ms = round((clock() - began) * 1000)
            out = {"ok": True, "waited_ms": waited_ms, "gone": gone, "checks": checks}
            if gone:
                out["was_present"] = bool(was_present)
                given = {k: params[k] for k in ("text", "desc", "id", "class_name", "package", "window", "ocr_text")
                         if params.get(k) not in (None, "")}
                out["matched"] = {"kind": kind, **given}
            else:
                out[kind] = found
                out["matched"] = {"kind": kind, **found}
            return out
        if clock() - began >= timeout:
            waited_ms = round((clock() - began) * 1000)
            raise DroidError(f"timed out after {waited_ms} ms waiting for "
                             f"{what} to {'disappear' if gone else 'appear'}")
        sleep(WAIT_POLL_S)


def capture(params: dict) -> dict:
    if params.get("image_id"):
        try:
            return screen.recall(params)
        except screen.ScreenError as exc:
            raise DroidError(str(exc)) from None
    params = screen.with_grid_default(params)
    try:
        _monitor, max_width, quality, max_bytes = screen.clamp_params(params)
        grid_opts = screen.grid_options(params)
    except screen.ScreenError as exc:
        raise DroidError(str(exc)) from None
    area = None
    if any(params.get(k) is not None for k in ("x", "y", "width", "height")):
        try:
            area = {"x": int(params.get("x") or 0), "y": int(params.get("y") or 0),
                    "width": int(params["width"]), "height": int(params["height"])}
        except (KeyError, TypeError, ValueError):
            raise DroidError("an area needs x, y, width and height") from None
    plan = _grid_plan(area, max_width, grid_opts) if grid_opts["mode"] != "off" else None
    sent = None if plan is None else (plan if plan.get("mode") != "points" else grid.android_plan(plan))
    shot = droid.call("screenshot", max_width=max_width, quality=quality,
                      max_bytes=max_bytes, area=area, grid=sent)
    if plan is not None:
        shot["grid"] = grid.describe(plan, shot.get("scale") or 1.0)
    if params.get("inline") is not True:
        jpeg = base64.b64decode(shot.pop("data_b64", "") or "")
        try:
            screen.deliver(shot, jpeg, params)
        except (screen.ScreenError, OSError) as exc:
            raise DroidError(str(exc)) from None
    return shot


def _grid_plan(area: dict | None, max_width: int, options: dict | None = None) -> dict:
    """The overlay for the screen (or area, clipped to it as the phone clips it).

    Points (default): the whole plan in picture px, for the picture the phone makes
    first (width min(area, max_width), height scaled down and floored as it does);
    ShotGrid.kt scales it if the phone shrinks the picture further. Lines: the old
    cell grid at the phone's own density."""
    options = options or grid.options({})
    info = droid.call("info")["screen"]
    sw, sh = int(info["width"]), int(info["height"])
    left = top = 0
    if area is None:
        width, height = sw, sh
    else:
        left, top = min(max(area["x"], 0), sw - 1), min(max(area["y"], 0), sh - 1)
        width, height = min(area["width"], sw - left), min(area["height"], sh - top)
        if width <= 0 or height <= 0:
            raise DroidError("the area is outside the screen")
    if options["mode"] == "lines":
        return grid.plan(width, height, min(1.0, max_width / width),
                         (info.get("density_dpi") or 160) / 160)
    pic_w = min(width, max_width)
    pic_h = max(1, height * pic_w // width)
    try:
        return grid.plan_points(width, height, left, top, pic_w, pic_h, options)
    except grid.GridError as exc:
        raise DroidError(str(exc)) from None


def _point(params: dict, prefix: str = "") -> tuple[int, int] | None:
    x, y = params.get(prefix + "x"), params.get(prefix + "y")
    if x is None and y is None:
        return None
    if x is None or y is None:
        raise DroidError(f"give both {prefix}x and {prefix}y")
    try:
        return raw_input.to_screen_point(x, y, params.get("scale"),
                                         params.get("origin_x"), params.get("origin_y"))
    except (raw_input.InputError, TypeError, ValueError) as exc:
        raise DroidError(str(exc)) from None


TARGET = focusguard.Target()        # the app being worked on (input.* checks it)
_PASS_THROUGH = ("keyboard", "overlay", "magnifier", "divider")   # never stop a touch on these


def guard_windows() -> list[dict]:
    """The phone's windows, front-most first, as focusguard compares them (an app's
    windows share its package, so a dialog of the app counts as the app)."""
    out = []
    for w in droid.call("windows").get("windows") or []:
        bounds = list(w.get("bounds") or [0, 0, 0, 0]) + [0, 0, 0, 0]
        package = w.get("package") or ""
        out.append({"id": w.get("id"), "title": w.get("title") or package, "exe": package,
                    "owner": package or w.get("id"), "type": w.get("type"),
                    "layer": w.get("layer") or 0, "active": bool(w.get("active")),
                    "rect": {"left": bounds[0], "top": bounds[1],
                             "right": bounds[2], "bottom": bounds[3]}})
    out.sort(key=lambda w: -w["layer"])
    return out


def _front(windows: list[dict]) -> dict | None:
    return next((w for w in windows if w["active"] and w["type"] == "app"), None) \
        or next((w for w in windows if w["type"] == "app"), None)


def _named(windows: list[dict], window) -> dict:
    needle = str(window).strip().lower()
    for w in windows:
        if w["type"] != "keyboard" and (needle in str(w["exe"]).lower()
                                        or needle in str(w["title"]).lower()):
            return w
    raise DroidError(f"no window of an app like {window!r}; ui.windows lists them")


def _target(windows: list[dict]) -> dict:
    """The app being worked on: its window when listed, else as remembered. A window
    fully covered (the notification shade pulled all the way down) drops out of the
    accessibility window list, and the app is still the target then."""
    remembered = TARGET.get()
    owner = remembered.get("owner")
    if not owner:
        return {}
    return next((w for w in windows if w["owner"] == owner), remembered)


def check_touch(x: int, y: int, window=None) -> dict | None:
    """focusguard's click rule on the phone; the window under the point."""
    windows = guard_windows()
    under = focusguard.window_at(windows, x, y)
    if under and under["type"] in _PASS_THROUGH:
        return under
    if window:
        why = focusguard.wrong_window(x, y, under, _named(windows, window))
    else:
        why = focusguard.click_refusal(x, y, under, _target(windows), _front(windows), verb="touch")
    if why:
        raise DroidError(f"nothing touched: {why}")
    return under


def _remember_at(x: int, y: int) -> None:
    try:
        under = focusguard.window_at(guard_windows(), x, y)
    except DroidError:
        return
    if under and under["type"] == "app":
        TARGET.remember(under)


def _fingers(params: dict) -> list[list[list[int]]]:
    """multi's fingers as [[[t_ms, x, y], ...], ...] in screen pixels."""
    fingers = params.get("fingers")
    if not isinstance(fingers, list) or not fingers:
        raise DroidError("fingers is required: [[{x, y, t_ms}, ...], ...], one list per finger")
    if len(fingers) > 10:
        raise DroidError("at most 10 fingers in one call")
    out = []
    for n, finger in enumerate(fingers, 1):
        if not isinstance(finger, list) or not finger:
            raise DroidError(f"finger {n} has no points")
        pts = []
        for p in finger:
            if isinstance(p, dict):
                x, y, t = p.get("x"), p.get("y"), p.get("t_ms", p.get("t"))
            elif isinstance(p, (list, tuple)) and len(p) == 3:
                x, y, t = p
            else:
                raise DroidError("each point is {x, y, t_ms} (or [x, y, t_ms])")
            if t is None:
                raise DroidError("each point needs t_ms")
            point = _point({**params, "x": x, "y": y})
            try:
                t = max(0, round(float(t)))
            except (TypeError, ValueError):
                raise DroidError("t_ms must be a number") from None
            if t > MAX_GESTURE_MS:
                raise DroidError(f"t_ms is at most {MAX_GESTURE_MS}")
            if pts and t < pts[-1][0]:
                raise DroidError("t_ms must not go back within a finger")
            pts.append([t, int(point[0]), int(point[1])])
        out.append(pts)
    return out


def _pinch_fingers(params: dict, center: tuple[int, int]) -> tuple[list, float, int]:
    """Two fingers on a 45° line through center, moving apart (scale > 1) or together."""
    raw = params.get("scale_factor", params.get("pinch_scale"))
    try:
        factor = float(raw) if raw is not None else 2.0
    except (TypeError, ValueError):
        raise DroidError("scale_factor must be a number") from None
    factor = max(0.2, min(factor, 5.0))
    ms = _int(params, "duration_ms", 500, 150, 5000)
    screen = (droid.call("info").get("screen") or {})
    width, height = int(screen.get("width") or 1080), int(screen.get("height") or 2340)
    if params.get("distance") is not None:
        try:
            dist = float(params["distance"]) / float(params.get("scale") or 1)
        except (TypeError, ValueError, ZeroDivisionError):
            raise DroidError("distance must be a number") from None
    else:
        dist = width * (0.16 if factor >= 1 else 0.5)
    # Half the distance along each axis of a 45° line.
    start = max(20.0, dist / 2 / 2 ** 0.5)
    end = max(20.0, start * factor)
    room = min(center[0], width - 1 - center[0], center[1], height - 1 - center[1])
    start, end = min(start, max(room, 20)), min(end, max(room, 20))

    def finger(sign: int) -> list:
        a = [round(center[0] + sign * start), round(center[1] + sign * start)]
        b = [round(center[0] + sign * end), round(center[1] + sign * end)]
        return [[0, *a], [60, *a], [60 + ms, *b], [60 + ms + 120, *b]]

    return [finger(-1), finger(1)], factor, ms


@inputlock.guarded("input.touch")
def touch(params: dict) -> dict:
    action = params.get("action") or "tap"
    if action not in _TOUCH:
        raise DroidError(f"action must be one of {', '.join(_TOUCH)}")
    if action == "multi":
        fingers = _fingers(params)
        droidguard.check_input("input.touch", params, point=(fingers[0][0][1], fingers[0][0][2]))
        seen = {}
        if params.get("check_foreground", True) is not False or params.get("window"):
            under = check_touch(fingers[0][0][1], fingers[0][0][2], params.get("window"))
            if under:
                seen["window"] = {"title": under["title"], "exe": under["exe"]}
        answer = droid.call("fingers", fingers=fingers)
        return {"action": action, **seen, **answer}
    start = _point(params)
    seen_ref = {}
    if params.get("ref") is not None:
        if start is not None:
            raise DroidError("give x/y or ref, not both")
        center = droid.call("center", ref=_int(params, "ref", -1, -1, 1 << 30),
                            stale_ok=True if params.get("stale_ok") is True else None)
        start = (int(center["x"]), int(center["y"]))
        if center.get("snapshot") is not None:
            seen_ref = {"ref": params["ref"], "snapshot": center["snapshot"]}
    if start is None:
        raise DroidError("give x/y or ref")
    droidguard.check_input("input.touch", params, point=start)
    if action == "pinch":
        fingers, factor, ms = _pinch_fingers(params, start)
        seen = {}
        if params.get("check_foreground", True) is not False or params.get("window"):
            under = check_touch(start[0], start[1], params.get("window"))
            if under:
                seen["window"] = {"title": under["title"], "exe": under["exe"]}
        answer = droid.call("fingers", fingers=fingers)
        out = {"action": action, "x": start[0], "y": start[1], "pinched": factor,
               "duration_ms": ms, **seen_ref, **seen, **answer}
        if params.get("scale_factor", params.get("pinch_scale")) is None and params.get("scale") is not None:
            out["note"] = ("scale here is screen.capture's scale (image pixels); the pinch used the "
                           "default scale_factor 2. Pass scale_factor to zoom by another amount.")
        return out
    defaults = {"tap": 50, "double": 50, "long": 800, "swipe": 300, "drag": 1500}
    duration = _int(params, "duration_ms", defaults[action], 1, MAX_GESTURE_MS)
    if action in ("swipe", "drag"):
        end = _point(params, "end_")
        if end is None:
            raise DroidError(f"{action} needs end_x and end_y")
        if action == "drag":
            # Hold still first, so the app takes it as a drag, not a fling.
            strokes = [{"points": [start, start, end], "start_ms": 0, "duration_ms": duration}]
        else:
            strokes = [{"points": [start, end], "start_ms": 0, "duration_ms": duration}]
    elif action == "double":
        strokes = [{"points": [start], "start_ms": 0, "duration_ms": duration},
                   {"points": [start], "start_ms": duration + 80, "duration_ms": duration}]
    else:
        strokes = [{"points": [start], "start_ms": 0, "duration_ms": duration}]
    for stroke in strokes:
        stroke["points"] = [[int(x), int(y)] for x, y in stroke["points"]]
    seen = {}
    if params.get("check_foreground", True) is not False or params.get("window"):
        under = check_touch(start[0], start[1], params.get("window"))
        if under:
            seen["window"] = {"title": under["title"], "exe": under["exe"]}
    # A tap on a ref: the node's own click action when it (or its clickable parent) covers
    # the point, else the gesture; the answer's method says which.
    by_ref = int(params["ref"]) if action == "tap" and seen_ref else None
    answer = droid.call("gesture", strokes=strokes, ref=by_ref)
    if action in ("tap", "double", "long"):
        _remember_at(*start)
    return {"action": action, "x": start[0], "y": start[1], **seen_ref, **seen, **answer}


def check_typing(window=None) -> dict | None:
    """focusguard's typing rule on the phone; the app in front."""
    windows = guard_windows()
    front = _front(windows)
    if window:
        wanted = _named(windows, window)
        if not focusguard.same_window(front, wanted):
            raise DroidError(f"nothing typed: {wanted['title']!r} is not in front "
                             f"({focusguard.name(front)} is)")
        TARGET.remember(wanted)
        return front
    why = focusguard.typing_refusal(front, _target(windows))
    if why:
        raise DroidError(f"nothing typed: {why}")
    return front


@inputlock.guarded("input.keyboard")
def keyboard(params: dict) -> dict:
    text, key = params.get("text"), params.get("keys")
    if (text is None) == (key is None):
        raise DroidError("give text or keys")
    keys = []
    if key is not None:
        try:
            keys = [focusguard.media_key(k) or k.lower() for k in focusguard.key_presses(key)]
        except focusguard.KeysError as exc:
            raise DroidError(f"{exc}; phone keys: {', '.join(_KEYS)}") from None
        bad = [k for k in keys if k not in _KEYS]
        if bad:
            raise DroidError(f"keys must be one of {', '.join(_KEYS)} (got {bad[0]!r}); "
                             f"several in order: [\"back\", \"home\"]")
    droidguard.check_input("input.keyboard", params)
    switching = focusguard.any_switches(keys, phone=True)
    # Volume and media keys go to the whole phone, whatever app is in front.
    media = focusguard.all_media(keys)
    if (params.get("check_foreground", True) is not False and not switching and not media) or params.get("window"):
        check_typing(params.get("window"))
    if switching:
        TARGET.clear()          # the next touch or typing picks the new app
    if text is not None:
        if not isinstance(text, str):
            raise DroidError("text must be a string")
        method = params.get("method")
        if method is not None and method not in TYPE_METHODS:
            raise DroidError(f"method must be one of {', '.join(TYPE_METHODS)}")
        log.info("input.keyboard: %s", textlen.typing_label(text))     # never the text itself
        return droid.call("type", text=text, method=method)
    result = {}
    for k in keys:
        result = droid.call("key", key="backspace" if k == "delete" else k)
    if len(keys) > 1 and isinstance(result, dict):
        result = {**result, "pressed": keys}
    return result


def app_list(params: dict) -> dict:
    return droid.call("apps", query=params.get("query") or None)


def app_start(params: dict) -> dict:
    if not any(params.get(k) for k in ("package", "name", "uri")):
        raise DroidError("give package, name or uri")
    droidguard.check_input("app.start", params)
    out = droid.call("launch", package=params.get("package") or None,
                     name=params.get("name") or None, uri=params.get("uri") or None)
    # Like ui.window focus on the desktops: the app just started is the one being
    # worked on (once it is in front), so input to anything that covers it is refused.
    TARGET.clear()
    for _ in range(START_CHECKS):
        time.sleep(START_POLL_S)
        try:
            front = _front(guard_windows())
        except DroidError:
            break
        wanted = params.get("package")
        if front and (not wanted or front["exe"] == wanted):
            TARGET.remember(front)
            if isinstance(out, dict):
                out["target"] = {"title": front["title"], "exe": front["exe"]}
            break
    return out


TYPE_METHODS = ("auto", "set_text", "paste", "ime")
START_CHECKS = 10
START_POLL_S = 0.2


def clipboard_get(_params: dict) -> dict:
    return droid.call("clipboard_get")


def clipboard_set(params: dict) -> dict:
    if not isinstance(params.get("text"), str):
        raise DroidError("text must be a string")
    return droid.call("clipboard_set", text=params["text"])


OPERATIONS = {
    "ui.windows": windows, "ui.tree": tree, "ui.app_switcher": app_switcher, "ui.find": find, "ui.act": act, "ui.wait": wait,
    "screen.capture": capture, "input.touch": touch, "input.keyboard": keyboard,
    "app.list": app_list, "app.start": app_start,
    "clipboard.get": clipboard_get, "clipboard.set": clipboard_set,
}
