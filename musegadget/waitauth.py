"""device.wait_auth: hand the screen to the person for something only they can do.

Muse calls it when it reaches a UAC prompt, a login or password field, a permission
dialog, a 2FA code: things it must not (or cannot) do itself. While it waits:

- the indicator shows "Muse 在等你 · <reason>" (Windows, Linux X11; Android shows the
  reason on its pill), so the person knows it is their turn;
- the person's input is expected, not interference: no human_input_started is reported
  and nothing is refused because of it (humaninput.exempt), and for 3 s after the wait
  ends Muse may act at once;
- nothing is sent to the device: it is not an action (no outcome, never refused by the
  guard's human check).

It returns when the first of these happens:

- ``gone``: the thing waited for was there and went away: the prompt only the person
  clears (Windows: the secure desktop, i.e. a UAC prompt or the lock screen; Android: a
  system / permission dialog, as ui.alert reads it; iPhone: the lock screen or a system
  alert, ios/App/Sources/WaitAuth.swift), a window whose title contains ``window``
  (desktops), or ``text`` on screen (OCR; every platform);
- ``done``: the person used the device after the wait began and then left it alone for
  ``quiet_s`` (typing a password, then stopping);
- ``timeout`` after ``timeout_s`` (default 180, at most 600); ``never_appeared`` when
  ``until=gone`` and the window / secure desktop did not show within ``appear_s``.

``until``: ``auto`` (default, either of gone/done), ``gone`` or ``done``.
"""

from __future__ import annotations

import logging
import os
import sys
import threading
import time

from musegadget import humaninput, indicator

log = logging.getLogger(__name__)

POLL_S = 0.25
GONE_STABLE_S = 1.0             # absent this long before it counts as gone (no flicker)
AFTER_EXEMPT_S = 3.0            # Muse may act at once after the person's last input
DEFAULT_TIMEOUT_S, MAX_TIMEOUT_S = 180, 600
DEFAULT_QUIET_S, DEFAULT_APPEAR_S = 3.0, 10.0
MAX_REASON = 40

clock = time.monotonic
# One Event per running wait, so a cancel is never undone by a wait that starts
# after it (no shared Event cleared at each start); _closing: the daemon is
# shutting down, and a wait that starts now ends at once.
_waits_lock = threading.Lock()
_waits: set = set()
_closing = False


class WaitAuthError(Exception):
    pass


# --- what the platform can see -----------------------------------------------------------

def _windows_secure_desktop() -> bool | None:
    try:
        import ctypes
        from musegadget.platforms.windows import session
        name = session._input_desktop(ctypes)
    except Exception:
        return None
    return name is None or name.lower() != "default"


def _window_titles() -> list[str] | None:
    try:
        if os.name == "nt":
            from musegadget.platforms.windows import winmgr
            return [w.get("title") or "" for w in winmgr.list_windows()]
        if sys.platform == "darwin":
            from musegadget.platforms.macos import mwindows
            return [w.get("title") or "" for w in mwindows._list()]
        from musegadget.platforms.linux import xwindows
        return [w.get("title") or "" for w in xwindows.windows({}).get("windows", [])]
    except Exception:
        return None


def _android_dialog() -> bool | None:
    try:
        from musegadget.platforms.android import droidextra
        found, _window = droidextra.find_alert()
    except Exception:
        return None
    return found is not None


def secure_desktop() -> bool | None:
    """True while a prompt only the person clears is up: UAC / the lock screen
    (Windows), a system or permission dialog (Android); None when unknown."""
    from musegadget import host
    if os.name == "nt":
        return _windows_secure_desktop()
    if host.ANDROID:
        return _android_dialog()
    if host.MACOS:
        return _mac_locked()
    return None


def _mac_locked() -> bool | None:
    """The Mac's screen is locked (or at the login window): only the person can clear it."""
    try:
        from musegadget.platforms.macos import macsession
        info = macsession.quartz().CGSessionCopyCurrentDictionary() or {}
    except Exception:
        return None
    return bool(info.get("CGSSessionScreenIsLocked")) or info.get("kCGSSessionOnConsoleKey") is False


