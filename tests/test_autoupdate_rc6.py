"""Auto-update review fixes: rolled-back releases, the lock, idle before restart,
the guard, manual downgrades, a helper that cannot start, leftovers spared."""

import json
import subprocess
import sys
import threading
import time

import pytest

from musegadget import activity, autoupdate, config, update_helper, updater
from tests.test_autoupdate import Clock, make_loop, release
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


def rolled_back(to="0.2.11", frm="0.2.10", at="2026-12-20T10:00:00+0800", auto=True):
    return {"state": "rolled_back", "from": frm, "to": to, "auto": auto, "reason": "exited",
            "rollback": {"kind": "exited", "reason": "the new version exited", "from": frm,
                         "to": to, "at": at}}


# --- 1. a rolled-back release is not installed again ------------------------------------

def test_rolled_back_release_is_skipped_then_retried_after_a_day_doubling():
    clock, installs = Clock(), []
    state = {"now": rolled_back()}
    loop = make_loop(clock, tag="v0.2.11", version="0.2.10", installs=installs,
                     guard=lambda: "", update_state=lambda: state["now"])
    assert loop.tick() == autoupdate.INTERVAL_S and not installs
    assert "rolled back" in loop.status["last_result"]
    saved = config.load_json(autoupdate.SETTINGS_FILE)["failed"]["0.2.11"]
    assert saved["count"] == 1
    out = autoupdate.status()
    assert "0.2.11" in out["skipped"] and out["skipped"]["0.2.11"]["rolled_back"] == 1
    clock.advance(23 * 3600)
    assert loop.tick() == autoupdate.INTERVAL_S and not installs      # same rollback: not counted again
    assert config.load_json(autoupdate.SETTINGS_FILE)["failed"]["0.2.11"]["count"] == 1
    clock.advance(3600)
    assert loop.tick() is None and len(installs) == 1                 # 24 h later: one retry
    # The retry rolls back too: 48 h now.
    state["now"] = rolled_back(at="2026-12-21T10:00:00+0800")
    again = make_loop(clock, tag="v0.2.11", version="0.2.10", installs=installs,
                      guard=lambda: "", update_state=lambda: state["now"])
    assert again.tick() == autoupdate.INTERVAL_S
    assert config.load_json(autoupdate.SETTINGS_FILE)["failed"]["0.2.11"]["count"] == 2
    clock.advance(47 * 3600)
    assert again.tick() == autoupdate.INTERVAL_S and len(installs) == 1
    clock.advance(3600)
    again.done = False
    assert again.tick() is None and len(installs) == 2


def test_a_newer_release_than_the_rolled_back_one_installs():
    clock, installs = Clock(), []
    loop = make_loop(clock, tag="v0.2.12", version="0.2.10", installs=installs,
                     guard=lambda: "", update_state=lambda: rolled_back())
    assert loop.tick() is None and installs


def test_previous_rollback_counts_and_reaching_the_version_clears_it():
    clock, installs = Clock(), []
    pending = {"state": "confirmed", "from": "0.2.9", "to": "0.2.10",
               "previous_rollback": rolled_back()["rollback"]}
    loop = make_loop(clock, tag="v0.2.11", version="0.2.10", installs=installs,
                     guard=lambda: "", update_state=lambda: pending)
    assert loop.tick() == autoupdate.INTERVAL_S and not installs
    later = make_loop(clock, tag="v0.2.11", version="0.2.11", update_state=lambda: {},
                      guard=lambda: "")
    later.tick()
    assert "failed" not in (config.load_json(autoupdate.SETTINGS_FILE) or {})


def test_enabled_setting_keeps_the_failed_list():
    autoupdate.save_settings(failed={"0.2.11": {"count": 1, "at": time.time()}})
    autoupdate.run_auto_update({"enabled": False})
    data = config.load_json(autoupdate.SETTINGS_FILE)
    assert data["enabled"] is False and "0.2.11" in data["failed"]


# --- 2. status does not wait for a check or an install --------------------------------

