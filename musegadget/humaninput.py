"""Is a person using the device right now? So Muse stops instead of fighting them.

A platform source watches the real mouse, keyboard or touch on a thread of its
own and calls ``note_human()`` for each input a person made (never for input
Muse sent itself):

- Windows: low-level mouse and keyboard hooks; everything Muse sends carries
  the ``MAGIC`` mark in dwExtraInfo (fallback: GetLastInputInfo minus Muse's
  own sends).
- Linux X11: XInput2 raw events (devices other than XTEST are people; XTEST
  only outside Muse's own sends, e.g. x11vnc); fallback the X idle time.
- Linux Wayland: the kernel input devices (/dev/input, root), Muse's own
  uinput devices left out.
- Android: accessibility events (clicks, text edits, the app in front changing)
  outside Muse's own actions: an approximation, reported as such in ``source``.

``status()`` is what device.health shows as ``human_input``; ``interference()``
is the check before each action: an in-memory timestamp compared with the
clock, no system call. ``active`` means a person's input in the last
``WINDOW_S`` seconds. The first input after a quiet spell (an edge) is
reported once as ``human_input_started`` (notices: on that account's next reply,
or the notify channel when feedback goes to the chat) to the account
whose action ran last, and written to the device log, again at most every
``REPEAT_S`` while it goes on, and only while Muse has been acting on the
device recently (``ENGAGED_S``), so a person working alone is never reported.

``force`` (``bypass()``) lets one action through; ``exempt()`` lets every
action through for a while (a wait for the person to type a password).
"""

from __future__ import annotations

import contextlib
import logging
import os
import threading
import time

from musegadget import host, outcome

log = logging.getLogger(__name__)

WINDOW_S = 3.0          # input this recent: a person is using the device
REPEAT_S = 10.0         # human_input_started at most this often while it goes on
ENGAGED_S = 60.0        # report only if Muse acted this recently
INJECT_GRACE_S = 0.35   # input this soon after Muse sent some may be Muse's own echo
EVENT = "human_input_started"
DISABLE_ENV = "MUSEGADGET_HUMAN_INPUT"      # "0": no watching, never refused

clock = time.monotonic

# Written by one source thread, read by any: plain assignments (atomic in CPython).
_last_human: float | None = None
_last_kind = ""
_last_report = 0.0
_started_at: float | None = None
_last_inject = -1e9
_injecting = 0
_last_action: float | None = None
_last_account: str | None = None
_last_session: str | None = None    # the Muse chat that acted last (when Muse names it)
_exempt_until = 0.0
_exempt_depth = 0
_exempt_reason = ""
_source = "none"
_available = False
_note = ""
_running = None          # the started source (has .stop())
_reports: list = []      # recent reports, newest last (health and tests)
_lock = threading.Lock()
_local = threading.local()

reporter = None          # callable(message: str, account) -> bool; None: notify.send


def enabled() -> bool:
    return os.environ.get(DISABLE_ENV, "1").strip().lower() not in ("0", "false", "off", "no")


# --- what sources call -----------------------------------------------------------

def note_human(kind: str = "input", at: float | None = None) -> None:
    """A person's input happened (now or at ``at``, time.monotonic). Cheap: called per event."""
    global _last_human, _last_kind, _last_report, _started_at
    now = clock() if at is None else at
    previous = _last_human
    if previous is not None and now <= previous:
        return
    _last_human = now
    _last_kind = kind
    if previous is None or now - previous >= WINDOW_S:
        _started_at = now
        _last_report = now
        _report(now, repeat=False)
    elif now - _last_report >= REPEAT_S:
        _last_report = now
        _report(now, repeat=True)


def note_injection(at: float | None = None) -> None:
    """Muse is about to send input (outcome.sending calls this)."""
    global _last_inject
    _last_inject = clock() if at is None else at


@contextlib.contextmanager
def injecting():
    """Muse sends input inside: what a source sees meanwhile (and just after) is Muse's."""
    global _injecting
    _injecting += 1
    note_injection()
    try:
        yield
    finally:
        _injecting -= 1
        note_injection()


