"""Update and restart fixes: a Running task is not a new daemon, atomic backups,
restore problems reported, early recovery, kill without the helper, restart on
Windows, one pip at a time."""

import errno
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from musegadget import ocr, update_helper, updater
from musegadget.updater import UpdateError

ROOT = Path(__file__).resolve().parent.parent

OLD, CHROME, RENDERER, NEW = 4100, 4200, 4300, 4400


@pytest.fixture
def state_dir(tmp_path, monkeypatch):
    state = tmp_path / "state"
    monkeypatch.setenv("MUSEGADGET_STATE_DIR", str(state))
    return state


@pytest.fixture(autouse=True)
def _reset_helper(monkeypatch):
    monkeypatch.setattr(update_helper, "_started", None)
    monkeypatch.setattr(update_helper, "_state_file", None)
    monkeypatch.setattr(update_helper, "_launch", {})
    monkeypatch.setattr(update_helper, "_old", 0)


# --- 1. a Running task is not a new daemon ------------------------------------------

class World:
    """Fake processes and Task Scheduler: the old daemon's Chrome keeps the task Running."""

    def __init__(self, tmp_path, monkeypatch, state=None):
        self.me = os.getpid()
        self.table = {OLD: 1, self.me: OLD, CHROME: OLD, RENDERER: CHROME}
        self.live = {CHROME, RENDERER, self.me}
        self.runs, self.ended, self.killed, self.popens = [], 0, [], []
        self.start_on_run = None        # a /Run that works writes this pid
        self.state_file = tmp_path / "update.json"
        update_helper.write(self.state_file, state or {
            "state": "pending", "old_pid": OLD, "program_dir": str(tmp_path),
            "backup_dir": str(tmp_path / "b"), "argv": ["pythonw", "windaemon.py"]})
        update_helper._state_file = self.state_file
        m = monkeypatch.setattr
        m(update_helper, "process_table", lambda: dict(self.table))
        m(update_helper, "alive", lambda pid: pid in self.live)
        m(update_helper, "_terminate", self.terminate)
        m(update_helper, "task_exists", lambda: True)
        m(update_helper, "task_state", lambda: "Running" if self.task_running() else "Ready")
        m(update_helper, "_quiet", self.quiet)
        m(update_helper, "VERIFY_S", 0)
        m(update_helper.subprocess, "Popen", self.popen)

    def task_running(self):
        return bool(self.live - {self.me})

    def terminate(self, pid):
        self.killed.append(pid)
        self.live.discard(pid)

    def quiet(self, argv):
        if "/End" in argv or "stop" in argv:
            self.ended += 1
            return 0
        self.runs.append(argv)
        if self.start_on_run and not (self.live - {self.me}):   # IgnoreNew: only when idle
            self.live.add(self.start_on_run)
            data = update_helper.read(self.state_file)
            data["started_pid"] = self.start_on_run
            update_helper.write(self.state_file, data)
        return 0

    def popen(self, argv, **kw):
        self.popens.append(argv)

        class P:
            pid = 9999

            def poll(self):
                return None
        return P()


def test_running_task_held_by_old_leftovers_is_ended_and_run_again(tmp_path, monkeypatch):
    world = World(tmp_path, monkeypatch)
    world.start_on_run = NEW
    state = update_helper.read(world.state_file)
    assert update_helper.launch(state, sleep=lambda s: None) == "task"
    assert len(world.runs) == 2 and world.ended == 1          # ignored, ended, run again
    assert set(world.killed) == {CHROME, RENDERER}             # never the helper itself
    assert update_helper.new_pid({OLD}) == NEW and not world.popens


def test_task_running_without_a_new_pid_is_not_still_starting(tmp_path, monkeypatch):
    world = World(tmp_path, monkeypatch)
    update_helper._old = OLD
    assert update_helper.task_running() is True
    assert update_helper.still_starting() is False             # only the old Chrome
    world.live -= {CHROME, RENDERER}
    world.live.add(NEW)                                        # a new instance, pid not written yet
    assert update_helper.still_starting() is True


def test_the_old_pid_never_counts_as_came_up(tmp_path, monkeypatch):
    world = World(tmp_path, monkeypatch)
    world.live.add(OLD)
    data = update_helper.read(world.state_file)
    data["started_pid"] = OLD
    update_helper.write(world.state_file, data)
    assert update_helper._came_up({OLD}) is False
    data["started_pid"] = NEW                                  # written, but already gone
    update_helper.write(world.state_file, data)
    assert update_helper._came_up({OLD}) is False