def test_snapshot_and_poke_do_not_wait_for_the_install():
    clock = Clock()
    entered, release_install = threading.Event(), threading.Event()

    def install():
        entered.set()
        release_install.wait(5)
        return {"updated": True, "to": "0.2.11"}
    loop = autoupdate.Loop(clock=clock, rng=lambda a, b: 0.0, fetch=lambda: release("v0.2.11"),
                           install=install, busy=lambda: "", version="0.2.10",
                           guard=lambda: "", update_state=lambda: {})
    worker = threading.Thread(target=loop.tick)
    worker.start()
    assert entered.wait(5)
    started = time.monotonic()
    snap = loop.snapshot()
    loop.poke(60)
    assert time.monotonic() - started < 0.5
    assert snap["last_check"] is not None
    release_install.set()
    worker.join(5)
    assert loop.done


# --- 3. idle again before files are replaced ------------------------------------------

def test_wait_until_idle_polls_then_gives_up():
    clock, slept = Clock(0.0), []
    answers = iter(["running input.sequence", "running input.sequence", ""])
    updater.wait_until_idle(busy=lambda: next(answers), clock=clock,
                            sleep=lambda s: slept.append(s) or clock.advance(s))
    assert len(slept) == 2
    with pytest.raises(updater.Busy):
        updater.wait_until_idle(busy=lambda: "running ui.act", clock=clock,
                                sleep=lambda s: clock.advance(s), seconds=60)


def test_wait_until_idle_uses_activity():
    with activity.command("input.sequence"):
        with pytest.raises(updater.Busy):
            updater.wait_until_idle(seconds=0, sleep=lambda s: None)
    activity.reset()
    updater.wait_until_idle(seconds=0)


def test_busy_install_waits_like_busy_and_changes_nothing():
    clock = Clock()

    def install():
        raise updater.Busy("still busy after 10 min (running input.sequence); nothing was changed")
    loop = autoupdate.Loop(clock=clock, rng=lambda a, b: 0.0, fetch=lambda: release("v0.2.11"),
                           install=install, busy=lambda: "", version="0.2.10",
                           guard=lambda: "", update_state=lambda: {})
    assert loop.tick() == autoupdate.BUSY_RETRY_S and loop.failures == 0
    assert "waiting for idle" in loop.status["last_result"] and loop.waiting == "0.2.11"


@pytest.fixture
def program(tmp_path, monkeypatch):
    program = tmp_path / "program"
    (program / "musegadget").mkdir(parents=True)
    (program / "windaemon.py").write_text("old daemon")
    (program / "requirements.txt").write_text("pyusb\n")
    monkeypatch.setattr(updater, "program_dir", lambda: program)
    monkeypatch.setattr(updater, "__version__", "0.1.0")
    return program


def ok_run(args, cwd, timeout):
    return subprocess.CompletedProcess(args, 0, "", "")


def test_auto_update_waits_for_idle_before_replacing_files(program):
    seen = []

    def wait_idle():
        seen.append((program / "windaemon.py").read_text())
        raise updater.Busy("busy")
    with pytest.raises(updater.Busy):
        updater.update({}, get=fake_get(make_zip(RELEASE_FILES)), run=ok_run,
                       restart=lambda h: None, auto=True, wait_idle=wait_idle)
    assert seen == ["old daemon"] and (program / "windaemon.py").read_text() == "old daemon"
    assert updater.read_state().get("state") != "pending"
    calls = []
    out = updater.update({}, get=fake_get(make_zip(RELEASE_FILES)), run=ok_run,
                         restart=lambda h: None, auto=True, wait_idle=lambda: calls.append(1))
    assert out["updated"] and calls == [1]


def test_manual_update_does_not_wait_for_idle(program):
    with activity.command("device.update"):
        out = updater.update({}, get=fake_get(make_zip(RELEASE_FILES)), run=ok_run,
                             restart=lambda h: None)
    assert out["updated"]


# --- 4. the owner's guard ------------------------------------------------------------

def test_guard_refusal_skips_the_install_and_shows_off_by_guard():
    clock, installs = Clock(), []
    loop = make_loop(clock, tag="v0.2.11", version="0.2.10", installs=installs,
                     guard=lambda: "refused by the owner's guard: ask first",
                     update_state=lambda: {})
    assert loop.tick() == autoupdate.INTERVAL_S and not installs
    assert "ask first" in loop.status["last_result"]
    autoupdate._loop = loop
    out = autoupdate.status()
    assert out["off_by"] == "guard" and "ask first" in out["guard_refused"]


