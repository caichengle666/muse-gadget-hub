"""Is the device idle? Commands in flight and the last time one ran.

The executor wraps every command it runs (``command``); the auto-update loop
asks ``busy`` / ``idle`` before it installs, so an update never cuts off a
command or a burst of commands. Probes add what outlives a command: the
input lock held (input.sequence, routine.run, a trigger step typing) and a
timed-out code.run whose worker is still inside a call.

Commands that only read the device's own status (device.health,
device.guide, device.auto_update) are counted while in flight but do not
reset the quiet period, so a monitor polling health never holds updates back.
"""

from __future__ import annotations

import contextlib
import threading
import time

QUIET_S = 300.0         # no command for this long counts as idle
PASSIVE = frozenset({"device.health", "device.diagnose", "device.guide", "device.auto_update"})

_lock = threading.Lock()
_in_flight: dict[int, tuple[str, float]] = {}    # token -> (command, started)
_next = 0
_last: float | None = None          # monotonic end of the last non-passive command
_probes: dict = {}                  # name -> () -> truthy while busy


def _clock() -> float:
    return time.monotonic()


@contextlib.contextmanager
def command(name: str, clock=None):
    """Count ``name`` as running for the duration of the block."""
    global _next, _last
    now = clock or _clock
    with _lock:
        _next += 1
        token = _next
        _in_flight[token] = (name, now())
    try:
        yield
    finally:
        with _lock:
            _in_flight.pop(token, None)
            if name not in PASSIVE:
                _last = now()


def set_probe(name: str, probe) -> None:
    """``probe()`` truthy means busy (None removes it)."""
    with _lock:
        if probe is None:
            _probes.pop(name, None)
        else:
            _probes[name] = probe


def in_flight() -> list[str]:
    with _lock:
        return [name for name, _ in _in_flight.values()]


def last_activity() -> float | None:
    return _last


def busy(quiet_s: float = QUIET_S, clock=None) -> str:
    """Why the device is not idle; empty when it is."""
    now = (clock or _clock)()
    running = in_flight()
    if running:
        return "running " + ", ".join(sorted(set(running)))
    last = _last
    if last is not None and now - last < quiet_s:
        return f"a command ran {now - last:.0f} s ago"
    for name, probe in list(_probes.items()):
        try:
            if probe():
                return f"{name} active"
        except Exception:
            continue
    return ""


def idle(quiet_s: float = QUIET_S, clock=None) -> bool:
    return not busy(quiet_s, clock)


def _input_held():
    from musegadget import inputlock
    return inputlock.holder()


set_probe("input", _input_held)


def reset() -> None:
    """Tests: forget everything (the input probe stays)."""
    global _last
    with _lock:
        _in_flight.clear()
        _last = None
        for name in [n for n in _probes if n != "input"]:
            _probes.pop(name)
