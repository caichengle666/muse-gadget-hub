"""input.mouse / input.keyboard on macOS: CGEvents posted at the HID tap, so
programs see them as the real mouse and keyboard. Needs the Accessibility
permission (without it macOS drops the events silently, so the command refuses
up front instead).

Text in any language is typed as Unicode key events (CGEventKeyboardSetUnicodeString),
independent of the keyboard layout. While an input method (拼音、搜狗…) is on, the
keyboard is switched to a plain ASCII layout for the typing and back afterwards
(minputsource), since an input method reads the key code instead of the string.
Key combos name the Mac keys: cmd (also
command/super/win/meta), option (also alt/opt), ctrl, shift, fn.
"""

from __future__ import annotations

import contextlib
import logging
import time

from musegadget import focusguard, inputlock, outcome
from musegadget.platforms.macos import macsession, minputsource, mwindows
from musegadget.platforms.macos.macsession import MacError
from musegadget.raw_input import CLICKS, MAX_CLICKS, MAX_SCROLL_NOTCHES, InputError, to_screen_point

log = logging.getLogger(__name__)

MAX_TEXT_CHARS = 20000
DRAG_STEPS = 20
HOVER_S = 0.04
HOLD_S = 0.03
CLICK_GAP_S = 0.07
DRAG_HOLD_S = 0.12
DRAG_MOVE_S = 0.015
DRAG_DWELL_S = 0.35
KEY_GAP_S = 0.004

SPECS = {
    "input.mouse": {
        "description": (
            "Mouse on the Mac desktop. x/y are points (global, top-left of the main display), or "
            "screen.capture image pixels when scale (+origin_x/origin_y) from that capture is "
            "passed. Returns the cursor position."
        ),
        "required": {},
        "optional": {
            "action": {"type": "string", "description": "move/move_by (relative dx/dy)/click (default)/double/right/middle/down/up/drag/scroll."},
            "x": {"type": "number", "description": "X coordinate."},
            "y": {"type": "number", "description": "Y coordinate."},
            "end_x": {"type": "number", "description": "Drag end X."},
            "end_y": {"type": "number", "description": "Drag end Y."},
            "dx": {"type": "integer", "description": "Scroll horizontal lines, or drag/move_by X offset."},
            "dy": {"type": "integer", "description": "Scroll vertical lines (positive = up), or drag/move_by Y offset."},
            "button": {"type": "string", "description": "left (default)/right/middle."},
            "clicks": {"type": "integer", "description": "Click count. Default 1."},
            "scale": {"type": "number", "description": "screen.capture scale, if x/y are image pixels."},
            "origin_x": {"type": "integer", "description": "screen.capture origin.x."},
            "origin_y": {"type": "integer", "description": "screen.capture origin.y."},
            "window": {"type": "string", "description": "Click only if this window (title or program) is at the point."},
            "check_foreground": {"type": "boolean", "description": (
                "Default true: refuse a click whose point is not on the window last focused or "
                "clicked into (or its own dialogs). window=... clicks another window on purpose; "
                "false clicks anyway.")},
        },
    },
    "input.keyboard": {
        "description": (
            "Keyboard on the Mac to the focused window: type text (any language), or press a key "
            "combo. Mac shortcuts use cmd: cmd+s save, cmd+c copy, cmd+v paste, cmd+tab switch "
            "programs, cmd+space Spotlight; option = alt. Refused (nothing typed) when the window "
            "in front is not the one last focused or clicked into; cmd+tab and cmd+space switch on "
            "purpose and make the new front window the target."),
        "required": {},
        "optional": {
            "text": {"type": "string", "description": "Text to type."},
            "keys": {"type": "string", "description": "Key combo, +-separated (cmd+s, enter); several in order with commas (\"cmd+a, delete\"). A list [\"cmd+a\", \"delete\"] is taken too. Media keys (system-wide, no foreground check): volume_up, volume_down, mute, play_pause, next_track, prev_track."},
            "window": {"type": "string", "description": "Type only if this window (title or program) is in front."},
            "check_foreground": {"type": "boolean", "description": "Default true. false: type anyway."},
        },
    },
}

