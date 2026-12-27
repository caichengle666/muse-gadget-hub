# Copyright (c) Meta Platforms, Inc. and affiliates.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Raw mouse/keyboard control: ``input.*`` commands via SendInput.

Coordinates are virtual-desktop pixels (multi-monitor aware, negative
values allowed left/above the primary). To click a point read off a
``screen.capture`` image, pass that reply's ``scale`` and
``origin.x``/``origin.y`` as ``scale``/``origin_x``/``origin_y`` and
give x/y in image pixels; they are converted back to screen pixels.

Limits: signed-in user's session, screen unlocked; elevated windows
ignore input unless the daemon itself runs elevated (UIPI).
"""

from __future__ import annotations

import logging
import os
import time

from musegadget import inputlock
from musegadget.platforms.windows import uia

log = logging.getLogger(__name__)

# MOUSEEVENTF_* flags.
MOVE = 0x0001
LEFT_DOWN, LEFT_UP = 0x0002, 0x0004
RIGHT_DOWN, RIGHT_UP = 0x0008, 0x0010
MIDDLE_DOWN, MIDDLE_UP = 0x0020, 0x0040
WHEEL, HWHEEL = 0x0800, 0x1000
ABSOLUTE, VIRTUALDESK = 0x8000, 0x4000

_BUTTONS = {"left": (LEFT_DOWN, LEFT_UP), "right": (RIGHT_DOWN, RIGHT_UP),
            "middle": (MIDDLE_DOWN, MIDDLE_UP)}
WHEEL_DELTA = 120
MAX_CLICKS = 10
MAX_SCROLL_NOTCHES = 100
DRAG_STEPS = 20
DRAG_HOLD_S = 0.12      # after pressing: apps start a drag only once the press has settled
DRAG_MOVE_S = 0.015     # between moves
DRAG_DWELL_S = 0.35     # over the target before letting go: a drop target (an Explorer
                        # folder) must see the drag hover there, or the drop is lost


class InputError(Exception):
    """An input.* command could not be carried out."""


# ---------------------------------------------------------------------------
# Pure helpers (unit-tested off Windows)
# ---------------------------------------------------------------------------

def to_screen_point(x, y, scale=None, origin_x=0, origin_y=0) -> tuple[int, int]:
    """Image coords + capture scale/origin -> virtual-desktop pixels.

    Without ``scale`` (or scale=1 and no origin) x/y already are screen
    pixels and pass through rounded.
    """
    if x is None or y is None:
        raise InputError("x and y are required")
    if scale:
        if float(scale) <= 0:
            raise InputError("scale must be positive")
        return (round(float(x) / float(scale)) + int(origin_x or 0),
                round(float(y) / float(scale)) + int(origin_y or 0))
    return round(float(x)), round(float(y))


def normalize_absolute(x: int, y: int, rect: dict) -> tuple[int, int]:
    """Virtual-desktop pixel -> SendInput absolute 0..65535 coords."""
    width, height = int(rect["width"]), int(rect["height"])
    if width <= 1 or height <= 1:
        raise InputError("bad virtual screen size")
    # Aim at the pixel's center: Windows maps back with floor(n * size / 65536),
    # so this lands on exactly (x, y) at any desktop size.
    nx = ((x - int(rect["left"])) * 2 + 1) * 65536 // (2 * width)
    ny = ((y - int(rect["top"])) * 2 + 1) * 65536 // (2 * height)
    return max(0, min(65535, nx)), max(0, min(65535, ny))


def mouse_events(action: str, x=None, y=None, rect: dict | None = None,
                 button: str = "left", clicks: int = 1,
                 dx: int = 0, dy: int = 0,
                 end_x=None, end_y=None) -> list:
    """Build the SendInput event list for one mouse action (pure).

    Events are (kind, fields) tuples in uia._send_input's shape.
    ``x``/``y``/``end_x``/``end_y`` are screen pixels; ``rect`` is the
    virtual screen. Drag interpolates DRAG_STEPS moves, then wiggles on the target.
    """
    action = (action or "").lower()
    if button not in _BUTTONS:
        raise InputError(f"unknown button: {button!r} (left/right/middle)")
    down, up = _BUTTONS[button]
    clicks = max(1, min(int(clicks or 1), MAX_CLICKS))

    def move_event(px, py):
        nx, ny = normalize_absolute(px, py, rect)
        return ("mouse", {"dx": nx, "dy": ny,
                          "dwFlags": MOVE | ABSOLUTE | VIRTUALDESK})

    if action == "scroll":
        events = []
        if x is not None and y is not None:
            events.append(move_event(x, y))
        notches_y = max(-MAX_SCROLL_NOTCHES,
                        min(int(dy or 0), MAX_SCROLL_NOTCHES))
        notches_x = max(-MAX_SCROLL_NOTCHES,
                        min(int(dx or 0), MAX_SCROLL_NOTCHES))
        if not notches_x and not notches_y:
            raise InputError("scroll needs dy (vertical notches, "
                             "positive = up) and/or dx (horizontal)")
        if notches_y:
            events.append(("mouse", {"mouseData": (notches_y * WHEEL_DELTA)
                                     & 0xFFFFFFFF, "dwFlags": WHEEL}))
        if notches_x:
            events.append(("mouse", {"mouseData": (notches_x * WHEEL_DELTA)
                                     & 0xFFFFFFFF, "dwFlags": HWHEEL}))
        return events

    if action == "move_by":
        # Relative motion: what games reading raw mouse input turn into camera moves.
        if not dx and not dy:
            raise InputError("move_by needs dx and/or dy (pixels)")
        return [("mouse", {"dx": int(dx), "dy": int(dy), "dwFlags": MOVE})]

    if x is None or y is None:
        raise InputError(f"input.mouse action={action or '?'} needs x and y")
    if action == "move":
        return [move_event(x, y)]
    if action in ("click", "double", "right", "middle"):
        btn_down, btn_up = down, up
        if action == "right":
            btn_down, btn_up = RIGHT_DOWN, RIGHT_UP
        elif action == "middle":
            btn_down, btn_up = MIDDLE_DOWN, MIDDLE_UP
        count = 2 if action == "double" else clicks
        events = [move_event(x, y)]
        for _ in range(count):
            events += [("mouse", {"dwFlags": btn_down}),
                       ("mouse", {"dwFlags": btn_up})]
        return events
    if action == "down":
        return [move_event(x, y), ("mouse", {"dwFlags": down})]
    if action == "up":
        return [move_event(x, y), ("mouse", {"dwFlags": up})]
    if action == "drag":
        if end_x is None or end_y is None:
            raise InputError("drag needs end_x/end_y (or dx/dy offset)")
        events = [move_event(x, y), ("mouse", {"dwFlags": down})]
        for step in range(1, DRAG_STEPS + 1):
            px = round(x + (end_x - x) * step / DRAG_STEPS)
            py = round(y + (end_y - y) * step / DRAG_STEPS)
            events.append(move_event(px, py))
        # a small wiggle on the target, so it gets drag-over events, then back
        events += [move_event(end_x + 3, end_y + 3), move_event(end_x, end_y)]
        events.append(("mouse", {"dwFlags": up}))
        return events
    raise InputError("unknown mouse action: "
                     f"{action!r} (move/move_by/click/double/right/middle/"
                     "down/up/drag/scroll)")


# ---------------------------------------------------------------------------
# Windows layer
# ---------------------------------------------------------------------------

def _require_windows() -> None:
    if os.name != "nt":
        raise InputError("input.* commands need Windows; this daemon is "
                         "not running on Windows")


def _virtual_rect() -> dict:
    from musegadget.screen import _virtual_screen_rect
    return _virtual_screen_rect()


def _ref(params: dict, key: str) -> int | None:
    from musegadget import refs
    try:
        return refs.ref_param(params.get(key))
    except ValueError as exc:
        raise InputError(f"{key}: {exc}") from None


def _ref_point(ref: int, stale_ok: bool = False) -> tuple[int, int]:
    """Where a ref is right now (on screen, enabled, not stale unless
    ``stale_ok``), from UI Automation."""
    try:
        return uia.ref_point(ref, stale_ok) if stale_ok else uia.ref_point(ref)
    except uia.UiaError as exc:
        raise InputError(str(exc)) from None


def _release_modifiers() -> list[str]:
    try:
        return uia.release_modifiers()
    except uia.UiaError as exc:
        raise InputError(str(exc))


def _send(events: list) -> None:
    try:
        uia._send_input(events)
    except uia.UiaError as exc:
        raise InputError(str(exc))


@inputlock.guarded("input.mouse")
def mouse(params: dict) -> dict:
    _require_windows()
    action = (params.get("action") or "click").lower()
    scale = params.get("scale")
    origin_x, origin_y = params.get("origin_x") or 0, params.get("origin_y") or 0
    x = y = end_x = end_y = None
    ref, to_ref = _ref(params, "ref"), _ref(params, "to_ref")
    if ref is not None:
        if params.get("x") is not None:
            raise InputError("give x/y or ref, not both")
        x, y = _ref_point(ref, bool(params.get("stale_ok")))
    elif params.get("x") is not None or action not in ("scroll", "move_by"):
        x, y = to_screen_point(params.get("x"), params.get("y"),
                               scale, origin_x, origin_y)
    if to_ref is not None and action != "drag":
        raise InputError("to_ref is only for action=drag")
    if action == "drag":
        if to_ref is not None:
            if params.get("end_x") is not None:
                raise InputError("give end_x/end_y or to_ref, not both")
            end_x, end_y = _ref_point(to_ref, bool(params.get("stale_ok")))
        elif params.get("end_x") is not None:
            end_x, end_y = to_screen_point(params.get("end_x"),
                                           params.get("end_y"),
                                           scale, origin_x, origin_y)
        elif params.get("dx") is not None or params.get("dy") is not None:
            # dx/dy are screen-pixel offsets for drag.
            end_x = x + int(params.get("dx") or 0)
            end_y = y + int(params.get("dy") or 0)
    result_extra = {}
    guarded = action in CLICKS + ("drag", "down") and x is not None
    if guarded and (params.get("check_foreground", True) is not False or params.get("window")):
        from musegadget.platforms.windows import winmgr
        window = params.get("window")
        if not window and ref is not None:
            # A ref names its own window: click it only if that window is at the point.
            from musegadget import refs
            entry = refs.TABLE.get(ref) or {}
            if entry.get("kind") == "element" and entry.get("window"):
                window = str(entry["window"])
        try:
            under = winmgr.check_click_target(x, y, window)
        except winmgr.WindowError as exc:
            raise InputError(f"nothing clicked: {exc}") from None
        if under:
            result_extra["window"] = {"title": under["title"], "exe": under.get("exe", "")}
    released = _release_modifiers() if action in CLICKS + ("drag", "down") else []
    send_mouse(action, x, y, paced=True, button=(params.get("button") or "left").lower(),
               clicks=params.get("clicks") or 1, dx=params.get("dx") or 0,
               dy=params.get("dy") or 0, end_x=end_x, end_y=end_y)
    result = {"action": action, "x": x, "y": y, **result_extra}
    if action in CLICKS + ("down",) and x is not None:
        try:
            from musegadget.platforms.windows import winmgr
            winmgr.remember_target(winmgr.window_at(x, y))
        except Exception:
            pass
    if released:
        result["released_modifiers"] = released
    if end_x is not None:
        result["end_x"], result["end_y"] = end_x, end_y
    result["cursor"] = cursor({})["cursor"]
    _add_foreground(result)
    return result


CLICKS = ("click", "double", "right", "middle")
GLIDES = CLICKS + ("move", "down", "up", "drag", "scroll")


def _glide_to(x: int, y: int) -> int:
    """Smooth move (options.json mouse.smooth): steps taken, 0 when off."""
    from musegadget import smoothmove
    if not smoothmove.enabled():
        return 0
    import ctypes
    user32 = ctypes.windll.user32
    return smoothmove.glide(x, y, lambda: uia._cursor_at(user32), user32.SetCursorPos, on=True)


def send_mouse(action: str, x=None, y=None, paced: bool = False, **options) -> None:
    """Build and send one mouse action (screen pixels). Drags are always
    paced; with ``paced`` clicks are too (hover, hold, gap), as a hand
    would. input.sequence leaves clicks instant: it has wait steps."""
    events = mouse_events(action, x, y, _virtual_rect(), **options)
    if paced and x is not None and y is not None and action in GLIDES:
        _glide_to(x, y)         # mouse.smooth on: the cursor glides there first
    if paced and action in CLICKS:
        _send(events[:1])
        uia.paced_clicks(_send, events[1], events[2], (len(events) - 1) // 2)
        return
    if action == "drag":
        # Sent in one go, the app sees press, move and release before its
        # drag loop starts, so nothing drops; pace it like a hand would.
        # The release always goes out: a move that fails half way must not
        # leave the button held down (everything after would be a drag).
        finished = False
        try:
            _send(events[:2])
            time.sleep(DRAG_HOLD_S)
            for event in events[2:-3]:
                _send([event])
                time.sleep(DRAG_MOVE_S)
            for event in events[-3:-1]:
                _send([event])
                time.sleep(DRAG_DWELL_S / 2)
            finished = True
        finally:
            try:
                _send(events[-1:])
            except Exception:
                if finished:
                    raise       # only the release failed: say so
                # else the move's own error is the one to report
    else:
        _send(events)


@inputlock.guarded("input.keyboard")
def keyboard(params: dict) -> dict:
    """Type ``text`` and/or press the ``keys`` combo (in that order)."""
    _require_windows()
    text, combo = params.get("text"), params.get("keys") or params.get("key")
    if not text and not combo:
        raise InputError("give text and/or keys")
    if text is not None and not isinstance(text, str):
        raise InputError("text must be a string")
    if text and len(text) > uia.MAX_TEXT_CHARS:
        raise InputError(f"text too long (max {uia.MAX_TEXT_CHARS} chars)")
    from musegadget import focusguard
    try:
        presses = focusguard.key_presses(combo) if combo else []
        codes = [uia.parse_key_combo(p) for p in presses]      # all checked before any is pressed
    except (focusguard.KeysError, uia.UiaError) as exc:
        raise InputError(f"{exc}" if isinstance(exc, focusguard.KeysError)
                         else f"{exc}; {focusguard.KEYS_EXAMPLE}") from None
    result = {}
    # Combos that switch or open windows on purpose (win+r, alt+tab) need no check;
    # the window they bring up becomes the one being worked on.
    switching = bool(presses) and not text and focusguard.any_switches(presses)
    # Volume and media keys go to the whole system, whatever window is in front.
    media = bool(presses) and not text and focusguard.all_media(presses)
    if (params.get("check_foreground", True) is not False and not switching and not media) or params.get("window"):
        from musegadget.platforms.windows import winmgr
        try:
            front = winmgr.check_typing_target(params.get("window"))
        except winmgr.WindowError as exc:
            raise InputError(f"nothing typed: {exc}") from None
        if front:
            result["foreground"] = {"title": front["title"], "exe": front.get("exe", "")}
    try:
        released = uia.release_modifiers()
        if released:
            result["released_modifiers"] = released
        if text:
            uia._type_text(text)
            result["typed"] = len(text)
        for i, vks in enumerate(codes):
            if i:
                time.sleep(0.03)
            uia._press_keys(vks)
        if presses:
            result["pressed"] = presses[0] if len(presses) == 1 else presses
    except uia.UiaError as exc:
        raise InputError(str(exc))
    if switching:
        time.sleep(0.4)
        try:
            from musegadget.platforms.windows import winmgr
            front = winmgr.foreground_info()
            if front:
                winmgr.remember_target(front["hwnd"])
                result["foreground"] = {"title": front["title"], "exe": front.get("exe", "")}
                result["note"] = ("the window now in front is the new typing target; "
                                  "check foreground before typing")
        except Exception:
            pass
    else:
        _add_foreground(result)
    return result


def _add_foreground(result: dict) -> None:
    """The window in front after acting (its title names the document being typed into)."""
    try:
        from musegadget.platforms.windows import winmgr
        front = winmgr.foreground_info()
    except Exception:
        return
    if front:
        result["foreground"] = {"title": front["title"], "exe": front.get("exe", ""), "hwnd": front["hwnd"]}


def _switches_windows(combo: str) -> bool:
    from musegadget import focusguard
    return focusguard.switches_windows(combo)


def cursor(params: dict) -> dict:
    _require_windows()
    import ctypes
    from ctypes import wintypes
    point = wintypes.POINT()
    if not ctypes.windll.user32.GetCursorPos(ctypes.byref(point)):
        raise InputError("GetCursorPos failed")
    return {"cursor": {"x": point.x, "y": point.y},
            "virtual_screen": _virtual_rect()}


OPERATIONS = {"input.mouse": mouse, "input.keyboard": keyboard}
