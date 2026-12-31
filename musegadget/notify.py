"""Messages from the PC to Muse, from any thread.

A trigger watching the screen runs in its own thread; when it fires with
``notify`` set, it tells Muse without Muse having to poll ``trigger.list``.
Each account's service attaches its live session here; ``send`` posts on the
named account's session (default: the account the current command runs for,
else the primary one) as a chat message from this device
(``LinkSession.send_chat``) and never blocks the caller. With no session
(offline, reconnecting) the message is dropped and the caller is told so.
"""

from __future__ import annotations

import asyncio
import collections
import json
import logging
import os
import threading
import time

from musegadget import control, msglog

log = logging.getLogger(__name__)

MAX_CHARS = 4000
SEND_TIMEOUT_S = 30

_lock = threading.Lock()
_targets: dict = {}     # account -> (loop, session)

# Messages from one account's trigger to another account on this device.
CROSS_GAP_S = 30        # default least time between one trigger's messages to another account
MIN_GAP_S = 5
HOURLY_CAP = 60         # per (from, to) pair, over every trigger
_pair_sent: dict = {}   # (from, to) -> deque of send times
clock = time.monotonic


class AccountError(ValueError):
    """notify_account names no account this device can send to."""


def _choices(connected: dict) -> str:
    return ", ".join(f"{n} ({control.label(n)}{'' if up else ', offline'})"
                     for n, up in connected.items())


def blocked() -> set:
    """Accounts that take no messages from other accounts
    (MUSEGADGET_NOTIFY_BLOCK: comma list of account names, or *)."""
    raw = os.environ.get("MUSEGADGET_NOTIFY_BLOCK", "")
    return {n.strip() for n in raw.split(",") if n.strip()}


def resolve_account(name, source: str | None, online: bool = True) -> str:
    """The account id ``name`` means (its id or the name it is shown as).

    Raises AccountError naming the choices when there is no such account, it
    refuses messages from other accounts, or (``online``) it is not connected.
    """
    if not isinstance(name, str) or not name.strip():
        raise AccountError("notify_account must be an account name")
    connected = control.connected()
    if len(connected) < 2:
        raise AccountError("notify_account needs another account paired on this device; "
                           "there is only one")
    found = find_account(name)
    if found != source:
        stop = blocked()
        if "*" in stop or found in stop:
            raise AccountError(f"account {found} ({control.label(found)}) takes no messages "
                               "from other accounts (MUSEGADGET_NOTIFY_BLOCK)")
        if online and not connected.get(found):
            raise AccountError(f"account {found} ({control.label(found)}) is not connected "
                               f"now. Accounts: {_choices(connected)}")
    return found


def find_account(name) -> str:
    """The registered account ``name`` means (id, shown name or Muse name),
    online or not; AccountError naming the choices when there is none."""
    if not isinstance(name, str) or not name.strip():
        raise AccountError("notify_account must be an account name")
    name = name.strip()
    connected = control.connected()
    if name in connected:
        found = name
    else:
        hits = [n for n in connected if control.label(n) == name]
        if not hits:        # the Muse's own name, before numbering (小马哥 for 小马哥1, 小马哥2)
            muse = {a["name"]: a.get("muse_name", "") for a in control.status()["accounts"]}
            hits = [n for n in connected if muse.get(n) == name]
        if len(hits) > 1:
            raise AccountError(f"{name!r} is shown for several accounts; use the id. "
                               f"Accounts: {_choices(connected)}")
        if not hits:
            raise AccountError(f"no account {name!r} on this device. "
                               f"Accounts: {_choices(connected)}")
        found = hits[0]
    return found


def inbox(account: str | None) -> str | None:
    """Account ``account``'s configured default chat (message.inbox); None = main chat."""
    if not account:
        return None
    from musegadget import config
    try:
        return config.inbox_chat(account)
    except Exception:       # a bad name or unreadable file: the main chat
        log.debug("inbox of %s unreadable", account, exc_info=True)
        return None


_last_message: dict = {}    # (from, to) -> when message.send last sent


def message_room(source: str | None, target: str) -> str:
    """Why message.send may not send now (MIN_GAP_S apart, the hourly cap); empty when it may."""
    now = clock()
    with _lock:
        last = _last_message.get((source, target))
        if last is not None and now - last < MIN_GAP_S:
            return (f"too soon: one message to account {target} every {MIN_GAP_S} s; "
                    f"try again in {MIN_GAP_S - (now - last):.0f} s")
    if not pair_room(source, target):
        return f"hourly cap to account {target} reached ({hourly_cap()} an hour)"
    with _lock:
        _last_message[(source, target)] = now
    return ""


def hourly_cap() -> int:
    """MUSEGADGET_NOTIFY_HOURLY when it is a whole number of at least 1, else HOURLY_CAP."""
    try:
        cap = int(os.environ.get("MUSEGADGET_NOTIFY_HOURLY") or HOURLY_CAP)
    except ValueError:
        return HOURLY_CAP
    return cap if cap >= 1 else HOURLY_CAP


def unsent(source: str | None, target: str) -> None:
    """message.send could not deliver: give back its place in the limits."""
    with _lock:
        _last_message.pop((source, target), None)
        sent = _pair_sent.get((source, target))
        if sent:
            sent.pop()


def pair_room(source: str | None, target: str) -> bool:
    """Count one message from ``source`` to ``target``; False past HOURLY_CAP an hour."""
    return pair_slot(source, target) is not None


