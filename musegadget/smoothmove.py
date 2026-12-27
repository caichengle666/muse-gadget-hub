"""Smooth mouse moves: glide the cursor to a click target instead of jumping there.

Off by default; ``"mouse.smooth": true`` in options.json (the GUI's 平滑移动鼠标
switch) turns it on. The cursor then moves from where it is to the target in
small eased steps over about ``DURATION_S``, so a person watching can follow
where Muse is about to click. Nothing extra is confirmed or waited for.

Every step is Muse's own input: it runs inside ``humaninput.injecting()``, so
the human-input watch never mistakes the glide for a person. Pure Python: the
platform passes how to read and set the cursor.
"""

from __future__ import annotations

import math
import time

from musegadget import humaninput, options, outcome

OPTION = "mouse.smooth"
DURATION_S = 0.2
MAX_STEPS = 16
MIN_DISTANCE_PX = 4         # closer than this: no glide, the click's own move is enough
PX_PER_STEP = 6             # short distances take fewer steps


def enabled() -> bool:
    try:
        return options.flag(OPTION)
    except Exception:
        return False


def steps_for(start, end) -> int:
    distance = math.hypot(end[0] - start[0], end[1] - start[1])
    if distance < MIN_DISTANCE_PX:
        return 0
    return max(2, min(MAX_STEPS, int(distance // PX_PER_STEP)))


def path(start, end, steps: int) -> list[tuple[int, int]]:
    """``steps`` points after ``start`` to ``end`` (the last is exactly ``end``), eased
    in and out so the cursor starts and stops gently."""
    points = []
    for i in range(1, steps + 1):
        t = i / steps
        eased = t * t * (3 - 2 * t)         # smoothstep
        points.append((round(start[0] + (end[0] - start[0]) * eased),
                       round(start[1] + (end[1] - start[1]) * eased)))
    if points:
        points[-1] = (int(end[0]), int(end[1]))
    return points


def glide(x, y, get_pos, set_pos, sleep=None, on=None) -> int:
    """With smooth moves on, walk the cursor to (x, y); the number of steps taken
    (0 when off, already there, or the cursor cannot be read)."""
    if not (enabled() if on is None else on):
        return 0
    sleep = sleep or time.sleep
    try:
        start = tuple(int(v) for v in get_pos())
    except Exception:
        return 0
    target = (int(x), int(y))
    steps = steps_for(start, target)
    if not steps:
        return 0
    outcome.sending()                       # the cursor moving is input going out
    interval = DURATION_S / steps
    for point in path(start, target, steps):
        with humaninput.injecting():        # never counted as a person's move
            set_pos(*point)
        sleep(interval)
    return steps