def test_leftovers_that_will_not_die_end_in_a_direct_start(tmp_path, monkeypatch):
    world = World(tmp_path, monkeypatch)
    monkeypatch.setattr(update_helper, "_terminate", world.killed.append)   # nothing dies
    state = update_helper.read(world.state_file)
    assert update_helper.launch(state, sleep=lambda s: None) == "process"
    assert len(world.runs) == update_helper.RUN_TRIES and world.popens == [state["argv"]]
    assert update_helper._launch["leftovers_ended"] >= 2


def test_rollback_launch_is_verified_and_falls_back_to_the_process(tmp_path, monkeypatch):
    program, backup = tmp_path / "p", tmp_path / "b"
    program.mkdir()
    backup.mkdir()
    (program / "windaemon.py").write_text("new")
    (backup / "windaemon.py").write_text("old")
    world = World(tmp_path, monkeypatch, state={
        "state": "pending", "old_pid": OLD, "program_dir": str(program), "backup_dir": str(backup),
        "argv": ["pythonw", "windaemon.py"], "started_pid": NEW, "confirm_s": 0})
    world.live.add(NEW)
    calls = []

    def fake_launch(state):          # what the old code did: "task" because Running
        calls.append("launch")
        return "task"
    monkeypatch.setattr(update_helper, "launch", fake_launch)

    def start_process(state):
        calls.append("process")
        data = update_helper.read(world.state_file)
        data["started_pid"] = 5555          # the restored daemon (mark_started)
        update_helper.write(world.state_file, data)
        world.live.add(5555)
        return "process"
    monkeypatch.setattr(update_helper, "start_process", start_process)
    monkeypatch.setattr(update_helper, "START_WAIT_S", 0)
    monkeypatch.setattr(update_helper, "START_WAIT_RUNNING_S", 0)
    assert update_helper.roll_back(world.state_file, "x", "timeout", sleep=lambda s: None) == "rolled_back"
    state = update_helper.read(world.state_file)
    assert calls == ["launch", "process"] and world.ended >= 1
    assert NEW in world.killed and CHROME in world.killed
    assert state["relaunch"]["came_up"] is True and state["relaunch"]["via"] == "process"
    assert state["failed_pids"] == [NEW]
    assert (program / "windaemon.py").read_text() == "old"


def test_restored_version_writes_its_pid_for_the_helper(state_dir, monkeypatch):
    monkeypatch.setattr(updater, "__version__", "0.1.0")
    updater._write_state({"state": "rolled_back", "from": "0.1.0", "to": "0.2.0", "started_pid": None})
    updater.mark_started()
    assert updater.read_state()["started_pid"] == os.getpid()


# --- 2. disk full while backing up ------------------------------------------------------

def _apply_setup(tmp_path):
    program, staging = tmp_path / "program", tmp_path / "staging"
    for folder, tag in ((program, "old"), (staging, "new")):
        (folder / "musegadget").mkdir(parents=True)
        for rel in ("windaemon.py", "musegadget/a.py", "musegadget/b.py"):
            (folder / rel).write_text(f"{tag} {rel}")
    return program, staging, ["windaemon.py", "musegadget/a.py", "musegadget/b.py"]


def test_full_disk_during_backup_leaves_no_partial_file_and_restores_only_full_ones(
        state_dir, tmp_path, monkeypatch):
    program, staging, names = _apply_setup(tmp_path)
    backup = tmp_path / "backup"
    real = update_helper.shutil.copy2

    def copy2(source, target):
        if Path(source).name == "b.py" and "backup" in str(target):
            Path(target).write_text("half")                     # a partial write, then
            raise OSError(errno.ENOSPC, "No space left on device", str(target))
        return real(source, target)
    monkeypatch.setattr(update_helper.shutil, "copy2", copy2)
    with pytest.raises(UpdateError, match="could not back up musegadget/b.py.*nothing changed"):
        updater.apply(staging, names, program, backup)
    assert update_helper.backed_up(backup) == ["windaemon.py", "musegadget/a.py"]
    assert not list(backup.rglob("*.part")) and not (backup / "musegadget" / "b.py").exists()
    for rel in names:
        assert (program / rel).read_text() == f"old {rel}"


