"""Round 10 update and connection fixes: a Running task the helper itself holds,
restore retried after a partial one, stale "applying", the "updated" message
retried, atomic lock takeover, UTF-8 child output, work dir cleaned, fsynced
backups, icacls in the token wizard, pairing reads retried, forget under the
owner lock, BOM-tolerant JSON, ASCII CLI output, monotonic reassembly timeouts,
folder ACL."""

import datetime
import json
import os
import subprocess
import time
import types

import pytest

import token_wizard
from musegadget import config, transfer, update_helper, updater
from musegadget.noise import framing
from musegadget.updater import UpdateError

OLD, CHROME, NEW = 4100, 4200, 4400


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
    monkeypatch.setattr(update_helper, "_in_job", None, raising=False)


# --- 1. U-H1 / N1: a Running task with nothing of the old daemon left -------------

class Task:
    """Task Scheduler with IgnoreNew; something (``holder``) keeps the task Running."""

    def __init__(self, tmp_path, monkeypatch, in_job=False, holder=None):
        self.me = os.getpid()
        self.live = {self.me}
        self.holder = self.me if holder is None else holder   # the helper itself by default
        self.live.add(self.holder)
        self.runs, self.ended, self.popens = [], 0, []
        self.last_run = "2026-12-20T09:00:00"
        self.state_file = tmp_path / "update.json"
        update_helper.write(self.state_file, {
            "state": "pending", "old_pid": OLD, "program_dir": str(tmp_path),
            "backup_dir": str(tmp_path / "b"), "argv": ["pythonw", "windaemon.py"]})
        update_helper._state_file = self.state_file
        m = monkeypatch.setattr
        m(update_helper, "process_table", lambda: {OLD: 1, self.me: OLD})
        m(update_helper, "alive", lambda pid: pid in self.live)
        m(update_helper, "_terminate", lambda pid: self.live.discard(pid))
        m(update_helper, "task_exists", lambda: True)
        m(update_helper, "task_state", lambda: "Running" if self.holder in self.live else "Ready")
        m(update_helper, "last_run_time", lambda: self.last_run)
        m(update_helper, "helper_in_job", lambda: in_job)
        m(update_helper, "_quiet", self.quiet)
        m(update_helper, "VERIFY_S", 0)
        m(update_helper.subprocess, "Popen", self.popen)

    def quiet(self, argv):
        if "/End" in argv or "stop" in argv:
            self.ended += 1
            if self.holder == self.me:
                pytest.fail("/End would have ended the helper itself")
            self.live.discard(self.holder)
            return 0
        self.runs.append(argv)
        return 0            # IgnoreNew: ignored while Running, LastRunTime unchanged

    def popen(self, argv, **kw):
        self.popens.append((argv, kw))

        class P:
            pid = NEW

            def poll(self):
                return None
        return P()


def test_helper_in_the_tasks_job_starts_the_daemon_directly_and_never_ends_the_task(
        tmp_path, monkeypatch):
    task = Task(tmp_path, monkeypatch, in_job=True)
    state = update_helper.read(task.state_file)
    assert update_helper.launch(state, sleep=lambda s: None) == "process"
    assert task.ended == 0 and task.runs == []             # no /Run that IgnoreNew drops
    assert [a for a, _ in task.popens] == [state["argv"]]
    assert update_helper._launch["helper_in_job"] is True
    assert update_helper.still_starting() is True          # the process it started


def test_running_instance_not_started_by_run_is_not_taken_for_the_new_daemon(tmp_path, monkeypatch):
    task = Task(tmp_path, monkeypatch, holder=CHROME)      # not the old daemon's descendant
    state = update_helper.read(task.state_file)
    assert update_helper.launch(state, sleep=lambda s: None) == "process"
    assert task.ended >= 1 and len(task.popens) == 1      # ended (helper not in a job), then direct
    assert update_helper._launch["not_started_by_run"] >= 1


def test_running_after_run_changed_last_run_time_is_a_slow_new_daemon(tmp_path, monkeypatch):
    task = Task(tmp_path, monkeypatch, holder=NEW)

    def quiet(argv):
        task.runs.append(argv)
        task.last_run = "2026-12-20T10:00:00"              # Task Scheduler started an instance
        return 0
    monkeypatch.setattr(update_helper, "_quiet", quiet)
    state = update_helper.read(task.state_file)
    assert update_helper.launch(state, sleep=lambda s: None) == "task"
    assert task.popens == []


