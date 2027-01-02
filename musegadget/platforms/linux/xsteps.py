"""input.sequence and trigger steps on a Linux desktop (XTEST on X11, uinput on Wayland).

The parser is sequence.parse_steps; on Linux it turns keys into keysyms.
This runner sends them the way xinput does, and lets go of every key or
button still held when a run ends, as on Windows.
"""

from __future__ import annotations

import time

from musegadget import sequence
from musegadget.platforms.linux import xinput, xsession, xwatch
from musegadget.raw_input import InputError
from musegadget.platforms.linux.xsession import XError

_BUTTONS = {"left": 1, "middle": 2, "right": 3}
TYPE_CHECK_EVERY = 16       # characters typed between checks for a stop

SPECS = {
    "input.sequence": {
        **sequence.SPECS["input.sequence"],
        "description": (
            "Run many mouse/keyboard steps back to back on the desktop, with exact "
            "gaps, in one call. steps is an array of objects with do = "
            "click/double/right/middle/move/move_by/down/up/drag/scroll (x, y, "
            "button, end_x, end_y, dx, dy), key/key_down/key_up (keys), type (text), "
            "wait (ms), launch (name or uri as app.start, args, wait_ms), act (find_text or ref, "
            "action, text, role as ui.act, AT-SPI); any step may add repeat, gap_ms, window (runs only while "
            "that window is in front) and expect (a trigger.start condition object: "
            "pixel+color/element (AT-SPI name/role)/window/text (OCR)/image, gone, timeout_ms; checked before the step, a "
            "pointer step without x/y acts where it matched). A run that stops "
            "returns completed=false, stopped_at and error."
        ),
        "optional": dict(sequence.SPECS["input.sequence"]["optional"]),
    },
}
OPERATIONS = {"input.sequence": sequence.run_sequence}


def _x(fn):
    """fn(display) on the desktop (the uinput seat on Wayland); trouble becomes the step's error."""
    try:
        return xsession.run_input(fn)
    except XError as exc:
        raise InputError(str(exc)) from None


def send_mouse(kind: str, x, y, button: str = "left", end_x=None, end_y=None,
               dx: int = 0, dy: int = 0) -> None:
    number = {"right": 3, "middle": 2}.get(kind, _BUTTONS[button])

    def go(d):
        if kind == "move_by":
            here = xinput._cursor(d)
            xinput._move(d, here["x"] + dx, here["y"] + dy)
            return
        if kind == "drag":
            xinput._drag(d, number, x, y, end_x, end_y)
            return
        if x is not None:
            xinput._move(d, x, y)
            if kind != "move":
                time.sleep(xinput.HOVER_S)
        if kind in ("click", "double", "right", "middle"):
            xinput._click(d, number, 2 if kind == "double" else 1)
        elif kind in ("down", "up"):
            xinput._button(d, number, kind == "down")
        elif kind == "scroll":
            for wheel, notches in xinput.scroll_buttons(dx, dy):
                xinput._click(d, wheel, notches)
    _x(go)


def check_window(window: str) -> None:
    try:
        xwatch.check_in_front(window)
    except XError as exc:
        raise InputError(str(exc)) from None


def _locate_ref(ref, stale_ok: bool = False) -> tuple[int, int]:
    """Center of an AT-SPI (or observed text) ref: its nodes carry screen rectangles.
    A gone or changed element is refused (unless ``stale_ok``)."""
    from musegadget.platforms.linux import xatspi
    try:
        return xatspi.ref_point(ref, stale_ok)
    except XError as exc:
        raise InputError(str(exc)) from None


class XRunner(sequence.Runner):
    """sequence.Runner sending through XTEST; held keys are keysyms."""

    def __init__(self, send_mouse_=None, check_window_=None, x=None, sleep=None) -> None:
        super().__init__(send=lambda _events: None, send_mouse=send_mouse_ or send_mouse,
                         sleep=sleep, locate=_locate_ref, check_window=check_window_ or check_window)
        self.x = x or _x

    def _one(self, step: dict, match, wait) -> None:
        kind = step["do"]
        if kind in sequence.APP_KINDS:
            self._app_step(step)
        elif kind == "wait":
            seconds = step["ms"] / 1000
            cut = seconds > self._left()        # would run past the limit: wait up to it
            wait(self._capped(seconds))
            if cut:
                raise InputError(f"stopped: the sequence ran past {sequence.RUN_LIMIT_S:g} s")
        elif kind == "type":
            self.x(lambda d: _type(d, step["text"]))
        elif kind == "key":
            self.x(lambda d: _combo(d, step["vks"]))
        elif kind == "key_down":
            self.x(lambda d: _keys(d, step["vks"], True))
            self.held_keys.extend(k for k in step["vks"] if k not in self.held_keys)
        elif kind == "key_up":
            self.x(lambda d: _keys(d, reversed(step["vks"]), False))
            self.held_keys = [k for k in self.held_keys if k not in step["vks"]]
        else:
            self._mouse(step, match)

    def release(self) -> list[str]:
        released = []
        for keysym in reversed(self.held_keys):
            try:
                self.x(lambda d, k=keysym: _keys(d, [k], False))
                released.append(f"key {_name(keysym)}")
            except Exception:
                pass
        for button in self.held_buttons:
            try:
                self.x(lambda d, b=button: xinput._button(d, _BUTTONS[b], False))
                released.append(f"{button} button")
            except Exception:
                pass
        self.held_keys, self.held_buttons = [], []
        self.released += released
        return released


def _name(keysym: int) -> str:
    try:
        from Xlib import XK
    except ImportError:
        return f"0x{keysym:X}"
    return XK.keysym_to_string(keysym) or f"0x{keysym:X}"


def _type(d, text: str) -> None:
    from musegadget import inputlock
    if xsession.is_seat(d):
        d.type_text(text, stop=inputlock.stop_requested)
        return
    kb = xinput._Keyboard(d)
    try:
        for count, ch in enumerate(text.replace("\r\n", "\n")):
            if count % TYPE_CHECK_EVERY == 0 and count:
                # A sequence past its time limit, or a stopped trigger, stops typing here.
                why = inputlock.stop_requested()
                if why:
                    raise InputError(f"typing stopped ({why}) after {count} of {len(text)} characters")
            if ch != "\r":
                kb.tap(xinput.char_keysym(ch))
    finally:
        kb.restore()


def _combo(d, keysyms: list[int]) -> None:
    kb = xinput.keyboard_for(d)
    try:
        kb.combo(keysyms)
    finally:
        kb.restore()


def _keys(d, keysyms, down: bool) -> None:
    """Press or let go of keys, held across steps: only keys the layout has
    (a borrowed keycode could be remapped before the key is let go)."""
    if xsession.is_seat(d):
        d.keys(keysyms, down)
        return
    from Xlib import X
    from Xlib.ext import xtest
    keycodes = []
    for keysym in keysyms:      # all found first: a half-pressed chord stays stuck
        keycode = d.keysym_to_keycode(keysym)
        if not keycode:
            raise InputError(f"key {_name(keysym)} is not on this keyboard layout; "
                             "use key (press and release) instead")
        keycodes.append(keycode)
    from musegadget import outcome
    outcome.sending()
    for keycode in keycodes:
        xtest.fake_input(d, X.KeyPress if down else X.KeyRelease, keycode)
    d.sync()
