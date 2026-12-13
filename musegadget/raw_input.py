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

from musegadget import uia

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
    nx = round((x - int(rect["left"])) * 65535 / (width - 1))
    ny = round((y - int(rect["top"])) * 65535 / (height - 1))
    return max(0, min(65535, nx)), max(0, min(65535, ny))


def mouse_events(action: str, x=None, y=None, rect: dict | None = None,
                 button: str = "left", clicks: int = 1,
                 dx: int = 0, dy: int = 0,
                 end_x=None, end_y=None) -> list:
    """Build the SendInput event list for one mouse action (pure).

    Events are (kind, fields) tuples in uia._send_input's shape.
    ``x``/``y``/``end_x``/``end_y`` are screen pixels; ``rect`` is the
    virtual screen. Drag interpolates DRAG_STEPS moves.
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
        events.append(("mouse", {"dwFlags": up}))
        return events
    raise InputError("unknown mouse action: "
                     f"{action!r} (move/click/double/right/middle/"
                     "down/up/drag/scroll)")


# ---------------------------------------------------------------------------
# Windows layer
# ---------------------------------------------------------------------------

def _require_windows() -> None:
    if os.name != "nt":
        raise InputError("input.* commands need Windows; this daemon is "
                         "not running on Windows")


def _virtual_rect() -> dict:
    from musegadget.screen import _dpi_aware, _virtual_screen_rect
    _dpi_aware()
    return _virtual_screen_rect()


def _send(events: list) -> None:
    try:
        uia._send_input(events)
    except uia.UiaError as exc:
        raise InputError(str(exc))


def mouse(params: dict) -> dict:
    _require_windows()
    action = (params.get("action") or "click").lower()
    scale = params.get("scale")
    origin_x, origin_y = params.get("origin_x") or 0, params.get("origin_y") or 0
    x = y = end_x = end_y = None
    if params.get("x") is not None or action != "scroll":
        x, y = to_screen_point(params.get("x"), params.get("y"),
                               scale, origin_x, origin_y)
    if action == "drag":
        if params.get("end_x") is not None:
            end_x, end_y = to_screen_point(params.get("end_x"),
                                           params.get("end_y"),
                                           scale, origin_x, origin_y)
        elif params.get("dx") is not None or params.get("dy") is not None:
            # dx/dy are screen-pixel offsets for drag.
            end_x = x + int(params.get("dx") or 0)
            end_y = y + int(params.get("dy") or 0)
    events = mouse_events(
        action, x, y, _virtual_rect(),
        button=(params.get("button") or "left").lower(),
        clicks=params.get("clicks") or 1,
        dx=params.get("dx") or 0, dy=params.get("dy") or 0,
        end_x=end_x, end_y=end_y)
    if action == "drag":
        # One call can outrun the target app; pace the moves.
        _send(events[:2])
        for event in events[2:-1]:
            _send([event])
            time.sleep(0.015)
        _send(events[-1:])
    else:
        _send(events)
    result = {"action": action, "x": x, "y": y}
    if end_x is not None:
        result["end_x"], result["end_y"] = end_x, end_y
    result["cursor"] = cursor({})["cursor"]
    return result


def keyboard(params: dict) -> dict:
    _require_windows()
    text = params.get("text")
    if not isinstance(text, str) or text == "":
        raise InputError("text is required")
    if len(text) > uia.MAX_TEXT_CHARS:
        raise InputError(f"text too long (max {uia.MAX_TEXT_CHARS} chars)")
    try:
        uia._type_text(text)
    except uia.UiaError as exc:
        raise InputError(str(exc))
    return {"typed": len(text)}


def key(params: dict) -> dict:
    _require_windows()
    combo = params.get("keys") or params.get("key")
    try:
        vks = uia.parse_key_combo(combo)
        uia._press_keys(vks)
    except uia.UiaError as exc:
        raise InputError(str(exc))
    return {"pressed": combo}


def cursor(params: dict) -> dict:
    _require_windows()
    import ctypes
    from ctypes import wintypes
    point = wintypes.POINT()
    if not ctypes.windll.user32.GetCursorPos(ctypes.byref(point)):
        raise InputError("GetCursorPos failed")
    return {"cursor": {"x": point.x, "y": point.y},
            "virtual_screen": _virtual_rect()}


OPERATIONS = {
    "input.mouse": mouse,
    "input.keyboard": keyboard,
    "input.key": key,
    "input.cursor": cursor,
}
