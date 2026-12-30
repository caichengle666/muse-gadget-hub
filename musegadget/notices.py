"""Operation feedback for Muse (操作反馈), such as ``human_input_started``.

By default it is not posted to the owner's chat (where it shows as a message
from the device): it waits for the account it is for and rides on that
account's next command reply as ``notices``, which only Muse reads. When Muse names
the chat a command came from (``session_id`` in the link.invoke frame, or
``_chat`` in its params, the id message.send chat= takes; control.invoke_session), feedback about that action
goes back to that chat only: its next reply, or that chat when chat is on. With chat
on, feedback is posted only when the chat is named ("main" for the main chat); an
action from an unnamed chat keeps it in replies, never in the main chat by guess. With chat
on (``device.feedback chat=true``, kept in ``feedback.json``) it goes to the
chat as before through ``notify``. Messages the owner asked for (a trigger's
``notify``, ``message.send``, the update report) are not operation feedback.
"""

from __future__ import annotations

import logging
import threading
import time

log = logging.getLogger(__name__)

FILE = "feedback.json"
KEEP = 10               # notices waiting per account
MAX_AGE_S = 300.0       # older ones are dropped
RECENT = 5              # shown in device.health

clock = time.time
_lock = threading.Lock()
_queues: dict = {}      # (account or "", chat session or "") -> list of notices, oldest first
_recent: list = []
_chat: bool | None = None   # cached setting


def chat() -> bool:
    """Feedback goes to the chat (default False). options.json ``feedback.chat`` is the
    one setting every switch reads and writes (the Windows control center, the console
    menus, device.feedback); reread when the file changes. An older feedback.json
    (device.feedback before 0.2.17) is moved into it once, so a switch never shows off
    while feedback still goes to the chat."""
    global _chat
    try:
        from musegadget import options
        if "feedback.chat" not in options._load():
            _migrate(options)
        return options.flag("feedback.chat")
    except Exception:
        log.debug("options unreadable", exc_info=True)
    if _chat is None:
        try:
            from musegadget import config
            _chat = bool((config.load_json(FILE) or {}).get("chat", False))
        except Exception:
            log.debug("feedback setting unreadable", exc_info=True)
            _chat = False
    return _chat


def _migrate(options) -> None:
    """feedback.json's chat into options.json (once; feedback.json is then removed)."""
    from musegadget import config
    try:
        old = config.load_json(FILE)
    except Exception:
        old = None
    if not isinstance(old, dict) or "chat" not in old:
        return
    options.set("feedback.chat", bool(old.get("chat")))
    try:
        (config.state_dir() / FILE).unlink()
    except OSError:
        pass
    log.info("operation feedback setting moved to options.json (chat=%s)", bool(old.get("chat")))


def set_chat(on: bool) -> str | None:
    """Saved in options.json, what every switch shows (and chat() reads). None when
    saved; else why not (the switch keeps its old state)."""
    global _chat
    try:
        from musegadget import options
        options.set("feedback.chat", bool(on))
    except Exception as exc:
        log.warning("feedback setting not saved", exc_info=True)
        return str(exc) or type(exc).__name__
    _chat = bool(on)
    return None


MAIN_NAMES = frozenset({"main", "default", "primary"})


def chat_target(session: str) -> str | None:
    """The send_chat session for a named chat: None (the main chat) for "main"."""
    return None if session.strip().lower() in MAIN_NAMES else session


def _stamp(t: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(t))


def _fresh(q: list, now: float) -> list:
    return [n for n in q if now - n["_t"] < MAX_AGE_S]


def _key(account: str | None, session: str | None) -> tuple:
    return (account or "", session or "")