def test_guard_refusal_runs_the_owners_program(state):
    state.mkdir(parents=True, exist_ok=True)
    script = state / "guard.py"
    script.write_text("import json, sys\nreq = json.load(sys.stdin)\n"
                      "print('saw', req['command'], req['params'])\n"
                      "sys.exit(0 if req['params'].get('auto') is None else 3)\n")
    (state / "guard.json").write_text(json.dumps({"exec": [sys.executable, str(script)],
                                                   "commands": ["device.update"]}))
    refused = autoupdate.guard_refusal()
    assert refused.startswith("refused by the owner's guard") and "'auto': True" in refused
    (state / "guard.json").write_text(json.dumps({"exec": [sys.executable, str(script)],
                                                   "commands": ["system.run"]}))
    assert autoupdate.guard_refusal() == ""


def test_no_guard_allows(state):
    assert autoupdate.guard_refusal() == ""


# --- 6. a manual downgrade pauses auto-update -----------------------------------------

def test_manual_downgrade_pauses_until_a_newer_release():
    clock, installs = Clock(), []
    downgraded = {"state": "confirmed", "from": "0.2.11", "to": "0.2.9", "reported": True}
    loop = make_loop(clock, tag="v0.2.11", version="0.2.9", installs=installs,
                     guard=lambda: "", update_state=lambda: downgraded)
    assert loop.tick() == autoupdate.INTERVAL_S and not installs
    assert "paused" in loop.status["last_result"]
    assert "0.2.11" in autoupdate.status()["paused"]
    newer = make_loop(clock, tag="v0.2.12", version="0.2.9", installs=installs,
                      guard=lambda: "", update_state=lambda: downgraded)
    assert newer.tick() is None and installs


def test_auto_or_upgrade_does_not_pause():
    clock, installs = Clock(), []
    for state in ({"state": "confirmed", "from": "0.2.8", "to": "0.2.9"},
                  {"state": "rolled_back", "from": "0.2.9", "to": "0.2.10rc1"}):
        loop = make_loop(clock, tag="v0.2.11", version="0.2.9", installs=installs,
                         guard=lambda: "", update_state=lambda s=state: s)
        assert loop.tick() is None
    assert len(installs) == 2 and "hold" not in (config.load_json(autoupdate.SETTINGS_FILE) or {})


def test_hold_survives_a_later_manual_update_below_it_and_clears_at_it():
    clock = Clock()
    loop = make_loop(clock, tag="v0.2.11", version="0.2.9", guard=lambda: "",
                     update_state=lambda: {"state": "confirmed", "from": "0.2.11", "to": "0.2.9"})
    loop.tick()
    mid = make_loop(clock, tag="v0.2.11", version="0.2.10", guard=lambda: "",
                    update_state=lambda: {"state": "confirmed", "from": "0.2.9", "to": "0.2.10"})
    assert mid.tick() == autoupdate.INTERVAL_S and "paused" in mid.status["last_result"]
    top = make_loop(clock, tag="v0.2.11", version="0.2.11", guard=lambda: "",
                    update_state=lambda: {"state": "confirmed", "from": "0.2.10", "to": "0.2.11"})
    top.tick()
    assert "hold" not in (config.load_json(autoupdate.SETTINGS_FILE) or {})


# --- 7. the helper cannot be started --------------------------------------------------

def test_auto_helper_failure_restores_files_and_backs_off(program, monkeypatch):
    def popen(*a, **k):
        raise OSError(13, "Access is denied")
    monkeypatch.setattr(updater.subprocess, "Popen", popen)
    exits = []
    monkeypatch.setattr(updater, "_exit_soon", lambda: exits.append(1))
    get = fake_get(make_zip(RELEASE_FILES))
    loop = autoupdate.Loop(clock=Clock(), rng=lambda a, b: 0.0, busy=lambda: "",
                           fetch=lambda: updater.fetch_release(None, get=get),
                           install=lambda: updater.update({}, get=get, run=ok_run, auto=True,
                                                          wait_idle=lambda: None),
                           version="0.1.0", guard=lambda: "", update_state=lambda: {})
    assert loop.tick() == autoupdate.BACKOFF_START_S and not loop.done
    assert "update helper" in loop.status["last_error"] and not exits
    assert (program / "windaemon.py").read_text() == "old daemon"
    state = updater.read_state()
    assert state["state"] == "failed" and "nothing changed" in state["reason"]


