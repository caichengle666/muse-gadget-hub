"""input.post on a Mac: input to one program without bringing it to the front or
moving the real pointer (CGEventPostToPid). Keys and text reach most Cocoa
programs; many programs ignore pointer events while in the background, and
window_changed says whether the window changed."""

from __future__ import annotations

import hashlib
import time

from musegadget import outcome
from musegadget.platforms.macos import macsession, minput, mscreen, mwindows
from musegadget.platforms.macos.macsession import MacError
from musegadget.raw_input import InputError, to_screen_point

ACTIONS = ("click", "double", "right", "middle", "move", "down", "up", "scroll", "text", "keys")
SETTLE_S = 0.25

SPECS = {
    "input.post": {
        "description": (
            "Input to a Mac program without bringing its window to the front or moving the real "
            "mouse/keyboard (events posted to that program, CGEventPostToPid). Actions: click, double, "
            "right, middle, move, down, up, scroll, text, keys. x/y are screen points (default: the "
            "window's centre). Keys and text reach most programs; many ignore background clicks: "
            "window_changed says whether the window changed."
        ),
        "required": {"action": {"type": "string", "description": "/".join(ACTIONS) + "."}},
        "optional": {
            "window": {"type": "string", "description": "Target window (title substring, program or id). Required unless ref is given."},
            "x": {"type": "integer", "description": "Screen x (points)."},
            "y": {"type": "integer", "description": "Screen y (points)."},
            "ref": {"type": "integer", "description": "A ref from ui.find/ui.tree instead of x/y (its program is the target)."},
            "text": {"type": "string", "description": "text: characters to send (any language)."},
            "keys": {"type": "string", "description": "keys: key or combo, e.g. enter, cmd+s."},
            "notches": {"type": "integer", "description": "scroll: + up, - down. Default -3."},
            "verify": {"type": "boolean", "description": "Compare the window before and after (window_changed). Default true."},
            "scale": {"type": "number", "description": "screen.capture scale, if x/y are image pixels."},
            "origin_x": {"type": "integer", "description": "screen.capture origin.x."},
            "origin_y": {"type": "integer", "description": "screen.capture origin.y."},
        },
    },
}


def _q():
    return macsession.quartz()


def _to(pid: int, event) -> None:
    outcome.sending()
    _q().CGEventPostToPid(int(pid), event)


def _mouse(pid: int, kind, x, y, button_code, clicks: int = 1) -> None:
    q = _q()
    event = q.CGEventCreateMouseEvent(None, kind, (float(x), float(y)), button_code)
    q.CGEventSetIntegerValueField(event, q.kCGMouseEventClickState, clicks)
    _to(pid, event)


def _key(pid: int, code: int, down: bool, flags: int = 0) -> None:
    q = _q()
    event = q.CGEventCreateKeyboardEvent(None, code, down)
    q.CGEventSetFlags(event, flags)
    _to(pid, event)


