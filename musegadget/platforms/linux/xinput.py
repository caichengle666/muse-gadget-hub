"""input.mouse / input.keyboard on a Linux X11 desktop (XTEST: the X
server sees them as real devices). Text in any language is typed through
a spare keycode mapped for the moment to the character, as xdotool does.

On Wayland the same code runs against the uinput seat
(xsession.run_input hands it out instead of the X display; the small
helpers below check which they got): kernel virtual devices, with text
outside the US layout pasted (wayland/seat.py)."""

from __future__ import annotations

import time

from musegadget import focusguard, inputlock, outcome
from musegadget.platforms.linux import xsession, xwindows
from musegadget.raw_input import CLICKS, MAX_CLICKS, MAX_SCROLL_NOTCHES, to_screen_point
from musegadget.platforms.linux.xsession import XError

MAX_TEXT_CHARS = 20000
DRAG_STEPS = 20
HOVER_S = 0.04          # over the target before pressing
HOLD_S = 0.03           # button down
CLICK_GAP_S = 0.07      # between the clicks of a double click
DRAG_HOLD_S = 0.12
DRAG_MOVE_S = 0.015
DRAG_DWELL_S = 0.35
KEY_GAP_S = 0.004
REMAP_SETTLE_S = 0.03   # apps must see the new mapping before the key comes

SPECS = {
    "input.mouse": {
        "description": (
            "Mouse on the X desktop. x/y are desktop pixels, or screen.capture "
            "image pixels when scale (+origin_x/origin_y) from that capture is "
            "passed; or ref/to_ref (from ui.find/ui.tree/observe) for where an element is now. "
            "Returns the cursor position."
        ),
        "required": {},
        "optional": {
            "action": {"type": "string", "description": "move/move_by (relative dx/dy)/click (default)/double/right/middle/down/up/drag/scroll."},
            "x": {"type": "number", "description": "X coordinate."},
            "y": {"type": "number", "description": "Y coordinate."},
            "ref": {"type": "integer", "description": "Act on this ref instead of x/y."},
            "end_x": {"type": "number", "description": "Drag end X."},
            "end_y": {"type": "number", "description": "Drag end Y."},
            "to_ref": {"type": "integer", "description": "Drag onto this ref instead of end_x/end_y."},
            "stale_ok": {"type": "boolean", "description": "ref/to_ref: act even if the element changed since it was found."},
            "dx": {"type": "integer", "description": "Scroll horizontal notches, or drag/move_by X offset."},
            "dy": {"type": "integer", "description": "Scroll vertical notches (positive = up), or drag/move_by Y offset."},
            "button": {"type": "string", "description": "left (default)/right/middle."},
            "clicks": {"type": "integer", "description": "Click count. Default 1."},
            "scale": {"type": "number", "description": "screen.capture scale, if x/y are image pixels."},
            "origin_x": {"type": "integer", "description": "screen.capture origin.x."},
            "origin_y": {"type": "integer", "description": "screen.capture origin.y."},
            "window": {"type": "string", "description": "Click only if this window (title or id) is at the point."},
            "check_foreground": {"type": "boolean", "description": (
                "Default true, like input.keyboard: refuse a click whose point is not on the window "
                "last focused or clicked into (or its own dialogs). window=... clicks another window "
                "on purpose; false clicks anyway.")},
        },
    },
    "input.keyboard": {
        "description": (
            "Keyboard on the X desktop to the focused window: type text (any language), or press "
            "a key combo such as ctrl+s, alt+f4, super, enter. Refused (nothing typed) when the "
            "window in front is not the one last focused or clicked into; super and alt+tab "
            "switch on purpose and make the new front window the target."),
        "required": {},
        "optional": {
            "text": {"type": "string", "description": "Text to type."},
            "keys": {"type": "string", "description": "Key combo, +-separated (ctrl+s, enter); several in order with commas (\"ctrl+a, delete\"). A list [\"ctrl+a\", \"delete\"] is taken too. Media keys (system-wide, no foreground check): volume_up, volume_down, mute, play_pause, next_track, prev_track, media_stop."},
            "window": {"type": "string", "description": "Type only if this window (title or id) is in front."},
            "check_foreground": {"type": "boolean", "description": "Default true. false: type anyway."},
        },
    },
}