def muse_sending(at: float | None = None) -> bool:
    """True when input seen at ``at`` may be Muse's own (sent then, or just before)."""
    now = clock() if at is None else at
    return _injecting > 0 or abs(now - _last_inject) <= INJECT_GRACE_S


def set_source(name: str, available: bool, note: str = "") -> None:
    global _source, _available, _note
    _source, _available, _note = name, available, note


outcome.listeners.append(note_injection)


# --- what commands read -----------------------------------------------------------

def status(now: float | None = None) -> dict:
    """device.health's ``human_input``."""
    now = clock() if now is None else now
    last = _last_human
    age = None if last is None else max(0, int((now - last) * 1000))
    out = {"active": age is not None and age < WINDOW_S * 1000,
           "last_input_age_ms": age, "source": _source, "available": _available}
    if _note:
        out["note"] = _note
    if exempt_now(now):
        out["exempt"] = _exempt_reason or True
    if _reports:
        out["last_reported_ms_ago"] = int((now - _reports[-1]["at"]) * 1000)
    return out


def exempt_now(now: float | None = None) -> bool:
    return _exempt_depth > 0 or (clock() if now is None else now) < _exempt_until


def forced() -> bool:
    return bool(getattr(_local, "force", False))


def interference(now: float | None = None) -> dict | None:
    """{last_input_age_ms, source} when an action must wait for the person; else None.

    Only reads memory: the last input's timestamp and this thread's force flag."""
    last = _last_human
    if last is None or getattr(_local, "force", False):
        return None
    now = clock() if now is None else now
    age = now - last
    if age >= WINDOW_S or age < -1.0 or _exempt_depth > 0 or now < _exempt_until:
        return None
    return {"last_input_age_ms": max(0, int(age * 1000)), "source": _source}


def refusal_text(found: dict) -> str:
    return (f"a person is using the device (input {found['last_input_age_ms']} ms ago, "
            f"{found['source']}); nothing was sent. Wait until they stop "
            f"({WINDOW_S:g} s quiet) or pass force=true only if the user asked to act anyway")


def engaged(account: str | None = None, now: float | None = None,
            session: str | None = None) -> None:
    """Muse runs an action now: human_input_started is reported for a while, to
    ``account`` and the chat ``session`` it came from (None: not named)."""
    global _last_action, _last_account, _last_session
    _last_action = clock() if now is None else now
    if account is not None:
        _last_account = account
    _last_session = session


@contextlib.contextmanager
def bypass(force: bool = True):
    """force=true: actions on this thread go ahead while a person uses the device."""
    before = getattr(_local, "force", False)
    _local.force = bool(force) or before
    try:
        yield
    finally:
        _local.force = before


@contextlib.contextmanager
def watching(on: bool = True):
    """Inside an action command: long runs (input.sequence) stop when a person starts."""
    before = getattr(_local, "watch", False)
    _local.watch = bool(on)
    try:
        yield
    finally:
        _local.watch = before


def watched() -> bool:
    """True inside an action command that a person's input stops (not when forced)."""
    return bool(getattr(_local, "watch", False)) and not getattr(_local, "force", False)


@contextlib.contextmanager
def exempt(reason: str = ""):
    """Actions go ahead while inside, e.g. waiting for the person to type a password."""
    global _exempt_depth, _exempt_reason
    with _lock:
        _exempt_depth += 1
        _exempt_reason = reason
    try:
        yield
    finally:
        with _lock:
            _exempt_depth -= 1
            if not _exempt_depth:
                _exempt_reason = ""


def exempt_for(seconds: float, reason: str = "") -> None:
    """Actions go ahead for the next ``seconds`` (0 ends it)."""
    global _exempt_until, _exempt_reason
    _exempt_until = clock() + max(0.0, float(seconds))
    _exempt_reason = reason if seconds > 0 else ""


# --- reporting --------------------------------------------------------------------

