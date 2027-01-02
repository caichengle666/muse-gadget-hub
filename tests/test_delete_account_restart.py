"""Deleting an account while the daemon runs (2027-01-02, macOS report "删除账号后不会自己
重启进程，导致一直报错"): the apps stop/restart the daemon themselves on every platform, a
deleted account's connection loop goes quiet, nothing of the daemon makes the deleted folder
again, and a start with nothing paired never loops under launchd or systemd."""

import asyncio
import json
import pathlib
import time

import pytest

import windaemon
from musegadget import config, control, link_client, linkstatus, service as service_mod
from musegadget.identity import Identity
from musegadget.service import Service

ROOT = pathlib.Path(__file__).resolve().parents[1]
PAIRING = {"access_token": "a", "refresh_token": "r",
           "access_token_saved_at": 1, "node_id": "gadget-abc123"}


@pytest.fixture(autouse=True)
def clean():
    control.reset()
    linkstatus.clear()
    yield
    control.reset()
    linkstatus.clear()


class _Probe:
    windows = desktop = None

    def specs(self, **_):
        return {}


def test_deleted_account_loop_is_quiet(tmp_path, monkeypatch, caplog):
    work = tmp_path / "accounts" / "work"
    work.mkdir(parents=True)
    control.register("main", primary=True)
    control.register("work")
    control.unregister("work")                  # watch_accounts saw its pairing.json go
    monkeypatch.setattr(service_mod, "UNPAIRED_POLL_S", 0.01)
    svc = Service(identity=Identity("02:00:00:ab:c1:23"), executor=_Probe(),
                  account="work", directory=work)
    monkeypatch.setattr(Service, "describe", lambda self: None)

    async def run():
        task = asyncio.ensure_future(svc.run())
        await asyncio.sleep(0.2)
        svc.stop()
        await asyncio.wait_for(task, 2)
    caplog.set_level("INFO")
    asyncio.run(run())
    assert linkstatus.get("work") is None                   # no 未配对 line left for it
    lines = [r.getMessage() for r in caplog.records]
    assert sum("was deleted; its connection loop waits" in m for m in lines) == 1
    assert not any("not paired" in m or "link[work]" in m for m in lines)
    assert work.is_dir() and not list(work.iterdir())       # nothing written into it


def test_unpaired_but_not_deleted_still_reports(tmp_path, monkeypatch):
    work = tmp_path / "accounts" / "work"
    work.mkdir(parents=True)
    control.register("work")
    monkeypatch.setattr(service_mod, "UNPAIRED_POLL_S", 0.01)
    monkeypatch.setattr(Service, "describe", lambda self: None)
    svc = Service(identity=Identity("02:00:00:ab:c1:23"), executor=_Probe(),
                  account="work", directory=work)

    async def run():
        task = asyncio.ensure_future(svc.run())
        await asyncio.sleep(0.05)
        svc.stop()
        await asyncio.wait_for(task, 2)
    asyncio.run(run())
    assert linkstatus.get("work")["step"] == "not_paired"


def test_rotation_never_makes_a_deleted_folder_again(tmp_path):
    gone = tmp_path / "accounts" / "work"
    result = service_mod.rotate_tokens(dict(PAIRING), "gadget-abc123", "http://127.0.0.1:9", None,
                                       directory=gone)
    assert result[0] is service_mod.Rotation.REPLACED and not gone.exists()


def test_action_ledger_never_makes_a_deleted_folder_again(tmp_path):
    gone = tmp_path / "accounts" / "work"
    cache = link_client.InvokeCache(ledger=gone / "action-ledger.json")
    cache._saved["inv-1"] = (time.time(), "input.touch")
    cache._save_ledger()
    assert not gone.exists()
    ok = tmp_path / "ledger.json"
    cache = link_client.InvokeCache(ledger=ok)
    cache._saved["inv-1"] = (time.time(), "input.touch")
    cache._save_ledger()
    assert "inv-1" in json.loads(ok.read_text())["actions"]