def test_good_update_is_not_rolled_back_when_the_helper_holds_the_task(tmp_path, monkeypatch):
    task = Task(tmp_path, monkeypatch, in_job=True)

    def popen(argv, **kw):              # the new daemon comes up and confirms
        data = update_helper.read(task.state_file)
        data.update(started_pid=NEW, state="confirmed")
        update_helper.write(task.state_file, data)
        task.live.add(NEW)
        return task.popen(argv, **kw)
    monkeypatch.setattr(update_helper.subprocess, "Popen", popen)
    monkeypatch.setattr(update_helper, "wait_gone", lambda *a, **k: True)
    assert update_helper.run(task.state_file, sleep=lambda s: None) == "confirmed"
    assert task.ended == 0


def test_clear_leftovers_skips_end_inside_a_job(monkeypatch):
    ended = []
    monkeypatch.setattr(update_helper, "end_task", lambda: ended.append(1))
    monkeypatch.setattr(update_helper, "kill", lambda pid: [])
    monkeypatch.setattr(update_helper, "helper_in_job", lambda: True)
    update_helper.clear_leftovers(0, extra=[OLD])
    assert ended == [] and update_helper._launch["end_skipped"] is True
    monkeypatch.setattr(update_helper, "helper_in_job", lambda: False)
    update_helper.clear_leftovers(0, extra=[OLD])
    assert ended == [1]


def test_a_directly_started_daemon_that_exited_is_not_still_starting(monkeypatch):
    class Done:
        def poll(self):
            return 1
    monkeypatch.setattr(update_helper, "_started", Done())
    monkeypatch.setattr(update_helper, "task_running", lambda: True)    # held by the helper
    monkeypatch.setattr(update_helper, "leftovers", lambda pid: [])
    assert update_helper.still_starting() is False


def test_direct_start_breaks_away_from_the_job_and_falls_back(tmp_path, monkeypatch):
    flags = []

    def popen(argv, **kw):
        flags.append(kw["creationflags"])
        if kw["creationflags"] & update_helper.BREAKAWAY:
            raise PermissionError("breakaway not allowed")
        return types.SimpleNamespace(poll=lambda: None)
    monkeypatch.setattr(update_helper.os, "name", "nt")
    monkeypatch.setattr(update_helper.subprocess, "Popen", popen)
    assert update_helper.start_process({"argv": ["x"], "program_dir": str(tmp_path)}) == "process"
    assert flags == [update_helper.DETACHED | update_helper.BREAKAWAY, update_helper.DETACHED]


def test_helper_in_job_is_false_off_windows(monkeypatch):
    if os.name == "nt":
        pytest.skip("posix only")
    assert update_helper.helper_in_job() is False
    assert update_helper.last_run_time() == ""


# --- 2. U-M1: a partial restore is retried at the next start -----------------------

def test_partial_restore_after_a_failed_apply_is_retried_at_next_start(state_dir, tmp_path, monkeypatch):
    staging, program = tmp_path / "staging", tmp_path / "program"
    for d in (staging / "musegadget", program / "musegadget"):
        d.mkdir(parents=True)
    for name in ("a.py", "b.py"):
        (staging / "musegadget" / name).write_text("NEW " + name)
        (program / "musegadget" / name).write_text("OLD " + name)
    real = update_helper.replace_file
    calls = []

    def flaky(source, target):
        calls.append(target.name)
        if target.name == "b.py" and len(calls) == 2:
            raise PermissionError(13, "denied", str(target))
        if len(calls) > 2 and target.name == "a.py" and len(calls) == 3:
            raise PermissionError(13, "locked", str(target))      # the restore of a.py fails
        return real(source, target)
    monkeypatch.setattr(update_helper, "replace_file", flaky)
    with pytest.raises(UpdateError):
        updater.apply(staging, ["musegadget/a.py", "musegadget/b.py"], program, tmp_path / "backup")
    state = updater.read_state()
    assert state["restore_problems"] and update_helper.needs_restore(state)
    assert (program / "musegadget" / "a.py").read_text() == "NEW a.py"
    monkeypatch.setattr(update_helper, "replace_file", real)
    # the next start (another pid; the failed one is gone)
    data = updater.read_state()
    data["pid"] = 999999
    updater._write_state(data)
    undone = update_helper.recover_applying(updater.state_path(), is_alive=lambda pid: False)
    assert undone["state"] == "rolled_back" and not undone.get("restore_problems")
    assert undone["rollback"]["kind"] == "restore_retried"
    assert (program / "musegadget" / "a.py").read_text() == "OLD a.py"


