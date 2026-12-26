"""Mouse and keyboard on a Wayland desktop: the uinput devices plus typing rules.

xinput, xsteps and xatspi act through a "display" object; on Wayland they
get this Seat instead (xsession.run_input), whose methods mirror what they
do with XTEST: move, press buttons, tap keysyms, hold keys.

Text: characters the US layout has (ASCII, newline, tab) are typed as key
presses. Anything else (Chinese, accents, emoji) cannot be typed through a
kernel keyboard, so it goes in through the desktop: on wlroots with
``wtype`` installed, the virtual-keyboard protocol types it directly; else
it is pasted: the clipboard is saved, set to the text (checked), ctrl+v
pressed (ctrl+shift+v in a terminal), and the saved clipboard put back.
MUSEGADGET_WAYLAND_TYPE=paste pastes all text (e.g. a non-US layout, or an
input method that would catch typed letters); =keys never pastes.
"""

from __future__ import annotations

import logging
import os
import shutil
import threading
import time

from musegadget import outcome
from musegadget.platforms.linux.wayland import capture, clip, keymap, uinput
from musegadget.platforms.linux.wayland import session as wsession
from musegadget.platforms.linux.wayland.session import Session, SessionError

log = logging.getLogger(__name__)

KEY_GAP_S = 0.006
PASTE_SETTLE_S = 0.25           # the program fetches the clipboard after ctrl+v arrives
RESTORE_AFTER_S = 0.35
TERMINALS = {"gnome-terminal", "gnome-terminal-server", "kgx", "konsole", "kitty", "alacritty",
             "foot", "footclient", "wezterm", "wezterm-gui", "tilix", "terminator",
             "xfce4-terminal", "qterminal", "lxterminal", "terminology", "ptyxis", "blackbox",
             "org.gnome.terminal", "org.gnome.console", "org.kde.konsole", "com.mitchellh.ghostty",
             "ghostty", "rio", "st", "urxvt", "xterm", "mate-terminal", "deepin-terminal"}
_WHEEL = {4: (uinput.REL_WHEEL, 1), 5: (uinput.REL_WHEEL, -1),
          6: (uinput.REL_HWHEEL, -1), 7: (uinput.REL_HWHEEL, 1)}
_BUTTONS = {1: keymap.BTN_LEFT, 2: keymap.BTN_MIDDLE, 3: keymap.BTN_RIGHT}


class SeatError(Exception):
    """Input could not be sent."""