def text_present(text: str) -> bool | None:
    """``text`` is on screen (OCR, exact match); None when the screen can't be read."""
    from musegadget import host
    try:
        if host.ANDROID:
            from musegadget.platforms.android import droidvision
            found = droidvision.screen_ocr({"find": text, "fuzzy": False, "max_lines": 1})
        else:
            from musegadget import ocr
            found = ocr.ocr({"find": text, "fuzzy": False, "max_lines": 1})
    except Exception:
        log.debug("wait_auth: screen not readable", exc_info=True)
        return None
    return bool(found.get("count")) and not found.get("fuzzy")


def window_present(title: str) -> bool | None:
    titles = _window_titles()
    if titles is None:
        return None
    needle = title.casefold()
    return any(needle in t.casefold() for t in titles)


# --- the wait ----------------------------------------------------------------------------

def _clean_reason(value) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= MAX_REASON else text[:MAX_REASON - 1] + "…"


def _number(params, key, default, low, high) -> float:
    value = params.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise WaitAuthError(f"{key} must be a number")
    return float(min(high, max(low, value)))


TEXT_EVERY_S = 1.5              # OCR is the slow probe


def _watch(start, until, timeout, quiet, appear, window, text, cancelled,
           probe_secure, probe_window, probe_text, sleep, reason):
    """The wait itself: (resolved, human_seen, secure_seen, window_seen, text_seen)."""
    seen_target = window_seen = text_seen = human_seen = secure_seen = False
    text_state = text_at = absent_since = None
    resolved = "timeout"
    with humaninput.exempt(f"wait_auth: {reason}"), indicator.waiting(reason):
        while True:
            now = clock()
            if now - start >= timeout:
                break
            if cancelled.is_set():
                resolved = "cancelled"
                break
            secure = probe_secure()
            win = probe_window(window) if window else None
            if text and (text_at is None or now - text_at >= TEXT_EVERY_S):
                text_state, text_at = probe_text(text), now
                text_seen = text_seen or bool(text_state)
            present = bool(secure) or bool(win) or bool(text_state)
            secure_seen = secure_seen or bool(secure)
            window_seen = window_seen or bool(win)
            if present:
                seen_target, absent_since = True, None
            elif seen_target:
                absent_since = absent_since if absent_since is not None else now
            last = humaninput._last_human
            if last is not None and last > start:
                human_seen = True
            if until in ("auto", "gone") and seen_target and absent_since is not None \
                    and now - absent_since >= GONE_STABLE_S:
                resolved = "gone"
                break
            if until in ("auto", "done") and human_seen and not present \
                    and last is not None and now - last >= quiet:
                resolved = "done"
                break
            if until == "gone" and not seen_target and now - start >= appear:
                resolved = "never_appeared"
                break
            if sleep is time.sleep:
                cancelled.wait(POLL_S)      # a cancel ends the poll at once
            else:
                sleep(POLL_S)
    return resolved, human_seen, secure_seen, window_seen, text_seen


