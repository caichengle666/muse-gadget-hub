"""Android phone commands: windows and nodes (accessibility), screenshots,
touch, keys and text, apps, the clipboard. The app does the work
(``droid``); this module checks parameters and shapes the answers the
way the desktop commands do, so screen.capture's scale and origin feed
input.touch unchanged.
"""

from __future__ import annotations

import base64
import time

from musegadget import droid, grid, raw_input, screen
from musegadget.droid import DroidError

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
         "backspace", "delete", "lock", "screenshot", "power", "split_screen")
_TOUCH = ("tap", "double", "long", "swipe", "drag")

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

SPECS = {
    "ui.windows": {
        "description": (
            "Windows on the phone screen now (apps, dialogs, keyboard, system bars): "
            "id, type, package, title, bounds, focused/active."
        ),
        "required": {},
        "optional": {},
    },
    "ui.tree": {
        "description": (
            "The accessibility nodes of the active app window (or one window): ref, "
            "class, text, desc, id, bounds, and what each can do (click, long, edit, "
            "scroll, check). Refs last until the next ui.tree or ui.find."
        ),
        "required": {},
        "optional": {
            "window": {"type": "integer", "description": "ui.windows id. Default: the active window."},
            "max_nodes": {"type": "integer", "description": f"Default {DEFAULT_TREE_NODES}, max {MAX_NODES}."},
            "all": {"type": "boolean", "description": "Also invisible and empty layout nodes. Default false."},
        },
    },
    "ui.find": {
        "description": "Nodes matching text/desc/id/class in every window (or one), with refs.",
        "required": {},
        "optional": {**_MATCH, "max": {"type": "integer", "description": f"Default {DEFAULT_FIND}."}},
    },
    "ui.act": {
        "description": (
            "Do an accessibility action on a node: " + "/".join(_ACTIONS) +
            " (set_text replaces the text with text)."
        ),
        "required": {
            "ref": {"type": "integer", "description": "Node ref from ui.tree or ui.find."},
            "action": {"type": "string", "description": "Action name."},
        },
        "optional": {"text": {"type": "string", "description": "set_text: the new text."}},
    },
    "ui.wait": {
        "description": "Wait until a node matching text/desc/id/class appears (or is gone).",
        "required": {},
        "optional": {
            **_MATCH,
            "gone": {"type": "boolean", "description": "Wait for it to disappear."},
            "timeout_ms": {"type": "integer", "description": f"Default 10000, max {MAX_WAIT_MS}."},
        },
    },
    "screen.capture": {
        "description": (
            "Screenshot as base64 JPEG (Android 11+): the screen or an area. Returns "
            "width/height, scale (image px per screen px) and origin; pass scale+origin "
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
            "grid": grid.SPEC,
            "save_path": {"type": "string", "description": "Save the JPEG on the phone at this absolute path and return the path instead."},
        },
    },
    "input.touch": {
        "description": (
            "Touch the screen by gesture: " + "/".join(_TOUCH) + ". x/y are screen "
            "pixels, or image pixels with screen.capture's scale/origin, or ref."
        ),
        "required": {},
        "optional": {
            "action": {"type": "string", "description": "tap (default)/double/long/swipe/drag."},
            "x": {"type": "number", "description": "X coordinate."},
            "y": {"type": "number", "description": "Y coordinate."},
            "ref": {"type": "integer", "description": "Touch the center of this node instead of x/y."},
            "end_x": {"type": "number", "description": "swipe/drag end X."},
            "end_y": {"type": "number", "description": "swipe/drag end Y."},
            "duration_ms": {"type": "integer", "description": "Gesture length. Defaults: tap 50, long 800, swipe 300, drag 1500."},
            **_SCALE,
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
            "keys": {"type": "string", "description": "Key name."},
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


def windows(_params: dict) -> dict:
    return droid.call("windows")


def tree(params: dict) -> dict:
    return droid.call("tree", window=params.get("window"),
                      max_nodes=_int(params, "max_nodes", DEFAULT_TREE_NODES, 1, MAX_NODES),
                      all=bool(params.get("all")))


def find(params: dict) -> dict:
    return droid.call("find", max=_int(params, "max", DEFAULT_FIND, 1, MAX_NODES), **_match(params))


def act(params: dict) -> dict:
    action = params.get("action")
    if action not in _ACTIONS:
        raise DroidError(f"action must be one of {', '.join(_ACTIONS)}")
    if action == "set_text" and not isinstance(params.get("text"), str):
        raise DroidError("set_text needs text")
    return droid.call("act", ref=_int(params, "ref", -1, -1, 1 << 30), action=action,
                      text=params.get("text"))


def wait(params: dict, clock=time.monotonic, sleep=time.sleep) -> dict:
    criteria = _match(params)
    gone = bool(params.get("gone"))
    timeout = _int(params, "timeout_ms", 10_000, 0, MAX_WAIT_MS) / 1000
    began = clock()
    checks = 0
    while True:
        found = droid.call("find", max=1, **criteria).get("nodes") or []
        checks += 1
        if bool(found) != gone:
            out = {"met": True, "checks": checks, "waited_ms": round((clock() - began) * 1000)}
            if found:
                out["node"] = found[0]
            return out
        if clock() - began >= timeout:
            return {"met": False, "checks": checks, "waited_ms": round((clock() - began) * 1000)}
        sleep(WAIT_POLL_S)


def capture(params: dict) -> dict:
    try:
        _monitor, max_width, quality, max_bytes = screen.clamp_params(params)
    except screen.ScreenError as exc:
        raise DroidError(str(exc)) from None
    area = None
    if any(params.get(k) is not None for k in ("x", "y", "width", "height")):
        try:
            area = {"x": int(params.get("x") or 0), "y": int(params.get("y") or 0),
                    "width": int(params["width"]), "height": int(params["height"])}
        except (KeyError, TypeError, ValueError):
            raise DroidError("an area needs x, y, width and height") from None
    plan = _grid_plan(area, max_width) if screen.wants_grid(params) else None
    shot = droid.call("screenshot", max_width=max_width, quality=quality,
                      max_bytes=max_bytes, area=area, grid=plan)
    if plan is not None:
        shot["grid"] = grid.legend(plan, shot["scale"])
    if params.get("save_path"):
        jpeg = base64.b64decode(shot.pop("data_b64"))
        try:
            shot["saved"] = screen.save_jpeg(params["save_path"], jpeg)
        except (screen.ScreenError, OSError) as exc:
            raise DroidError(str(exc)) from None
    return shot


def _grid_plan(area: dict | None, max_width: int) -> dict:
    """The grid for the screen (or area, clipped to it), at the phone's own density."""
    info = droid.call("info")["screen"]
    sw, sh = int(info["width"]), int(info["height"])
    if area is None:
        width, height = sw, sh
    else:
        left, top = min(max(area["x"], 0), sw - 1), min(max(area["y"], 0), sh - 1)
        width, height = min(area["width"], sw - left), min(area["height"], sh - top)
        if width <= 0 or height <= 0:
            raise DroidError("the area is outside the screen")
    return grid.plan(width, height, min(1.0, max_width / width),
                     (info.get("density_dpi") or 160) / 160)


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


def touch(params: dict) -> dict:
    action = params.get("action") or "tap"
    if action not in _TOUCH:
        raise DroidError(f"action must be one of {', '.join(_TOUCH)}")
    start = _point(params)
    if params.get("ref") is not None:
        if start is not None:
            raise DroidError("give x/y or ref, not both")
        center = droid.call("center", ref=_int(params, "ref", -1, -1, 1 << 30))
        start = (int(center["x"]), int(center["y"]))
    if start is None:
        raise DroidError("give x/y or ref")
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
    answer = droid.call("gesture", strokes=strokes)
    return {"action": action, "x": start[0], "y": start[1], **answer}


def keyboard(params: dict) -> dict:
    text, key = params.get("text"), params.get("keys")
    if (text is None) == (key is None):
        raise DroidError("give text or keys")
    if text is not None:
        if not isinstance(text, str):
            raise DroidError("text must be a string")
        return droid.call("type", text=text)
    key = str(key).strip().lower()
    if key not in _KEYS:
        raise DroidError(f"keys must be one of {', '.join(_KEYS)}")
    return droid.call("key", key="backspace" if key == "delete" else key)


def app_list(params: dict) -> dict:
    return droid.call("apps", query=params.get("query") or None)


def app_start(params: dict) -> dict:
    if not any(params.get(k) for k in ("package", "name", "uri")):
        raise DroidError("give package, name or uri")
    return droid.call("launch", package=params.get("package") or None,
                      name=params.get("name") or None, uri=params.get("uri") or None)


def clipboard_get(_params: dict) -> dict:
    return droid.call("clipboard_get")


def clipboard_set(params: dict) -> dict:
    if not isinstance(params.get("text"), str):
        raise DroidError("text must be a string")
    return droid.call("clipboard_set", text=params["text"])


OPERATIONS = {
    "ui.windows": windows, "ui.tree": tree, "ui.find": find, "ui.act": act, "ui.wait": wait,
    "screen.capture": capture, "input.touch": touch, "input.keyboard": keyboard,
    "app.list": app_list, "app.start": app_start,
    "clipboard.get": clipboard_get, "clipboard.set": clipboard_set,
}
