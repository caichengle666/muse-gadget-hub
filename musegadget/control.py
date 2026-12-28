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

import asyncio
import contextlib
import contextvars
import logging
import math
import threading
import time
from collections import deque

from musegadget import msglog, outcome

log = logging.getLogger(__name__)

HOLD_S = 60.0
# Every command that changes the device (outcome.ACTION_COMMANDS: desktop, browser
# and the Android commands), plus the iPhone's ui.scroll_to and location.clear
# (iOS Accounts.swift), so every platform holds control for the same commands.
ACTIONS = outcome.ACTION_COMMANDS | frozenset({"ui.scroll_to", "location.clear"})

_account: contextvars.ContextVar = contextvars.ContextVar("musegadget_account", default=None)
_lock = threading.Lock()
_publish_lock = threading.Lock()   # one snapshot written at a time, in the order taken
_connected: dict[str, bool] = {}
_notes: dict[str, str] = {}       # the owner's notes on accounts (notes.json)
_muse: dict[str, str] = {}        # each account's Muse name, as its VM said
_shown_cache: dict[str, str] = {}  # what each account is shown as (config.display_names)
_primary: str | None = None
_holder: str | None = None
_until = 0.0
_recent: dict[str, deque] = {}
_deleted: set[str] = set()        # accounts unregistered (deleted) and not registered again
_unregister_hooks: list = []      # called with the name after unregister (triggers.stop_account)
_status_sink = None
# Set by watch_accounts: whether an account is paired on this device now, so a
# link coming up for one that is not registered (paired again after it was
# deleted) registers it, and a deleted one's late events never bring it back.
_paired_check = None
clock = time.monotonic


def register(name: str, primary: bool = False, note: str = "", muse_name: str = "") -> None:
    global _primary
    with _lock:
        _deleted.discard(name)
        _connected.setdefault(name, False)
        if note:
            _notes[name] = note
        if muse_name:
            _muse[name] = muse_name
        _refresh_shown()
        _recent.setdefault(name, deque(maxlen=3))
        if primary:
            _primary = name
    _publish()


def reset() -> None:
    global _primary, _holder, _until, _status_sink, _paired_check
    _paired_check = None
    with _lock:
        _connected.clear()
        _deleted.clear()
        _recent.clear()
        msglog.forget()
        _notes.clear()
        _muse.clear()
        _shown_cache.clear()
        _primary = _holder = None
        _until = 0.0
        _status_sink = None


def primary() -> str | None:
    return _primary


def set_primary(name: str) -> None:
    global _primary
    with _lock:
        if name in _connected and name != _primary:
            log.info("primary account is now %s", name)
            _primary = name
    _publish()


def set_notes(notes: dict) -> None:
    """The owner changed account notes (notes.json): show them."""
    with _lock:
        new = {n: t for n, t in notes.items() if n in _connected and t}
        if new == _notes:
            return
        _notes.clear()
        _notes.update(new)
    _publish()


def set_muse_name(name: str, muse_name: str) -> None:
    """The account's VM told its Muse's name."""
    with _lock:
        if not muse_name or _muse.get(name) == muse_name:
            return
        _muse[name] = muse_name
        _refresh_shown()
    _publish()


def _refresh_shown() -> None:
    from musegadget.config import display_names
    _shown_cache.clear()
    _shown_cache.update(display_names([(n, _muse.get(n, "")) for n in _connected]))


def label(name: str | None) -> str:
    """How account ``name`` is shown: its Muse's name (numbered when repeated), else the id."""
    with _lock:
        return _shown(name)


def describe(name: str | None) -> dict:
    """Account ``name`` as the screens show it: {label, note, role}; role is 主账号,
    辅助账号, or empty for an account this device does not run."""
    with _lock:
        if not name:
            return {"label": "", "note": "", "role": ""}
        role = "主账号" if name == _primary else ("辅助账号" if name in _connected else "")
        return {"label": _shown(name), "note": _notes.get(name, ""), "role": role}


def _shown(name: str | None) -> str:
    return _shown_cache.get(name, name) if name else ""


def unregister(name: str) -> None:
    """The account was deleted on this device: drop it from the status and from
    the control checks (its service no longer connects)."""
    global _holder, _primary
    with _lock:
        if name not in _connected:
            return
        for table in (_connected, _recent, _notes, _muse):
            table.pop(name, None)
        _deleted.add(name)
        if _holder == name:
            _holder = None
        if _primary == name:
            _primary = None
        _refresh_shown()
        hooks = list(_unregister_hooks)
    _publish()
    for hook in hooks:      # e.g. its triggers stop and its kept ones are forgotten
        try:
            hook(name)
        except Exception:
            log.exception("account %s: cleanup after delete failed", name)


