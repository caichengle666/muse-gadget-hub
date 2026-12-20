"""Automatic updates: schedule, idle gating, pre-releases, opt-out, backoff, shutdown."""

import json
import subprocess
import threading
import time

import pytest

from musegadget import activity, autoupdate, config, updater
from musegadget.executor import Executor
from tests.test_updater import RELEASE_FILES, fake_get, make_zip


@pytest.fixture(autouse=True)
def clean(tmp_path, monkeypatch):
    monkeypatch.setenv("MUSEGADGET_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.delenv(autoupdate.ENV, raising=False)
    activity.reset()
    yield
    autoupdate.stop(timeout=2)
    autoupdate._loop = None
    activity.reset()


class Clock:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t

    def advance(self, seconds):
        self.t += seconds


def release(tag):
    return {"tag": tag, "name": tag, "asset": "x.zip", "notes": "", "published": None,
            "url": "https://dl/zip", "size": 0, "digest": ""}


def make_loop(clock, *, tag="v0.2.10", version="0.2.10rc2", busy=lambda: "", installs=None,
              fetch=None, result=None, rng=lambda a, b: 0.0, is_enabled=lambda: True, **kw):
    installs = [] if installs is None else installs

    def install():
        installs.append(clock())
        return result if result is not None else {"updated": True, "to": updater.plain_version(tag)}
    return autoupdate.Loop(clock=clock, rng=rng, fetch=fetch or (lambda: release(tag)),
                           install=install, busy=busy, version=version, is_enabled=is_enabled, **kw)


# --- versions ------------------------------------------------------------------

def test_rc_orders_before_final_and_never_downgrades():
    vt = updater.version_tuple
    assert vt("0.2.10rc2") < vt("0.2.10") < vt("0.2.10.1") < vt("0.2.11rc1")
    assert vt("0.2.9") < vt("0.2.10rc1") < vt("0.2.10rc2")
    assert updater.is_prerelease("v0.2.10rc2") and not updater.is_prerelease("v0.2.10")


def test_rc_device_takes_the_final_release():
    clock, installs = Clock(), []
    loop = make_loop(clock, tag="v0.2.10", version="0.2.10rc2", installs=installs)
    assert loop.tick() is None and installs and loop.done


def test_older_final_release_is_not_installed():
    clock, installs = Clock(), []
    loop = make_loop(clock, tag="v0.2.9", version="0.2.10rc2", installs=installs)
    assert loop.tick() == autoupdate.INTERVAL_S
    assert not installs and "up to date" in loop.status["last_result"]


def test_prerelease_is_skipped():
    clock, installs = Clock(), []
    loop = make_loop(clock, tag="v0.2.11rc1", version="0.2.10", installs=installs)
    assert loop.tick() == autoupdate.INTERVAL_S
    assert not installs and "pre-release" in loop.status["last_result"]


# --- schedule --------------------------------------------------------------------

def test_first_check_after_ten_minutes_then_every_six_hours_with_jitter():
    clock = Clock()
    loop = make_loop(clock, tag="v0.2.9", rng=lambda a, b: b)     # the top of each jitter
    loop.start_schedule()
    assert loop.due - clock() == autoupdate.FIRST_CHECK_S + autoupdate.FIRST_JITTER_S
    assert 480 <= autoupdate.FIRST_CHECK_S - autoupdate.FIRST_JITTER_S
    assert loop.tick() == pytest.approx(6 * 3600 * 1.1)
    low = make_loop(clock, tag="v0.2.9", rng=lambda a, b: a)
    assert low.tick() == pytest.approx(6 * 3600 * 0.9)


def test_run_loop_with_fake_clock_checks_on_schedule():
    clock, checks = Clock(), []

    def fetch():
        checks.append(clock())
        return release("v0.2.9")
    loop = make_loop(clock, fetch=fetch)
    stop = threading.Event()

    def wait(seconds):
        clock.advance(seconds)
        if len(checks) >= 3:
            stop.set()
        return stop.is_set()
    start = clock()
    loop.run(stop, wait=wait)
    assert [round(c - start) for c in checks] == [600, 600 + 6 * 3600, 600 + 12 * 3600]


def test_loop_ends_after_installing():
    clock = Clock()
    loop = make_loop(clock)
    stop = threading.Event()
    waits = []

    def wait(seconds):
        waits.append(seconds)
        clock.advance(seconds)
        return False
    loop.run(stop, wait=wait)
    assert loop.done and sum(waits) == pytest.approx(600)
    assert loop.status["next_check"] is None


# --- idle gating -------------------------------------------------------------------

def test_busy_retries_every_ten_minutes_then_installs():
    clock, installs = Clock(), []
    state = {"busy": "running input.sequence"}
    loop = make_loop(clock, busy=lambda: state["busy"], installs=installs)
    assert loop.tick() == autoupdate.BUSY_RETRY_S
    assert "waiting for idle" in loop.status["last_result"] and not installs
    clock.advance(600)
    assert loop.tick() == autoupdate.BUSY_RETRY_S
    state["busy"] = ""
    clock.advance(600)
    assert loop.tick() is None and len(installs) == 1


def test_busy_for_a_day_gives_up_until_next_cycle():
    clock, installs, fetches = Clock(), [], []

    def fetch():
        fetches.append(1)
        return release("v0.2.10")
    loop = make_loop(clock, busy=lambda: "a command ran 3 s ago", installs=installs, fetch=fetch)
    delays = []
    for _ in range(200):
        delay = loop.tick()
        delays.append(delay)
        if delay != autoupdate.BUSY_RETRY_S:
            break
        clock.advance(delay)
    assert delays[-1] == autoupdate.INTERVAL_S and len(delays) == 24 * 6 + 1
    assert not installs and len(fetches) == 1 and loop.waiting is None
    assert "busy for 24 h" in loop.status["last_result"]


def test_update_already_in_progress_counts_as_busy():
    clock = Clock()
    loop = make_loop(clock, result={"updated": False, "in_progress": True,
                                    "note": updater.IN_PROGRESS})
    assert loop.tick() == autoupdate.BUSY_RETRY_S and loop.waiting == "0.2.10"


def test_activity_tracks_in_flight_and_quiet_period():
    clock = Clock(100.0)
    assert activity.idle(clock=clock)
    with activity.command("input.sequence", clock=clock):
        assert "input.sequence" in activity.busy(clock=clock)
    assert "ran 0 s ago" in activity.busy(clock=clock)
    clock.advance(299)
    assert not activity.idle(clock=clock)
    clock.advance(2)
    assert activity.idle(clock=clock)
    with activity.command("device.health", clock=clock):    # passive: in flight only
        assert not activity.idle(clock=clock)
    assert activity.idle(clock=clock)


def test_activity_probes_input_lock_and_stuck_code_run():
    from musegadget import inputlock
    with inputlock.held("input.sequence"):
        assert activity.busy() == "input active"
    activity.set_probe("code.run", lambda: {"in": "ui.find", "seconds": 40})
    assert activity.busy() == "code.run active"
    activity.set_probe("code.run", None)
    assert activity.idle()


def test_executor_dispatch_marks_activity(state):
    executor = Executor(windows=False, desktop=False)
    seen = []
    executor._handlers["test.probe"] = lambda p: seen.append(activity.in_flight()) or {}
    executor.builtins = {**executor.builtins, "test.probe": {}}
    executor.run("test.probe", {})
    assert seen == [["test.probe"]]
    assert activity.in_flight() == [] and not activity.idle()


# --- failures and shutdown -------------------------------------------------------------

def test_failure_backoff_doubles_to_a_day_and_resets():
    clock = Clock()
    state = {"fail": True}

    def fetch():
        if state["fail"]:
            raise updater.UpdateError("could not reach GitHub: timed out")
        return release("v0.2.9")
    loop = make_loop(clock, fetch=fetch)
    delays = [loop.tick() for _ in range(7)]
    assert delays == [3600, 7200, 14400, 28800, 57600, 86400, 86400]
    assert loop.status["last_result"] == "error"
    assert "timed out" in loop.status["last_error"]
    state["fail"] = False
    assert loop.tick() == autoupdate.INTERVAL_S
    assert loop.failures == 0 and loop.status["last_error"] is None


def test_install_failure_backs_off():
    clock = Clock()

    def install():
        raise updater.UpdateError("download failed: reset")
    loop = autoupdate.Loop(clock=clock, rng=lambda a, b: 0.0, fetch=lambda: release("v0.2.10"),
                           install=install, busy=lambda: "", version="0.2.10rc2")
    assert loop.tick() == 3600 and "install: download failed" in loop.status["last_error"]
    assert loop.waiting is None


def test_unexpected_error_does_not_kill_the_loop():
    clock = Clock()
    loop = make_loop(clock)
    loop.tick = lambda: (_ for _ in ()).throw(RuntimeError("boom"))
    stop = threading.Event()
    calls = []

    def wait(seconds):
        calls.append(seconds)
        clock.advance(seconds)
        if len(calls) > 5:
            stop.set()
        return stop.is_set()
    loop.run(stop, wait=wait)
    assert loop.due - clock() <= autoupdate.BACKOFF_START_S


def test_thread_stops_cleanly_on_shutdown(state):
    loop = autoupdate.Loop(fetch=lambda: pytest.fail("no check before 10 min"))
    assert autoupdate.start(loop) is True and autoupdate.running()
    started = time.monotonic()
    autoupdate.stop(timeout=5)
    assert not autoupdate.running() and time.monotonic() - started < 3


# --- opt-out --------------------------------------------------------------------------

def test_env_opt_out_does_not_start(state, monkeypatch):
    monkeypatch.setenv(autoupdate.ENV, "0")
    assert autoupdate.start() is False and not autoupdate.running()
    out = autoupdate.status()
    assert out["enabled"] is False and out["off_by"] == "MUSEGADGET_AUTO_UPDATE=0"
    assert "keeps it off" in autoupdate.run_auto_update({"enabled": True})["note"]


def test_setting_persists_and_skips_checks(state):
    assert autoupdate.run_auto_update({})["enabled"] is True        # default on
    out = autoupdate.run_auto_update({"enabled": False})
    assert out["enabled"] is False and out["off_by"] == "device.auto_update"
    assert json.loads((state / autoupdate.SETTINGS_FILE).read_text()) == {"enabled": False}
    clock, fetches = Clock(), []
    loop = make_loop(clock, fetch=lambda: fetches.append(1) or release("v0.2.10"),
                     is_enabled=autoupdate.enabled)
    assert loop.tick() == autoupdate.INTERVAL_S and not fetches
    assert loop.status["last_result"] == "off"
    autoupdate._loop = loop
    autoupdate.run_auto_update({"enabled": "true"})
    assert config.load_json(autoupdate.SETTINGS_FILE) == {"enabled": True}
    assert loop.due - clock() == autoupdate.FIRST_CHECK_S       # checked again soon
    with pytest.raises(updater.UpdateError):
        autoupdate.run_auto_update({"enabled": "maybe"})


def test_command_and_health(state):
    executor = Executor(windows=False, desktop=False)
    assert "device.auto_update" in executor.builtins
    assert len(executor.builtins["device.auto_update"]["description"]) < 250
    out = executor.run("device.auto_update", {"enabled": False})
    assert out["ok"] and out["payload"]["enabled"] is False
    health = executor.run("device.health", {})["payload"]["auto_update"]
    assert set(health) >= {"enabled", "last_check", "next_check", "last_result", "last_error"}


# --- through the real updater ----------------------------------------------------------

def test_auto_flag_recorded_and_reported(state, tmp_path, monkeypatch):
    program = tmp_path / "program"
    (program / "musegadget").mkdir(parents=True)
    (program / "windaemon.py").write_text("old daemon")
    (program / "requirements.txt").write_text("pyusb\n")
    monkeypatch.setattr(updater, "program_dir", lambda: program)
    monkeypatch.setattr(updater, "__version__", "0.2.0rc1")
    get = fake_get(make_zip(RELEASE_FILES), tag="v0.2.0")
    run = lambda args, cwd, timeout: subprocess.CompletedProcess(args, 0, "", "")  # noqa: E731
    loop = autoupdate.Loop(clock=Clock(), rng=lambda a, b: 0.0, busy=lambda: "",
                           fetch=lambda: updater.fetch_release(None, get=get),
                           install=lambda: updater.update({}, get=get, run=run,
                                                          restart=lambda h: None, auto=True),
                           version="0.2.0rc1")
    assert loop.tick() is None and "installing 0.2.0" in loop.status["last_result"]
    assert updater.read_state()["auto"] is True
    monkeypatch.setattr(updater, "__version__", "0.2.0")
    sent = []
    updater.on_registered(send=lambda text: sent.append(text) or True)
    assert sent == ["自动更新：已更新到 0.2.0（原来是 0.2.0rc1）。"]
    assert updater.health()["last_update"]["auto"] is True


def test_manual_update_has_no_auto_flag(state, monkeypatch):
    monkeypatch.setattr(updater, "__version__", "0.2.0")
    updater._write_state({"state": "pending", "from": "0.1.0", "to": "0.2.0", "reported": False})
    assert "auto" not in updater.health()["last_update"]
