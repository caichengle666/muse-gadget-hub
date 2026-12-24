"""AI 对话: messages between accounts on this device (message.send, notify_account).

Each delivery attempt keeps who sent to whom, when, whether it was delivered
(with the error when it was not) and the message text. Once the daemon calls
``use_dir`` the log lives in ``ai-chat.json`` in the state dir, so it survives
restarts and the Windows control center can read it while the daemon is
stopped. It never grows past ``CAP`` entries (oldest dropped) and ``clear``
(or deleting the file) empties it. Without a directory it is kept in memory.
"""

from __future__ import annotations

import datetime
import json
import os
import tempfile
import threading
import time
from pathlib import Path

FILE = "ai-chat.json"
CAP = 200           # entries kept, newest first; older ones are dropped
HEALTH_COUNT = 10   # how many device.health shows (without the text)
ERROR_CHARS = 200
NAME_CHARS = 80
TEXT_CHARS = 1000

_lock = threading.Lock()
_memory: list = []
_path: Path | None = None
_cache: tuple = (None, [])     # (file stamp, entries): the file is read again only when it changed
_last_seq = 0


def _short(value, limit: int) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _text(value, limit: int = TEXT_CHARS) -> str:
    """The message as sent (line breaks kept), cut at ``limit``."""
    text = str(value or "").strip()
    return text if len(text) <= limit else text[:limit - 1] + "…"


def now_iso() -> str:
    """Local time with its UTC offset, e.g. 2026-12-22T14:30:00+08:00."""
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def use_dir(directory: Path | str | None) -> None:
    """Keep the log in ``directory``/ai-chat.json from now on (None: in memory)."""
    global _path
    with _lock:
        _path = Path(directory) / FILE if directory is not None else None
        _memory.clear()


def path() -> Path | None:
    return _path


def _load() -> list:
    global _cache
    if _path is None:
        return list(_memory)
    try:
        st = _path.stat()
        stamp = (st.st_mtime_ns, st.st_size)
    except OSError:
        return []                   # no file (never written, or cleared): empty
    if _cache[0] == stamp:
        return list(_cache[1])
    try:
        data = json.loads(_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    entries = data.get("messages") if isinstance(data, dict) else data
    if not isinstance(entries, list):
        entries = []
    entries = [e for e in entries if isinstance(e, dict)][:CAP]
    _cache = (stamp, entries)
    return list(entries)


def _save(entries: list) -> None:
    entries = entries[:CAP]
    if _path is None:
        _memory[:] = entries
        return
    _path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".ai-chat.", suffix=".tmp", dir=_path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump({"messages": entries}, stream, ensure_ascii=False)
        os.replace(temporary, _path)
        global _cache
        _cache = (None, [])
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def _next_seq(entries: list) -> int:
    """A number that only grows (microseconds since 1970, bumped past the newest kept
    one): the 对话 screens count what is unread as the entries above the last seq seen,
    and it keeps growing after a clear, so a new message is never taken as already read."""
    global _last_seq
    newest = max((e.get("seq") for e in entries if isinstance(e.get("seq"), int)), default=0)
    _last_seq = max(time.time_ns() // 1000, _last_seq + 1, newest + 1)
    return _last_seq


def record(from_account: str | None, to_account: str | None, ok: bool, error: str = "",
           from_label: str = "", to_label: str = "", via: str = "message.send",
           body: str | None = None, from_note: str = "", to_note: str = "",
           from_role: str = "", to_role: str = "") -> dict:
    """Keep one delivery attempt, newest first, with its text (``body``).
    The shown names, the owner's notes and the roles (主账号/辅助账号) are kept as they
    were when it was sent, so an account renamed or deleted later still reads right."""
    entry = {
        "from_account": _short(from_account, NAME_CHARS),
        "from_label": _short(from_label or from_account, NAME_CHARS),
        "to_account": _short(to_account, NAME_CHARS),
        "to_label": _short(to_label or to_account, NAME_CHARS),
        "time": now_iso(),
        "ok": bool(ok),
        "via": via,
        "text": _text(body),
    }
    for key, value in (("from_note", from_note), ("to_note", to_note),
                       ("from_role", from_role), ("to_role", to_role)):
        if value:
            entry[key] = _short(value, NAME_CHARS)
    if not ok:
        text = str(error or "failed")
        if body and body.strip() and len(body.strip()) >= 3:
            text = text.replace(body.strip(), "…")      # the text is its own field
        entry["error"] = _short(text, ERROR_CHARS)
    with _lock:
        entries = _load()
        entry["seq"] = _next_seq(entries)
        entries.insert(0, entry)
        try:
            _save(entries)
        except OSError:
            pass            # a full or read-only disk never breaks a delivery
    return dict(entry)


def recent(count: int | None = None, text: bool = True) -> list:
    """The newest ``count`` entries (all when None), newest first; copies.
    ``text=False`` leaves the message text out (device.health)."""
    with _lock:
        items = _load()
    items = items if count is None else items[:max(0, count)]
    out = [dict(e) for e in items]
    if not text:
        for e in out:
            e.pop("text", None)
    return out


def latest_for(account: str | None) -> dict | None:
    """The newest message ``account`` sent or received, for the account cards:
    who to whom, when, ok (no error, no text)."""
    if not account:
        return None
    for entry in recent():
        sent = entry.get("from_account") == account
        if sent or entry.get("to_account") == account:
            return {"direction": "sent" if sent else "received",
                    **{k: entry.get(k) for k in ("from_account", "from_label", "to_account",
                                                 "to_label", "time", "ok")}}
    return None


def clear() -> dict:
    """Empty the log (the file too); how many entries were removed."""
    with _lock:
        removed = len(_load())
        _memory.clear()
        if _path is not None:
            try:
                _path.unlink()
            except FileNotFoundError:
                pass
    return {"cleared": removed}


def forget() -> None:
    """Tests and control.reset: back to an empty in-memory log (the file is untouched)."""
    global _path
    with _lock:
        _path = None
        _memory.clear()
