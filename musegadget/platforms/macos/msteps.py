"""input.sequence and trigger steps on a Mac (CGEvents, as minput sends them).

The parser is sequence.parse_steps; on a Mac it turns keys into macOS key codes
(modifiers first, then the key). Every key or button still held when a run ends
is let go, as on Windows and Linux.
"""

from __future__ import annotations

import time

from musegadget import sequence
from musegadget.platforms.macos import minput, minputsource, mwatch
from musegadget.platforms.macos.macsession import MacError
from musegadget.raw_input import InputError

TYPE_CHECK_EVERY = 16
_MOD_MASKS = {code: mask for code, mask in minput.MODIFIERS.values()}
_NAMES = {**{code: name for name, code in minput.KEYCODES.items()},
          **{code: name for name, (code, _m) in minput.MODIFIERS.items() if name in
             ("cmd", "shift", "option", "ctrl", "fn", "rwin")}}

SPECS = {
    "input.sequence": {
        **sequence.SPECS["input.sequence"],
        "description": (
            "Run many mouse/keyboard steps back to back on the Mac, with exact gaps, in one call. "
            "steps is an array of objects with do = click/double/right/middle/move/move_by/down/up/"
            "drag/scroll (x, y, button, end_x, end_y, dx, dy), key/key_down/key_up (keys, Mac names: "
            "cmd+s, option+tab), type (text), wait (ms), launch (name or uri as app.start, args, "
            "wait_ms), act (find_text (an element name) or ref, action, text, role as ui.act); any step may add repeat, gap_ms, window "
            "(runs only while that window is in front) and expect (a trigger.start condition object: "
            "pixel+color/window/text (OCR)/image, gone, timeout_ms; checked before the step, a "
            "pointer step without x/y acts where it matched). A run that stops returns "
            "completed=false, stopped_at and error."
        ),
        "optional": dict(sequence.SPECS["input.sequence"]["optional"]),
    },
}
OPERATIONS = {"input.sequence": sequence.run_sequence}


def parse_keys(combo) -> list[int]:
    """'cmd+shift+s' -> [55, 56, 1]: modifier key codes first, then the key."""
    try:
        mods, key = minput.parse_combo(str(combo))
    except MacError as exc:
        raise InputError(str(exc)) from None
    return [code for code, _mask in mods] + ([] if key is None else [key])


def _flags(codes) -> int:
    out = 0
    for code in codes:
        out |= _MOD_MASKS.get(code, 0)
    return out


def _mac(fn):
    try:
        return fn()
    except MacError as exc:
        raise InputError(str(exc)) from None


def send_mouse(kind: str, x, y, button: str = "left", end_x=None, end_y=None, dx: int = 0, dy: int = 0) -> None:
    name = {"right": "right", "middle": "middle"}.get(kind, button)

    def go():
        if kind == "move_by":
            here = minput.cursor()
            minput._move(here["x"] + dx, here["y"] + dy)
            return
        if kind == "drag":
            minput._drag(name, x, y, end_x, end_y)
            return
        if x is not None:
            minput._move(x, y)
            if kind != "move":
                time.sleep(minput.HOVER_S)
        at = minput.cursor() if x is None else {"x": x, "y": y}
        if kind in ("click", "double", "right", "middle"):
            minput._click(name, 2 if kind == "double" else 1, at["x"], at["y"])
        elif kind in ("down", "up"):
            minput._button(name, kind == "down", at["x"], at["y"])
        elif kind == "scroll":
            minput._scroll(dx, dy)
    _mac(go)


def check_window(window: str) -> None:
    _mac(lambda: mwatch.check_in_front(window))


def _no_ref(ref, stale_ok: bool = False):
    raise InputError("ref in steps needs ui.find refs (macOS: use x/y from screen.capture)")


def _locate_ref(ref, stale_ok: bool = False) -> tuple[int, int]:
    try:
        from musegadget.platforms.macos import maccess
    except ImportError:
        return _no_ref(ref, stale_ok)
    try:
        return maccess.ref_point(ref, stale_ok)
    except MacError as exc:
        raise InputError(str(exc)) from None


def type_text(text: str) -> None:
    from musegadget import inputlock
    text = text.replace("\r\n", "\n")
    if not text:
        return
    minput.check_secure_input()             # secure input would drop every key: refuse
    with minputsource.ascii_input() as ime:
        if ime["paste"]:
            minput.type_text(text)              # no plain layout to switch to: pastes
            return
        for count, ch in enumerate(text):
            if count % TYPE_CHECK_EVERY == 0 and count:
                why = inputlock.stop_requested()
                if why:
                    raise InputError(f"typing stopped ({why}) after {count} of {len(text)} characters")
            minput.type_text(ch, switch_input=False)


def combo(codes: list[int]) -> None:
    flags = 0
    mods = [c for c in codes if c in _MOD_MASKS]
    keys = [c for c in codes if c not in _MOD_MASKS]
    for code in mods:
        flags |= _MOD_MASKS[code]
        minput._key(code, True, flags)
    try:
        for code in keys:
            minput._key(code, True, flags)
            minput._key(code, False, flags)
    finally:
        for code in reversed(mods):
            flags &= ~_MOD_MASKS[code]
            minput._key(code, False, flags)


class MacRunner(sequence.Runner):
    """sequence.Runner sending CGEvents; held keys are key codes."""

    def __init__(self, send_mouse_=None, check_window_=None, sleep=None) -> None:
        super().__init__(send=lambda _events: None, send_mouse=send_mouse_ or send_mouse,
                         sleep=sleep, locate=_locate_ref, check_window=check_window_ or check_window)

    def _one(self, step: dict, match, wait) -> None:
        kind = step["do"]
        if kind in sequence.APP_KINDS:
            self._app_step(step)
        elif kind == "wait":
            seconds = step["ms"] / 1000
            cut = seconds > self._left()
            wait(self._capped(seconds))
            if cut:
                raise InputError(f"stopped: the sequence ran past {sequence.RUN_LIMIT_S:g} s")
        elif kind == "type":
            _mac(lambda: type_text(step["text"]))
        elif kind == "key":
            _mac(lambda: combo(step["vks"]))
        elif kind == "key_down":
            held = self.held_keys + [k for k in step["vks"] if k not in self.held_keys]
            minput.set_held_flags(0)
            try:
                _mac(lambda: [minput._key(k, True, _flags(held)) for k in step["vks"]])
            finally:
                self.held_keys = held
                minput.set_held_flags(_flags(held))     # later keys and clicks carry them
        elif kind == "key_up":
            left = [k for k in self.held_keys if k not in step["vks"]]
            minput.set_held_flags(0)
            try:
                _mac(lambda: [minput._key(k, False, _flags(left)) for k in reversed(step["vks"])])
            finally:
                self.held_keys = left
                minput.set_held_flags(_flags(left))
        else:
            self._mouse(step, match)

    def release(self) -> list[str]:
        released = []
        minput.set_held_flags(0)
        for code in reversed(self.held_keys):
            try:
                minput._key(code, False, 0)
                released.append(f"key {_NAMES.get(code, code)}")
            except Exception:
                pass
        for button in self.held_buttons:
            try:
                here = minput.cursor()
                minput._button(button, False, here["x"], here["y"])
                released.append(f"{button} button")
            except Exception:
                pass
        self.held_keys, self.held_buttons = [], []
        self.released += released
        return released