def test_a_new_update_first_undoes_a_partial_one(state_dir, monkeypatch):
    updater._write_state({"state": "failed", "restore_problems": ["a.py: locked"],
                          "backup_dir": "x", "pid": os.getpid()})
    seen = []
    monkeypatch.setattr(update_helper, "recover_applying",
                        lambda path: seen.append(path) or {"restore_problems": ["a.py: locked"]})
    with pytest.raises(UpdateError, match="partly undone"):
        updater._update({}, {"asset": "z.zip"}, "0.1", None, None, None, time.monotonic() + 999,
                        time.monotonic)
    assert seen == [updater.state_path()]


# --- 3. U-M2: a reused pid never blocks recovery forever --------------------------

def _applying(tmp_path, at):
    program, backup = tmp_path / "p", tmp_path / "b"
    program.mkdir()
    update_helper.start_backup(backup)
    (program / "x.py").write_text("NEW")
    (backup / "x.py").write_text("OLD")
    (backup / update_helper.BACKUP_LIST).write_text("x.py\n")
    state_file = tmp_path / "update.json"
    update_helper.write(state_file, {"state": "applying", "pid": 4242, "at": at.isoformat(),
                                     "program_dir": str(program), "backup_dir": str(backup)})
    return state_file, program


def test_old_applying_with_a_live_pid_is_recovered(tmp_path):
    at = datetime.datetime.now().astimezone() - datetime.timedelta(hours=1)
    state_file, program = _applying(tmp_path, at)
    assert update_helper.recover_applying(state_file, is_alive=lambda pid: True) is not None
    assert (program / "x.py").read_text() == "OLD"


def test_pid_started_after_the_record_is_not_the_updater(tmp_path, monkeypatch):
    at = datetime.datetime.now().astimezone().replace(microsecond=0) - datetime.timedelta(seconds=30)
    state_file, program = _applying(tmp_path, at)
    monkeypatch.setattr(update_helper, "started_at", lambda pid: time.time())   # rebooted, reused
    assert update_helper.recover_applying(state_file, is_alive=lambda pid: True) is not None
    assert (program / "x.py").read_text() == "OLD"


def test_fresh_applying_by_a_live_older_process_is_left_alone(tmp_path, monkeypatch):
    at = datetime.datetime.now().astimezone().replace(microsecond=0)
    state_file, program = _applying(tmp_path, at)
    monkeypatch.setattr(update_helper, "started_at", lambda pid: at.timestamp() - 300)
    assert update_helper.recover_applying(state_file, is_alive=lambda pid: True) is None
    assert (program / "x.py").read_text() == "NEW"


def test_started_at_knows_this_process():
    born = update_helper.started_at(os.getpid())
    if born is None:
        pytest.skip("no process start time on this system")
    assert born <= time.time() + 1


# --- 4. U-L1: the "updated" message is sent later when the first send fails -------

def test_updated_message_retried_on_the_next_registration(state_dir, monkeypatch):
    monkeypatch.setattr(updater, "__version__", "0.2.0")
    updater._write_state({"state": "pending", "from": "0.1.0", "to": "0.2.0", "reported": False})
    updater.on_registered(send=lambda text: False)
    assert updater.read_state()["state"] == "confirmed"
    sent = []
    updater.on_registered(send=lambda text: sent.append(text) or True)
    updater.on_registered(send=lambda text: sent.append(text) or True)
    assert sent == ["已更新到 0.2.0（原来是 0.1.0）。"]
    assert updater.read_state()["reported"] is True


# --- 5. U-L3 / N4: lock takeover is atomic -----------------------------------------

def test_two_takers_of_one_stale_lock_never_both_win(tmp_path):
    path = tmp_path / "update.lock"
    path.write_text(json.dumps({"pid": 1, "at": "old"}))
    won = []

    def stale_then_raced(p):
        # judged stale; meanwhile another process took it over
        won.append(update_helper.take_lock(path, {"pid": "A"}, lambda q: True))
        return True
    assert update_helper.take_lock(path, {"pid": "B"}, stale_then_raced) is False
    assert won == [True]
    assert json.loads(path.read_text()) == {"pid": "A"}
    assert not list(tmp_path.glob("*.stale"))


def test_stale_lock_is_taken_over(tmp_path):
    path = tmp_path / "pip.lock"
    path.write_text(json.dumps({"pid": 1}))
    assert update_helper.take_lock(path, {"pid": 2}, lambda p: True) is True
    assert json.loads(path.read_text()) == {"pid": 2}
    assert update_helper.take_lock(path, {"pid": 3}, lambda p: False) is False


