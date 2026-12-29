import hashlib
import os
import io
import time
import json
import subprocess
import zipfile

from pathlib import Path
import pytest

from musegadget import update_helper, updater
from musegadget.updater import UpdateError


@pytest.fixture
def state_dir(tmp_path, monkeypatch):
    state = tmp_path / "state"
    monkeypatch.setenv("MUSEGADGET_STATE_DIR", str(state))
    return state


def make_zip(files: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return buf.getvalue()


RELEASE_FILES = {
    "windaemon.py": "new daemon",
    "musegadget/__init__.py": '__version__ = "0.2.0"\n',
    "musegadget/update_helper.py": "helper",
    "musegadget/new_module.py": "new",
    "requirements.txt": "pyusb\n",
    "proxy.txt": "should never be written",
}


class Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def fake_get(zip_bytes: bytes, tag="v0.2.0", digest=True, asset=updater.ASSET):
    names = [asset] if isinstance(asset, str) else list(asset)
    release = {"tag_name": tag, "name": tag, "body": "改进", "published_at": "2026-12-15",
               "assets": [{"name": name, "browser_download_url": "https://dl/zip",
                           "size": len(zip_bytes),
                           "digest": ("sha256:" + hashlib.sha256(zip_bytes).hexdigest())
                           if digest else None} for name in names]}

    def get(url, accept=None):
        if url == "https://dl/zip":
            return Response(zip_bytes)
        assert "api.github.com/repos/" in url
        return Response(json.dumps(release).encode())
    return get


def test_version_tuple():
    assert updater.version_tuple("v0.10.1") > updater.version_tuple("0.9.9")
    with pytest.raises(UpdateError):
        updater.version_tuple("latest")


def test_check_only_changes_nothing(state_dir, monkeypatch):
    monkeypatch.setattr(updater, "__version__", "0.1.0")
    out = updater.update({"check_only": True}, get=fake_get(make_zip(RELEASE_FILES)))
    assert out == {"current": "0.1.0", "latest": "0.2.0", "newer": True,
                   "published": "2026-12-15", "notes": "改进"}
    assert not state_dir.exists()


@pytest.mark.parametrize("asset", updater.ASSETS)
def test_every_asset_name_is_found(state_dir, monkeypatch, asset):
    monkeypatch.setattr(updater, "__version__", "0.1.0")
    get = fake_get(make_zip(RELEASE_FILES), asset=asset)
    assert updater.update({"check_only": True}, get=get)["newer"] is True


def test_not_newer_is_left_alone(state_dir, monkeypatch):
    monkeypatch.setattr(updater, "__version__", "0.2.0")
    out = updater.update({}, get=fake_get(make_zip(RELEASE_FILES)))
    assert out["updated"] is False


def test_full_update_backs_up_replaces_and_restarts(state_dir, tmp_path, monkeypatch):
    program = tmp_path / "program"
    (program / "musegadget").mkdir(parents=True)
    (program / "windaemon.py").write_text("old daemon")
    (program / "musegadget" / "__init__.py").write_text('__version__ = "0.1.0"\n')
    (program / "musegadget" / "gone.py").write_text("removed in new version")
    (program / "proxy.txt").write_text("http://my-proxy")
    (program / "requirements.txt").write_text("pyusb\n")
    monkeypatch.setattr(updater, "program_dir", lambda: program)
    monkeypatch.setattr(updater, "__version__", "0.1.0")
    ran, restarted = [], []

    def run(args, cwd, timeout):
        ran.append(args)
        return subprocess.CompletedProcess(args, 0, "", "")
    out = updater.update({}, get=fake_get(make_zip(RELEASE_FILES)), run=run,
                         restart=restarted.append)
    assert out["updated"] is True and out["to"] == "0.2.0"
    assert out["dependencies_changed"] is False            # requirements unchanged
    assert len(ran) == 1 and "-c" in ran[0]                # the smoke test only
    assert (program / "windaemon.py").read_text() == "new daemon"
    assert (program / "proxy.txt").read_text() == "http://my-proxy"
    assert not (program / "musegadget" / "gone.py").exists()
    backup = state_dir / "update" / "backup"
    assert (backup / "windaemon.py").read_text() == "old daemon"
    assert (backup / "musegadget" / "gone.py").exists()
    state = json.loads((state_dir / "update.json").read_text())
    assert state["state"] == "pending" and state["to"] == "0.2.0"
    assert "musegadget/new_module.py" in state["created"]
    assert restarted and restarted[0].name == "update_helper.py"

    # The helper's rollback puts the old program back exactly.
    update_helper.restore(state)
    assert (program / "windaemon.py").read_text() == "old daemon"
    assert (program / "musegadget" / "gone.py").exists()
    assert not (program / "musegadget" / "new_module.py").exists()


def test_bad_download_and_bad_release_rejected(state_dir, monkeypatch):
    monkeypatch.setattr(updater, "__version__", "0.1.0")
    good = make_zip(RELEASE_FILES)
    get = fake_get(good)

    def corrupt(url, accept=None):
        response = get(url, accept)
        return Response(response.getvalue()[:-1] + b"x") if url == "https://dl/zip" else response
    with pytest.raises(UpdateError, match="sha256"):
        updater.update({}, get=corrupt)
    missing = {k: v for k, v in RELEASE_FILES.items() if k != "windaemon.py"}
    with pytest.raises(UpdateError, match="no windaemon.py"):
        updater.update({}, get=fake_get(make_zip(missing)))
    with pytest.raises(UpdateError, match="contains version"):
        updater.update({}, get=fake_get(good, tag="v0.3.0"))
    with pytest.raises(UpdateError, match="unsafe path"):
        updater.update({}, get=fake_get(make_zip({**RELEASE_FILES, "../evil.py": "x"})))


def test_broken_release_stops_before_touching_files(state_dir, tmp_path, monkeypatch):
    program = tmp_path / "program"
    program.mkdir()
    (program / "windaemon.py").write_text("old daemon")
    monkeypatch.setattr(updater, "program_dir", lambda: program)
    monkeypatch.setattr(updater, "__version__", "0.1.0")

    def run(args, cwd, timeout):
        code = 1 if "-c" in args else 0
        return subprocess.CompletedProcess(args, code, "", "SyntaxError: boom")
    with pytest.raises(UpdateError, match="does not load: SyntaxError"):
        updater.update({}, get=fake_get(make_zip(RELEASE_FILES)), run=run, restart=lambda h: None)
    assert (program / "windaemon.py").read_text() == "old daemon"
    assert not (state_dir / "update.json").exists()


def test_changed_requirements_are_detected(tmp_path):
    staging, current = tmp_path / "s", tmp_path / "c"
    staging.mkdir()
    current.mkdir()
    (staging / "requirements.txt").write_text("pyusb\nnewlib\n")
    (current / "requirements.txt").write_text("pyusb\n")
    assert updater.deps_changed(staging, current) is True
    (current / "requirements.txt").write_text("pyusb\nnewlib\n")
    assert updater.deps_changed(staging, current) is False


def test_hooks_confirm_and_report_once(state_dir, monkeypatch):
    monkeypatch.setattr(updater, "__version__", "0.2.0")
    updater._write_state({"state": "pending", "from": "0.1.0", "to": "0.2.0", "reported": False})
    updater.on_start()
    assert updater.read_state()["started_pid"]
    sent = []
    updater.on_registered(send=lambda text: sent.append(text) or True)
    updater.on_registered(send=lambda text: sent.append(text) or True)
    assert sent == ["已更新到 0.2.0（原来是 0.1.0）。"]
    assert updater.read_state()["state"] == "confirmed"
    assert updater.health()["last_update"]["state"] == "confirmed"


def test_confirmed_even_when_the_message_cannot_go_out(state_dir, monkeypatch):
    monkeypatch.setattr(updater, "__version__", "0.2.0")
    updater._write_state({"state": "pending", "from": "0.1.0", "to": "0.2.0", "reported": False})
    updater.on_registered(send=lambda text: False)
    state = updater.read_state()
    assert state["state"] == "confirmed" and state["reported"] is False


def test_rollback_reported(state_dir, monkeypatch):
    monkeypatch.setattr(updater, "__version__", "0.1.0")
    updater._write_state({"state": "rolled_back", "from": "0.1.0", "to": "0.2.0",
                          "reason": "the new version did not connect to Muse in time",
                          "reported": False})
    sent = []
    updater.on_registered(send=lambda text: sent.append(text) or True)
    assert "已退回 0.1.0" in sent[0]


# --- helper ---------------------------------------------------------------

def test_helper_confirmed_path(tmp_path, monkeypatch):
    state_file = tmp_path / "update.json"
    update_helper.write(state_file, {"state": "pending", "old_pid": 0, "program_dir": str(tmp_path),
                                     "backup_dir": str(tmp_path / "b"), "argv": ["x"],
                                     "confirm_s": 5})
    launched = []

    def launch(state):
        launched.append(1)
        data = update_helper.read(state_file)
        data.update(started_pid=123, state="confirmed")
        update_helper.write(state_file, data)
        return "process"
    monkeypatch.setattr(update_helper, "launch", launch)
    assert update_helper.run(state_file, sleep=lambda s: None) == "confirmed"
    assert launched == [1]


def test_helper_rolls_back_when_new_version_never_connects(tmp_path, monkeypatch):
    program, backup = tmp_path / "p", tmp_path / "b"
    program.mkdir()
    backup.mkdir()
    (program / "windaemon.py").write_text("new")
    (program / "added.py").write_text("new file")
    (backup / "windaemon.py").write_text("old")
    state_file = tmp_path / "update.json"
    update_helper.write(state_file, {"state": "pending", "old_pid": 0, "program_dir": str(program),
                                     "backup_dir": str(backup), "created": ["added.py"],
                                     "argv": ["x"], "confirm_s": 0})
    launches, killed = [], []
    monkeypatch.setattr(update_helper, "launch", lambda state: launches.append(1) or "process")
    monkeypatch.setattr(update_helper, "kill", killed.append)
    monkeypatch.setattr(update_helper, "START_WAIT_S", 0)
    assert update_helper.run(state_file, sleep=lambda s: None) == "rolled_back"
    assert (program / "windaemon.py").read_text() == "old"
    assert not (program / "added.py").exists()
    assert len(launches) == 2                    # the new version, then the old one
    state = update_helper.read(state_file)
    assert state["state"] == "rolled_back" and state["reported"] is False
    assert "did not start" in state["reason"]


def test_helper_waits_for_old_process():
    seen = iter([True, True, False])
    assert update_helper.wait_gone(5, 10, sleep=lambda s: None, is_alive=lambda pid: next(seen))


def test_stale_pending_does_not_block(state_dir, monkeypatch):
    monkeypatch.setattr(updater, "__version__", "0.1.0")
    updater._write_state({"state": "pending", "at": "2020-01-01T00:00:00+08:00"})
    assert not updater._restart_in_progress(updater.read_state())
    updater._write_state({"state": "pending", "at": updater._now()})
    with pytest.raises(UpdateError, match="already restarting"):
        updater.update({}, get=fake_get(make_zip(RELEASE_FILES)))


# --- release assets ---------------------------------------------------------

def test_linux_prefers_linux_zip_when_both_are_published():
    both = ("muse-gadget-windows.zip", "muse-gadget-linux.zip")
    get = fake_get(b"zip", asset=both)
    assert updater.fetch_release(get=get, assets=updater.platform_assets(False))["asset"] \
        == "muse-gadget-linux.zip"
    assert updater.fetch_release(get=get, assets=updater.platform_assets(True))["asset"] \
        == "muse-gadget-windows.zip"


def test_windows_never_takes_the_linux_zip():
    with pytest.raises(UpdateError):
        updater.fetch_release(get=fake_get(b"zip", asset="muse-gadget-linux.zip"),
                              assets=updater.platform_assets(True))


@pytest.mark.parametrize("published", ["muse-gadget-windows.zip", "muse-gadget-hub.zip"])
def test_older_releases_still_found_on_linux(published):
    get = fake_get(b"zip", asset=published)
    assert updater.fetch_release(get=get, assets=updater.platform_assets(False))["asset"] == published


def test_missing_asset_error_names_every_asset():
    with pytest.raises(UpdateError) as caught:
        updater.fetch_release(get=fake_get(b"zip", asset="other.zip"))
    for name in updater.ALL_ASSETS:
        assert name in str(caught.value)


def test_download_is_saved_under_the_chosen_asset_name(state_dir, tmp_path, monkeypatch):
    program = make_program(tmp_path)
    monkeypatch.setattr(updater, "program_dir", lambda: program)
    monkeypatch.setattr(updater, "__version__", "0.1.0")
    asset = "muse-gadget-hub.zip"
    updater.update({}, get=fake_get(make_zip(RELEASE_FILES), asset=asset), run=ok_run,
                   restart=lambda h: None)
    assert (state_dir / "update" / asset).exists()


# --- helpers for the tests below ------------------------------------------------

def make_program(tmp_path):
    program = tmp_path / "program"
    (program / "musegadget").mkdir(parents=True)
    (program / "windaemon.py").write_text("old daemon")
    (program / "musegadget" / "__init__.py").write_text('__version__ = "0.1.0"\n')
    (program / "requirements.txt").write_text("pyusb\n")
    return program


def ok_run(args, cwd, timeout):
    return subprocess.CompletedProcess(args, 0, "", "")


# --- dependencies move to the helper -------------------------------------------

def test_changed_requirements_go_to_the_helper_not_pip_here(state_dir, tmp_path, monkeypatch):
    program = make_program(tmp_path)
    (program / "requirements.txt").write_text("pyusb\nold\n")
    monkeypatch.setattr(updater, "program_dir", lambda: program)
    monkeypatch.setattr(updater, "__version__", "0.1.0")
    ran = []
    out = updater.update({}, get=fake_get(make_zip(RELEASE_FILES)),
                         run=lambda a, c, t: ran.append(a) or ok_run(a, c, t),
                         restart=lambda h: None)
    assert out["dependencies_changed"] is True
    assert all("pip" not in args for args in ran)            # only the smoke test ran
    assert "True" in ran[0][-1]                              # missing third-party modules allowed
    deps = updater.read_state()["deps"]
    assert deps["requirements"] == str(program / "requirements.txt")


def _smoke_staging(tmp_path, executor_source):
    staging = tmp_path / "smoke"
    (staging / "musegadget").mkdir(parents=True)
    (staging / "musegadget" / "__init__.py").write_text("")
    for name in ("service", "updater"):
        (staging / "musegadget" / f"{name}.py").write_text("")
    (staging / "musegadget" / "executor.py").write_text(executor_source)
    (staging / "windaemon.py").write_text("")
    return staging


def test_smoke_test_allows_a_not_yet_installed_dependency_only(tmp_path):
    staging = _smoke_staging(tmp_path, "import not_installed_dep_xyz\n")
    updater.smoke_test(staging, missing_ok=True)
    with pytest.raises(UpdateError, match="does not load"):
        updater.smoke_test(staging, missing_ok=False)
    own = _smoke_staging(tmp_path / "own", "import musegadget.missing_module\n")
    with pytest.raises(UpdateError, match="does not load"):
        updater.smoke_test(own, missing_ok=True)


def fake_pip(calls, fail_install=False):
    def pip(python, args, timeout=0):
        calls.append(args)
        if args[0] == "freeze":
            return subprocess.CompletedProcess(args, 0, "pyusb==1.2\n-e git+x#egg=y\nz @ file:///z\n", "")
        code = 1 if fail_install and "freeze" not in args[-1] else 0
        return subprocess.CompletedProcess(args, code, "", "no such package" if code else "")
    return pip


def test_helper_installs_deps_and_keeps_a_freeze_for_rollback(tmp_path):
    state = {"backup_dir": str(tmp_path / "b"),
             "deps": {"python": "py", "requirements": "/p/requirements.txt"}}
    calls = []
    assert update_helper.install_deps(state, pip=fake_pip(calls)) == ""
    assert calls[1][:1] == ["install"] and calls[1][-1] == "/p/requirements.txt"
    frozen = (tmp_path / "b" / update_helper.FREEZE_FILE).read_text()
    assert frozen == "pyusb==1.2\n"
    assert update_helper.restore_deps(state, pip=fake_pip(calls)) == []
    assert calls[-1][-1].endswith(update_helper.FREEZE_FILE)
    assert update_helper.install_deps({"deps": None}, pip=fake_pip(calls)) == ""


def test_helper_rolls_back_when_deps_fail(tmp_path, monkeypatch):
    program, backup = tmp_path / "p", tmp_path / "b"
    program.mkdir()
    backup.mkdir()
    (program / "windaemon.py").write_text("new")
    (backup / "windaemon.py").write_text("old")
    state_file = tmp_path / "update.json"
    update_helper.write(state_file, {"state": "pending", "old_pid": 0, "program_dir": str(program),
                                     "backup_dir": str(backup), "argv": ["x"],
                                     "deps": {"python": "py", "requirements": "r"}})
    calls, launches = [], []
    monkeypatch.setattr(update_helper, "_pip", fake_pip(calls, fail_install=True))
    monkeypatch.setattr(update_helper, "launch", lambda state: launches.append(1) or "process")
    monkeypatch.setattr(update_helper, "kill", lambda pid: None)
    assert update_helper.run(state_file, sleep=lambda s: None) == "rolled_back"
    state = update_helper.read(state_file)
    assert "dependencies failed" in state["reason"]
    assert (program / "windaemon.py").read_text() == "old" and launches == [1]   # old one only


# --- confirm window ------------------------------------------------------------

class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def _watch(tmp_path, monkeypatch, states, alive=True, reachable=True, seconds=600):
    """states: called with the clock time, returns the state the daemon wrote."""
    clock = Clock()
    monkeypatch.setattr(update_helper, "read", lambda path: states(clock.now))
    return update_helper.watch(tmp_path / "u.json", seconds, sleep=clock.sleep,
                               is_alive=lambda pid: alive(clock.now) if callable(alive) else alive,
                               is_reachable=lambda probe: reachable, clock=clock), clock.now


def test_slow_registration_is_not_rolled_back_while_alive(tmp_path, monkeypatch):
    # Registered after 5 minutes: the old 2-minute window would have rolled back.
    outcome, _ = _watch(tmp_path, monkeypatch, lambda t: {"started_pid": 7,
                        "state": "confirmed" if t >= 300 else "pending"})
    assert outcome == ("confirmed", "")


def test_exited_new_version_rolls_back_at_once(tmp_path, monkeypatch):
    outcome, at = _watch(tmp_path, monkeypatch, lambda t: {"started_pid": 7, "state": "pending"},
                         alive=lambda t: t < 20)
    assert outcome[0] == "failed" and "exited" in outcome[1]
    assert at < 30


def test_network_down_at_the_deadline_waits_longer(tmp_path, monkeypatch):
    outcome, at = _watch(tmp_path, monkeypatch, lambda t: {"started_pid": 7, "state": "pending"},
                         reachable=False, seconds=10)
    assert outcome[0] == "failed" and "in time" in outcome[1]
    assert at >= 10 + update_helper.NETWORK_GRACE_S


def test_never_connecting_with_network_up_fails_at_the_deadline(tmp_path, monkeypatch):
    outcome, at = _watch(tmp_path, monkeypatch, lambda t: {"started_pid": 7, "state": "pending"},
                         seconds=10)
    assert outcome[0] == "failed" and 10 <= at < 15


def test_rollback_does_nothing_if_confirmed_meanwhile(tmp_path, monkeypatch):
    state_file = tmp_path / "update.json"
    update_helper.write(state_file, {"state": "confirmed", "program_dir": str(tmp_path),
                                     "backup_dir": str(tmp_path / "b")})
    monkeypatch.setattr(update_helper, "launch", lambda state: pytest.fail("relaunched"))
    assert update_helper.roll_back(state_file, "late") == "confirmed"
    assert update_helper.read(state_file)["state"] == "confirmed"


# --- one update at a time ---------------------------------------------------------

def test_second_update_while_one_runs_is_refused(state_dir, tmp_path, monkeypatch):
    import os
    monkeypatch.setattr(updater, "__version__", "0.1.0")
    state_dir.mkdir()
    updater.lock_path().write_text(json.dumps({"pid": os.getppid(), "at": "now"}))
    out = updater.update({}, get=fake_get(make_zip(RELEASE_FILES)))
    assert out["updated"] is False and out["note"] == updater.IN_PROGRESS
    assert updater.lock_path().exists()                     # the other one's lock is kept
    with updater._update_lock:
        updater.lock_path().unlink()
        out = updater.update({}, get=fake_get(make_zip(RELEASE_FILES)))
    assert out["in_progress"] is True


def test_stale_lock_is_taken_over_and_released(state_dir, tmp_path, monkeypatch):
    program = make_program(tmp_path)
    monkeypatch.setattr(updater, "program_dir", lambda: program)
    monkeypatch.setattr(updater, "__version__", "0.1.0")
    monkeypatch.setattr(update_helper, "alive", lambda pid: False)     # its process is gone
    state_dir.mkdir()
    updater.lock_path().write_text(json.dumps({"pid": 999999, "at": "then"}))
    out = updater.update({}, get=fake_get(make_zip(RELEASE_FILES)), run=ok_run,
                         restart=lambda h: None)
    assert out["updated"] is True
    assert not updater.lock_path().exists()


# --- applying state and recovery ---------------------------------------------------

def test_state_says_applying_before_the_first_file_changes(state_dir, tmp_path, monkeypatch):
    program = make_program(tmp_path)
    monkeypatch.setattr(updater, "program_dir", lambda: program)
    monkeypatch.setattr(updater, "__version__", "0.1.0")
    seen = []
    real = update_helper.replace_file

    def spy(source, target):
        seen.append(updater.read_state().get("state"))
        return real(source, target)
    monkeypatch.setattr(update_helper, "replace_file", spy)
    updater.update({}, get=fake_get(make_zip(RELEASE_FILES)), run=ok_run, restart=lambda h: None)
    assert seen and set(seen) == {"applying"}
    assert updater.read_state()["state"] == "pending"


def test_interrupted_apply_is_undone_on_daemon_start(state_dir, tmp_path, monkeypatch):
    program, backup = tmp_path / "p", tmp_path / "b"
    program.mkdir()
    backup.mkdir()
    (program / "windaemon.py").write_text("new, half way")
    (program / "added.py").write_text("new")
    (backup / "windaemon.py").write_text("old")
    updater._write_state({"state": "applying", "pid": 999999, "program_dir": str(program),
                          "backup_dir": str(backup), "created": ["added.py"], "to": "0.2.0"})
    monkeypatch.setattr(update_helper, "alive", lambda pid: False)
    assert updater.on_start() is True
    assert (program / "windaemon.py").read_text() == "old"
    assert not (program / "added.py").exists()
    state = updater.read_state()
    assert state["state"] == "rolled_back" and state["reported"] is False
    assert updater.on_start() is False                     # once


def test_applying_by_a_live_process_is_left_alone(state_dir, monkeypatch):
    updater._write_state({"state": "applying", "pid": 4242, "program_dir": "x", "backup_dir": "y"})
    monkeypatch.setattr(update_helper, "alive", lambda pid: True)
    assert updater.on_start() is False
    assert updater.read_state()["state"] == "applying"


def test_helper_finding_applying_restores(tmp_path, monkeypatch):
    program, backup = tmp_path / "p", tmp_path / "b"
    program.mkdir()
    backup.mkdir()
    (program / "windaemon.py").write_text("new")
    (backup / "windaemon.py").write_text("old")
    state_file = tmp_path / "update.json"
    update_helper.write(state_file, {"state": "applying", "old_pid": 0, "program_dir": str(program),
                                     "backup_dir": str(backup), "argv": ["x"]})
    monkeypatch.setattr(update_helper, "launch", lambda state: "process")
    monkeypatch.setattr(update_helper, "kill", lambda pid: None)
    assert update_helper.run(state_file, sleep=lambda s: None) == "rolled_back"
    assert (program / "windaemon.py").read_text() == "old"


def test_failed_essential_file_puts_everything_back(state_dir, tmp_path, monkeypatch):
    program = make_program(tmp_path)
    monkeypatch.setattr(updater, "program_dir", lambda: program)
    monkeypatch.setattr(updater, "__version__", "0.1.0")
    real = update_helper.replace_file

    def flaky(source, target):
        if target.name == "update_helper.py":
            raise PermissionError(13, "in use", str(target))
        return real(source, target)
    monkeypatch.setattr(update_helper, "replace_file", flaky)
    with pytest.raises(UpdateError, match="nothing changed"):
        updater.update({}, get=fake_get(make_zip(RELEASE_FILES)), run=ok_run,
                       restart=lambda h: None)
    assert (program / "windaemon.py").read_text() == "old daemon"
    assert updater.read_state()["state"] == "failed"
    assert not updater.lock_path().exists()


# --- locked and unchanged files ------------------------------------------------------

def test_unchanged_files_are_not_touched(state_dir, tmp_path, monkeypatch):
    program = make_program(tmp_path)
    (program / "musegadget" / "update_helper.py").write_text("helper")   # same as the release
    monkeypatch.setattr(updater, "program_dir", lambda: program)
    monkeypatch.setattr(updater, "__version__", "0.1.0")
    updater.update({}, get=fake_get(make_zip(RELEASE_FILES)), run=ok_run, restart=lambda h: None)
    assert not (state_dir / "update" / "backup" / "musegadget" / "update_helper.py").exists()


def test_locked_exe_is_renamed_aside(tmp_path, monkeypatch):
    import os
    source, target = tmp_path / "new.exe", tmp_path / "zadig.exe"
    source.write_bytes(b"new")
    target.write_bytes(b"old, running")
    real = os.replace

    def locked(a, b):       # Windows: a running exe cannot be replaced, only renamed
        if str(b) == str(target) and target.exists() and target.read_bytes() == b"old, running":
            raise PermissionError(13, "in use", str(b))
        return real(a, b)
    monkeypatch.setattr(update_helper.os, "replace", locked)
    monkeypatch.setattr(update_helper.time, "sleep", lambda s: None)
    assert update_helper.replace_file(source, target) == "renamed"
    assert target.read_bytes() == b"new"
    assert (tmp_path / "zadig.exe.old").read_bytes() == b"old, running"
    assert update_helper.replace_file(source, target) == "same"


def test_a_locked_non_essential_file_does_not_fail_the_update(state_dir, tmp_path, monkeypatch):
    program = make_program(tmp_path)
    (program / "zadig.exe").write_bytes(b"old exe")
    monkeypatch.setattr(updater, "program_dir", lambda: program)
    monkeypatch.setattr(updater, "__version__", "0.1.0")
    real = update_helper.replace_file

    def stuck(source, target):
        if target.name == "zadig.exe":
            raise PermissionError(13, "in use", str(target))
        return real(source, target)
    monkeypatch.setattr(update_helper, "replace_file", stuck)
    files = {**RELEASE_FILES, "zadig.exe": "new exe"}
    out = updater.update({}, get=fake_get(make_zip(files)), run=ok_run, restart=lambda h: None)
    assert out["updated"] is True and out["not_replaced_in_use"] == ["zadig.exe"]
    assert (program / "windaemon.py").read_text() == "new daemon"
    assert updater.read_state()["skipped"] == ["zadig.exe"]
    sent = []
    monkeypatch.setattr(updater, "__version__", "0.2.0")
    updater.on_registered(send=lambda text: sent.append(text) or True)
    assert "zadig.exe" in sent[0]


# --- state file on Windows --------------------------------------------------------

def test_state_write_retries_a_briefly_locked_file(state_dir, monkeypatch):
    import os
    real, failures = os.replace, [2]

    def busy(a, b):
        if failures[0]:
            failures[0] -= 1
            raise PermissionError(13, "in use")
        return real(a, b)
    monkeypatch.setattr(update_helper.os, "replace", busy)
    monkeypatch.setattr(update_helper.time, "sleep", lambda s: None)
    updater._write_state({"state": "pending"})
    assert updater.read_state() == {"state": "pending"}
    assert not list(state_dir.glob("*.tmp")) and not list(state_dir.glob(".*.tmp"))


def test_on_start_never_raises(state_dir, monkeypatch):
    monkeypatch.setattr(updater, "__version__", "0.2.0")
    updater._write_state({"state": "pending", "to": "0.2.0"})

    def broken(data):
        raise PermissionError(13, "in use")
    monkeypatch.setattr(updater, "_write_state", broken)
    assert updater.on_start() is False


# --- overall deadline -------------------------------------------------------------

def test_slow_download_stops_before_the_command_times_out(state_dir, tmp_path, monkeypatch):
    program = make_program(tmp_path)
    monkeypatch.setattr(updater, "program_dir", lambda: program)
    monkeypatch.setattr(updater, "__version__", "0.1.0")
    import os
    big = make_zip({**RELEASE_FILES, "blob.bin": os.urandom(300_000)})
    ticks = iter(range(0, 100_000, 200))         # each read takes minutes
    with pytest.raises(UpdateError, match="too slow"):
        updater.update({}, get=fake_get(big), run=ok_run, restart=lambda h: None,
                       clock=lambda: next(ticks))
    assert (program / "windaemon.py").read_text() == "old daemon"
    assert not updater.lock_path().exists()


def test_no_time_left_for_the_smoke_test_changes_nothing(state_dir, tmp_path, monkeypatch):
    program = make_program(tmp_path)
    monkeypatch.setattr(updater, "program_dir", lambda: program)
    monkeypatch.setattr(updater, "__version__", "0.1.0")
    times = iter([0, 0] + [updater.UPDATE_DEADLINE_S - 10] * 50)   # start, download, then late
    with pytest.raises(UpdateError, match="within the command's time"):
        updater.update({}, get=fake_get(make_zip(RELEASE_FILES)), run=ok_run,
                       restart=lambda h: None, clock=lambda: next(times))
    assert (program / "windaemon.py").read_text() == "old daemon"


@pytest.mark.parametrize("older,newer", [
    ("0.2.5rc1", "0.2.5"), ("v0.2.5b2", "v0.2.5rc1"), ("0.2.5a1", "0.2.5b1"),
    ("0.2.5.dev3", "0.2.5a1"), ("0.2.5-beta", "0.2.5"), ("0.2.4", "0.2.5rc1"),
    ("0.2.5rc1", "0.2.5rc2"), ("0.2.5", "0.2.5.1"), ("v0.9.9", "v0.10.0"),
])
def test_pre_releases_sort_below_the_release(older, newer):
    assert updater.version_tuple(older) < updater.version_tuple(newer)


def test_equal_versions_ignore_v_and_missing_zeros():
    assert updater.version_tuple("v0.2") == updater.version_tuple("0.2.0")
    assert updater.version_tuple("V0.2.5") == updater.version_tuple("0.2.5")
    with pytest.raises(UpdateError):
        updater.version_tuple("beta")


def test_installed_rc_sees_the_final_release_as_newer(state_dir, monkeypatch):
    monkeypatch.setattr(updater, "__version__", "0.2.0rc1")
    assert updater.update({"check_only": True},
                          get=fake_get(make_zip(RELEASE_FILES)))["newer"] is True


def _http_error(url, code, headers, body=b"{}"):
    import email.message
    import urllib.error
    msg = email.message.Message()
    for k, v in headers.items():
        msg[k] = v
    return urllib.error.HTTPError(url, code, "x", msg, io.BytesIO(body))


def test_rate_limited_api_falls_back_to_github_com():
    """A forced update failed with a bare 403 (rate limit, 2026-12-18)."""
    seen = []

    class Final(Response):
        def geturl(self):
            return f"https://github.com/{updater.REPO}/releases/tag/v0.2.6"

    def get(url, accept=None, method=None):
        seen.append((url, method))
        if "api.github.com" in url:
            raise _http_error(url, 403, {"X-RateLimit-Remaining": "0",
                                         "X-RateLimit-Reset": str(int(time.time()) + 1800)})
        if url.endswith("/releases/latest"):
            return Final(b"<html>")
        if url.endswith("muse-gadget-linux.zip"):
            raise _http_error(url, 404, {})
        return Response(b"")
    release = updater.fetch_release(get=get, assets=updater.platform_assets(False))
    assert release["tag"] == "v0.2.6" and release["asset"] == "muse-gadget-windows.zip"
    assert release["url"].endswith("/releases/download/v0.2.6/muse-gadget-windows.zip")
    assert release["size"] == 0 and "rate-limited" in release["via"]


def test_403_messages_tell_rate_limit_from_refusal():
    def limited(url, accept=None, method=None):
        if "api.github.com" in url:
            raise _http_error(url, 403, {"X-RateLimit-Remaining": "0",
                                         "X-RateLimit-Reset": str(int(time.time()) + 1800)})
        raise OSError("offline")
    with pytest.raises(UpdateError, match=r"rate limit.*about 30 min"):
        updater.fetch_release(get=limited)

    def refused(url, accept=None, method=None):
        raise _http_error(url, 403, {}, b'{"message": "Repository access blocked"}')
    with pytest.raises(UpdateError, match=r"Repository access blocked.*not a rate limit"):
        updater.fetch_release(get=refused)

    calls = []
    def brief(url, accept=None, method=None):           # lifts in 5 s: waited out once
        calls.append(url)
        if len(calls) == 1:
            raise _http_error(url, 429, {"Retry-After": "5"})
        return fake_get(b"zip")(url)
    slept = []
    assert updater.fetch_release(get=brief, sleep=slept.append)["tag"] == "v0.2.0" and slept == [6]


def test_token_only_goes_to_the_api(monkeypatch):
    sent = []

    class Opener:
        def open(self, request, timeout=None):
            sent.append((request.full_url, request.get_header("Authorization")))
            return Response(b"{}")
    monkeypatch.setattr(updater.network, "opener", lambda: Opener())
    monkeypatch.setenv("MUSEGADGET_GITHUB_TOKEN", "t0k")
    updater._get("https://api.github.com/repos/x/y/releases/latest")
    updater._get("https://github.com/x/y/releases/download/v1/a.zip")
    assert sent == [("https://api.github.com/repos/x/y/releases/latest", "Bearer t0k"),
                    ("https://github.com/x/y/releases/download/v1/a.zip", None)]


def test_launch_rechecks_an_ignored_run_then_starts_the_process(tmp_path, monkeypatch):
    runs, popens = [], []
    monkeypatch.setattr(update_helper, "task_exists", lambda: True)
    monkeypatch.setattr(update_helper, "_quiet", lambda argv: runs.append(argv) or 0)
    monkeypatch.setattr(update_helper, "task_state", lambda: "Ready")     # /Run ignored
    monkeypatch.setattr(update_helper, "VERIFY_S", 0)
    monkeypatch.setattr(update_helper, "_state_file", None)

    class FakePopen:
        def __init__(self, *a, **k):
            popens.append(a)

        def poll(self):
            return None
    monkeypatch.setattr(update_helper.subprocess, "Popen", FakePopen)
    via = update_helper.launch({"argv": ["pythonw", "windaemon.py"], "program_dir": str(tmp_path)},
                               sleep=lambda s: None)
    assert via == "process" and len(runs) == update_helper.RUN_TRIES and len(popens) == 1
    assert update_helper._launch["launch_via"] == "process"
    assert update_helper._launch["task_state"] == "Ready"


def test_launch_accepts_a_task_that_runs(tmp_path, monkeypatch):
    # Running with nothing of the old daemon left: a new one slow to write its pid.
    states = iter(["Running", "Running"])
    monkeypatch.setattr(update_helper, "task_exists", lambda: True)
    monkeypatch.setattr(update_helper, "_quiet", lambda argv: 0)
    monkeypatch.setattr(update_helper, "task_state", lambda: next(states))
    monkeypatch.setattr(update_helper, "_state_file", None)
    monkeypatch.setattr(update_helper, "VERIFY_S", 0)
    monkeypatch.setattr(update_helper.subprocess, "Popen", lambda *a, **k: pytest.fail("popen"))
    assert update_helper.launch({"argv": ["x"], "program_dir": str(tmp_path)},
                                sleep=lambda s: None) == "task"
    assert update_helper._launch == {"launch_via": "task", "run_tries": 1, "task_state": "Running"}


def test_helper_gives_a_running_but_slow_daemon_more_time(tmp_path, monkeypatch):
    state_file = tmp_path / "update.json"
    update_helper.write(state_file, {"state": "pending", "old_pid": 0, "program_dir": str(tmp_path),
                                     "backup_dir": str(tmp_path / "b"), "argv": ["x"],
                                     "confirm_s": 5})
    waits = []
    real_wait_for = update_helper.wait_for

    def wait_for(path, test, seconds, sleep=None):
        waits.append(seconds)
        if len(waits) == 2:                                    # the extension: it comes up
            data = update_helper.read(path)
            data.update(started_pid=7, state="confirmed")
            update_helper.write(path, data)
        return real_wait_for(path, test, 0, sleep=lambda s: None)
    monkeypatch.setattr(update_helper, "launch", lambda state: "task")
    monkeypatch.setattr(update_helper, "wait_for", wait_for)
    monkeypatch.setattr(update_helper, "still_starting", lambda: True)
    assert update_helper.run(state_file, sleep=lambda s: None) == "confirmed"
    assert waits == [update_helper.START_WAIT_S,
                     update_helper.START_WAIT_RUNNING_S - update_helper.START_WAIT_S]


def test_not_started_rollback_records_how_it_was_launched(tmp_path, monkeypatch):
    program, backup = tmp_path / "p", tmp_path / "b"
    program.mkdir()
    backup.mkdir()
    state_file = tmp_path / "update.json"
    update_helper.write(state_file, {"state": "pending", "old_pid": 0, "program_dir": str(program),
                                     "backup_dir": str(backup), "argv": ["x"], "confirm_s": 0})

    def launch(state):
        update_helper._launch.clear()
        update_helper._launch.update(launch_via="process", run_tries=2, task_state="Ready")
        return "process"
    monkeypatch.setattr(update_helper, "launch", launch)
    monkeypatch.setattr(update_helper, "kill", lambda pid: None)
    monkeypatch.setattr(update_helper, "still_starting", lambda: False)
    monkeypatch.setattr(update_helper, "task_exists", lambda: True)
    monkeypatch.setattr(update_helper, "task_state", lambda: "Ready")
    monkeypatch.setattr(update_helper, "START_WAIT_S", 0)
    assert update_helper.run(state_file, sleep=lambda s: None) == "rolled_back"
    rb = update_helper.read(state_file)["rollback"]
    assert rb["kind"] == "not_started" and rb["launch_via"] == "process" and rb["run_tries"] == 2
    assert rb["task_state_at_launch"] == "Ready" and rb["task_state"] == "Ready"


def test_mark_started_writes_the_pid_at_once(state_dir, monkeypatch):
    monkeypatch.setattr(updater, "__version__", "9.9.9")
    updater._write_state({"state": "pending", "to": "9.9.9"})
    updater.mark_started()
    assert updater.read_state()["started_pid"] == os.getpid()
    updater._write_state({"state": "pending", "to": "1.0.0"})          # not this version
    updater.mark_started()
    assert "started_pid" not in updater.read_state()


@pytest.mark.parametrize("tag", ["v0.2.9rc1", "v0.2.9RC1", "v0.2.9b2", "v0.2.9-dev", "0.3.0a1"])
def test_prerelease_tags_are_recognised(tag):
    assert updater.is_prerelease(tag)


@pytest.mark.parametrize("tag", ["v0.2.9", "0.3.0", "v0.2.9.1"])
def test_release_tags_are_not_prereleases(tag):
    assert not updater.is_prerelease(tag)


@pytest.mark.parametrize("tag", ["v0.3.0RC1", "v0.3.0rc1"])
def test_prerelease_listed_as_latest_is_not_installed(state_dir, monkeypatch, tag):
    """A pre-release published without GitHub's pre-release mark becomes 'latest'."""
    monkeypatch.setattr(updater, "__version__", "0.2.0")
    get = fake_get(make_zip(RELEASE_FILES), tag=tag)
    checked = updater.update({"check_only": True}, get=get)
    assert checked["newer"] is False and "pre-release" in checked["note"]
    out = updater.update({"force": True}, get=get)
    assert out["updated"] is False and not state_dir.exists()


def test_prerelease_offered_when_asked_for_by_version(state_dir, monkeypatch):
    monkeypatch.setattr(updater, "__version__", "0.2.0")
    get = fake_get(make_zip(RELEASE_FILES), tag="v0.3.0rc1")
    assert updater.update({"check_only": True, "version": "v0.3.0rc1"}, get=get)["newer"] is True


def test_android_apk_check_skips_prerelease(tmp_path, monkeypatch):
    from musegadget.platforms.android import droidapp
    monkeypatch.setattr(droidapp, "__version__", "0.2.0")
    get = fake_get(b"apk", tag="v0.3.0RC1", asset=droidapp.APK_ASSET)
    out = droidapp.apk_update(str(tmp_path), download=True, get=get)
    assert out["newer"] is False and "path" not in out


def test_rate_limited_fallback_adds_v_to_version_and_names_rate_limit():
    """rc7 field (2026-12-21): device.update to 0.2.14rc7 while rate-limited reported
    'release has none of muse-gadget-windows.zip': the fallback looked up tag 0.2.14rc7."""
    seen = []
    limited = {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": str(int(time.time()) + 1800)}

    def get(url, accept=None, method=None):
        seen.append(url)
        if "api.github.com" in url:
            raise _http_error(url, 403, limited)
        if "/download/v0.2.14rc7/" in url:
            return Response(b"")
        raise _http_error(url, 404, {})
    release = updater.fetch_release("0.2.14rc7", get=get, assets=("muse-gadget-windows.zip",))
    assert release["tag"] == "v0.2.14rc7"
    assert release["url"].endswith("/releases/download/v0.2.14rc7/muse-gadget-windows.zip")

    def gone(url, accept=None, method=None):
        if "api.github.com" in url:
            raise _http_error(url, 403, limited)
        raise _http_error(url, 404, {})
    with pytest.raises(UpdateError, match=r"rate limit.*no muse-gadget-windows.zip for v0.2.14rc7"):
        updater.fetch_release("0.2.14rc7", get=gone, assets=("muse-gadget-windows.zip",))


def test_owner_network_files_survive_update_and_android_names_rate_limit():
    assert {"proxy.txt", "relay.txt"} <= updater.KEEP
    kt = (Path(__file__).resolve().parent.parent / "android/app/src/main/java/com/musegadget/hub/ApkUpdate.kt").read_text(encoding="utf-8")
    assert kt.index('"rate limit" in e') < kt.index('"none of" in e')


def test_folders_older_full_packages_shipped_are_removed(state_dir, tmp_path, monkeypatch):
    program = make_program(tmp_path)
    for rel in ("android/app/build.gradle", "ios/README.md", "docs/a.md", "windows/x.cpp",
                "tests/old_test.py", "examples/guard.ps1"):
        (program / rel).parent.mkdir(parents=True, exist_ok=True)
        (program / rel).write_text("old")
    monkeypatch.setattr(updater, "program_dir", lambda: program)
    monkeypatch.setattr(updater, "__version__", "0.1.0")
    updater.update({}, get=fake_get(make_zip(RELEASE_FILES)), run=ok_run, restart=lambda h: None)
    for d in ("android", "ios", "docs", "windows", "tests"):
        assert not (program / d).exists(), d
    assert (program / "examples/guard.ps1").exists()      # not a retired folder


def test_retired_folders_stay_in_a_git_checkout(state_dir, tmp_path, monkeypatch):
    program = make_program(tmp_path)
    (program / ".git").mkdir()
    (program / "android").mkdir()
    (program / "android/x.kt").write_text("mine")
    monkeypatch.setattr(updater, "program_dir", lambda: program)
    monkeypatch.setattr(updater, "__version__", "0.1.0")
    updater.update({}, get=fake_get(make_zip(RELEASE_FILES)), run=ok_run, restart=lambda h: None)
    assert (program / "android/x.kt").read_text() == "mine"