# macOS virtual key codes (ANSI layout positions; Carbon's kVK_* constants).
KEYCODES = {
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9, "b": 11,
    "q": 12, "w": 13, "e": 14, "r": 15, "y": 16, "t": 17, "1": 18, "2": 19, "3": 20, "4": 21,
    "6": 22, "5": 23, "=": 24, "9": 25, "7": 26, "-": 27, "8": 28, "0": 29, "]": 30, "o": 31,
    "u": 32, "[": 33, "i": 34, "p": 35, "l": 37, "j": 38, "'": 39, "k": 40, ";": 41, "\\": 42,
    ",": 43, "/": 44, "n": 45, "m": 46, ".": 47, "`": 50,
    "enter": 36, "return": 36, "tab": 48, "space": 49, "backspace": 51, "esc": 53, "escape": 53,
    "capslock": 57, "caps_lock": 57,
    "delete": 117, "del": 117, "forward_delete": 117, "insert": 114, "help": 114,
    "home": 115, "end": 119, "pageup": 116, "page_up": 116, "pgup": 116,
    "pagedown": 121, "page_down": 121, "pgdn": 121,
    "left": 123, "right": 124, "down": 125, "up": 126,
    "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97, "f7": 98, "f8": 100,
    "f9": 101, "f10": 109, "f11": 103, "f12": 111, "f13": 105, "f14": 107, "f15": 113,
    "f16": 106, "f17": 64, "f18": 79, "f19": 80, "f20": 90,
    "plus": 24, "minus": 27, "comma": 43, "period": 47, "slash": 44, "semicolon": 41,
}
# name -> (keycode, CGEventFlags mask)
MODIFIERS = {
    "cmd": (55, 0x100000), "command": (55, 0x100000), "super": (55, 0x100000),
    "win": (55, 0x100000), "meta": (55, 0x100000), "lwin": (55, 0x100000), "rwin": (54, 0x100000),
    "windows": (55, 0x100000),
    "shift": (56, 0x20000),
    "option": (58, 0x80000), "alt": (58, 0x80000), "opt": (58, 0x80000),
    "ctrl": (59, 0x40000), "control": (59, 0x40000),
    "fn": (63, 0x800000),
}
# NX_KEYTYPE_* of the media keys (sent as system-defined events).
MEDIA = {"volume_up": 0, "volume_down": 1, "mute": 7, "play_pause": 16, "next_track": 17,
         "prev_track": 18}
_BUTTONS = ("left", "right", "middle")


def parse_combo(combo: str) -> tuple[list[tuple[int, int]], int | None]:
    """'cmd+shift+s' -> ([(55, cmd flag), (56, shift flag)], keycode of s);
    a combo of modifiers alone has no key (None). 'cmd++' is cmd with the plus key."""
    raw = str(combo).strip().lower()
    tail_plus = raw == "+" or raw.endswith("++")
    parts = [p.strip() for p in raw.split("+") if p.strip()]
    if tail_plus:
        parts.append("+")
    if not parts:
        raise MacError("empty key combo")
    *names, last = parts
    mods = []
    for name in names:
        if name not in MODIFIERS:
            raise MacError(f"unknown modifier {name!r}")
        mods.append(MODIFIERS[name])
    key = None
    if last in MODIFIERS:
        mods.append(MODIFIERS[last])
    elif last in KEYCODES:
        key = KEYCODES[last]
    elif last == "+":
        key = KEYCODES["="]
        mods.append(MODIFIERS["shift"])
    else:
        raise MacError(f"unknown key {last!r}")
    return mods, key


def switches(press: str) -> bool:
    """cmd+tab, cmd+space, ctrl+arrow (Spaces), cmd+` change the window in front on purpose."""
    keys = {k.strip().lower() for k in press.split("+")}
    cmd = bool(keys & {"cmd", "command", "super", "win", "meta", "lwin", "rwin", "windows"})
    return (cmd and bool(keys & {"tab", "space", "`"})) or (
        bool(keys & {"ctrl", "control"}) and bool(keys & {"left", "right", "up", "down"}))


# --- posting --------------------------------------------------------------------

def _q():
    return macsession.quartz()


# Modifier flags of keys an input.sequence holds down (key_down shift ... key_up shift).
# A CGEvent carries its own modifier flags, so every key and mouse event posted while
# they are held gets them too: shift+arrow, cmd+click.
HELD_FLAGS = 0


def set_held_flags(flags: int) -> None:
    global HELD_FLAGS
    HELD_FLAGS = int(flags or 0)


