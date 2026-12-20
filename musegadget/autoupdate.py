"""Automatic program updates for the Windows and Linux daemon.

A background thread checks GitHub's latest release about 10 minutes after
the daemon starts and then every 6 hours (with jitter). Only a final release
newer than the running version counts: pre-releases are never taken (the same
rule as device.update without version=) and nothing is ever downgraded; a
device on 0.2.10rc2 does take 0.2.10. A failed check backs off 1 h, 2 h, 4 h
... up to 24 h.

An update installs only while the device is idle (musegadget.activity: no
command in flight, none in the last 5 minutes, no input held, no stuck
code.run). Running triggers do not count: kept ones resume after the restart.
While busy it looks again every 10 minutes for up to 24 hours, then waits for
the next regular check.

Installing goes through updater.update(auto=True): the same lock, helper,
rollback and chat message as device.update, with ``auto`` in the update state.

Off with MUSEGADGET_AUTO_UPDATE=0, or device.auto_update {enabled: false}
(saved as auto_update.json in the state dir). On by default.
"""

from __future__ import annotations

import datetime
import logging
import os
import random
import threading
import time

from musegadget import __version__, activity, config, updater

log = logging.getLogger(__name__)

ENV = "MUSEGADGET_AUTO_UPDATE"
SETTINGS_FILE = "auto_update.json"
FIRST_CHECK_S = 600.0
FIRST_JITTER_S = 120.0
INTERVAL_S = 6 * 3600.0
INTERVAL_JITTER = 0.1           # +-10 % of the interval
BACKOFF_START_S = 3600.0
BACKOFF_MAX_S = 24 * 3600.0
BUSY_RETRY_S = 600.0
BUSY_MAX_S = 24 * 3600.0
QUIET_S = activity.QUIET_S
WAIT_SLICE_S = 60.0             # the loop wakes at least this often (clock jumps, stop, poke)

SPECS = {
    "device.auto_update": {
        "description": (
            "Automatic updates to the newest final GitHub release (checked every 6 h, "
            "installed only when no command ran for 5 min; on by default). Without "
            "enabled: show the setting and the last and next check."
        ),
        "required": {},
        "optional": {
            "enabled": {"type": "boolean", "description": "Turn automatic updates on or off (kept)."},
        },
    },
}


def env_off() -> bool:
    return os.environ.get(ENV, "").strip().lower() in ("0", "false", "no", "off")


def setting_on() -> bool:
    try:
        data = config.load_json(SETTINGS_FILE) or {}
    except OSError:
        data = {}
    return data.get("enabled", True) is not False


def enabled() -> bool:
    return not env_off() and setting_on()


def _iso(when: float | None) -> str | None:
    if when is None:
        return None
    return datetime.datetime.fromtimestamp(when).astimezone().isoformat(timespec="seconds")