def test_manual_helper_failure_restores_files(program, monkeypatch):
    def popen(*a, **k):
        raise OSError(13, "Access is denied")
    monkeypatch.setattr(updater.subprocess, "Popen", popen)
    monkeypatch.setattr(updater, "_exit_process", lambda: pytest.fail("must not exit"))
    timers = []

    class Timer:
        def __init__(self, delay, fn):
            timers.append(fn)
            self.daemon = True

        def start(self):
            pass
    monkeypatch.setattr(updater.threading, "Timer", Timer)
    out = updater.update({}, get=fake_get(make_zip(RELEASE_FILES)), run=ok_run)
    assert out["updated"]
    timers[0]()
    assert (program / "windaemon.py").read_text() == "old daemon"
    assert updater.read_state()["state"] == "failed"


def test_auto_restart_starts_the_helper_then_exits(program, monkeypatch):
    started, exits = [], []
    monkeypatch.setattr(updater.subprocess, "Popen", lambda args, **k: started.append(args))
    monkeypatch.setattr(updater, "_exit_soon", lambda: exits.append(1))
    out = updater.update({}, get=fake_get(make_zip(RELEASE_FILES)), run=ok_run, auto=True,
                         wait_idle=lambda: None)
    assert out["updated"] and len(started) == 1 and exits == [1]
    assert updater.read_state()["state"] == "pending"


# --- 5. auto updates leave the owner's programs open ----------------------------------

OLD, CHROME, RENDERER, PYCHILD = 4100, 4200, 4300, 4500


def test_auto_kill_spares_non_python_leftovers(monkeypatch):
    table = {OLD: 1, CHROME: OLD, RENDERER: CHROME, PYCHILD: OLD}
    exes = {OLD: r"C:\Python312\pythonw.exe", CHROME: r"C:\Program Files\Google\Chrome\chrome.exe",
            RENDERER: r"C:\Program Files\Google\Chrome\chrome.exe",
            PYCHILD: r"C:\Python312\python.exe"}
    killed = []
    monkeypatch.setattr(update_helper, "process_table", lambda: table)
    monkeypatch.setattr(update_helper, "alive", lambda pid: True)
    monkeypatch.setattr(update_helper, "process_exe", lambda pid: exes.get(pid, ""))
    monkeypatch.setattr(update_helper, "_terminate", killed.append)
    monkeypatch.setattr(update_helper, "_spare_others", True)
    assert set(update_helper.kill(OLD)) == {OLD, PYCHILD} and set(killed) == {OLD, PYCHILD}
    killed.clear()
    monkeypatch.setattr(update_helper, "_spare_others", False)      # manual: the whole tree
    assert set(update_helper.kill(OLD)) == {OLD, CHROME, RENDERER, PYCHILD}


def test_unknown_executable_counts_as_the_daemons(monkeypatch):
    monkeypatch.setattr(update_helper, "process_exe", lambda pid: "")
    assert update_helper.daemon_process(1)
    monkeypatch.setattr(update_helper, "process_exe", lambda pid: "/usr/bin/python3.11")
    assert update_helper.daemon_process(1)
    monkeypatch.setattr(update_helper, "process_exe", lambda pid: "/opt/google/chrome/chrome")
    assert not update_helper.daemon_process(1)


def test_helper_run_sets_the_mode_from_the_state(tmp_path, monkeypatch):
    path = tmp_path / "update.json"
    update_helper.write(path, {"state": "applying", "auto": True, "old_pid": 0})
    monkeypatch.setattr(update_helper, "wait_gone", lambda *a, **k: True)
    monkeypatch.setattr(update_helper, "roll_back", lambda *a, **k: "rolled_back")
    monkeypatch.setattr(update_helper, "_spare_others", False)
    update_helper.run(path)
    assert update_helper._spare_others is True
    update_helper.write(path, {"state": "applying", "old_pid": 0})
    update_helper.run(path)
    assert update_helper._spare_others is False


def test_process_exe_of_this_process():
    assert update_helper.process_exe(__import__("os").getpid())