def test_updater_and_pip_locks_use_the_atomic_takeover(state_dir, tmp_path, monkeypatch):
    used = []
    real = update_helper.take_lock
    monkeypatch.setattr(update_helper, "take_lock", lambda *a: used.append(a[0].name) or real(*a))
    assert updater._take_lock_file() is True
    updater._drop_lock_file()
    assert update_helper.pip_lock_take(tmp_path, "update") is True
    assert used == ["update.lock", "pip.lock"]


# --- 6. U-L4: child Pythons write UTF-8 ---------------------------------------------

def test_pip_and_smoke_children_get_pythonioencoding(tmp_path, monkeypatch):
    envs = []
    monkeypatch.setattr(subprocess, "run",
                        lambda *a, **kw: envs.append(kw.get("env")) or subprocess.CompletedProcess(a, 0, "", ""))
    update_helper._pip("python", ["freeze"])
    updater._run(["python", "-c", "1"], tmp_path, 5)
    assert all(env and env["PYTHONIOENCODING"] == "utf-8" for env in envs) and len(envs) == 2


# --- 7. U-L5: the work dir is cleaned after a confirmed update ----------------------

def test_confirm_removes_zip_and_staging_but_keeps_the_backup(state_dir, monkeypatch):
    work = updater.work_dir()
    (work / "staging" / "musegadget").mkdir(parents=True)
    (work / "backup").mkdir()
    (work / "backup" / "a.py").write_text("old")
    (work / updater.ASSET).write_bytes(b"zip")
    monkeypatch.setattr(updater, "__version__", "0.2.0")
    updater._write_state({"state": "pending", "from": "0.1.0", "to": "0.2.0", "reported": False})
    updater.on_registered(send=lambda text: True)
    assert not (work / "staging").exists() and not (work / updater.ASSET).exists()
    assert (work / "backup" / "a.py").read_text() == "old"


# --- 8. N3: a backup is on disk before it is listed ---------------------------------

def test_backup_file_is_fsynced_before_it_is_listed(tmp_path, monkeypatch):
    backup = tmp_path / "b"
    update_helper.start_backup(backup)
    source = tmp_path / "a.py"
    source.write_text("old")
    order = []
    real_fsync = os.fsync

    def fsync(fd):
        order.append(("fsync", (backup / update_helper.BACKUP_LIST).read_text()))
        real_fsync(fd)
    monkeypatch.setattr(update_helper.os, "fsync", fsync)
    update_helper.backup_file(source, backup, "a.py")
    assert order[0] == ("fsync", "")            # the copy, before the list names it
    assert update_helper.backed_up(backup) == ["a.py"]


# --- 9. L-M6: the token wizard's icacls ---------------------------------------------

def test_save_token_icacls_hidden_with_timeout_and_never_raises(tmp_path, monkeypatch):
    seen = []

    def run(args, **kw):
        seen.append(kw)
        raise subprocess.TimeoutExpired("icacls", 15)
    monkeypatch.setattr(token_wizard.os, "name", "nt")
    monkeypatch.setenv("USERNAME", "me")
    monkeypatch.setattr(token_wizard.subprocess, "run", run)
    path = token_wizard.save_token(tmp_path, "mgst_" + "a" * 43)
    assert path.read_text().strip() == "mgst_" + "a" * 43
    assert seen[0]["creationflags"] == 0x08000000 and seen[0]["timeout"]

    monkeypatch.setattr(token_wizard.subprocess, "run",
                        lambda *a, **k: (_ for _ in ()).throw(FileNotFoundError("icacls")))
    token_wizard.save_token(tmp_path, "mgst_" + "b" * 43)


# --- 10. L-9: a transient read error is not an unpairing ----------------------------

def test_pairing_is_retries_a_failed_read_once(tmp_path, monkeypatch):
    config.save_json(config.PAIRING_FILE, {"pairing_id": "p1"}, tmp_path)
    real, calls = config.load_json, []

    def flaky(name, directory=None):
        calls.append(name)
        if len(calls) == 1:
            raise PermissionError("in use")
        return real(name, directory)
    monkeypatch.setattr(config, "load_json", flaky)
    assert config.pairing_is("p1", tmp_path, sleep=lambda s: None) is True
    calls.clear()
    monkeypatch.setattr(config, "load_json", lambda *a: (_ for _ in ()).throw(PermissionError()))
    assert config.pairing_is("p1", tmp_path, sleep=lambda s: None) is False