def _post(event, keyboard: bool = False) -> None:
    q = _q()
    if HELD_FLAGS and not keyboard:
        q.CGEventSetFlags(event, HELD_FLAGS)
    outcome.sending()
    q.CGEventPost(q.kCGHIDEventTap, event)


def _key(keycode: int, down: bool, flags: int = 0) -> None:
    q = _q()
    event = q.CGEventCreateKeyboardEvent(None, keycode, down)
    q.CGEventSetFlags(event, flags | HELD_FLAGS)
    _post(event, keyboard=True)


def _unicode(ch: str) -> None:
    q = _q()
    for down in (True, False):
        event = q.CGEventCreateKeyboardEvent(None, 0, down)
        q.CGEventKeyboardSetUnicodeString(event, len(ch.encode("utf-16-le")) // 2, ch)
        q.CGEventSetFlags(event, HELD_FLAGS)
        _post(event, keyboard=True)


def press_combo(combo: str) -> None:
    mods, key = parse_combo(combo)
    flags = 0
    for code, mask in mods:
        flags |= mask
        _key(code, True, flags)
        time.sleep(KEY_GAP_S)
    try:
        if key is not None:
            _key(key, True, flags)
            time.sleep(KEY_GAP_S)
            _key(key, False, flags)
    finally:
        for code, mask in reversed(mods):
            flags &= ~mask
            _key(code, False, flags)
            time.sleep(KEY_GAP_S)


PASTE_SETTLE_S = 0.15


def _type_keys(text: str) -> int:
    count = 0
    for ch in text:
        if ch == "\n":
            _key(KEYCODES["return"], True)
            _key(KEYCODES["return"], False)
        elif ch == "\t":
            _key(KEYCODES["tab"], True)
            _key(KEYCODES["tab"], False)
        else:
            _unicode(ch)
        count += 1
        time.sleep(KEY_GAP_S)
    return count


PASTE_TYPE = "public.utf8-plain-text"        # NSPasteboardTypeString


def _pasteboard():
    try:
        from AppKit import NSPasteboard
    except ImportError:
        raise MacError("pasting needs pyobjc-framework-Cocoa") from None
    return NSPasteboard.generalPasteboard()


def board_snapshot(board) -> list[list[tuple[str, bytes]]]:
    """Every item on the pasteboard with every type it carries (text, images, files, rich
    text...), as bytes: what a paste must put back, not just the plain text."""
    items = []
    for item in list(board.pasteboardItems() or []):
        entry = []
        for kind in list(item.types() or []):
            data = item.dataForType_(kind)
            if data is not None:
                entry.append((str(kind), bytes(data)))
        items.append(entry)
    return items


def board_restore(board, items: list[list[tuple[str, bytes]]]) -> None:
    from AppKit import NSPasteboardItem
    from Foundation import NSData
    board.clearContents()
    objects = []
    for entry in items:
        item = NSPasteboardItem.alloc().init()
        for kind, data in entry:
            item.setData_forType_(NSData.dataWithBytes_length_(data, len(data)), kind)
        objects.append(item)
    if objects:
        board.writeObjects_(objects)


@contextlib.contextmanager
def pasting(text: str, settle: float):
    """The pasteboard holds ``text`` inside the block; ``settle`` seconds after it the
    pasteboard is put back as it was (every item and type), unless something else
    (the user, the program) changed it meanwhile: that newer content is kept."""
    board = _pasteboard()
    try:
        saved = board_snapshot(board)
    except Exception as exc:
        log.warning("pasteboard snapshot failed, it is not put back: %s", exc)
        saved = None
    try:
        board.clearContents()
        if not board.setString_forType_(text, PASTE_TYPE):
            raise RuntimeError("setString refused")
        ours = board.changeCount()
    except Exception as exc:
        raise MacError(f"an input method is on and the clipboard cannot be set to paste: {exc}") from None
    try:
        yield
        time.sleep(settle)
    finally:
        if saved is not None and board.changeCount() == ours:
            try:
                board_restore(board, saved)
            except Exception as exc:
                log.warning("pasteboard restore failed: %s", exc)


def _paste(text: str) -> int:
    """Type ``text`` by pasting it (cmd+v), the pasteboard put back afterwards."""
    with pasting(text, PASTE_SETTLE_S):
        press_combo("cmd+v")
    return len(text)


_CARBON: list = []


def secure_input() -> bool:
    """Whether Secure Event Input is on (a password field has focus, Terminal/iTerm's
    Secure Keyboard Entry, some password managers): macOS then drops posted key events
    without a word, so typing would report text that never arrived."""
    try:
        if not _CARBON:
            import ctypes
            lib = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/Carbon.framework/Carbon")
            fn = lib.IsSecureEventInputEnabled
            fn.restype, fn.argtypes = ctypes.c_bool, []
            _CARBON.append(fn)
        return bool(_CARBON[0]())
    except Exception:
        return False


SECURE_INPUT_ERROR = ("not typed: macOS secure input is on (a password field has focus, or Secure "
                      "Keyboard Entry is on in Terminal/iTerm or a password manager), so typed keys "
                      "would be dropped; nothing was sent. Type it by hand, or turn Secure Keyboard "
                      "Entry off and focus a normal field")


def check_secure_input() -> None:
    """MacError (nothing sent) while Secure Event Input would swallow the typing."""
    if secure_input():
        err = MacError(SECURE_INPUT_ERROR)
        err.outcome_reason = outcome.REFUSED
        raise err


def type_text(text: str, switch_input: bool = True) -> int:
    """Type ``text``; with switch_input, past an input method (see minputsource).

    Callers that type one character at a time (input.sequence) hold
    ``minputsource.ascii_input()`` themselves, check ``check_secure_input`` once and
    pass switch_input=False. Refused (MacError, nothing sent) while secure input is on."""
    text = text.replace("\r\n", "\n").replace("\r", "")
    if not text:
        return 0
    if not switch_input:
        return _type_keys(text)
    check_secure_input()
    with minputsource.ascii_input() as ime:
        if ime["paste"]:
            count = 0
            for i, part in enumerate(text.split("\n")):
                if i:
                    count += _type_keys("\n")
                if part:
                    count += _paste(part)
            return count
        return _type_keys(text)


def media(name: str) -> None:
    code = MEDIA.get(name)
    if code is None:
        raise MacError(f"{name} has no macOS key")
    ak = macsession.appkit()
    for down in (True, False):
        state = 0xA if down else 0xB
        event = ak.NSEvent.otherEventWithType_location_modifierFlags_timestamp_windowNumber_context_subtype_data1_data2_(
            14, (0, 0), state << 8, 0, 0, None, 8, (code << 16) | (state << 8), -1)
        _post(event.CGEvent(), keyboard=True)


_MOD_FLAGS = (("cmd", 55, 0x100000), ("shift", 56, 0x20000), ("option", 58, 0x80000),
              ("ctrl", 59, 0x40000))


def release_modifiers() -> list[str]:
    """Modifier keys held down (by a person or an earlier command), let go."""
    q = _q()
    try:
        held = int(q.CGEventSourceFlagsState(q.kCGEventSourceStateHIDSystemState))
    except Exception:
        return []
    released = []
    for name, code, mask in _MOD_FLAGS:
        if held & mask:
            _key(code, False, 0)
            released.append(name)
    return released


# --- keyboard -------------------------------------------------------------------

@inputlock.guarded("input.keyboard")
def keyboard(params: dict) -> dict:
    text, combo = params.get("text"), params.get("keys") or params.get("key")
    if not text and not combo:
        raise MacError("give text and/or keys")
    if text is not None and not isinstance(text, str):
        raise MacError("text must be a string")
    if text and len(text) > MAX_TEXT_CHARS:
        raise MacError(f"text too long (max {MAX_TEXT_CHARS} chars)")
    try:
        presses = focusguard.key_presses(combo) if combo else []
        for p in presses:
            if not focusguard.media_key(p):
                parse_combo(p)                  # all checked before any is pressed
    except focusguard.KeysError as exc:
        raise MacError(str(exc)) from None
    except MacError as exc:
        raise MacError(f"{exc}; e.g. cmd+s, enter, \"cmd+a, delete\"") from None
    macsession.need_accessibility("input.keyboard")
    switching = bool(presses) and not text and any(switches(p) for p in presses)
    is_media = bool(presses) and not text and focusguard.all_media(presses)
    result = {}
    if (params.get("check_foreground", True) is not False and not switching and not is_media) \
            or params.get("window"):
        try:
            front = mwindows.check_typing(params.get("window"))
        except MacError as exc:
            raise MacError(f"nothing typed: {exc}") from None
        if front:
            result["foreground"] = {"title": front["title"], "exe": front.get("exe", "")}
    if text:
        check_secure_input()                # before anything is sent, even a key-up
    released = release_modifiers()
    if released:
        result["released_modifiers"] = released
    if text:
        result["typed"] = type_text(text)
    for p in presses:
        name = focusguard.media_key(p)
        if name:
            media(name)
        else:
            press_combo(p)
    if presses:
        result["pressed"] = presses[0] if len(presses) == 1 else presses
    if switching:
        time.sleep(0.4)
        front = mwindows.remember_front()
        if front:
            result["foreground"] = {"title": front["title"], "exe": front.get("exe", "")}
            result["note"] = ("the window now in front is the new typing target; "
                              "check foreground before typing")
    return result


# --- mouse ----------------------------------------------------------------------

def cursor() -> dict:
    q = _q()
    loc = q.CGEventGetLocation(q.CGEventCreate(None))
    return {"x": int(round(loc.x)), "y": int(round(loc.y))}


def _mouse_types(button: str):
    q = _q()
    return {
        "left": (q.kCGEventLeftMouseDown, q.kCGEventLeftMouseUp, q.kCGEventLeftMouseDragged,
                 q.kCGMouseButtonLeft),
        "right": (q.kCGEventRightMouseDown, q.kCGEventRightMouseUp, q.kCGEventRightMouseDragged,
                  q.kCGMouseButtonRight),
        "middle": (q.kCGEventOtherMouseDown, q.kCGEventOtherMouseUp, q.kCGEventOtherMouseDragged,
                   q.kCGMouseButtonCenter),
    }[button]


# Buttons pressed by a "down" (input.mouse action=down, an input.sequence down step)
# and not yet let go: a move while one is held must be a *MouseDragged event, or
# macOS apps see a hover and nothing drags (Finder, title bars, sliders, selection).
HELD_BUTTONS: list[str] = []


def held_button() -> str | None:
    """The button a move drags with: the one a down left held (left first), else one
    the window server says is down (a down from before the daemon restarted)."""
    for name in _BUTTONS:
        if name in HELD_BUTTONS:
            return name
    q = _q()
    try:
        state = q.kCGEventSourceStateCombinedSessionState
        for name in _BUTTONS:
            if q.CGEventSourceButtonState(state, _mouse_types(name)[3]):
                return name
    except Exception:
        pass
    return None


def _move(x: float, y: float, smooth: bool = True, dragging: str | None = None) -> None:
    q = _q()
    dragging = dragging or held_button()
    if dragging:
        kind, button = _mouse_types(dragging)[2], _mouse_types(dragging)[3]
    else:
        kind, button = q.kCGEventMouseMoved, q.kCGMouseButtonLeft

    def put(px, py):
        _post(q.CGEventCreateMouseEvent(None, kind, (float(px), float(py)), button))

    if smooth:                          # a drag glides too (each point a *MouseDragged)
        from musegadget import smoothmove
        smoothmove.glide(x, y, lambda: (cursor()["x"], cursor()["y"]), put)
    put(x, y)


def _button(button: str, down: bool, x: float, y: float, click_state: int = 1) -> None:
    q = _q()
    down_type, up_type, _drag, code = _mouse_types(button)
    event = q.CGEventCreateMouseEvent(None, down_type if down else up_type, (float(x), float(y)), code)
    q.CGEventSetIntegerValueField(event, q.kCGMouseEventClickState, click_state)
    _post(event)
    if down and button not in HELD_BUTTONS:
        HELD_BUTTONS.append(button)
    elif not down and button in HELD_BUTTONS:
        HELD_BUTTONS.remove(button)


def _click(button: str, clicks: int, x: float, y: float) -> None:
    for i in range(1, clicks + 1):
        if i > 1:
            time.sleep(CLICK_GAP_S)
        _button(button, True, x, y, i)
        time.sleep(HOLD_S)
        _button(button, False, x, y, i)


def _scroll(dx: int, dy: int) -> None:
    q = _q()
    dy = max(-MAX_SCROLL_NOTCHES, min(MAX_SCROLL_NOTCHES, dy))
    dx = max(-MAX_SCROLL_NOTCHES, min(MAX_SCROLL_NOTCHES, dx))
    _post(q.CGEventCreateScrollWheelEvent(None, q.kCGScrollEventUnitLine, 2, dy, dx))


def _drag(button: str, x, y, end_x, end_y) -> None:
    _move(x, y)
    time.sleep(HOVER_S)
    _button(button, True, x, y)
    time.sleep(DRAG_HOLD_S)
    try:
        for step in range(1, DRAG_STEPS + 1):
            _move(x + (end_x - x) * step / DRAG_STEPS, y + (end_y - y) * step / DRAG_STEPS,
                  smooth=False, dragging=button)
            time.sleep(DRAG_MOVE_S)
        time.sleep(DRAG_DWELL_S)
    finally:
        _button(button, False, end_x, end_y)


def _point(px, py, scale, ox, oy) -> tuple[int, int]:
    try:
        return to_screen_point(px, py, scale, ox, oy)
    except InputError as exc:
        raise MacError(str(exc)) from None


@inputlock.guarded("input.mouse")
def mouse(params: dict) -> dict:
    action = (params.get("action") or "click").lower()
    actions = CLICKS + ("move", "move_by", "down", "up", "drag", "scroll")
    if action not in actions:
        raise MacError(f"action must be one of: {', '.join(actions)}")
    scale = params.get("scale")
    ox, oy = params.get("origin_x") or 0, params.get("origin_y") or 0
    x = y = end_x = end_y = None
    if params.get("ref") is not None:          # a ui.find/ui.tree element (its centre now) or screen.ocr text
        from musegadget.platforms.macos import maccess
        x, y = maccess.ref_point(params["ref"], bool(params.get("stale_ok")))
    elif params.get("x") is not None or action not in ("scroll", "move_by", "up", "down"):
        x, y = _point(params.get("x"), params.get("y"), scale, ox, oy)
    if action == "drag" and params.get("to_ref") is not None:
        from musegadget.platforms.macos import maccess
        params = {**params, "end_x": None}
        end_x, end_y = maccess.ref_point(params["to_ref"], bool(params.get("stale_ok")))
    dx, dy = int(params.get("dx") or 0), int(params.get("dy") or 0)
    if action == "drag" and end_x is not None:
        pass
    elif action == "drag":
        if params.get("end_x") is not None:
            end_x, end_y = _point(params.get("end_x"), params.get("end_y"), scale, ox, oy)
        elif params.get("dx") is not None or params.get("dy") is not None:
            end_x, end_y = x + dx, y + dy
        else:
            raise MacError("drag needs end_x/end_y or dx/dy")
    if action == "scroll" and not dx and not dy:
        raise MacError("scroll needs dx and/or dy")
    name = (params.get("button") or "left").lower()
    if name not in _BUTTONS:
        raise MacError("button must be left, right or middle")
    button = {"right": "right", "middle": "middle"}.get(action, name)
    clicks = 2 if action == "double" else max(1, min(int(params.get("clicks") or 1), MAX_CLICKS))
    macsession.need_accessibility("input.mouse")
    result = {"action": action, "x": x, "y": y}
    guarded = action in CLICKS + ("drag", "down") and x is not None
    if guarded and (params.get("check_foreground", True) is not False or params.get("window")):
        try:
            under = mwindows.check_click(x, y, params.get("window"))
        except MacError as exc:
            raise MacError(f"nothing clicked: {exc}") from None
        if under:
            result["window"] = {"title": under["title"], "exe": under.get("exe", "")}
    if action in CLICKS + ("drag", "down"):
        released = release_modifiers()
        if released:
            result["released_modifiers"] = released
    if action == "move_by":
        here = cursor()
        _move(here["x"] + dx, here["y"] + dy)
    elif action == "drag":
        _drag(button, x, y, end_x, end_y)
        result["end_x"], result["end_y"] = end_x, end_y
    else:
        if x is not None:
            _move(x, y)
            if action != "move":
                time.sleep(HOVER_S)
        at = cursor() if x is None else {"x": x, "y": y}
        if action in CLICKS:
            _click(button, clicks, at["x"], at["y"])
        elif action in ("down", "up"):
            _button(button, action == "down", at["x"], at["y"])
        elif action == "scroll":
            _scroll(dx, dy)
    result["cursor"] = cursor()
    try:
        result["screen"] = macsession.whole()
    except MacError:
        pass
    if action in CLICKS + ("down",) and x is not None:
        mwindows.remember_at(x, y)
    return result


OPERATIONS = {"input.mouse": mouse, "input.keyboard": keyboard}
