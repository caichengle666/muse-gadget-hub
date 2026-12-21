"""Recent messages between accounts on this device (message.send, notify_account).

An in-process ring buffer only: who sent to whom, when, and whether it was
delivered (with the error when it was not). Never the message text, never
written to a file or a log by this module, and empty again in a new process
(the daemon restarting) or after ``clear``.
"""

from __future__ import annotations

import datetime
import threading
from collections import deque

CAP = 50            # entries kept, newest first
HEALTH_COUNT = 10   # how many device.health shows
ERROR_CHARS = 200
NAME_CHARS = 80

_lock = threading.Lock()
_entries: deque = deque(maxlen=CAP)


def _short(value, limit: int) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def now_iso() -> str:
    """Local time with its UTC offset, e.g. 2026-12-21T17:30:05+08:00."""
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def record(from_account: str | None, to_account: str | None, ok: bool, error: str = "",
           from_label: str = "", to_label: str = "", via: str = "message.send",
           body: str | None = None) -> dict:
    """Keep one delivery attempt; ``body`` (the message text) is only used to
    blank it out of ``error`` and is never kept."""
    entry = {
        "from_account": _short(from_account, NAME_CHARS),
        "from_label": _short(from_label or from_account, NAME_CHARS),
        "to_account": _short(to_account, NAME_CHARS),
        "to_label": _short(to_label or to_account, NAME_CHARS),
        "time": now_iso(),
        "ok": bool(ok),
        "via": via,
    }
    if not ok:
        text = str(error or "failed")
        if body and body.strip() and len(body.strip()) >= 3:
            text = text.replace(body.strip(), "…")
        entry["error"] = _short(text, ERROR_CHARS)
    with _lock:
        _entries.appendleft(entry)
    return dict(entry)


def recent(count: int | None = None) -> list:
    """The newest ``count`` entries (all when None), newest first; copies."""
    with _lock:
        items = list(_entries) if count is None else list(_entries)[:max(0, count)]
    return [dict(e) for e in items]


def latest_for(account: str | None) -> dict | None:
    """The newest message ``account`` sent or received, for the account cards:
    who to whom, when, ok (no error text, no body)."""
    if not account:
        return None
    with _lock:
        for entry in _entries:
            sent = entry["from_account"] == account
            if sent or entry["to_account"] == account:
                return {"direction": "sent" if sent else "received",
                        **{k: entry[k] for k in ("from_account", "from_label", "to_account",
                                                 "to_label", "time", "ok")}}
    return None


def clear() -> None:
    with _lock:
        _entries.clear()