def _char(pid: int, ch: str) -> None:
    q = _q()
    for down in (True, False):
        event = q.CGEventCreateKeyboardEvent(None, 0, down)
        q.CGEventKeyboardSetUnicodeString(event, len(ch.encode("utf-16-le")) // 2, ch)
        _to(pid, event)


def _fingerprint(window: dict) -> str | None:
    """A hash of the window's picture (what changed tells whether the input landed)."""
    r = window.get("rect")
    if not r or not macsession.screen_recording():
        return None
    try:
        image = mscreen._grab(r)
    except MacError:
        return None
    return hashlib.blake2b(image.resize((max(1, r["width"] // 4), max(1, r["height"] // 4))).tobytes(),
                           digest_size=12).hexdigest()


def post(params: dict) -> dict:
    action = str(params.get("action") or "").lower()
    if action not in ACTIONS:
        raise MacError(f"action must be one of: {', '.join(ACTIONS)}")
    macsession.need_accessibility("input.post")
    x = y = None
    if params.get("ref") is not None:
        from musegadget import refs
        from musegadget.platforms.macos import maccess
        x, y = maccess.ref_point(params["ref"])
        entry = refs.TABLE.get(int(params["ref"])) or {}
        pid = int((entry.get("runtime_id") or (0,))[0])
        window = next((w for w in mwindows._list() if w["pid"] == pid), {"pid": pid, "title": "", "exe": "",
                                                                         "id": 0, "rect": None})
    else:
        if not params.get("window"):
            raise MacError("give window (title, program or id) or ref")
        window = mwindows.find_window({"title": params["window"]})
        pid = int(window["pid"])
        if params.get("x") is not None or params.get("y") is not None:
            try:
                x, y = to_screen_point(params.get("x"), params.get("y"), params.get("scale"),
                                       params.get("origin_x") or 0, params.get("origin_y") or 0)
            except InputError as exc:
                raise MacError(str(exc)) from None
    r = window.get("rect")
    if x is None and r:
        x, y = r["left"] + r["width"] // 2, r["top"] + r["height"] // 2
    if action not in ("text", "keys") and x is None:
        raise MacError("the window is minimized; give x/y or restore it")
    verify = params.get("verify", True) is not False
    before = _fingerprint(window) if verify else None
    q = _q()
    buttons = {"right": ("right", q.kCGEventRightMouseDown, q.kCGEventRightMouseUp, q.kCGMouseButtonRight),
               "middle": ("middle", q.kCGEventOtherMouseDown, q.kCGEventOtherMouseUp, q.kCGMouseButtonCenter)}
    _name, down_t, up_t, code = buttons.get(action, ("left", q.kCGEventLeftMouseDown, q.kCGEventLeftMouseUp,
                                                     q.kCGMouseButtonLeft))
    result = {"action": action, "window": {"title": window.get("title", ""), "exe": window.get("exe", ""),
                                           "pid": pid}}
    if action in ("click", "right", "middle", "double"):
        for i in range(1, (2 if action == "double" else 1) + 1):
            _mouse(pid, down_t, x, y, code, i)
            time.sleep(0.03)
            _mouse(pid, up_t, x, y, code, i)
    elif action == "down":
        _mouse(pid, down_t, x, y, code)
    elif action == "up":
        _mouse(pid, up_t, x, y, code)
    elif action == "move":
        _mouse(pid, q.kCGEventMouseMoved, x, y, q.kCGMouseButtonLeft)
    elif action == "scroll":
        notches = int(params.get("notches") if params.get("notches") is not None else -3)
        _to(pid, q.CGEventCreateScrollWheelEvent(None, q.kCGScrollEventUnitLine, 2, notches, 0))
    elif action == "text":
        text = params.get("text")
        if not isinstance(text, str) or not text:
            raise MacError("text needs text")
        for ch in text.replace("\r\n", "\n"):
            if ch == "\n":
                _key(pid, minput.KEYCODES["return"], True)
                _key(pid, minput.KEYCODES["return"], False)
            else:
                _char(pid, ch)
        result["typed"] = len(text)
    elif action == "keys":
        try:
            mods, key = minput.parse_combo(str(params.get("keys") or ""))
        except MacError as exc:
            raise MacError(f"{exc}; e.g. enter, cmd+s") from None
        flags = 0
        for c, m in mods:
            flags |= m
            _key(pid, c, True, flags)
        if key is not None:
            _key(pid, key, True, flags)
            _key(pid, key, False, flags)
        for c, m in reversed(mods):
            flags &= ~m
            _key(pid, c, False, flags)
        result["pressed"] = params.get("keys")
    if x is not None and action not in ("text", "keys"):
        result["x"], result["y"] = x, y
    if verify and before is not None:
        time.sleep(SETTLE_S)
        after = _fingerprint(window)
        if after is not None:
            result["window_changed"] = after != before
    return result


OPERATIONS = {"input.post": post}