def _report(now: float, repeat: bool) -> None:
    """human_input_started, when Muse is acting here; off the source's thread."""
    action = _last_action
    if action is None or now - action > ENGAGED_S:
        return
    if exempt_now(now):             # the person was asked to act (device.wait_auth)
        return
    entry = {"at": now, "repeat": repeat, "kind": _last_kind, "source": _source,
             "account": _last_account, "session": _last_session}
    _reports.append(entry)
    del _reports[:-20]
    threading.Thread(target=_send_report, args=(entry,), name="human-input-report",
                     daemon=True).start()


def _send_report(entry: dict) -> None:
    detail = {"event": EVENT, "source": entry["source"], "kind": entry["kind"],
              "repeat": entry["repeat"], "pause_s": WINDOW_S}
    text = (f"{EVENT}: a person is using the device ({entry['kind']}); "
            f"Muse's actions are refused until {WINDOW_S:g} s after they stop")
    # The device log keeps it too (windaemon.log / the app's log), whatever the notify does.
    log.info("%s (%s, source %s%s) -> account %s", EVENT, entry["kind"], entry["source"],
             ", repeat" if entry["repeat"] else "", entry["account"] or "(primary)")
    try:
        if reporter is not None:
            reporter(text, detail, entry["account"])
            return
        from musegadget import notices
        session = entry.get("session")
        if not notices.chat() or not session:
            # Replies only: by default, and with chat on whenever Muse did not say which
            # chat the action came from (never guessed to be the main chat).
            notices.post(detail, entry["account"], session)
            return
        from musegadget import notify
        # Chat on: only the chat the action came from ("main" is the main chat). When
        # it cannot go now (link down, not registered) or Muse refuses it, it rides on
        # the next reply instead, as on the iPhone.
        account = entry["account"]

        def keep(_error=None) -> None:
            notices.post(detail, account, session)
        if not notify.send(notify.compose(text, detail), on_error=keep,
                           chat=notices.chat_target(session), account=account):
            keep()
    except Exception:
        log.debug("human_input_started not reported", exc_info=True)


def reports() -> list[dict]:
    return list(_reports)


# --- starting the platform source -------------------------------------------------

def start(windows: bool = False, android: bool = False, desktop: bool = True) -> str:
    """Start this platform's source once (its own thread); the source's name."""
    global _running
    if not enabled():
        set_source("off", False, f"{DISABLE_ENV}=0")
        return _source
    with _lock:
        if _running is not None:
            return _source
        try:
            if windows:
                from musegadget.platforms.windows import humanhook
                _running = humanhook.start(note_human, set_source, muse_sending)
            elif android:
                from musegadget.platforms.android import droidhuman
                _running = droidhuman.start(note_human, set_source)
            elif desktop and host.MACOS:
                from musegadget.platforms.macos import mhuman
                _running = mhuman.start(note_human, set_source, muse_sending)
            elif desktop:
                from musegadget.platforms.linux import xhuman
                _running = xhuman.start(note_human, set_source, muse_sending)
            else:
                set_source("none", False, "no desktop: nobody's input to watch")
        except Exception as exc:        # never stops the daemon
            log.warning("human input watching unavailable: %s", exc)
            set_source("unavailable", False, str(exc)[:200])
    return _source


def stop() -> None:
    global _running
    with _lock:
        running, _running = _running, None
    if running is not None:
        try:
            running.stop()
        except Exception:
            pass


def reset_for_tests() -> None:
    """Forget all state (tests)."""
    global _last_human, _last_kind, _last_report, _started_at, _last_inject, _injecting
    global _last_action, _last_account, _last_session, _exempt_until, _exempt_depth, _exempt_reason
    global reporter
    _last_human, _last_kind, _last_report, _started_at = None, "", 0.0, None
    _last_inject, _injecting = -1e9, 0
    _last_action, _last_account, _last_session = None, None, None
    _exempt_until, _exempt_depth, _exempt_reason = 0.0, 0, ""
    _reports.clear()
    reporter = None
    _local.force = False
    _local.watch = False
    set_source("none", False, "")