def pair_slot(source: str | None, target: str) -> float | None:
    """Like pair_room, but the slot taken (its time, for refund_pair); None past the cap."""
    now = clock()
    cap = hourly_cap()
    with _lock:
        sent = _pair_sent.setdefault((source, target), collections.deque())
        while sent and now - sent[0] >= 3600:
            sent.popleft()
        if len(sent) >= cap:
            return None
        sent.append(now)
        return now


def refund_pair(source: str | None, target: str, slot: float | None = None) -> None:
    """A message counted by pair_slot was not delivered: give back that one slot
    in the hourly cap (and nothing else, unlike unsent)."""
    with _lock:
        sent = _pair_sent.get((source, target))
        if not sent:
            return
        if slot is None:
            sent.pop()
            return
        for index in range(len(sent) - 1, -1, -1):
            if sent[index] == slot:
                del sent[index]
                return


def log_message(source: str | None, target: str | None, ok: bool, error: str = "",
                via: str = "message.send", body: str | None = None) -> None:
    """Note one cross-account delivery with its text in the AI 对话 log (msglog)
    and show it on the account cards at once."""
    try:
        sender, receiver = control.describe(source), control.describe(target)
        msglog.record(source, target, ok, error, from_label=sender["label"],
                      to_label=receiver["label"] if target else "", via=via, body=body,
                      from_note=sender["note"], to_note=receiver["note"],
                      from_role=sender["role"], to_role=receiver["role"])
        control.publish()
    except Exception:       # bookkeeping never breaks a delivery
        log.debug("could not note a message", exc_info=True)


def attach(loop: asyncio.AbstractEventLoop, session, account: str | None = None) -> None:
    with _lock:
        _targets[account] = (loop, session)


def detach(session) -> None:
    with _lock:
        for account, target in list(_targets.items()):
            if target[1] is session:
                del _targets[account]


def _target_for(account: str | None):
    with _lock:
        if account is not None:
            return _targets.get(account)
        return _targets.get(control.primary()) or next(iter(_targets.values()), None)


def compose(text: str, detail: dict | None = None) -> str:
    """``text``, then ``detail`` as compact JSON, cut to MAX_CHARS."""
    message = text.strip()
    if detail:
        message += "\n" + json.dumps(detail, ensure_ascii=False, separators=(",", ":"))
    return message if len(message) <= MAX_CHARS else message[:MAX_CHARS - 1] + "…"


def send(message: str, on_error=None, chat: str | None = None,
         account: str | None = None, on_ok=None) -> bool:
    """Queue ``message`` to Muse; False when no session is attached.

    ``chat`` is a Muse chat session id (a side chat); None is the main chat.
    ``account`` names whose Muse gets it (see the module docstring).

    ``on_error(text)`` is called (on the session's loop) if posting fails,
    ``on_ok()`` when Muse took it.
    """
    target = _target_for(account if account is not None else control.current())
    if target is None:
        return False
    loop, session = target
    if getattr(session, "registered_at", True) is None:
        return False            # connected, not yet registered with Muse

    try:
        asyncio.run_coroutine_threadsafe(_post(session, message, chat, on_error, on_ok), loop)
    except RuntimeError:            # the loop has closed
        return False
    return True


async def _post(session, message: str, chat: str | None, on_error=None, on_ok=None) -> str:
    """Post on ``session``; the error text, empty when Muse took it."""
    try:
        reply = await asyncio.wait_for(session.send_chat(message, chat), SEND_TIMEOUT_S)
    except Exception as exc:
        error = f"notify failed: {type(exc).__name__}: {exc}"
    else:
        if not isinstance(reply, dict) or reply.get("ok", True):
            if on_ok is not None:
                try:
                    on_ok()
                except Exception:
                    log.debug("on_ok failed", exc_info=True)
            return ""
        error = f"notify failed: Muse answered HTTP {reply.get('status')}"
    log.warning("%s", error)
    if on_error is not None:
        on_error(error)
    return error


def send_wait(message: str, chat: str | None, account: str) -> str:
    """Post now and wait for Muse's answer (from a worker thread, not a session's
    loop); the error text, empty when it was delivered."""
    target = _target_for(account)
    if target is None:
        return "not connected"
    loop, session = target
    if getattr(session, "registered_at", True) is None:
        return "connected, not yet registered with Muse"
    try:
        future = asyncio.run_coroutine_threadsafe(_post(session, message, chat), loop)
    except RuntimeError:
        return "not connected"
    try:
        return future.result(SEND_TIMEOUT_S + 5)
    except Exception as exc:                # timed out or cancelled
        future.cancel()
        return f"notify failed: {type(exc).__name__}"


UPLOAD_WAIT_S = 200


def upload_wait(path: str, data: bytes, filename: str, mime_type: str,
                account: str | None) -> str:
    """Upload a file to the Muse's files from a worker thread; the error text, empty when
    it is there."""
    target = _target_for(account if account is not None else control.current())
    if target is None:
        return "not uploaded: not connected"
    loop, session = target
    if getattr(session, "registered_at", True) is None:
        return "not uploaded: connected, not yet registered with Muse"
    if not hasattr(session, "upload_file"):
        return "not uploaded: this connection cannot upload files"
    try:
        future = asyncio.run_coroutine_threadsafe(
            session.upload_file(path, data, filename, mime_type), loop)
    except RuntimeError:
        return "not uploaded: not connected"
    try:
        reply = future.result(UPLOAD_WAIT_S)
    except Exception as exc:
        future.cancel()
        return f"not uploaded: {type(exc).__name__}: {exc}"[:300]
    if isinstance(reply, dict) and not reply.get("ok", True):
        return f"not uploaded: Muse answered HTTP {reply.get('status')}"
    return ""
