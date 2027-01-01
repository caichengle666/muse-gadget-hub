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
Once the release is downloaded the update waits (up to 10 minutes) for no
command in flight and the input free before it replaces a file and restarts.
The owner's guard (guard.json) is asked about device.update with
``{"auto": true}`` first; a refusal skips the install (off_by "guard").

A release that was rolled back is not installed again: its tag is kept in
auto_update.json and skipped until a newer release appears, or retried after
24 h, then 48 h, 96 h ... A manual device.update to an older version pauses
auto-update until a release newer than the version left appears.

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
FAILED_RETRY_S = 24 * 3600.0    # a rolled-back release: retried after 24 h, 48 h, 96 h ...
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


def settings() -> dict:
    try:
        return config.load_json(SETTINGS_FILE) or {}
    except OSError:
        return {}


def save_settings(**changes) -> dict:
    """Merge ``changes`` into auto_update.json (None removes a key)."""
    data = settings()
    for key, value in changes.items():
        if value is None:
            data.pop(key, None)
        else:
            data[key] = value
    config.save_json(SETTINGS_FILE, data)
    return data


def setting_on() -> bool:
    return settings().get("enabled", True) is not False


def guard_refusal() -> str:
    """What the owner's guard (and account control) say about device.update
    {"auto": true}, exactly as the executor would check it; empty when allowed."""
    from types import SimpleNamespace
    from musegadget import control, guard
    from musegadget.executor import Executor
    refused = control.check("device.update")
    if refused:
        return refused
    owner = guard.load(config.state_dir())
    if owner is None:
        return ""
    checker = SimpleNamespace(guard=owner, home=os.path.expanduser("~"))
    return Executor.check_guard(checker, "device.update", {"auto": True})


def enabled() -> bool:
    return not env_off() and setting_on()


def retry_at(entry: dict) -> float:
    """When a rolled-back release may be tried again: 24 h after the rollback,
    doubling with each further rollback of it."""
    count = max(1, int(entry.get("count") or 1))
    return float(entry.get("at") or 0) + min(FAILED_RETRY_S * 2 ** (count - 1), 365 * 86400.0)


def _iso(when: float | None) -> str | None:
    if when is None:
        return None
    return datetime.datetime.fromtimestamp(when).astimezone().isoformat(timespec="seconds")