def wait(params: dict, probe_secure=secure_desktop, probe_window=window_present,
         probe_text=text_present, sleep=time.sleep) -> dict:
    until = str(params.get("until") or "auto").lower()
    if until not in ("auto", "gone", "done"):
        raise WaitAuthError("until must be auto, gone or done")
    timeout = _number(params, "timeout_s", DEFAULT_TIMEOUT_S, 1, MAX_TIMEOUT_S)
    quiet = _number(params, "quiet_s", DEFAULT_QUIET_S, 1, 60)
    appear = _number(params, "appear_s", DEFAULT_APPEAR_S, 1, MAX_TIMEOUT_S)
    window = str(params.get("window") or "").strip()
    text = str(params.get("text") or "").strip()
    reason = _clean_reason(params.get("reason")) or "需要你来操作"
    available = humaninput.status()["available"]
    # Probe for a secure prompt only when the answer matters (before the person's input is exempt).
    watched = bool(window or text) or (
        (until == "gone" or not available) and probe_secure() is not None)
    if until == "gone" and not watched:
        raise WaitAuthError("until=gone needs window= or text= here (no prompt to watch on this platform)")
    if not available:
        # "done" is the person's input going quiet: nothing here sees their input.
        if until == "done":
            raise WaitAuthError("until=done needs the person's input to be seen, and it cannot be "
                                "here (see device.health human_input); use until=gone with "
                                "window= or text=")
        if not watched:
            raise WaitAuthError("nothing to watch here: the person's input cannot be seen "
                                "(see device.health human_input) and there is no prompt to "
                                "watch; give window= or text=")

    start = clock()
    cancelled = threading.Event()
    with _waits_lock:
        if _closing:
            cancelled.set()     # shutting down: this wait ends at once
        _waits.add(cancelled)
    log.info("wait_auth: waiting for the person (%s; until=%s%s, up to %.0f s)", reason, until,
             f", window={window!r}" if window else "", timeout)
    try:
        resolved, human_seen, secure_seen, window_seen, text_seen = _watch(
            start, until, timeout, quiet, appear, window, text, cancelled,
            probe_secure, probe_window, probe_text, sleep, reason)
    finally:
        with _waits_lock:
            _waits.discard(cancelled)
    humaninput.exempt_for(AFTER_EXEMPT_S, "wait_auth just ended")
    waited = int((clock() - start) * 1000)
    log.info("wait_auth: %s after %d ms (person %s)", resolved, waited, "seen" if human_seen else "not seen")
    out = {"resolved": resolved, "waited_ms": waited, "human_seen": human_seen,
           "reason": reason, "until": until}
    if text:
        out["text"] = text
        out["text_seen"] = text_seen
    if window:
        out["window"] = window
        out["window_seen"] = window_seen
    if secure_seen:
        out["secure_desktop_seen"] = True       # UAC / lock screen; Android: a system dialog
    if resolved == "timeout":
        out["hint"] = ("the person did not finish in time: take a screenshot to see where it stands, "
                       "then wait again or tell the user what is needed")
    elif resolved == "never_appeared":
        out["hint"] = "the window / prompt never showed: check the screen before going on"
    else:
        out["hint"] = "take a screenshot to check the result before going on"
    return out


def cancel() -> None:
    """The daemon is shutting down: end every running wait now, and any that
    starts before reopen() (a command thread the interpreter would join)."""
    global _closing
    with _waits_lock:
        _closing = True
        for event in _waits:
            event.set()


def reopen() -> None:
    """The daemon starts (again, in the same process on Android): waits run."""
    global _closing
    with _waits_lock:
        _closing = False


SPECS = {
    "device.wait_auth": {
        "description": (
            "Hand the screen to the person for something only they can do (a UAC prompt, a "
            "login or password, a permission dialog, a 2FA code) and wait until they are done. "
            "Watches UAC / the lock screen (Windows) or a system dialog (Android) by itself; "
            "window= and text= for the rest. "
            "Shows 'Muse 在等你 · reason' on screen; their input is expected (not interference). "
            "Returns resolved: gone (the prompt / window / text went away), done (they used the "
            "device, then stopped for quiet_s), timeout, never_appeared. Sends no input. Ask the "
            "user in the chat too; after it returns, take a screenshot before going on."),
        "required": {},
        "optional": {
            "reason": {"type": "string", "description": "What they need to do, short (shown on screen), e.g. 输入密码 / 点 UAC 的是."},
            "window": {"type": "string", "description": "Desktops: wait until a window whose title contains this goes away (e.g. the login dialog)."},
            "text": {"type": "string", "description": "Wait until this text is no longer on screen (OCR), e.g. the prompt's title. Every platform."},
            "until": {"type": "string", "description": "auto (default: gone or done, whichever first), gone, or done."},
            "timeout_s": {"type": "number", "description": f"Give up after this many seconds. Default {DEFAULT_TIMEOUT_S}, max {MAX_TIMEOUT_S}."},
            "quiet_s": {"type": "number", "description": f"done = their input then this many quiet seconds. Default {DEFAULT_QUIET_S:g}."},
            "appear_s": {"type": "number", "description": f"until=gone: give up when the window / prompt has not shown within this. Default {DEFAULT_APPEAR_S:g}."},
        },
        "timeout_ms": MAX_TIMEOUT_S * 1000 + 5000,
    },
}


def command(params: dict) -> dict:
    return wait(params)


OPERATIONS = {"device.wait_auth": command}
