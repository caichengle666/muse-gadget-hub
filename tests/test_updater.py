import hashlib
import io
import json
import subprocess
import zipfile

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
    release = {"tag_name": tag, "name": tag, "body": "改进", "published_at": "2026-12-15",
               "assets": [{"name": asset, "browser_download_url": "https://dl/zip",
                           "size": len(zip_bytes),
                           "digest": ("sha256:" + hashlib.sha256(zip_bytes).hexdigest())
                           if digest else None}]}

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
    assert out == {"current": "0.1.0", "latest": "v0.2.0", "newer": True,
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
    assert out["dependencies_installed"] is False          # requirements unchanged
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


def test_changed_requirements_are_installed(tmp_path):
    staging, current = tmp_path / "s", tmp_path / "c"
    staging.mkdir()
    current.mkdir()
    (staging / "requirements.txt").write_text("pyusb\nnewlib\n")
    (current / "requirements.txt").write_text("pyusb\n")
    calls = []

    def run(args, cwd, timeout):
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, "", "")
    assert updater.install_deps(staging, current, run) is True
    assert calls[0][1:4] == ["-m", "pip", "install"]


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