class Loop:
    """The schedule. ``tick`` does one step and says how long until the next."""

    def __init__(self, *, clock=time.time, rng=random.uniform, fetch=None, install=None,
                 busy=None, version: str = __version__, is_enabled=enabled,
                 guard=None, update_state=None) -> None:
        self.clock = clock
        self.rng = rng
        self.fetch = fetch or (lambda: updater.fetch_release(None))
        self.install = install or (lambda: updater.update({}, auto=True))
        self.busy = busy or (lambda: activity.busy(QUIET_S))
        self.guard = guard or guard_refusal
        self.update_state = update_state or updater.read_state
        self.version = version
        self.is_enabled = is_enabled
        self.guard_refused: str | None = None
        self.failures = 0
        self.waiting: str | None = None     # a newer release waiting for idle
        self.busy_since: float | None = None
        self.due: float | None = None
        self.done = False                   # installed: the process is restarting
        self.status = {"last_check": None, "next_check": None, "last_result": None,
                       "last_error": None, "latest_release": None}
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
        # The check and the install (minutes) run without the lock: status() and
        # poke() only wait for the schedule fields.
        delay = self._tick()
        now = self.clock()
        with self._lock:
            self.due = None if delay is None else now + delay
            self.status["next_check"] = self.due
        return delay

    def _set(self, **fields) -> None:
        with self._lock:
            self.status.update(fields)

    def _fail(self, what: str, exc: Exception) -> float:
        self.failures += 1
        self.waiting = self.busy_since = None
        message = str(exc) or type(exc).__name__
        self._set(last_result="error", last_error=f"{what}: {message}")
        delay = self.backoff()
        log.warning("auto-update %s failed (%s); next try in %.0f min", what, message, delay / 60)
        return delay

    def _tick(self) -> float | None:
        if not self.is_enabled():
            self.waiting = self.busy_since = None
            self._set(last_result="off")
            return self.interval()
        if self.waiting is None:
            now = self.clock()
            self._set(last_check=now)
            try:
                release = self.fetch()
                tag = release["tag"]
                latest = updater.plain_version(tag)
                if not updater.is_prerelease(tag):
                    self._set(latest_release=latest)
                if updater.is_prerelease(tag):
                    result = f"latest {latest} is a pre-release; not installed"
                    newer = False
                else:
                    newer = updater.version_tuple(tag) > updater.version_tuple(self.version)
                    result = f"{latest} available" if newer else f"up to date ({self.version}; latest {latest})"
            except Exception as exc:
                return self._fail("check", exc)
            self.failures = 0
            try:
                kept = self.sync(now)       # rollbacks and manual downgrades; drops what is reached
            except Exception:
                log.exception("auto-update: could not read the last update")
                kept = settings()
            held = self.held_back(latest, now, kept) if newer else ""
            if held:
                self._set(last_result=f"{latest} not installed: {held}", last_error=None)
                log.info("auto-update: %s not installed: %s", latest, held)
                return self.interval()
            self._set(last_result=result, last_error=None)
            if not newer:
                self.guard_refused = None
                return self.interval()
            log.info("auto-update: %s available (running %s)", latest, self.version)
            self.waiting, self.busy_since = latest, now
        return self._try_install()

    # --- releases held back -------------------------------------------------
    def sync(self, now: float | None = None) -> dict:
        """Bring auto_update.json up to date with update.json: a rollback adds its
        release to ``failed``; a manual update to an older version (running now)
        sets ``hold``. Entries the running version has reached are dropped."""
        now = self.clock() if now is None else now
        try:
            state = self.update_state() or {}
        except Exception:
            state = {}
        data = settings()
        failed = dict(data.get("failed") or {})
        hold = data.get("hold")
        mine = updater.version_tuple(self.version)
        changed = False
        rollback = updater.last_rollback(state)
        to = rollback.get("to")
        if to and self._newer(to, mine):
            key = updater.plain_version(to)
            entry = failed.get(key) or {}
            stamp = str(rollback.get("at") or state.get("at") or "")
            if entry.get("rollback_at") != stamp:
                failed[key] = {"count": int(entry.get("count") or 0) + 1, "at": now,
                               "rollback_at": stamp,
                               "reason": str(rollback.get("reason") or "")[:300]}
                changed = True
        if (state.get("state") in ("pending", "confirmed") and not state.get("auto")
                and state.get("to") and state.get("from")
                and updater.version_tuple(state["to"]) == mine
                and self._newer(state["from"], mine)):
            left = updater.plain_version(state["from"])
            if not hold or self._newer(left, updater.version_tuple(hold.get("above") or "0")):
                hold = {"above": left, "to": self.version, "at": state.get("at")}
                changed = True
        for key in [k for k in failed if not self._newer(k, mine)]:
            failed.pop(key)
            changed = True
        if hold and not self._newer(hold.get("above") or "0", mine):
            hold = None
            changed = True
        if changed:
            try:
                data = save_settings(failed=failed or None, hold=hold)
            except OSError:
                log.exception("auto-update: could not save auto_update.json")
                data = {**data, "failed": failed, "hold": hold}
        return data

    @staticmethod
    def _newer(version, than: tuple) -> bool:
        try:
            return updater.version_tuple(version) > than
        except updater.UpdateError:
            return False

    def held_back(self, latest: str, now: float, data: dict | None = None) -> str:
        """Why ``latest`` (newer than this version) is not installed now; empty when it may be."""
        data = self.sync(now) if data is None else data
        hold = data.get("hold")
        if hold and not self._newer(latest, updater.version_tuple(hold.get("above") or "0")):
            return (f"paused after the manual change to {hold.get('to')} until a release "
                    f"newer than {hold.get('above')} appears")
        entry = (data.get("failed") or {}).get(latest)
        if entry:
            retry = retry_at(entry)
            if now < retry:
                return (f"it was rolled back on this device; skipped until a newer release, "
                        f"or retried after {_iso(retry)}")
        return ""

    def _try_install(self) -> float | None:
        now = self.clock()
        why = self.busy()
        if why:
            if now - (self.busy_since or now) >= BUSY_MAX_S:
                self._set(last_result=(f"{self.waiting} not installed: busy for "
                                       f"{BUSY_MAX_S / 3600:.0f} h; trying at the next check"))
                self.waiting = self.busy_since = None
                return self.interval()
            self._set(last_result=f"{self.waiting} waiting for idle ({why})")
            return BUSY_RETRY_S
        try:
            refused = self.guard()
        except Exception as exc:
            refused = f"refused: the guard check failed ({type(exc).__name__}: {exc})"
        self.guard_refused = refused or None
        if refused:
            self._set(last_result=f"{self.waiting} not installed: {refused}", last_error=None)
            log.info("auto-update: %s not installed: %s", self.waiting, refused)
            self.waiting = self.busy_since = None
            return self.interval()
        try:
            result = self.install()
        except updater.Busy as exc:
            self._set(last_result=f"{self.waiting} waiting for idle ({exc})")
            return BUSY_RETRY_S
        except Exception as exc:
            return self._fail("install", exc)
        if result.get("updated"):
            self.failures = 0
            self.done = True
            self._set(last_result=f"installing {result.get('to')}; restarting", last_error=None)
            log.info("auto-update: installing %s", result.get("to"))
            return None
        if result.get("in_progress"):
            self._set(last_result=f"{self.waiting} waiting: {result.get('note')}")
            return BUSY_RETRY_S
        self.failures = 0
        self._set(last_result=result.get("note") or "not installed", last_error=None)
        self.waiting = self.busy_since = None
        return self.interval()

    # --- the thread ---------------------------------------------------------
    def start_schedule(self) -> None:
        try:
            self.sync()         # a rollback or manual downgrade shows in status() at once
        except Exception:
            log.exception("auto-update: could not read the last update")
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

    def latest(self) -> str | None:
        with self._lock:
            return self.status.get("latest_release")

    def snapshot(self) -> dict:
        with self._lock:
            status = dict(self.status)
        out = {"last_check": _iso(status["last_check"]), "next_check": _iso(status["next_check"]),
               "last_result": status["last_result"], "last_error": status["last_error"],
               "failures": self.failures}
        if self.guard_refused:
            out["guard_refused"] = self.guard_refused
        return out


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
    elif _loop is not None and _loop.guard_refused:
        out["off_by"] = "guard"
    data = settings()
    if data.get("hold"):
        hold = data["hold"]
        out["paused"] = (f"after the manual change to {hold.get('to')}: until a release newer "
                         f"than {hold.get('above')} appears")
    if data.get("failed"):
        out["skipped"] = {tag: {"rolled_back": entry.get("count"), "reason": entry.get("reason"),
                                "retry_after": _iso(retry_at(entry))}
                          for tag, entry in data["failed"].items()}
    out["running"] = running()
    if _loop is not None:
        out.update(_loop.snapshot())
    else:
        out.update(last_check=None, next_check=None, last_result=None, last_error=None)
    return out


APP_UPDATES = "the app updates itself (no daemon auto-update here)"


def version_info(android: bool = False) -> dict:
    """device.health version_info, the same keys on every platform: the running version,
    whether it is a pre-release, the newest final release the last check saw (None
    before a check; no network call here), the channel (pre-release builds are on
    "prerelease", else "release"; auto-update only ever installs final releases) and
    whether automatic updates are on and, if not, why."""
    pre = updater.is_prerelease(__version__)
    out = {"current": __version__, "prerelease": pre,
           "latest_release": _loop.latest() if _loop is not None and not android else None,
           "channel": "prerelease" if pre else "release"}
    if android:
        out.update(auto_update_enabled=False, auto_update_off_by=APP_UPDATES)
        return out
    st = status()
    out.update(auto_update_enabled=bool(st.get("enabled")), auto_update_off_by=st.get("off_by"))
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
        save_settings(enabled=on)
        if on and not was and _loop is not None:
            _loop.poke()            # check soon instead of at the old schedule
        log.info("automatic updates turned %s", "on" if on else "off")
    out = status()
    if env_off() and params.get("enabled"):
        out["note"] = f"{ENV}=0 in the daemon's environment keeps it off"
    return out


OPERATIONS = {"device.auto_update": run_auto_update}