class Loop:
    """The schedule. ``tick`` does one step and says how long until the next."""

    def __init__(self, *, clock=time.time, rng=random.uniform, fetch=None, install=None,
                 busy=None, version: str = __version__, is_enabled=enabled) -> None:
        self.clock = clock
        self.rng = rng
        self.fetch = fetch or (lambda: updater.fetch_release(None))
        self.install = install or (lambda: updater.update({}, auto=True))
        self.busy = busy or (lambda: activity.busy(QUIET_S))
        self.version = version
        self.is_enabled = is_enabled
        self.failures = 0
        self.waiting: str | None = None     # a newer release waiting for idle
        self.busy_since: float | None = None
        self.due: float | None = None
        self.done = False                   # installed: the process is restarting
        self.status = {"last_check": None, "next_check": None, "last_result": None,
                       "last_error": None}
        self._lock = threading.Lock()

    # --- delays -------------------------------------------------------------
    def first_delay(self) -> float:
        return FIRST_CHECK_S + self.rng(-FIRST_JITTER_S, FIRST_JITTER_S)

    def interval(self) -> float:
        return INTERVAL_S * (1 + self.rng(-INTERVAL_JITTER, INTERVAL_JITTER))

    def backoff(self) -> float:
        base = min(BACKOFF_START_S * 2 ** max(0, self.failures - 1), BACKOFF_MAX_S)
        return min(base * (1 + self.rng(0, INTERVAL_JITTER)), BACKOFF_MAX_S)

    # --- one step -----------------------------------------------------------
    def tick(self) -> float | None:
        """Check or try to install; seconds until the next step, None when done."""
        with self._lock:
            delay = self._tick()
            now = self.clock()
            self.due = None if delay is None else now + delay
            self.status["next_check"] = self.due
            return delay

    def _fail(self, what: str, exc: Exception) -> float:
        self.failures += 1
        self.waiting = self.busy_since = None
        message = str(exc) or type(exc).__name__
        self.status.update(last_result="error", last_error=f"{what}: {message}")
        delay = self.backoff()
        log.warning("auto-update %s failed (%s); next try in %.0f min", what, message, delay / 60)
        return delay

    def _tick(self) -> float | None:
        if not self.is_enabled():
            self.waiting = self.busy_since = None
            self.status["last_result"] = "off"
            return self.interval()
        if self.waiting is None:
            now = self.clock()
            self.status["last_check"] = now
            try:
                release = self.fetch()
                tag = release["tag"]
                latest = updater.plain_version(tag)
                if updater.is_prerelease(tag):
                    result = f"latest {latest} is a pre-release; not installed"
                    newer = False
                else:
                    newer = updater.version_tuple(tag) > updater.version_tuple(self.version)
                    result = f"{latest} available" if newer else f"up to date ({self.version}; latest {latest})"
            except Exception as exc:
                return self._fail("check", exc)
            self.failures = 0
            self.status.update(last_result=result, last_error=None)
            if not newer:
                return self.interval()
            log.info("auto-update: %s available (running %s)", latest, self.version)
            self.waiting, self.busy_since = latest, now
        return self._try_install()

    def _try_install(self) -> float | None:
        now = self.clock()
        why = self.busy()
        if why:
            if now - (self.busy_since or now) >= BUSY_MAX_S:
                self.status["last_result"] = (f"{self.waiting} not installed: busy for "
                                              f"{BUSY_MAX_S / 3600:.0f} h; trying at the next check")
                self.waiting = self.busy_since = None
                return self.interval()
            self.status["last_result"] = f"{self.waiting} waiting for idle ({why})"
            return BUSY_RETRY_S
        try:
            result = self.install()
        except Exception as exc:
            return self._fail("install", exc)
        if result.get("updated"):
            self.failures = 0
            self.done = True
            self.status.update(last_result=f"installing {result.get('to')}; restarting",
                               last_error=None)
            log.info("auto-update: installing %s", result.get("to"))
            return None
        if result.get("in_progress"):
            self.status["last_result"] = f"{self.waiting} waiting: {result.get('note')}"
            return BUSY_RETRY_S
        self.failures = 0
        self.status.update(last_result=result.get("note") or "not installed", last_error=None)
        self.waiting = self.busy_since = None
        return self.interval()

    # --- the thread ---------------------------------------------------------
    def start_schedule(self) -> None:
        with self._lock:
            self.due = self.clock() + self.first_delay()
            self.status["next_check"] = self.due

    def poke(self, delay: float | None = None) -> None:
        """Check again soon (after it was turned back on)."""
        with self._lock:
            self.due = self.clock() + (self.first_delay() if delay is None else delay)
            self.status["next_check"] = self.due

    def run(self, stop: threading.Event, wait=None) -> None:
        """Until ``stop`` is set or an update is installing. ``wait(seconds)`` is
        True once stopped (default: stop.wait)."""
        wait = wait or stop.wait
        if self.due is None:
            self.start_schedule()
        while not stop.is_set() and not self.done:
            now = self.clock()
            due = self.due
            if due is None:
                break
            if due - now > BUSY_MAX_S + INTERVAL_S:     # the wall clock went back a long way
                self.poke(self.interval())
                continue
            if now >= due:
                try:
                    if self.tick() is None:
                        break
                except Exception:       # never let the loop die quietly
                    log.exception("auto-update step failed")
                    self.poke(BACKOFF_START_S)
                continue
            if wait(min(due - now, WAIT_SLICE_S)):
                break

    def snapshot(self) -> dict:
        with self._lock:
            status = dict(self.status)
        return {"last_check": _iso(status["last_check"]), "next_check": _iso(status["next_check"]),
                "last_result": status["last_result"], "last_error": status["last_error"],
                "failures": self.failures}


# --- the daemon's one loop ----------------------------------------------------

_loop: Loop | None = None
_thread: threading.Thread | None = None
_stop = threading.Event()


def _git_checkout() -> bool:
    """A developer's git checkout: never overwrite it with release files."""
    import os
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.isdir(os.path.join(root, ".git"))


def start(loop: Loop | None = None) -> bool:
    """Start the background loop (the daemon calls this once). False when
    MUSEGADGET_AUTO_UPDATE=0 (a setting of off still starts it, so turning it
    on takes effect without a restart)."""
    global _loop, _thread
    if env_off():
        log.info("automatic updates off (%s=0)", ENV)
        return False
    if _thread is not None and _thread.is_alive():
        return True
    if loop is None and _git_checkout():
        log.info("automatic updates off: running from a git checkout")
        return False
    _stop.clear()
    _loop = loop or Loop()
    _loop.start_schedule()
    _thread = threading.Thread(target=_loop.run, args=(_stop,), name="auto-update", daemon=True)
    _thread.start()
    log.info("automatic updates %s; first check at %s", "on" if setting_on() else "off (setting)",
             _iso(_loop.due))
    return True


def stop(timeout: float = 5.0) -> None:
    """Stop the loop (shutdown). An install already running is not cut off."""
    global _thread
    _stop.set()
    thread = _thread
    if thread is not None and thread is not threading.current_thread():
        thread.join(timeout)
    _thread = None


def running() -> bool:
    return _thread is not None and _thread.is_alive()


def status() -> dict:
    """device.health auto_update and device.auto_update's answer."""
    out = {"enabled": enabled()}
    if env_off():
        out["off_by"] = f"{ENV}=0"
    elif not setting_on():
        out["off_by"] = "device.auto_update"
    out["running"] = running()
    if _loop is not None:
        out.update(_loop.snapshot())
    else:
        out.update(last_check=None, next_check=None, last_result=None, last_error=None)
    return out


def _flag(value) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().lower() in ("true", "1", "on", "yes"):
        return True
    if isinstance(value, str) and value.strip().lower() in ("false", "0", "off", "no"):
        return False
    raise updater.UpdateError("enabled must be true or false")


def run_auto_update(params: dict) -> dict:
    if params.get("enabled") is not None:
        on = _flag(params["enabled"])
        was = setting_on()
        config.save_json(SETTINGS_FILE, {"enabled": on})
        if on and not was and _loop is not None:
            _loop.poke()            # check soon instead of at the old schedule
        log.info("automatic updates turned %s", "on" if on else "off")
    out = status()
    if env_off() and params.get("enabled"):
        out["note"] = f"{ENV}=0 in the daemon's environment keeps it off"
    return out


OPERATIONS = {"device.auto_update": run_auto_update}