_BUTTONS = {"left": 1, "middle": 2, "right": 3}
_KEY_NAMES = {
    "ctrl": "Control_L", "control": "Control_L", "shift": "Shift_L", "alt": "Alt_L",
    "altgr": "ISO_Level3_Shift", "win": "Super_L", "super": "Super_L", "meta": "Super_L",
    "cmd": "Super_L", "enter": "Return", "return": "Return", "esc": "Escape",
    "escape": "Escape", "tab": "Tab", "space": "space", "backspace": "BackSpace",
    "delete": "Delete", "del": "Delete", "insert": "Insert", "ins": "Insert",
    "home": "Home", "end": "End", "pageup": "Prior", "pgup": "Prior",
    "pagedown": "Next", "pgdn": "Next", "up": "Up", "down": "Down", "left": "Left",
    "right": "Right", "capslock": "Caps_Lock", "printscreen": "Print", "prtsc": "Print",
    "menu": "Menu", "apps": "Menu", "pause": "Pause", "numlock": "Num_Lock",
    "plus": "plus", "minus": "minus",
}
# Media and volume keys (focusguard.MEDIA_ALIASES names them).
_MEDIA_KEYSYMS = {"volume_up": "XF86AudioRaiseVolume", "volume_down": "XF86AudioLowerVolume",
                  "mute": "XF86AudioMute", "play_pause": "XF86AudioPlay", "next_track": "XF86AudioNext",
                  "prev_track": "XF86AudioPrev", "media_stop": "XF86AudioStop"}
_MODIFIERS = ("Shift_L", "Shift_R", "Control_L", "Control_R", "Alt_L", "Alt_R",
              "Super_L", "Super_R", "Meta_L", "Meta_R", "ISO_Level3_Shift")


def char_keysym(ch: str) -> int:
    """The X keysym that types one character."""
    if ch == "\n":
        return 0xFF0D             # Return
    if ch == "\t":
        return 0xFF09             # Tab
    code = ord(ch)
    if 0x20 <= code <= 0x7E or 0xA0 <= code <= 0xFF:
        return code
    return 0x01000000 + code


def key_keysym(name: str) -> int:
    """A combo part (ctrl, f5, a, Return...) as a keysym; XError if unknown."""
    try:
        from Xlib import XK
    except ImportError:             # Wayland without python-xlib: the names xinput uses
        return _keysym_without_xlib(name)
    raw = name.strip()
    if not raw:
        raise XError("empty key in combo")
    lower = raw.lower()
    if lower in _KEY_NAMES:
        return XK.string_to_keysym(_KEY_NAMES[lower])
    if focusguard.media_key(lower):
        raw = _MEDIA_KEYSYMS[focusguard.media_key(lower)]
    elif len(lower) > 1 and lower[0] == "f" and lower[1:].isdigit() and 1 <= int(lower[1:]) <= 35:
        return XK.string_to_keysym(f"F{int(lower[1:])}")
    elif len(raw) == 1:
        return char_keysym(lower)
    keysym = XK.string_to_keysym(raw)
    if not keysym and raw.startswith("XF86"):
        XK.load_keysym_group("xf86")       # python-xlib spells them XF86_AudioMute
        keysym = XK.string_to_keysym("XF86_" + raw[4:].lstrip("_"))
    if not keysym:
        raise XError(f"unknown key {name!r}")
    return keysym


def _keysym_without_xlib(name: str) -> int:
    from musegadget.platforms.linux.wayland import keymap
    raw = name.strip()
    lower = raw.lower()
    if not raw:
        raise XError("empty key in combo")
    if lower in _KEY_NAMES:
        return keymap.NAME_TO_KEYSYM[_KEY_NAMES[lower]]
    if focusguard.media_key(lower):
        return keymap.NAME_TO_KEYSYM[_MEDIA_KEYSYMS[focusguard.media_key(lower)]]
    if len(lower) > 1 and lower[0] == "f" and lower[1:].isdigit() and 1 <= int(lower[1:]) <= 24:
        return keymap.NAME_TO_KEYSYM[f"F{int(lower[1:])}"]
    if len(raw) == 1:
        return char_keysym(lower)
    if raw in keymap.NAME_TO_KEYSYM:
        return keymap.NAME_TO_KEYSYM[raw]
    raise XError(f"unknown key {name!r}")


def parse_combo(combo: str) -> list[int]:
    if not isinstance(combo, str) or not combo.strip():
        raise XError("keys must be a combo such as ctrl+s")
    parts = combo.split("+")
    # "ctrl++" means ctrl and the plus key.
    if combo.endswith("++"):
        parts = parts[:-2] + ["+"]
    return [key_keysym(p) for p in parts]