def test_restore_ignores_files_not_listed_as_fully_backed_up(tmp_path):
    program, backup = tmp_path / "p", tmp_path / "b"
    program.mkdir()
    update_helper.start_backup(backup)
    (program / "a.py").write_text("new a")
    (program / "b.py").write_text("good b")
    (tmp_path / "src.py").write_text("old a")
    update_helper.backup_file(tmp_path / "src.py", backup, "a.py")
    (backup / "b.py").write_text("partial")                          # never listed
    with open(backup / update_helper.BACKUP_LIST, "a") as handle:
        handle.write("c.p")                                          # a line cut short
    assert update_helper.restore({"program_dir": str(program), "backup_dir": str(backup)}) == []
    assert (program / "a.py").read_text() == "old a" and (program / "b.py").read_text() == "good b"


# --- 3. what could not be put back is reported -------------------------------------------

def test_failed_apply_with_restore_problems_says_partly_restored(state_dir, tmp_path, monkeypatch):
    program, staging, names = _apply_setup(tmp_path)
    real = update_helper.replace_file
    phase = {"restoring": False}

    def flaky(source, target):
        if target.name == "b.py" and not phase["restoring"]:
            phase["restoring"] = True
            raise PermissionError(13, "in use", str(target))
        if phase["restoring"] and target.name == "a.py":
            raise PermissionError(13, "locked", str(target))
        return real(source, target)
    monkeypatch.setattr(update_helper, "replace_file", flaky)
    with pytest.raises(UpdateError) as caught:
        updater.apply(staging, names, program, tmp_path / "backup")
    message = str(caught.value)
    assert "partly restored: 1 files could not be restored (musegadget/a.py" in message
    assert "nothing changed" not in message
    state = updater.read_state()
    assert state["state"] == "failed" and state["restore_problems"][0].startswith("musegadget/a.py")
    assert updater.health()["last_update"]["restore_problems"] == state["restore_problems"]


def test_rollback_report_and_health_mention_restore_problems(state_dir, monkeypatch):
    monkeypatch.setattr(updater, "__version__", "0.1.0")
    updater._write_state({"state": "rolled_back", "from": "0.1.0", "to": "0.2.0", "reason": "r",
                          "reported": False, "restore_problems": ["x.py: locked", "y.py: locked"],
                          "rollback": {"kind": "timeout", "reason": "r"}})
    sent = []
    updater.on_registered(send=lambda text: sent.append(text) or True)
    assert "2 个文件未能恢复" in sent[0] and "x.py: locked" in sent[0]
    health = updater.health()
    assert health["last_rollback"]["restore_problems"] == ["x.py: locked", "y.py: locked"]
    assert health["last_update"]["restore_problems"] == ["x.py: locked", "y.py: locked"]


# --- 4. interrupted update undone before the program loads -------------------------------

def _applying(state_dir, tmp_path):
    program, backup = tmp_path / "p", tmp_path / "b"
    program.mkdir()
    update_helper.start_backup(backup)
    (program / "windaemon.py").write_text("old")
    update_helper.backup_file(program / "windaemon.py", backup, "windaemon.py")
    (program / "windaemon.py").write_text("new, half way")
    state_dir.mkdir(parents=True, exist_ok=True)
    update_helper.write(state_dir / "update.json", {
        "state": "applying", "pid": 999999999, "program_dir": str(program),
        "backup_dir": str(backup), "created": [], "from": "0.1.0", "to": "0.2.0"})
    return program


def test_daemon_undoes_an_interrupted_update_before_anything_else(state_dir, tmp_path, monkeypatch):
    import windaemon
    program = _applying(state_dir, tmp_path)
    restarted = []
    monkeypatch.setattr(windaemon, "restart_process", restarted.append)
    monkeypatch.setattr(windaemon.updater, "mark_started", lambda: pytest.fail("too late"))
    monkeypatch.setattr(windaemon.network, "apply_proxy", lambda *a: pytest.fail("too late"))
    assert windaemon.main(["--no-token-prompt"]) == 0
    assert (program / "windaemon.py").read_text() == "old"
    assert restarted and restarted[0][1].endswith("windaemon.py")
    state = update_helper.read(state_dir / "update.json")
    assert state["state"] == "rolled_back" and state["rollback"]["kind"] == "interrupted"