# --- 11. L-10: forget under the owner lock; no older tokens over newer ones ---------

def _pairing(saved_at, refresh="r"):
    return {"access_token": "a", "refresh_token": refresh, "access_token_saved_at": saved_at,
            "node_id": "gadget-928b24", "pairing_id": "p1"}


def test_forget_holds_the_owner_lock(tmp_path, monkeypatch):
    config.save_json(config.PAIRING_FILE, _pairing(1), tmp_path)
    held = []
    real = config.owner_lock

    class Lock:
        def __init__(self, directory=None):
            self.inner = real(directory)

        def __enter__(self):
            held.append(True)
            return self.inner.__enter__()

        def __exit__(self, *exc):
            held.append(False)
            return self.inner.__exit__(*exc)
    monkeypatch.setattr(config, "owner_lock", Lock)
    assert transfer.forget(tmp_path) == {"forgotten": True}
    assert held == [True, False] and not (tmp_path / config.PAIRING_FILE).exists()
    assert transfer.forget(tmp_path / "missing") == {"forgotten": True}
    assert not (tmp_path / "missing").exists()


def test_import_refuses_older_tokens_of_the_same_pairing(tmp_path):
    config.save_json(config.PAIRING_FILE, _pairing(200, "r2"), tmp_path)
    old = json.dumps(_pairing(100, "r1"))
    result = transfer.import_text(tmp_path, old)
    assert "newer tokens" in result["error"]
    assert config.load_json(config.PAIRING_FILE, tmp_path)["refresh_token"] == "r2"
    assert transfer.import_text(tmp_path, old, force=True)["imported"] == "pairing"
    assert config.load_json(config.PAIRING_FILE, tmp_path)["refresh_token"] == "r1"
    newer = json.dumps(_pairing(300, "r3"))
    assert transfer.import_text(tmp_path, newer)["imported"] == "pairing"


# --- 12. L-11: JSON with a BOM ------------------------------------------------------

def test_load_json_accepts_a_bom(tmp_path):
    (tmp_path / "notes.json").write_bytes(b"\xef\xbb\xbf" + json.dumps({"a": "笔记"}).encode())
    assert config.load_json("notes.json", tmp_path) == {"a": "笔记"}


# --- 13. L-12: transfer prints ASCII JSON -------------------------------------------

def test_transfer_cli_output_is_ascii(state_dir, capsys):
    assert transfer.main(["note", "--text", "测试😀"]) == 0
    out = capsys.readouterr().out
    assert out.isascii() and json.loads(out)["note"] == "测试😀"


# --- 14. L-13: reassembly times out by the monotonic clock --------------------------

def test_reassembly_ignores_wall_clock_jumps(monkeypatch):
    clock = {"mono": 1000.0, "wall": 1_700_000_000.0}
    fake = types.SimpleNamespace(monotonic=lambda: clock["mono"], time=lambda: clock["wall"])
    monkeypatch.setattr(framing, "time", fake)
    data = os.urandom(framing.MAX_CHUNK_PAYLOAD + 10)
    frames = framing.encode_noise_frames(data)
    decoder = framing.NoiseFrameDecoder()
    assert decoder.decode(frames[0]) is None
    clock["wall"] += 86400                  # the wall clock jumps (NTP, manual change)
    clock["mono"] += 1
    assert decoder.decode(frames[1]) == data
    assert decoder.decode(frames[0]) is None
    clock["mono"] += framing.ASSEMBLY_TTL_SECONDS + 1
    clock["wall"] -= 86400 * 2
    fresh = framing.encode_noise_frames(b"x")
    assert decoder.decode(fresh[0]) == b"x"
    assert decoder._pending == {}           # the half-done one expired by monotonic time


# --- 15. N2: the folder's ACL is restricted too -------------------------------------

def test_save_json_restricts_an_existing_folder_once(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(config.os, "name", "nt")
    monkeypatch.setenv("USERNAME", "me")
    monkeypatch.setattr(config, "_acl_done", set())
    monkeypatch.setattr(config.subprocess, "run", lambda args, **kw: calls.append(args))
    directory = tmp_path / "existing"
    directory.mkdir()
    for _ in range(3):
        config.save_json("pairing.json", {"x": 1}, directory)
    folder = [c for c in calls if c[1] == str(directory)]
    assert len(folder) == 1 and folder[0][-1] == "me:(OI)(CI)F"