class _Keyboard:
    """Presses keysyms, borrowing a spare keycode for ones the layout lacks."""

    def __init__(self, d):
        self.d = d
        first, last = d.display.info.min_keycode, d.display.info.max_keycode
        self.first = first
        self.mapping = d.get_keyboard_mapping(first, last - first + 1)
        self.spare = [first + i for i, syms in enumerate(self.mapping) if not any(syms)]
        if not self.spare:
            self.spare = [last]             # borrow the last one; restored afterwards
        self.borrowed: dict[int, list] = {}
        self.shift = d.keysym_to_keycode(0xFFE1)    # Shift_L

    def _fake(self, keycode: int, down: bool) -> None:
        from Xlib import X
        from Xlib.ext import xtest
        outcome.sending()
        xtest.fake_input(self.d, X.KeyPress if down else X.KeyRelease, keycode)

    def locate(self, keysym: int) -> tuple[int, bool]:
        """(keycode, needs shift) for keysym, mapping a spare keycode if needed."""
        for keycode, index in self.d.keysym_to_keycodes(keysym):
            if index in (0, 1) and (index == 0 or self.shift):
                return keycode, index == 1
        keycode = self.spare[len(self.borrowed) % len(self.spare)]
        if keycode not in self.borrowed:
            self.borrowed[keycode] = list(self.mapping[keycode - self.first])
        self.d.change_keyboard_mapping(keycode, [(keysym, keysym)])
        self.d.sync()
        time.sleep(REMAP_SETTLE_S)
        return keycode, False

    def tap(self, keysym: int) -> None:
        keycode, shifted = self.locate(keysym)
        if shifted:
            self._fake(self.shift, True)
        self._fake(keycode, True)
        self._fake(keycode, False)
        if shifted:
            self._fake(self.shift, False)
        self.d.sync()
        time.sleep(KEY_GAP_S)

    def combo(self, keysyms: list[int]) -> None:
        codes = []
        for keysym in keysyms:
            keycode, _ = self.locate(keysym)
            codes.append(keycode)
        try:
            for keycode in codes:
                self._fake(keycode, True)
                self.d.sync()
        finally:
            for keycode in reversed(codes):
                self._fake(keycode, False)
            self.d.sync()

    def restore(self) -> None:
        if self.borrowed:
            time.sleep(REMAP_SETTLE_S)
            for keycode, syms in self.borrowed.items():
                self.d.change_keyboard_mapping(keycode, [tuple(syms)])
            self.d.sync()
            self.borrowed.clear()


def keyboard_for(d):
    """What types on ``d``: the X keyboard helper, or the Wayland seat itself."""
    return d.keyboard() if xsession.is_seat(d) else _Keyboard(d)