def post(detail: dict, account: str | None, session: str | None = None) -> None:
    """Keep one notice for ``account``'s next reply, from chat ``session`` when Muse
    named the chat that was acting (None: any reply to the account). The same event
    and source in a row is kept once, with count and last_at."""
    now = clock()
    key = _key(account, session)
    entry = {**detail, "at": _stamp(now), "_t": now}
    with _lock:
        shown = {k: v for k, v in entry.items() if k != "_t"} | {"account": account}
        if session:
            shown["session"] = session
        _recent.append(shown)
        del _recent[:-RECENT]
        q = _fresh(_queues.get(key, []), now)
        last = q[-1] if q else None
        if last and last.get("event") == entry.get("event") and last.get("source") == entry.get("source"):
            last["count"] = last.get("count", 1) + 1
            last["last_at"] = entry["at"]
            last["_t"] = now
        else:
            q.append(entry)
        _queues[key] = q[-KEEP:]


def take(account: str | None, session: str | None = None) -> list:
    """What waits for a reply to ``account`` from chat ``session`` (those queues are
    emptied), oldest first: notices from that chat and ones with no chat named. A reply
    whose chat is not named (Muse did not say) takes every notice of the account, so
    nothing is stranded; a named chat never gets another chat's notices."""
    now = clock()
    account = account or ""
    with _lock:
        if session:
            keys = [k for k in ((account, ""), (account, session)) if k in _queues]
        else:
            keys = [k for k in _queues if k[0] == account]
        q = []
        for k in keys:
            q.extend(_fresh(_queues.pop(k), now))
    q.sort(key=lambda n: n["_t"])
    return [{k: v for k, v in n.items() if k != "_t"} for n in q]


def attach(result: dict, account: str | None, session: str | None = None) -> dict:
    """``result`` with the waiting notices added: in the payload of a success, at the top
    level of a failure. With feedback to the chat on and this command's chat not named,
    every reply also carries ``session_id_needed`` asking Muse for ``_chat`` (the command
    itself is still carried out). Nothing to add: ``result`` itself."""
    if not isinstance(result, dict):
        return result
    q = take(account, session)
    extra = {}
    if q:
        extra["notices"] = q
    if not session and chat():
        # Feedback to the chat is on but this chat is unnamed: ask Muse for it, every time.
        extra["session_id_needed"] = SESSION_ASK
    if not extra:
        return result
    out = dict(result)
    payload = out.get("payload")
    if out.get("ok") and isinstance(payload, dict):
        out["payload"] = {**payload, **extra}
    elif out.get("ok") and payload is None:
        out["payload"] = extra
    else:
        out.update(extra)
    return out


SESSION_ASK = ("operation feedback to the chat is on, but this command did not say which chat it came "
               "from (it was still carried out), so operation feedback is kept in replies instead of posted: "
               "pass _chat=<this chat's "
               "session id, the same id message.send chat= takes; \"main\" for the main chat> in params "
               "of your next commands and it goes to this chat only")


def status() -> dict:
    with _lock:
        waiting = sum(len(q) for q in _queues.values())
        recent = list(_recent)
    return {"chat": chat(), "waiting": waiting, "recent": recent}


def reset_for_tests() -> None:
    global _chat
    with _lock:
        _queues.clear()
        _recent.clear()
    _chat = False
    try:
        from musegadget import options
        options.reset_for_tests()
    except Exception:
        pass


SPECS = {
    "device.feedback": {
        "description": ("Operation feedback such as human_input_started: by default it is not posted to the "
                        "owner's chat but added as notices to your next command reply (from the same chat when the command names it with _chat=<chat session id>). chat=true posts it "
                        "as a message to the chat the command came from, only when it names that chat with _chat "
                        "(\"main\" = the main chat; only when the user asks), chat=false back to "
                        "replies only (kept). "
                        "Without chat: the current setting."),
        "required": {},
        "optional": {
            "chat": {"type": "boolean", "description": "true: post feedback to the chat the action came from (needs _chat); false: only in replies (default)."},
        },
    },
}


class FeedbackError(ValueError):
    pass


def command(params: dict) -> dict:
    if "chat" in params:
        if not isinstance(params["chat"], bool):
            raise FeedbackError("chat must be true or false")
        error = set_chat(params["chat"])
        if error:
            raise FeedbackError(f"feedback setting not saved: {error}")
        log.info("operation feedback now %s", "posted to the chat" if params["chat"] else "in replies only")
    return status()


OPERATIONS = {"device.feedback": command}