def test_nothing_paired_exit_code_under_launchd():
    assert windaemon._not_paired_exit({}) == 2
    assert windaemon._not_paired_exit({"XPC_SERVICE_NAME": "0"}) == 2
    for label in ("com.musegadget.hub.daemon", "com.musegadget.daemon"):
        assert windaemon._not_paired_exit({"XPC_SERVICE_NAME": label}) == 0
    from macos.app import menubar
    assert {menubar.LABEL, menubar.LEGACY_LABEL} == set(windaemon.LAUNCHD_LABELS)
    assert "LABEL=com.musegadget.daemon" in (ROOT / "macos" / "muse-gadget-mac.sh").read_text()


def test_launchd_start_with_nothing_paired_exits_cleanly(tmp_path, monkeypatch):
    monkeypatch.setenv("XPC_SERVICE_NAME", "com.musegadget.hub.daemon")
    assert windaemon.main(["--state-dir", str(tmp_path / "empty"), "--no-token-prompt"]) == 0
    monkeypatch.delenv("XPC_SERVICE_NAME")
    assert windaemon.main(["--state-dir", str(tmp_path / "empty"), "--no-token-prompt"]) == 2


def test_systemd_units_do_not_restart_nothing_paired():
    from linux.app import helper
    assert "RestartPreventExitStatus=2" in helper.UNIT_TEXT
    assert "RestartPreventExitStatus=2" in (ROOT / "muse-gadget.sh").read_text()


def test_linux_gui_delete_stops_first_and_restarts_only_with_accounts_left(tmp_path, monkeypatch):
    from linux.app import helper
    calls = []
    state = tmp_path / "state"
    (state / "accounts" / "work").mkdir(parents=True)
    config.save_json(config.PAIRING_FILE, PAIRING, state)
    config.save_json(config.PAIRING_FILE, PAIRING, state / "accounts" / "work")
    monkeypatch.setattr(helper, "_root", lambda: state)
    monkeypatch.setattr(helper, "running", lambda: True)

    def stop():
        calls.append(("stop", (state / "accounts" / "work").exists()))
    monkeypatch.setattr(helper, "stop_daemon", stop)
    monkeypatch.setattr(helper, "start_daemon", lambda: calls.append(("start",)))
    r = helper.delete_account("work")
    assert r["ok"] and r["restarted"] and not r["stopped"]
    assert calls == [("stop", True), ("start",)]           # stopped while the folder was still there
    calls.clear()
    r = helper.delete_account("main")
    assert r["ok"] and not r["restarted"] and r["stopped"] and calls == [("stop", False)]


def test_shell_menus_stop_first_and_restart_only_with_accounts_left():
    for path in (ROOT / "muse-gadget.sh", ROOT / "macos" / "muse-gadget-mac.sh"):
        text = path.read_text(encoding="utf-8")
        body = text[text.index('6) read -r -p "删除 $name'):]
        body = body[:body.index(";;")]
        assert body.index("stop_daemon") < body.index("delete 2>&1")
        assert '[ -n "$(account_lines)" ]' in body and "没有账号了，守护进程保持停止。" in body


def test_windows_gui_and_powershell_restart_after_delete_without_a_checkbox():
    gui = (ROOT / "windows" / "Muse-Gadget-Gui.cpp").read_text(encoding="utf-8")
    body = gui[gui.index("void DeleteAccount() {"):]
    body = body[:body.index("\n}\n")] if "\n}\n" in body else body[:body.index("\r\n}\r\n")]
    assert "删除后重启守护进程" not in body and "FIELD_CHECK" not in body
    assert "const bool apply = g_state.running;" in body and "RestartDaemon(false)" in body
    assert 'RunScript(ACT_TOGGLE, {L"daemon-stop"}' in body
    ps = (ROOT / "Muse-Gadget.ps1").read_text(encoding="utf-8-sig")
    block = ps[ps.index("musegadget.transfer --account $account delete"):]
    block = block[:block.index("删除失败。")]
    assert "Get-PairedAccountNames" in block and "Restart-Daemon" in block and "Stop-Daemon" in block