def on_unregister(hook) -> None:
    """Call ``hook(name)`` whenever an account is deleted on this device."""
    with _lock:
        if hook not in _unregister_hooks:
            _unregister_hooks.append(hook)


def deleted(name: str | None) -> bool:
    """True when ``name`` was deleted on this device and not paired again."""
    with _lock:
        return name in _deleted


def set_connected(name: str, connected: bool) -> None:
    global _holder
    if connected and name not in _connected:
        check = _paired_check
        try:
            paired = check is not None and check(name)
        except Exception:
            paired = False
        if not paired:
            return              # never registered, or deleted meanwhile
        _register_again(name)
    with _lock:
        if name not in _connected:
            return              # never registered, or deleted meanwhile
        _connected[name] = connected
        if not connected and _holder == name:
            _holder = None      # an account that went away holds nothing
    _publish()


ERROR_CHARS = 200


def record_command(account: str | None, command: str, succeeded: bool,
                   duration_ms: int, error: str = "") -> None:
    """Keep a short, in-memory history without command arguments or results;
    a failure keeps the start of its error so the tray and GUI can say why."""
    if not account:
        return
    entry = {"command": command[:80], "ok": bool(succeeded),
             "duration_ms": max(0, int(duration_ms)), "at": int(time.time())}
    if not succeeded and error:
        text = " ".join(str(error).split())
        entry["error"] = text if len(text) <= ERROR_CHARS else text[:ERROR_CHARS - 1] + "…"
    with _lock:
        _recent.setdefault(account, deque(maxlen=3)).appendleft(entry)
    _publish()


def set_status_sink(sink) -> None:
    """Set an optional local snapshot writer (control-status.json; the Windows tray reads it)."""
    global _status_sink
    with _lock:
        _status_sink = sink
    _publish()


def current() -> str | None:
    return _account.get()


# The Muse chat (session id) the running command came from, when Muse names it.
_chat_session: contextvars.ContextVar = contextvars.ContextVar("musegadget_chat_session", default=None)
# In the link.invoke frame (or its meta / context). "chat" is the name message.send and
# message.inbox already give a Muse chat session id.
SESSION_KEYS = ("session_id", "chat_session_id", "chat_id", "chat")
# Or in its params, taken out before the command runs. A plain "chat" param is left
# alone: message.send, message.inbox and device.feedback have their own.
SESSION_PARAMS = ("_chat", "_session_id", "_chat_id")
SESSION_PARAM = "_session_id"
MAX_SESSION_LEN = 200


def _clean_session(value) -> str | None:
    if not isinstance(value, (str, int)) or isinstance(value, bool):
        return None
    text = str(value).strip()
    if not text or len(text) > MAX_SESSION_LEN or not text.isprintable() or any(c.isspace() for c in text):
        return None
    return text


def invoke_session(message: dict, params: dict) -> tuple[str | None, dict]:
    """The chat a link.invoke came from (None when Muse does not say), and ``params``
    without the session key Muse may have put there. Never raises."""
    session = None
    try:
        if isinstance(message, dict):
            for key in SESSION_KEYS:
                session = _clean_session(message.get(key))
                if session:
                    break
            if not session:
                for box in ("meta", "context"):
                    inner = message.get(box)
                    if isinstance(inner, dict):
                        session = next((s for s in (_clean_session(inner.get(k)) for k in SESSION_KEYS) if s), None)
                        if session:
                            break
        if isinstance(params, dict) and any(k in params for k in SESSION_PARAMS):
            for key in SESSION_PARAMS:
                session = session or _clean_session(params.get(key))
            params = {k: v for k, v in params.items() if k not in SESSION_PARAMS}
    except Exception:
        log.debug("invoke session unreadable", exc_info=True)
    return session, params


def chat_session() -> str | None:
    return _chat_session.get()


@contextlib.contextmanager
def in_chat(session: str | None):
    """The command running inside came from Muse chat ``session`` (None: not named)."""
    token = _chat_session.set(session)
    try:
        yield
    finally:
        _chat_session.reset(token)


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
        if account in _deleted:
            # A deleted account (a trigger of it still running, a late command)
            # never takes the mouse and keyboard.
            return f"refused: account {account} was deleted from this device"
        if len(_connected) < 2:
            return ""
        now = clock()
        if (_holder not in (None, account) and now < _until and account != _primary):
            return (f"refused: account {_shown(_holder)} has control of the mouse and keyboard "
                    f"for {math.ceil(_until - now)} more s")
        if _holder not in (None, account) and now < _until:
            log.info("account %s took control from %s", account, _holder)
        changed = _holder != account or now >= _until
        _holder, _until = account, now + HOLD_S
    if changed:
        _publish()          # a new controller shows at once, not at the next 2 s tick
    return ""