class Seat:
    """The virtual keyboard and pointer, shared by every command (made once)."""

    wayland = True

    def __init__(self, keyboard=None, pointer=None, session_=None, sleep=time.sleep,
                 front_window=None):
        self.kbd = keyboard or uinput.make_keyboard()
        self.ptr = pointer or uinput.make_pointer()
        self._session = session_ or wsession.current
        self.sleep = sleep
        self.front_window = front_window        # () -> window dict or None (paste keys)
        self.held: list[int] = []               # key codes down on our keyboard
        self.buttons: set[int] = set()
        self.pos: dict | None = None
        self.lock = threading.RLock()
        self.notes: list[str] = []

    # --- geometry ---------------------------------------------------------------
    def session(self) -> Session:
        return self._session()

    def screen_rect(self) -> dict:
        try:
            return capture.desktop_rect(self.session())
        except Exception as exc:
            raise SeatError(f"cannot tell the desktop size for the pointer: {exc}") from None

    def cursor(self) -> dict:
        """Where we last put the pointer (Wayland does not tell other programs)."""
        if self.pos is None:
            r = self.screen_rect()
            return {"x": r["left"] + r["width"] // 2, "y": r["top"] + r["height"] // 2}
        return dict(self.pos)

    # --- pointer ------------------------------------------------------------------
    def move(self, x: float, y: float) -> None:
        r = self.screen_rect()
        self._emit_ptr([(uinput.EV_ABS, uinput.ABS_X, uinput.to_abs(x, r["left"], r["width"])),
                        (uinput.EV_ABS, uinput.ABS_Y, uinput.to_abs(y, r["top"], r["height"]))])
        self.pos = {"x": int(round(x)), "y": int(round(y))}

    def button(self, number: int, down: bool) -> None:
        if number in _WHEEL:
            if down:
                axis, step = _WHEEL[number]
                self._emit_ptr([(uinput.EV_REL, axis, step)])
            return
        code = _BUTTONS.get(number)
        if code is None:
            raise SeatError(f"unknown mouse button {number}")
        self._emit_ptr([(uinput.EV_KEY, code, 1 if down else 0)])
        (self.buttons.add if down else self.buttons.discard)(code)

    def _emit_ptr(self, events) -> None:
        outcome.sending()
        try:
            self.ptr.emit(events)
        except uinput.UinputError as exc:
            raise SeatError(str(exc)) from None

    # --- keyboard -----------------------------------------------------------------
    def _emit_key(self, code: int, down: bool) -> None:
        outcome.sending()
        try:
            self.kbd.emit([(uinput.EV_KEY, code, 1 if down else 0)])
        except uinput.UinputError as exc:
            raise SeatError(str(exc)) from None
        if down and code not in self.held:
            self.held.append(code)
        elif not down and code in self.held:
            self.held.remove(code)

    def code_of(self, keysym: int) -> tuple[int, bool]:
        found = keymap.lookup(keysym)
        if found is None:
            raise SeatError(f"key 0x{keysym:X} has no key on a US keyboard; type it as text instead")
        return found

    def tap_code(self, code: int, shift: bool = False) -> None:
        if shift:
            self._emit_key(keymap.KEY["LEFTSHIFT"], True)
        try:
            self._emit_key(code, True)
            self._emit_key(code, False)
        finally:
            if shift:
                self._emit_key(keymap.KEY["LEFTSHIFT"], False)
        self.sleep(KEY_GAP_S)

    def tap(self, keysym: int) -> None:
        found = keymap.lookup(keysym)
        if found is not None:
            self.tap_code(*found)
            return
        ch = keymap.keysym_char(keysym)
        if ch is None:
            raise SeatError(f"key 0x{keysym:X} cannot be sent on Wayland")
        self.type_text(ch)

    def combo(self, keysyms: list[int]) -> None:
        codes = [self.code_of(k)[0] for k in keysyms]     # all found before any is pressed
        pressed = []
        try:
            for code in codes:
                self._emit_key(code, True)
                pressed.append(code)
        finally:
            for code in reversed(pressed):
                self._emit_key(code, False)

    def keys(self, keysyms, down: bool) -> None:
        codes = [self.code_of(k)[0] for k in keysyms]
        for code in codes:
            self._emit_key(code, down)

    def release_modifiers(self) -> list[str]:
        """Modifiers our keyboard still holds, let go (a person's own keys are theirs)."""
        released = []
        for code in list(self.held):
            if code in keymap.MODIFIER_KEYS:
                self._emit_key(code, False)
                released.append(keymap.MODIFIER_NAMES.get(code, str(code)))
        return released

    def release_all(self) -> list[str]:
        out = self.release_modifiers()
        for code in list(self.held):
            self._emit_key(code, False)
            out.append(f"key {code}")
        for code in list(self.buttons):
            self._emit_ptr([(uinput.EV_KEY, code, 0)])
            self.buttons.discard(code)
            out.append("mouse button")
        return out

    # xinput's _Keyboard interface: tap / combo / restore
    def keyboard(self):
        return self

    def restore(self) -> None:
        pass

    # --- text -------------------------------------------------------------------
    def mode(self) -> str:
        value = (os.environ.get("MUSEGADGET_WAYLAND_TYPE") or "auto").strip().lower()
        return value if value in ("auto", "paste", "keys") else "auto"

    def paste_keys(self) -> list[int]:
        """ctrl+v, or ctrl+shift+v when the window in front is a terminal."""
        forced = (os.environ.get("MUSEGADGET_PASTE_KEYS") or "").strip().lower()
        if forced in ("ctrl+shift+v", "shift+insert", "ctrl+v"):
            names = forced.split("+")
        else:
            names = ["ctrl", "v"]
            front = None
            if self.front_window is not None:
                try:
                    front = self.front_window()
                except Exception:
                    front = None
            if front and is_terminal(front):
                names = ["ctrl", "shift", "v"]
        table = {"ctrl": "LEFTCTRL", "shift": "LEFTSHIFT", "v": "V", "insert": "INSERT"}
        return [keymap.KEY[table[n]] for n in names]

    def type_text(self, text: str, stop=None) -> dict:
        """Type text; returns {typed, pasted?, via?}. ``stop()`` (a reason or None)
        is asked between runs, so a stopped sequence stops typing."""
        s = self.session()
        mode = self.mode()
        runs = [(False, text.replace("\r\n", "\n").replace("\r", ""))] if mode == "paste" \
            else keymap.split_runs(text)
        typed = pasted = 0
        saved, saved_taken = None, False
        via = set()
        try:
            for count, (as_keys, run) in enumerate(runs):
                if stop is not None and count:
                    why = stop()
                    if why:
                        raise SeatError(f"typing stopped ({why}) after {typed + pasted} of "
                                        f"{len(text)} characters")
                if as_keys:
                    for i, ch in enumerate(run):
                        if stop is not None and i and i % 16 == 0:
                            why = stop()
                            if why:
                                raise SeatError(f"typing stopped ({why}) after {typed + pasted} "
                                                f"of {len(text)} characters")
                        self.tap_code(*keymap.CHARS[ch])
                        typed += 1
                    continue
                if mode == "keys":
                    raise SeatError(f"{run[:20]!r} cannot be typed as keys (MUSEGADGET_WAYLAND_TYPE=keys)")
                if s.wlroots and shutil.which("wtype") and self._wtype(s, run):
                    pasted += len(run)
                    via.add("wtype")
                    continue
                if not clip.tools(s):
                    raise SeatError("typing characters outside the US keyboard (Chinese, accents, "
                                    "emoji) on Wayland pastes them and needs wl-clipboard: "
                                    "sudo apt install wl-clipboard" +
                                    (" (or wtype)" if s.wlroots else ""))
                if not saved_taken:
                    saved, saved_taken = clip.save(s), True
                try:
                    outcome.sending()      # the clipboard is changed for the paste
                    clip.set_text(s, run)
                except clip.ClipError as exc:
                    raise SeatError(f"typed {typed + pasted} of {len(text)} characters, then: {exc}") from None
                codes = self.paste_keys()
                pressed = []
                try:
                    for code in codes:
                        self._emit_key(code, True)
                        pressed.append(code)
                finally:
                    for code in reversed(pressed):
                        self._emit_key(code, False)
                self.sleep(PASTE_SETTLE_S)
                pasted += len(run)
                via.add("paste")
        finally:
            if saved_taken:
                self.sleep(RESTORE_AFTER_S)
                clip.restore(s, saved)
        out: dict = {"typed": typed + pasted}
        if pasted:
            out["pasted"] = pasted
            out["via"] = sorted(via)
            if "paste" in via:
                out["clipboard_restored"] = saved is not None
        return out

    def _wtype(self, s: Session, text: str) -> bool:
        try:
            done = wsession.run(s, ["wtype", "--", text], timeout=max(5, len(text) / 50))
        except SessionError as exc:
            log.info("wtype failed: %s", exc)
            return False
        if done.returncode != 0:
            log.info("wtype failed: %s", done.stderr.decode("utf-8", "replace").strip()[:200])
            return False
        return True

    def close(self) -> None:
        for dev in (self.kbd, self.ptr):
            try:
                dev.close()
            except Exception:
                pass


def is_terminal(window: dict) -> bool:
    names = {str(window.get(k) or "").casefold().rsplit("/", 1)[-1] for k in ("exe", "class_name")}
    return bool(names & TERMINALS)


_seat: list = []
_seat_lock = threading.Lock()


def get(front_window=None) -> Seat:
    """The process's seat (devices made on first input)."""
    with _seat_lock:
        if not _seat:
            seat = Seat(front_window=front_window)
            _seat.append(seat)
            import atexit
            atexit.register(seat.close)
        return _seat[0]