def test_early_state_dir_matches_config(tmp_path, monkeypatch):
    import windaemon
    monkeypatch.setenv("MUSEGADGET_STATE_DIR", str(tmp_path / "env"))
    assert windaemon.early_state_dir([]) == tmp_path / "env"
    assert windaemon.early_state_dir(["--state-dir", str(tmp_path / "a")]) == tmp_path / "a"
    assert windaemon.early_state_dir([f"--state-dir={tmp_path / 'b'}"]) == tmp_path / "b"


def test_update_helper_needs_only_the_standard_library():
    code = ("import sys, importlib.util; sys.path.insert(0, 'musegadget');"
            "import update_helper;"
            "bad = [m for m in sys.modules if m.startswith(('musegadget', 'psutil'))];"
            "print(bad)")
    done = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True)
    assert done.returncode == 0 and done.stdout.strip() == "[]", done.stderr


def test_early_recovery_runs_before_the_program_imports():
    source = (ROOT / "windaemon.py").read_text(encoding="utf-8")
    assert source.index("recover_interrupted_update(early_state_dir") < source.index("from musegadget import")


# --- 5. kill the old tree, never the helper ----------------------------------------------

def test_kill_spares_the_helper_and_what_it_started(monkeypatch):
    me = os.getpid()
    table = {OLD: 1, me: OLD, CHROME: OLD, RENDERER: CHROME, 7777: me}
    killed = []
    monkeypatch.setattr(update_helper, "process_table", lambda: table)
    monkeypatch.setattr(update_helper, "alive", lambda pid: True)
    monkeypatch.setattr(update_helper, "_terminate", killed.append)
    assert set(update_helper.kill(OLD)) == {OLD, CHROME, RENDERER}
    assert killed[0] == OLD and me not in killed and 7777 not in killed
    assert update_helper.kill(me) == []


def test_taskkill_is_never_given_the_tree_flag(monkeypatch):
    argvs = []
    monkeypatch.setattr(update_helper.os, "name", "nt")
    monkeypatch.setattr(update_helper.subprocess, "run", lambda argv, **kw: argvs.append(argv))
    update_helper._terminate(1234)
    assert argvs == [["taskkill", "/PID", "1234", "/F"]]


def test_process_table_lists_this_process():
    table = update_helper.process_table()
    assert table.get(os.getpid()) == os.getppid()


# --- 6. restart with spaces in the path ---------------------------------------------------

def test_restart_on_windows_starts_detached_then_exits():
    import windaemon
    seen, exits = [], []
    argv = [r"C:\Program Files\Python\pythonw.exe", r"C:\Muse Gadget\windaemon.py", "--proxy", "a b"]
    windaemon.restart_process(argv, windows=True, popen=lambda a, **kw: seen.append((a, kw)),
                              exit_=exits.append)
    assert seen[0][0] == argv and exits == [0]
    assert seen[0][1]["creationflags"] == 0x00000008 | 0x00000200 | 0x08000000


def test_restart_on_posix_still_execs():
    import windaemon
    seen = []
    windaemon.restart_process(["/usr/bin/python3", "/opt/m/windaemon.py"], windows=False,
                              execv=lambda path, argv: seen.append((path, argv)),
                              popen=lambda *a, **k: pytest.fail("popen"))
    assert seen == [("/usr/bin/python3", ["/usr/bin/python3", "/opt/m/windaemon.py"])]


# --- 7. one pip at a time -----------------------------------------------------------------

@pytest.fixture
def ocr_missing(monkeypatch):
    monkeypatch.setattr(ocr, "_auto", {})
    monkeypatch.setenv(ocr.AUTO_ENV, "1")
    monkeypatch.setattr(ocr, "_has", lambda name: name != "openvino")


def test_ocr_install_marks_itself_before_pip_and_names_the_pip_pid(tmp_path, monkeypatch, ocr_missing):
    seen = {}

    def pip_run(argv, started=None):
        seen["marker_before"] = json.loads((tmp_path / ocr.AUTO_FILE).read_text())
        started(4321)
        seen["marker"] = json.loads((tmp_path / ocr.AUTO_FILE).read_text())
        seen["lock"] = json.loads((tmp_path / update_helper.PIP_LOCK).read_text())
        return subprocess.CompletedProcess(argv, 1, "", "offline")
    monkeypatch.setattr(ocr, "_pip_run", pip_run)
    jobs = []
    ocr.check_install(tmp_path, run=jobs.append)
    assert json.loads((tmp_path / ocr.AUTO_FILE).read_text())["installing"] == os.getpid()
    jobs[0]()
    assert seen["marker"]["installing"] == 4321 and seen["lock"]["pip"] == 4321
    assert seen["lock"]["pid"] == os.getpid() and seen["lock"]["by"] == "ocr"
    assert not (tmp_path / update_helper.PIP_LOCK).exists()           # released


