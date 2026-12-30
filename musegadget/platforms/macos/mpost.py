"""input.post on a Mac: input to one program without bringing it to the front or
moving the real pointer (CGEventPostToPid). Keys and text reach most Cocoa
programs; many programs ignore pointer events while in the background, and
window_changed says whether the window changed."""

from __future__ import annotations

import hashlib
import time

from musegadget import focusguard, outcome
from musegadget.platforms.macos import macsession, minput, minputsource, mscreen, mwindows
from musegadget.platforms.macos.macsession import MacError
from musegadget.raw_input import InputError, to_screen_point

MAX_TEXT_CHARS = 5000
ACTIONS = ("click", "double", "right", "middle", "move", "down", "up", "scroll", "text", "keys")
SETTLE_S = 0.15            # as on Windows: long enough for the window to redraw
POST_PASTE_SETTLE_S = 0.6  # a background program reads the pasteboard when it gets to the cmd+v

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
            "ref": {"type": "integer", "description": "A ref from ui.find/ui.tree (its program is the target) or screen.ocr/screen.find_image (the window under it) instead of x/y."},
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


def _paste_to(pid: int, text: str) -> None:
    """Paste ``text`` into the program (pasteboard + cmd+v posted to its pid), the
    pasteboard put back afterwards. A background program reads the pasteboard when it
    gets to the event, so the wait before putting it back is longer than in front."""
    cmd_code, cmd_mask = minput.MODIFIERS["cmd"]
    with minput.pasting(text, POST_PASTE_SETTLE_S):
        _key(pid, cmd_code, True, cmd_mask)
        _key(pid, minput.KEYCODES["v"], True, cmd_mask)
        _key(pid, minput.KEYCODES["v"], False, cmd_mask)
        _key(pid, cmd_code, False, 0)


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
        entry = refs.TABLE.get(maccess.ref_number(params["ref"])) or {}
        if entry.get("kind") == "element":
            pid = int((entry.get("runtime_id") or (0,))[0])
            window = next((w for w in mwindows._list() if w["pid"] == pid),
                          {"pid": pid, "title": "", "exe": "", "id": 0, "rect": None})
        else:                               # screen.ocr / find_image text: the window under it
            window = focusguard.window_at(mwindows._list(), x, y)
            if window is None:
                raise MacError(f"no window under ref {params['ref']} at {x},{y}; give window and x/y")
            pid = int(window["pid"])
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
        try:
            notches = int(params.get("notches") if params.get("notches") is not None else -3)
        except (TypeError, ValueError):
            raise MacError("notches must be a number") from None
        notches = max(-minput.MAX_SCROLL_NOTCHES, min(minput.MAX_SCROLL_NOTCHES, notches))
        event = q.CGEventCreateScrollWheelEvent(None, q.kCGScrollEventUnitLine, 2, notches, 0)
        # A scroll goes to the view under its location; without one it lands at (0, 0),
        # outside the window, and the program ignores it.
        q.CGEventSetLocation(event, (float(x), float(y)))
        _to(pid, event)
    elif action == "text":
        text = params.get("text")
        if not isinstance(text, str) or not text:
            raise MacError("text needs text")
        if len(text) > MAX_TEXT_CHARS:
            raise MacError(f"text too long (max {MAX_TEXT_CHARS} chars); input.keyboard types longer text")
        text = text.replace("\r\n", "\n").replace("\r", "")
        with minputsource.ascii_input() as ime:
            if ime["paste"]:
                _paste_to(pid, text)
            else:
                for ch in text:
                    if ch == "\n":
                        _key(pid, minput.KEYCODES["return"], True)
                        _key(pid, minput.KEYCODES["return"], False)
                    else:
                        _char(pid, ch)
        if ime["input_method"]:
            result["note"] = ("an input method is on; typed through "
                              + ("a plain ASCII layout" if ime["switched"] else "the clipboard (cmd+v)"))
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