def release_modifiers(d) -> list[str]:
    """Modifier keys left down (by a person or an earlier command), let go."""
    if xsession.is_seat(d):
        return d.release_modifiers()
    from Xlib import X, XK
    from Xlib.ext import xtest
    pressed = d.query_keymap()
    released = []
    for name in _MODIFIERS:
        keycode = d.keysym_to_keycode(XK.string_to_keysym(name))
        if keycode and pressed[keycode // 8] & (1 << (keycode % 8)):
            outcome.sending()
            xtest.fake_input(d, X.KeyRelease, keycode)
            released.append(name)
    if released:
        d.sync()
    return released


@inputlock.guarded("input.keyboard")
def keyboard(params: dict) -> dict:
    text, combo = params.get("text"), params.get("keys") or params.get("key")
    if not text and not combo:
        raise XError("give text and/or keys")
    if text is not None and not isinstance(text, str):
        raise XError("text must be a string")
    if text and len(text) > MAX_TEXT_CHARS:
        raise XError(f"text too long (max {MAX_TEXT_CHARS} chars)")
    try:
        presses = focusguard.key_presses(combo) if combo else []
        combos = [parse_combo(p) for p in presses]       # all checked before any is pressed
    except focusguard.KeysError as exc:
        raise XError(str(exc)) from None
    except XError as exc:
        raise XError(f"{exc}; {focusguard.KEYS_EXAMPLE}") from None
    guard = {}
    switching = bool(presses) and not text and focusguard.any_switches(presses)
    # Volume and media keys go to the whole system, whatever window is in front.
    media = bool(presses) and not text and focusguard.all_media(presses)
    if (params.get("check_foreground", True) is not False and not switching and not media) or params.get("window"):
        try:
            front = xwindows.check_typing(params.get("window"))
        except XError as exc:
            raise XError(f"nothing typed: {exc}") from None
        if front:
            guard["foreground"] = {"title": front["title"], "exe": front.get("exe", "")}

    def go(d):
        result = dict(guard)
        released = release_modifiers(d)
        if released:
            result["released_modifiers"] = released
        kb = keyboard_for(d)
        try:
            if text and xsession.is_seat(d):
                result.update(d.type_text(text))
            elif text:
                for ch in text.replace("\r\n", "\n"):
                    if ch != "\r":
                        kb.tap(char_keysym(ch))
                result["typed"] = len(text)
            for keysyms in combos:
                kb.combo(keysyms)
            if presses:
                result["pressed"] = presses[0] if len(presses) == 1 else presses
        finally:
            kb.restore()
        return result

    result = xsession.run_input(go)
    if switching:
        time.sleep(0.4)
        front = xwindows.remember_front()
        if front:
            result["foreground"] = {"title": front["title"], "exe": front.get("exe", "")}
            result["note"] = ("the window now in front is the new typing target; "
                              "check foreground before typing")
    return result


# --- mouse --------------------------------------------------------------------

def _screen(d) -> dict:
    if xsession.is_seat(d):
        return d.screen_rect()
    s = d.screen()
    return {"left": 0, "top": 0, "width": s.width_in_pixels, "height": s.height_in_pixels}


def _cursor(d) -> dict:
    if xsession.is_seat(d):
        return d.cursor()
    p = d.screen().root.query_pointer()
    return {"x": p.root_x, "y": p.root_y}


def _move(d, x: int, y: int, smooth: bool = True) -> None:
    """Put the pointer on (x, y). With options.json mouse.smooth on (and ``smooth``)
    it glides there first (musegadget.smoothmove, like Windows), each step Muse's
    own input. A drag's own small steps pass smooth=False."""
    from musegadget import smoothmove
    glide = smoothmove.glide if smooth else (lambda *a, **k: 0)
    if xsession.is_seat(d):
        # Wayland: the seat only knows where Muse last put the pointer; before
        # the first move there is no start to glide from, so that one jumps.
        if getattr(d, "pos", None) is not None:
            glide(x, y, lambda: (d.pos["x"], d.pos["y"]), d.move)
        d.move(x, y)
        return
    from Xlib import X
    from Xlib.ext import xtest

    def put(px: int, py: int) -> None:
        xtest.fake_input(d, X.MotionNotify, x=int(px), y=int(py))
        d.sync()

    glide(x, y, lambda: (_cursor(d)["x"], _cursor(d)["y"]), put)
    outcome.sending()
    put(x, y)


def _button(d, button: int, down: bool) -> None:
    if xsession.is_seat(d):
        d.button(button, down)
        return
    from Xlib import X
    from Xlib.ext import xtest
    outcome.sending()
    xtest.fake_input(d, X.ButtonPress if down else X.ButtonRelease, button)
    d.sync()


def _click(d, button: int, clicks: int) -> None:
    for i in range(clicks):
        if i:
            time.sleep(CLICK_GAP_S)
        _button(d, button, True)
        time.sleep(HOLD_S)
        _button(d, button, False)


def scroll_buttons(dx: int, dy: int) -> list[tuple[int, int]]:
    """(button, notches): dy > 0 up (4), < 0 down (5); dx > 0 right (7), < 0 left (6)."""
    out = []
    if dy:
        out.append((4 if dy > 0 else 5, min(abs(dy), MAX_SCROLL_NOTCHES)))
    if dx:
        out.append((7 if dx > 0 else 6, min(abs(dx), MAX_SCROLL_NOTCHES)))
    return out


def _drag(d, button: int, x: int, y: int, end_x: int, end_y: int) -> None:
    _move(d, x, y)
    time.sleep(HOVER_S)
    _button(d, button, True)
    time.sleep(DRAG_HOLD_S)
    try:
        for step in range(1, DRAG_STEPS + 1):
            _move(d, x + (end_x - x) * step / DRAG_STEPS, y + (end_y - y) * step / DRAG_STEPS,
                  smooth=False)
            time.sleep(DRAG_MOVE_S)
        time.sleep(DRAG_DWELL_S)
    finally:
        _button(d, button, False)


def _ref(params: dict, key: str) -> int | None:
    from musegadget import refs
    try:
        return refs.ref_param(params.get(key))
    except ValueError as exc:
        raise XError(f"{key}: {exc}") from None


def _ref_point(ref: int, stale_ok: bool = False) -> tuple[int, int]:
    """Where a ref is right now (gone or changed: refused unless ``stale_ok``)."""
    from musegadget.platforms.linux import xatspi
    return xatspi.ref_point(ref, stale_ok)


@inputlock.guarded("input.mouse")
def mouse(params: dict) -> dict:
    action = (params.get("action") or "click").lower()
    actions = CLICKS + ("move", "move_by", "down", "up", "drag", "scroll")
    if action not in actions:
        raise XError(f"action must be one of: {', '.join(actions)}")
    try:
        scale = params.get("scale")
        origin_x, origin_y = params.get("origin_x") or 0, params.get("origin_y") or 0
        x = y = end_x = end_y = None
        ref, to_ref = _ref(params, "ref"), _ref(params, "to_ref")
        stale_ok = bool(params.get("stale_ok"))
        if ref is not None:
            if params.get("x") is not None:
                raise XError("give x/y or ref, not both")
            x, y = _ref_point(ref, stale_ok)
        elif params.get("x") is not None or action not in ("scroll", "move_by"):
            x, y = to_screen_point(params.get("x"), params.get("y"), scale, origin_x, origin_y)
        if to_ref is not None and action != "drag":
            raise XError("to_ref is only for action=drag")
        if action == "drag":
            if to_ref is not None:
                if params.get("end_x") is not None:
                    raise XError("give end_x/end_y or to_ref, not both")
                end_x, end_y = _ref_point(to_ref, stale_ok)
            elif params.get("end_x") is not None:
                end_x, end_y = to_screen_point(params.get("end_x"), params.get("end_y"),
                                               scale, origin_x, origin_y)
            elif params.get("dx") is not None or params.get("dy") is not None:
                end_x, end_y = x + int(params.get("dx") or 0), y + int(params.get("dy") or 0)
            else:
                raise XError("drag needs end_x/end_y or dx/dy")
    except Exception as exc:
        if isinstance(exc, XError):
            raise
        raise XError(str(exc)) from None
    name = (params.get("button") or "left").lower()
    if name not in _BUTTONS:
        raise XError("button must be left, right or middle")
    button = {"right": 3, "middle": 2}.get(action, _BUTTONS[name])
    clicks = 2 if action == "double" else max(1, min(int(params.get("clicks") or 1), MAX_CLICKS))
    dx, dy = int(params.get("dx") or 0), int(params.get("dy") or 0)
    seen = {}
    guarded = action in CLICKS + ("drag", "down") and x is not None
    if guarded and (params.get("check_foreground", True) is not False or params.get("window")):
        try:
            under = xwindows.check_click(x, y, params.get("window"))
        except XError as exc:
            raise XError(f"nothing clicked: {exc}") from None
        if under:
            seen["window"] = {"title": under["title"], "exe": under.get("exe", "")}

    def go(d):
        released = release_modifiers(d) if action in CLICKS + ("drag", "down") else []
        if action == "move_by":
            here = _cursor(d)
            _move(d, here["x"] + dx, here["y"] + dy)
        elif action == "drag":
            _drag(d, button, x, y, end_x, end_y)
        else:
            if x is not None:
                _move(d, x, y)
                if action != "move":
                    time.sleep(HOVER_S)
            if action in CLICKS:
                _click(d, button, clicks)
            elif action in ("down", "up"):
                _button(d, button, action == "down")
            elif action == "scroll":
                if not dx and not dy:
                    raise XError("scroll needs dx and/or dy")
                for wheel, notches in scroll_buttons(dx, dy):
                    for _ in range(notches):
                        _button(d, wheel, True)
                        _button(d, wheel, False)
        result = {"action": action, "x": x, "y": y, **seen}
        if released:
            result["released_modifiers"] = released
        if end_x is not None:
            result["end_x"], result["end_y"] = end_x, end_y
        result["cursor"] = _cursor(d)
        result["screen"] = _screen(d)
        return result

    result = xsession.run_input(go)
    if action in CLICKS + ("down",) and x is not None:
        xwindows.remember_at(x, y)
    return result


OPERATIONS = {"input.mouse": mouse, "input.keyboard": keyboard}
