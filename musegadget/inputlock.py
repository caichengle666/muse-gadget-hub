"""One input at a time: the mouse and keyboard are shared by every command.

Up to four commands run at once per session, triggers fire their steps on
their own threads, and ``code.run`` calls commands from its worker; two of
them typing or clicking at once would interleave their keys and clicks.
Every command that sends real input (``input.*``, ``ui.act`` that types or
clicks, ``input.sequence``, ``routine.run``) and every trigger step run
holds this one lock, on Windows, the Linux desktop and Android alike. It is
re-entrant, so a command that runs another (``routine.run`` runs
``input.sequence``) does not wait for itself.

A run that sends input also says how long it may go on: ``stop_requested``
is what typing loops check between chunks, so a long ``type`` stops at its
deadline or when its trigger is stopped, not hours later.
"""

from __future__ import annotations

import contextlib
import functools
import threading
import time

WAIT_S = 5.0            # how long a command waits for the input to be free

_lock = threading.RLock()
_owner: dict = {}       # command, since (monotonic) while held; changed only by the holder
_depth = 0
_local = threading.local()


class InputBusy(Exception):
    """Another command is sending input and did not finish in time."""


def holder() -> dict | None:
    """{command, seconds} of the command holding the input, or None."""
    owner = dict(_owner)
    if not owner:
        return None
    return {"command": owner.get("command"),
            "seconds": round(time.monotonic() - owner.get("since", time.monotonic()), 1)}


def busy_message() -> str:
    owner = holder()
    if not owner:
        return "input busy"
    return f"input busy with {owner['command']} for {owner['seconds']:g} s"


@contextlib.contextmanager
def held(command: str, timeout: float | None = None):
    """Hold the input for ``command``; InputBusy when it stays taken past ``timeout``."""
    global _depth
    wait = WAIT_S if timeout is None else timeout
    if not _lock.acquire(timeout=max(0.0, wait)):
        raise InputBusy(busy_message() + "; try again when it is done")
    _depth += 1
    if _depth == 1:
        _owner.update(command=command, since=time.monotonic())
    try:
        yield
    finally:
        _depth -= 1
        if _depth == 0:
            _owner.clear()
        _lock.release()


def guarded(command: str):
    """Decorator: the handler holds the input while it runs."""
    def wrap(fn):
        @functools.wraps(fn)
        def inner(*args, **kwargs):
            with held(command):
                return fn(*args, **kwargs)
        inner.input_command = command
        return inner
    return wrap


# Commands that send real input. ui.act only for its actions that type or click.
UI_ACT_INPUT = ("click", "invoke", "type", "set_value", "hover", "long_click", "set_text")


def needs_lock(command: str, params: dict | None) -> bool:
    if command.startswith("input.") or command == "routine.run":
        return True
    if command == "ui.act":
        params = params or {}
        action = params.get("action")
        if action in (None, "") and params.get("find_text") not in (None, ""):
            action = "click"        # find_text with no action clicks (uia_actions, xatspi)
        return str(action or "").lower() in UI_ACT_INPUT
    return False


# --- stopping a long run ------------------------------------------------------

@contextlib.contextmanager
def stop_when(deadline: float | None = None, event: threading.Event | None = None):
    """While inside, ``stop_requested()`` on this thread says whether the run
    passed ``deadline`` (time.monotonic) or ``event`` is set. Nested runs keep
    the earliest deadline and any event."""
    before = getattr(_local, "stops", None)
    deadlines = [d for d in (deadline, before[0] if before else None) if d is not None]
    events = ([event] if event is not None else []) + (list(before[1]) if before else [])
    _local.stops = (min(deadlines) if deadlines else None, events)
    try:
        yield
    finally:
        _local.stops = before


def stop_requested() -> str | None:
    """Why the current run must stop now ("deadline", "stopped"), or None."""
    stops = getattr(_local, "stops", None)
    if not stops:
        return None
    deadline, events = stops
    if any(e.is_set() for e in events):
        return "stopped"
    if deadline is not None and time.monotonic() >= deadline:
        return "deadline"
    return None
