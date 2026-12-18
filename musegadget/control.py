"""Who drives the mouse and keyboard when several Muse accounts share this PC.

An account that runs an action command (ACTIONS, or a trigger's steps) holds
control until HOLD_S seconds after its last one; meanwhile the other
accounts' actions are refused, naming the holder and the seconds left. The
primary account takes control at once. Reading commands are never held.
With one account nothing is checked.

The account a command runs for travels in a context variable that the
service sets per command, so code.run and routine.run calls inherit it.
"""

from __future__ import annotations

import contextlib
import contextvars
import logging
import math
import threading
import time

log = logging.getLogger(__name__)

HOLD_S = 60.0
ACTIONS = frozenset({
    "input.keyboard", "input.mouse", "input.sequence", "input.post",
    "ui.act", "ui.window", "routine.run",
    "browser.input", "browser.navigate", "browser.dialog",
})

_account: contextvars.ContextVar = contextvars.ContextVar("musegadget_account", default=None)
_lock = threading.Lock()
_connected: dict[str, bool] = {}
_primary: str | None = None
_holder: str | None = None
_until = 0.0
clock = time.monotonic


def register(name: str, primary: bool = False) -> None:
    global _primary
    with _lock:
        _connected.setdefault(name, False)
        if primary:
            _primary = name


def reset() -> None:
    global _primary, _holder, _until
    with _lock:
        _connected.clear()
        _primary = _holder = None
        _until = 0.0


def primary() -> str | None:
    return _primary


def set_primary(name: str) -> None:
    global _primary
    with _lock:
        if name in _connected and name != _primary:
            log.info("primary account is now %s", name)
            _primary = name


def set_connected(name: str, connected: bool) -> None:
    global _holder
    with _lock:
        _connected[name] = connected
        if not connected and _holder == name:
            _holder = None      # an account that went away holds nothing


def current() -> str | None:
    return _account.get()


@contextlib.contextmanager
def acting_as(name: str | None):
    token = _account.set(name)
    try:
        yield
    finally:
        _account.reset(token)


def claim(account: str | None) -> str:
    """Take or renew control for ``account``; the reason when another holds it."""
    global _holder, _until
    if account is None:
        return ""
    with _lock:
        if len(_connected) < 2:
            return ""
        now = clock()
        if (_holder not in (None, account) and now < _until and account != _primary):
            return (f"refused: account {_holder} has control of the mouse and keyboard "
                    f"for {math.ceil(_until - now)} more s")
        if _holder not in (None, account) and now < _until:
            log.info("account %s took control from %s", account, _holder)
        _holder, _until = account, now + HOLD_S
    return ""


def check(command: str) -> str:
    """Why ``command`` may not run now for the current account; empty when it may."""
    return claim(current()) if command in ACTIONS else ""


def connected() -> dict:
    """Every registered account and whether its link is up now."""
    with _lock:
        return dict(_connected)


def health() -> dict:
    """Accounts and who holds control, for device.health (only with several)."""
    with _lock:
        if len(_connected) < 2:
            return {}
        left = _until - clock()
        holder = _holder if _holder is not None and left > 0 else None
        return {
            "accounts": [{"name": n, "connected": c, "primary": n == _primary}
                         for n, c in _connected.items()],
            "control": {"holder": holder, "left_s": math.ceil(left)} if holder else None,
        }