def check(command: str, params: dict | None = None) -> str:
    """Why ``command`` may not run now for the current account; empty when it may.
    With ``params``, a read-only use of an action command (ui.act get_text,
    browser.tabs list, ui.alert get) takes no control."""
    if command not in ACTIONS:
        return ""
    if params is not None and command in outcome.ACTION_COMMANDS \
            and not outcome.is_action(command, params):
        return ""
    return claim(current())


def connected() -> dict:
    """Every registered account and whether its link is up now."""
    with _lock:
        return dict(_connected)


def status() -> dict:
    """Accounts, recent command names and the current input controller."""
    with _lock:
        return _snapshot()


def _snapshot() -> dict:
    left = _until - clock()
    holder = _holder if _holder is not None and left > 0 else None
    return {
        "accounts": [{"name": n, "label": _shown(n), "muse_name": _muse.get(n, ""),
                      "note": _notes.get(n, ""), "connected": c, "primary": n == _primary,
                      "recent_commands": list(_recent.get(n, ())),
                      "recent_message": msglog.latest_for(n)}
                     for n, c in _connected.items()],
        "control": {"holder": holder, "left_s": math.ceil(left)} if holder else None,
    }


def health() -> dict:
    """Accounts and who holds control, for device.health (only with several)."""
    with _lock:
        if len(_connected) < 2:
            return {}
    return status()


def publish() -> None:
    """Write the current snapshot through the sink now (the daemon's 2 s refresh)."""
    _publish()


def _publish() -> None:
    # The snapshot is taken and written under one lock, so an older snapshot can
    # never overwrite a newer one; _lock itself is not held while writing.
    with _publish_lock:
        with _lock:
            sink = _status_sink
            snapshot = _snapshot() if sink is not None else None
        if sink is not None:
            try:
                sink(snapshot)
            except Exception:
                log.debug("could not publish local account status", exc_info=True)


def _still_paired(state, names: list) -> list:
    """The accounts among ``names`` whose pairing file is still there."""
    from musegadget import config
    out = []
    for name in names:
        try:
            if (config.account_dir(name, state) / config.PAIRING_FILE).is_file():
                out.append(name)
        except ValueError:
            pass
    return out


def _register_again(name: str, state=None) -> None:
    """An account deleted earlier is paired again: show it again (as primary when
    no account is primary now), with its note and its Muse's name."""
    from musegadget import config
    note = muse = ""
    try:
        if state is None:
            state = config.state_dir()
        note = config.account_notes(state).get(name, "")
        muse = config.muse_name(config.account_dir(name, state))
    except (OSError, ValueError):
        pass
    with _lock:
        if name in _connected:
            return
        make_primary = _primary is None
    log.info("account %s is paired again; it shows in the status again", name)
    register(name, primary=make_primary, note=note, muse_name=muse)


async def watch_accounts(state, names: list, follow_file: bool = True, poll_s: float = 2.0) -> None:
    """Apply the owner's changes while the daemon runs, every ``poll_s``: notes.json;
    primary.txt (unless ``follow_file`` is off: a --primary flag); and an account
    deleted on this device leaves the status and the control checks, and when it
    was the primary the next account in order takes over (config.next_account,
    the same rule the delete itself writes to primary.txt). An account of ``names``
    paired again (its service keeps waiting for a pairing) comes back. Every
    platform runs it."""
    global _paired_check
    from musegadget import config
    known = list(names)

    def is_paired(name: str) -> bool:
        return name in known and bool(_still_paired(state, [name]))

    _paired_check = is_paired
    seen = config.primary_account(state)
    live = list(names)
    while True:
        await asyncio.sleep(poll_s)
        set_notes(await asyncio.to_thread(config.account_notes, state))
        paired = await asyncio.to_thread(_still_paired, state, known)
        registered = connected()
        for gone in [n for n in known if n not in paired and n in registered]:
            heir = config.next_account(live, gone, paired) if primary() == gone else ""
            log.info("account %s was deleted; it no longer connects", gone)
            await asyncio.to_thread(unregister, gone)   # its triggers stop (joins)
            if heir:
                log.info("primary account %s was deleted; %s is primary now", gone, heir)
                set_primary(heir)
        for back in [n for n in paired if n not in registered]:
            await asyncio.to_thread(_register_again, back, state)
        live = paired
        if not live or not follow_file:
            continue
        chosen = await asyncio.to_thread(config.primary_account, state)
        if chosen == seen:
            continue
        seen = chosen
        if chosen and chosen not in live:
            log.warning("%s names %s, which is not paired; primary stays %s",
                        config.PRIMARY_FILE, chosen, primary())
            continue
        set_primary(chosen or live[0])