def test_ocr_install_is_not_started_twice_across_restarts(tmp_path, monkeypatch, ocr_missing):
    monkeypatch.setattr(update_helper, "alive", lambda pid: pid == 4321)
    (tmp_path / ocr.AUTO_FILE).write_text(json.dumps({"installing": 4321, "at": 1000.0}))
    out = ocr.check_install(tmp_path, run=lambda fn: pytest.fail("second pip"), now=lambda: 1060.0)
    assert out["state"] == "installing_elsewhere"
    # stale: too old, or its pip is gone
    jobs = []
    late = 1000.0 + ocr.AUTO_STALE_S + 1
    assert ocr.check_install(tmp_path, run=jobs.append, now=lambda: late)["state"] == "installing"
    (tmp_path / ocr.AUTO_FILE).write_text(json.dumps({"installing": 999, "at": 1000.0}))
    assert ocr.check_install(tmp_path, run=jobs.append, now=lambda: 1060.0)["state"] == "installing"


def test_ocr_install_waits_for_the_update_helpers_pip(tmp_path, monkeypatch, ocr_missing):
    (tmp_path / update_helper.PIP_LOCK).write_text(json.dumps(
        {"pid": 31337, "at": time.time(), "by": "update"}))
    monkeypatch.setattr(update_helper, "alive", lambda pid: pid in (31337, os.getpid()))
    monkeypatch.setattr(ocr, "AUTO_LOCK_WAIT_S", 0)
    monkeypatch.setattr(ocr, "_pip_run", lambda *a, **k: pytest.fail("pip while another runs"))
    jobs = []
    ocr.check_install(tmp_path, run=jobs.append)
    jobs[0]()
    assert ocr._auto["state"] == "pip_busy"
    assert json.loads((tmp_path / update_helper.PIP_LOCK).read_text())["pid"] == 31337


def test_helper_install_deps_honors_and_then_ends_an_ocr_pip(tmp_path, monkeypatch):
    (tmp_path / update_helper.PIP_LOCK).write_text(json.dumps(
        {"pid": 1111, "pip": 2222, "at": time.time(), "by": "ocr"}))
    live = {2222}
    killed = []
    monkeypatch.setattr(update_helper, "alive", lambda pid: pid in live or pid == os.getpid())
    monkeypatch.setattr(update_helper, "kill", lambda pid: killed.append(pid) or live.discard(pid))
    monkeypatch.setattr(update_helper, "PIP_LOCK_WAIT_S", 2)
    sleeps, during = [], []

    def pip(python, args, timeout=0):
        during.append(json.loads((tmp_path / update_helper.PIP_LOCK).read_text())["by"])
        return subprocess.CompletedProcess(args, 0, "", "")
    state = {"backup_dir": str(tmp_path / "b"), "deps": {"python": "py", "requirements": "r"}}
    assert update_helper.install_deps(state, pip=pip, lock_dir=tmp_path, sleep=sleeps.append) == ""
    assert len(sleeps) >= 2                       # it waited for the other pip first
    assert killed == [2222] and during == ["update", "update"]
    assert not (tmp_path / update_helper.PIP_LOCK).exists()


def test_pip_lock_free_when_its_processes_are_gone_or_old(tmp_path, monkeypatch):
    path = tmp_path / update_helper.PIP_LOCK
    monkeypatch.setattr(update_helper, "alive", lambda pid: pid == 5)
    path.write_text(json.dumps({"pid": 4, "pip": 6, "at": time.time()}))
    assert update_helper.pip_lock_holder(tmp_path) == {}
    path.write_text(json.dumps({"pid": 5, "at": time.time() - update_helper.PIP_LOCK_STALE_S - 1}))
    assert update_helper.pip_lock_holder(tmp_path) == {}
    assert update_helper.pip_lock_take(tmp_path, "update") is True
