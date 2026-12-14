"""Messages from the PC to Muse, from any thread.

A trigger watching the screen runs in its own thread; when it fires with
``notify`` set, it tells Muse without Muse having to poll ``trigger.list``.
The service attaches its live session here; ``send`` posts on it as a chat
message from this device (``LinkSession.send_chat``) and never blocks the
caller. With no session (offline, reconnecting) the message is dropped and
the caller is told so.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading

log = logging.getLogger(__name__)

MAX_CHARS = 4000
SEND_TIMEOUT_S = 30

_lock = threading.Lock()
_target = None          # (loop, session)


def attach(loop: asyncio.AbstractEventLoop, session) -> None:
    global _target
    with _lock:
        _target = (loop, session)


def detach(session) -> None:
    global _target
    with _lock:
        if _target is not None and _target[1] is session:
            _target = None


def compose(text: str, detail: dict | None = None) -> str:
    """``text``, then ``detail`` as compact JSON, cut to MAX_CHARS."""
    message = text.strip()
    if detail:
        message += "\n" + json.dumps(detail, ensure_ascii=False, separators=(",", ":"))
    return message if len(message) <= MAX_CHARS else message[:MAX_CHARS - 1] + "…"


def send(message: str, on_error=None, chat: str | None = None) -> bool:
    """Queue ``message`` to Muse; False when no session is attached.

    ``chat`` is a Muse chat session id (a side chat); None is the main chat.

    ``on_error(text)`` is called (on the session's loop) if posting fails.
    """
    with _lock:
        target = _target
    if target is None:
        return False
    loop, session = target
    if getattr(session, "registered_at", True) is None:
        return False            # connected, not yet registered with Muse

    async def post():
        try:
            await asyncio.wait_for(session.send_chat(message, chat), SEND_TIMEOUT_S)
        except Exception as exc:
            log.warning("notify failed: %s", type(exc).__name__)
            if on_error is not None:
                on_error(f"notify failed: {type(exc).__name__}: {exc}")

    try:
        asyncio.run_coroutine_threadsafe(post(), loop)
    except RuntimeError:            # the loop has closed
        return False
    return True
