"""Kept triggers: ``trigger.start keep=true`` survives restarts.

A kept trigger has no time limit. Its parameters are saved in the state
dir and it starts again with the daemon (and so after a reboot, once the
daemon autostarts) until ``trigger.stop`` or ``max_fires`` ends it. When it
cannot start (its window is not open yet, the screen is locked) or fails
while running, it is tried again after ``RETRY_S``, doubling up to
``RETRY_MAX_S``; meanwhile ``trigger.list`` shows it under ``waiting``.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path

from musegadget import config, control

log = logging.getLogger(__name__)

FILE = "triggers.json"
PICTURES_DIR = "kept-templates"
RETRY_S = 30.0
RETRY_MAX_S = 600.0
ENDS = ("trigger.stop", "max_fires", "account_gone")     # reasons that end a kept trigger for good

_lock = threading.RLock()
_waiting: dict[str, dict] = {}           # id -> {"entry", "error", "due", "timer"}
_failures: dict[str, int] = {}
_reserved: set[str] = set()              # ids handed out by reserve_id, not yet saved
_closed = False
clock = time.monotonic


def _path() -> Path:
    return config.state_dir() / FILE


def load() -> list[dict]:
    try:
        data = json.loads(_path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as exc:
        log.warning("kept triggers: cannot read %s: %s", FILE, exc)
        return []
    entries = data.get("triggers") if isinstance(data, dict) else None
    return [e for e in entries or [] if isinstance(e, dict) and e.get("id") and
            isinstance(e.get("params"), dict)]


def _save(entries: list[dict]) -> None:
    config.save_json(FILE, {"triggers": entries})


def picture_path(trigger_id: str) -> Path:
    return config.state_dir() / PICTURES_DIR / f"{trigger_id}.png"


def next_id() -> str:
    with _lock:
        used = {e["id"] for e in load()} | set(_waiting) | _reserved
        n = 1
        while f"k{n}" in used:
            n += 1
        return f"k{n}"


def reserve_id() -> str:
    """A free id, held until remember() saves it or release() gives it back, so
    two keep=true starts at once never get the same one."""
    with _lock:
        trigger_id = next_id()
        _reserved.add(trigger_id)
        return trigger_id


def release(trigger_id: str) -> None:
    """The start that reserved ``trigger_id`` failed before it was saved."""
    with _lock:
        _reserved.discard(trigger_id)


def remember(trigger_id: str, params: dict, account: str | None) -> None:
    entry = {"id": trigger_id, "account": account, "params": params}
    with _lock:
        entries = [e for e in load() if e["id"] != trigger_id] + [entry]
        _save(entries)
        _reserved.discard(trigger_id)


def owner(trigger_id: str, default=None):
    """The account that started kept trigger ``trigger_id`` (waiting or saved);
    ``default`` when it is neither."""
    with _lock:
        held = _waiting.get(trigger_id)
        if held is not None:
            return held["entry"].get("account")
        for entry in load():
            if entry["id"] == trigger_id:
                return entry.get("account")
    return default


def _all(_owner) -> bool:
    return True


def is_saved(trigger_id: str) -> bool:
    with _lock:
        return any(e["id"] == trigger_id for e in load())


def forget(trigger_id: str) -> None:
    with _lock:
        _reserved.discard(trigger_id)
        held = _waiting.pop(trigger_id, None)
        if held:
            held["timer"].cancel()      # no retry of a trigger that is gone
        entries = load()
        if any(e["id"] == trigger_id for e in entries):
            _save([e for e in entries if e["id"] != trigger_id])
        _failures.pop(trigger_id, None)
        picture = picture_path(trigger_id)
        if picture.exists():
            try:
                picture.unlink()
            except OSError:
                log.warning("kept trigger %s: could not delete its template", trigger_id)


def ended(trigger) -> None:
    """A kept trigger stopped running: forget it, or try it again later."""
    if trigger.reason in ENDS:
        forget(trigger.id)
        return
    if trigger.reason == "shutdown":
        return
    entry = next((e for e in load() if e["id"] == trigger.id), None)
    if entry is None:
        return
    with _lock:
        fails = 1 if trigger.fires else _failures.get(trigger.id, 0) + 1
        _failures[trigger.id] = fails
    _schedule(entry, trigger.error or trigger.reason, fails)


def _delay(fails: int) -> float:
    return min(RETRY_S * 2 ** max(fails - 1, 0), RETRY_MAX_S)


def _schedule(entry: dict, error: str | None, fails: int) -> None:
    with _lock:
        if _closed:
            return
        if not any(e["id"] == entry["id"] for e in load()):
            return                       # stopped (forgotten) meanwhile: no retry
        old = _waiting.pop(entry["id"], None)
        if old:
            old["timer"].cancel()
        delay = _delay(fails)
        timer = threading.Timer(delay, _attempt, (entry,))
        timer.daemon = True
        _waiting[entry["id"]] = {"entry": entry, "error": error, "due": clock() + delay,
                                 "timer": timer}
        timer.start()
    log.info("kept trigger %s: trying again in %.0f s (%s)", entry["id"], delay, error)


def _attempt(entry: dict) -> None:
    from musegadget import triggers
    with _lock:
        if _closed:
            return
        _waiting.pop(entry["id"], None)
        if not any(e["id"] == entry["id"] for e in load()):
            return                       # stopped while it waited
        fails = _failures.get(entry["id"], 0)
    try:
        with control.acting_as(entry.get("account")):
            triggers.start_kept(entry, quiet=fails > 0)
        if closed():
            # stop_all came while it was starting and may have missed it (its
            # list is taken after close()): stop it here; it stays saved.
            triggers.stop({"id": entry["id"]}, reason="shutdown")
            return
        if not is_saved(entry["id"]):
            # trigger.stop came while it was starting: it must not run on.
            try:
                triggers.stop({"id": entry["id"]})
            except triggers.TriggerError:
                pass
            return
    except triggers.AccountGone as exc:
        _gone_for_good(entry, str(exc), getattr(exc, "creator", False))
    except Exception as exc:
        with _lock:
            fails = _failures[entry["id"]] = fails + 1
        error = str(exc) if isinstance(exc, triggers.TriggerError) else \
            f"{type(exc).__name__}: {exc}"
        _schedule(entry, error, fails)


_ended: list = []           # kept triggers ended at restore, shown by trigger.list
MAX_ENDED = 10


def _gone_for_good(entry: dict, error: str, creator: bool = False) -> None:
    """The trigger cannot run again (its notify_account, or with ``creator`` the
    account that made it, was deleted): forget it, show it in trigger.list and
    tell the account that made it, when that one is still here."""
    from musegadget import notify
    forget(entry["id"])
    params = entry.get("params", {})
    because = "account deleted" if creator else "notify_account deleted"
    status = {"id": entry["id"], "when": params.get("when"), "state": "failed", "kept": True,
              "ended_because": because, "last_error": error}
    with _lock:
        _ended[:] = (_ended + [(entry.get("account"), status)])[-MAX_ENDED:]
    log.warning("kept trigger %s ended: %s", entry["id"], error)
    if params.get("notify") and not creator:    # nobody is left to tell when the creator is gone
        message = notify.compose(params["notify"], {
            "trigger": entry["id"], "when": params.get("when"), "state": "failed",
            "ended_because": because, "error": error})
        _tell(status, message, entry.get("account"), TELL_TRIES)


TELL_TRIES = 20             # at daemon start the account may not be connected yet:
TELL_EVERY_S = 30           # try every 30 s for 10 minutes


def _tell(status: dict, message: str, account: str | None, left: int) -> None:
    from musegadget import notify
    status["told"] = notify.send(message, account=account)
    if status["told"] or left <= 1:
        return
    with _lock:
        if _closed:
            return
    timer = threading.Timer(TELL_EVERY_S, _tell, (status, message, account, left - 1))
    timer.daemon = True
    timer.start()


def ended_at_restore(visible=_all) -> list[dict]:
    """Kept triggers that ended at restore, of the accounts ``visible(account)`` allows."""
    with _lock:
        return [dict(s) for account, s in _ended if visible(account)]


def restore() -> int:
    """Start every saved trigger; returns how many there were."""
    global _closed
    _closed = False
    entries = load()
    for entry in entries:
        _attempt(entry)
    if entries:
        log.info("kept triggers: %d restored", len(entries))
    return len(entries)


def waiting(visible=_all) -> list[dict]:
    with _lock:
        now = clock()
        return [{"id": tid, "when": w["entry"]["params"].get("when"), "state": "waiting",
                 "kept": True, "last_error": w["error"],
                 "retry_in_s": max(0, round(w["due"] - now))}
                for tid, w in _waiting.items() if visible(w["entry"].get("account"))]


def drop(trigger_id: str) -> dict | None:
    """trigger.stop on a waiting kept trigger: forget it; its last status, or None."""
    with _lock:
        held = _waiting.pop(trigger_id, None)
        if held is None:
            return None
        held["timer"].cancel()
    forget(trigger_id)
    return {"id": trigger_id, "when": held["entry"]["params"].get("when"),
            "state": "stopped", "kept": True, "ended_because": "trigger.stop"}


def waiting_ids(visible=_all) -> list[str]:
    with _lock:
        return [tid for tid, w in _waiting.items() if visible(w["entry"].get("account"))]


def closed() -> bool:
    """Daemon shutting down: no kept trigger may start now."""
    with _lock:
        return _closed


def close() -> None:
    """Daemon shutdown: no more retries (the saved list stays for next start)."""
    global _closed
    with _lock:
        _closed = True
        for held in _waiting.values():
            held["timer"].cancel()
        _waiting.clear()
