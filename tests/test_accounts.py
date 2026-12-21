"""Several Muse accounts in one daemon: folders, control of input, notify routing."""

import asyncio
import json
import logging
import threading

import pytest

import windaemon
from musegadget import config, control, notify, triggers
from musegadget.executor import Executor

PAIRING = {"access_token": "a", "refresh_token": "r",
           "access_token_saved_at": 1, "node_id": "gadget-abc123"}


@pytest.fixture(autouse=True)
def clean_control(monkeypatch):
    control.reset()
    now = [100.0]
    monkeypatch.setattr(control, "clock", lambda: now[0])
    yield now
    control.reset()


@pytest.fixture(autouse=True)
def _restore_logging():
    root = logging.getLogger()
    saved = root.handlers[:], root.level
    yield
    for handler in root.handlers:
        if handler not in saved[0]:
            handler.close()
    root.handlers[:], root.level = saved


def two_accounts():
    control.register("main", primary=True)
    control.register("work")


def test_one_account_is_never_held():
    control.register("main", primary=True)
    assert control.claim("main") == "" and control.health() == {}


def test_holder_blocks_others_until_hold_ends(clean_control):
    two_accounts()
    assert control.claim("work") == ""
    clean_control[0] += 59
    assert control.claim("work") == ""          # renews the hold
    clean_control[0] += 30
    assert control.health()["control"] == {"holder": "work", "left_s": 30}
    with control.acting_as("other"):
        assert "work has control" in control.check("input.mouse")
        assert control.check("screen.capture") == ""     # reading is never held
    clean_control[0] += 31
    assert control.claim("other") == ""


def test_primary_takes_control_at_once():
    two_accounts()
    assert control.claim("work") == ""
    assert control.claim("main") == ""
    assert "main has control" in control.claim("work")


def test_disconnect_releases_control():
    two_accounts()
    control.set_connected("work", True)
    control.claim("work")
    control.set_connected("work", False)
    control.register("third")
    assert control.claim("third") == ""
    accounts = {a["name"]: a for a in control.health()["accounts"]}
    assert accounts["main"]["primary"] and not accounts["work"]["connected"]


def test_status_shows_recent_commands_and_controller():
    two_accounts()
    control.set_connected("work", True)
    control.claim("work")
    control.record_command("work", "input.mouse", True, 17)
    state = control.status()
    accounts = {item["name"]: item for item in state["accounts"]}
    assert accounts["work"]["connected"] is True
    assert accounts["main"]["primary"] is True
    assert accounts["work"]["recent_commands"][0]["command"] == "input.mouse"
    assert accounts["work"]["recent_commands"][0]["ok"] is True
    assert "params" not in accounts["work"]["recent_commands"][0]
    assert state["control"]["holder"] == "work"


def test_executor_refuses_actions_for_the_other_account():
    two_accounts()
    control.claim("main")
    with control.acting_as("work"):
        result = Executor().run("input.mouse", {"action": "move", "x": 1, "y": 1})
    assert not result["ok"] and "main has control" in result["error"]


def test_executor_records_command_for_current_account():
    two_accounts()
    with control.acting_as("work"):
        result = Executor().run("unsupported.command", {})
    assert result["ok"] is False
    recent = {a["name"]: a for a in control.status()["accounts"]}["work"]["recent_commands"]
    assert recent[0]["command"] == "unsupported.command"
    assert recent[0]["ok"] is False


def test_executor_history_marks_nonzero_shell_exit_as_failure(tmp_path):
    two_accounts()
    with control.acting_as("work"):
        result = Executor(home=str(tmp_path), windows=False).run("system.run", {"command": "exit 7"})
    assert result["ok"] is True and result["payload"]["exit_code"] == 7
    recent = {a["name"]: a for a in control.status()["accounts"]}["work"]["recent_commands"]
    assert recent[0]["ok"] is False


def test_windows_tray_status_snapshot_is_persisted(tmp_path):
    windaemon._write_control_status(tmp_path, {"accounts": [], "control": None})
    snapshot = config.load_json("control-status.json", tmp_path)
    assert snapshot["accounts"] == [] and snapshot["control"] is None
    assert isinstance(snapshot["updated_at"], int)


def test_daemon_diagnostics_snapshot_is_atomic_and_redacts_proxy_credentials(tmp_path, monkeypatch):
    proxy = "socks5h://me:secret-pass@proxy.example:1080"
    monkeypatch.setattr(windaemon.network, "current", lambda: proxy)
    monkeypatch.setattr(windaemon.network, "pool", lambda: [
        {"proxy": windaemon.network.shown(proxy), "in_use": True, "latency_ms": 37}])
    monkeypatch.setattr(windaemon.socket, "gethostname", lambda: "muse-pc")
    monkeypatch.setattr(windaemon.os, "getpid", lambda: 4321)

    windaemon._write_daemon_status(tmp_path, 1234.0, updated_at=5678)

    path = tmp_path / windaemon.DAEMON_STATUS_FILE
    raw = path.read_text(encoding="utf-8")
    snapshot = json.loads(raw)
    assert snapshot["schema_version"] == 1
    assert snapshot["updated_at"] == 5678 and snapshot["started_at"] == 1234
    assert snapshot["pid"] == 4321 and snapshot["hostname"] == "muse-pc"
    assert snapshot["proxy"] == "socks5h://me:***@proxy.example:1080"
    assert snapshot["proxies"][0]["latency_ms"] == 37
    assert "secret-pass" not in raw
    assert not list(tmp_path.glob(".daemon-status.*.tmp"))


def test_diagnostics_write_failure_does_not_break_control_status(tmp_path, monkeypatch):
    def fail(*_args):
        raise OSError("diagnostic file unavailable")

    monkeypatch.setattr(windaemon, "_write_daemon_status", fail)
    windaemon._write_control_status(tmp_path, {"accounts": [], "control": None}, 1234.0)
    assert config.load_json("control-status.json", tmp_path)["accounts"] == []


def test_trigger_skips_steps_while_another_account_holds(monkeypatch):
    two_accounts()
    sent = []
    monkeypatch.setattr(triggers.notify, "send",
                        lambda text, on_error=None, chat=None, account=None, on_ok=None: sent.append(account) or True)

    class Once:
        rebases = False

        def __init__(self):
            self.hits = [True]

        def check(self):
            return (self.hits.pop(0) if self.hits else False), (1, 2), {}

        def summary(self):
            return {}

    class Runner:
        released, calls = [], []

        def run(self, steps, match=None, stop=None):
            self.calls.append(match)
            return 1

        def release(self):
            return []

    with control.acting_as("work"):
        trigger = triggers.build({"when": "window", "interval_ms": 20, "duration_ms": 2000,
                                  "max_fires": 1, "steps": [{"do": "click"}], "notify": "x"},
                                 condition=Once())
    control.claim("main")
    trigger.runner = Runner()
    trigger.start()
    trigger.thread.join(5)
    status = trigger.status()
    assert "main has control" in status["last_fires"][0]["skipped"] and Runner.calls == []
    assert status["account"] == "work" and sent == ["work"]


class Session:
    registered_at = 1.0

    def __init__(self):
        self.sent = []
        self.done = threading.Event()

    async def send_chat(self, message, chat=None):
        self.sent.append(message)
        self.done.set()


def test_notify_goes_to_the_named_account_else_the_primary():
    two_accounts()
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    main, work = Session(), Session()
    notify.attach(loop, main, "main")
    notify.attach(loop, work, "work")
    try:
        assert notify.send("a", account="work") and work.done.wait(2)
        with control.acting_as("work"):
            notify.send("b")
        assert notify.send("c") and main.done.wait(2)
        assert notify.send("d", account="gone") is False
        for _ in range(50):
            if len(work.sent) == 2:
                break
            threading.Event().wait(0.02)
        assert work.sent == ["a", "b"] and main.sent == ["c"]
    finally:
        notify.detach(main)
        notify.detach(work)
        loop.call_soon_threadsafe(loop.stop)
        thread.join(2)
        loop.close()


def test_account_folders(state):
    assert config.accounts() == []
    config.save_json(config.PAIRING_FILE, PAIRING, config.account_dir("work"))
    config.account_dir("home").mkdir(parents=True)          # not paired: skipped
    config.save_json(config.PAIRING_FILE, PAIRING)
    assert config.accounts() == [("main", state), ("work", state / "accounts" / "work")]
    with pytest.raises(ValueError):
        config.account_dir("../x")


def test_daemon_runs_every_account_in_one_process(state, monkeypatch, tmp_path):
    for name in ("https_proxy", "http_proxy", "HTTPS_PROXY", "HTTP_PROXY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(windaemon, "HERE", tmp_path / "no-such-dir")
    monkeypatch.setenv(config.SDK_TOKEN_ENV, "mgst_" + "a" * 43)
    config.save_json(config.PAIRING_FILE, PAIRING)
    work = config.account_dir("work")
    config.save_json(config.PAIRING_FILE, {**PAIRING, "node_id": "gadget-def456"}, work)
    config.save_json(config.PAIRING_FILE, {"access_token": "a"}, config.account_dir("bad"))
    made = []

    class FakeService:
        def __init__(self, **kwargs):
            made.append(kwargs)

        async def run(self):
            pass

    monkeypatch.setattr(windaemon, "Service", FakeService)
    assert windaemon.main(["--no-token-prompt", "--primary", "work"]) == 0
    assert [m["account"] for m in made] == ["main", "work"]
    assert made[0]["executor"] is made[1]["executor"] and made[1]["directory"] == work
    assert made[1]["identity"].node_id == "gadget-def456"
    assert made[0]["sdk_token"] and made[1]["sdk_token"] is None    # env is the main account's
    assert control.primary() == "work"
    log_text = (state / windaemon.LOG_FILE).read_text(encoding="utf-8")
    assert "account bad: Saved pairing lacks device tokens" in log_text
    assert "--account bad --force" in log_text
    assert windaemon.main(["--no-token-prompt", "--primary", "nobody"]) == 2


def test_service_reads_its_own_folder_and_runs_as_its_account(state):
    from musegadget.identity import Identity
    from musegadget.service import Service

    work = config.account_dir("work")
    config.save_json(config.PAIRING_FILE, {**PAIRING, "pairing_id": "p1"}, work)

    class Probe:
        def run(self, name, params, timeout_ms):
            return {"account": control.current()}

        def specs(self, **_):
            return {}

    service = Service(identity=Identity("02:00:00:ab:c1:23"), executor=Probe(),
                      account="work", directory=work)
    assert service._pairing()["pairing_id"] == "p1" and service._still("p1")
    assert not config.pairing_is("p1")              # the main folder holds nothing
    assert service.run_command("x", {}) == {"account": "work"} and control.current() is None


def test_code_run_calls_keep_the_account():
    from musegadget import coderun

    seen = []
    runtime = coderun.Runtime(lambda name, params: seen.append(control.current())
                              or {"ok": True, "payload": {}}, lambda: [])
    with control.acting_as("work"):
        runtime.run({"code": "call('screen.capture')"})
    assert seen == ["work"]


def test_primary_from_the_owners_file(state, monkeypatch, tmp_path):
    for name in ("https_proxy", "http_proxy", "HTTPS_PROXY", "HTTP_PROXY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(windaemon, "HERE", tmp_path / "no-such-dir")
    config.save_json(config.PAIRING_FILE, PAIRING)
    config.save_json(config.PAIRING_FILE, {**PAIRING, "node_id": "gadget-def456"},
                     config.account_dir("work"))

    class FakeService:
        def __init__(self, **_):
            pass

        async def run(self):
            pass

    monkeypatch.setattr(windaemon, "Service", FakeService)
    (state / config.PRIMARY_FILE).write_text("\ufeffwork\r\n", encoding="utf-8")
    assert windaemon.main(["--no-token-prompt"]) == 0 and control.primary() == "work"
    control.reset()
    assert windaemon.main(["--no-token-prompt", "--primary", "main"]) == 0
    assert control.primary() == "main"          # the flag wins over the file
    control.reset()
    (state / config.PRIMARY_FILE).write_text("gone", encoding="utf-8")
    assert windaemon.main(["--no-token-prompt"]) == 0 and control.primary() == "main"
    assert "names gone, which is not paired" in (state / windaemon.LOG_FILE).read_text(encoding="utf-8")


def test_primary_file_change_applies_without_restart(state, monkeypatch):
    two_accounts()
    monkeypatch.setattr(windaemon, "PRIMARY_POLL_S", 0.01)

    async def body():
        task = asyncio.ensure_future(windaemon._watch_primary(state, ["main", "work"]))
        await asyncio.sleep(0.03)
        (state / config.PRIMARY_FILE).write_text("work", encoding="utf-8")
        await asyncio.sleep(0.05)
        assert control.primary() == "work"
        (state / config.PRIMARY_FILE).write_text("nobody", encoding="utf-8")
        await asyncio.sleep(0.05)
        assert control.primary() == "work"
        (state / config.PRIMARY_FILE).unlink()
        await asyncio.sleep(0.05)
        assert control.primary() == "main"
        task.cancel()

    state.mkdir(parents=True, exist_ok=True)
    for directory in (state, state / config.ACCOUNTS_DIR / "work"):
        directory.mkdir(parents=True, exist_ok=True)
        (directory / config.PAIRING_FILE).write_text("{}", encoding="utf-8")
    asyncio.run(body())


def test_next_account_after_a_deleted_one_wraps_round():
    order = ["main", "a", "b"]
    assert config.next_account(order, "main", ["a", "b"]) == "a"
    assert config.next_account(order, "a", ["main", "b"]) == "b"
    assert config.next_account(order, "b", ["main", "a"]) == "main"
    assert config.next_account(order, "b", []) == ""


def _paired_accounts(root, names):
    for name in names:
        directory = config.account_dir(name, root)
        directory.mkdir(parents=True, exist_ok=True)
        (directory / config.PAIRING_FILE).write_text("{}", encoding="utf-8")


def test_deleting_the_primary_hands_it_to_the_next_account(tmp_path):
    from musegadget import transfer
    _paired_accounts(tmp_path, ["main", "a", "b"])
    assert transfer.delete("main", tmp_path) == {"deleted": "main", "primary": "a"}
    assert config.primary_account(tmp_path) == "a"
    assert transfer.delete("b", tmp_path) == {"deleted": "b"}      # not the primary: unchanged
    assert config.primary_account(tmp_path) == "a"
    _paired_accounts(tmp_path, ["main"])
    assert transfer.delete("a", tmp_path) == {"deleted": "a", "primary": "main"}   # wraps round


def test_daemon_drops_a_deleted_account_and_moves_primary_on(state, monkeypatch):
    control.reset()
    for name in ("main", "a", "b"):
        control.register(name, primary=name == "main")
    _paired_accounts(state, ["main", "a", "b"])
    monkeypatch.setattr(windaemon, "PRIMARY_POLL_S", 0.01)

    async def body():
        task = asyncio.ensure_future(windaemon._watch_primary(state, ["main", "a", "b"]))
        await asyncio.sleep(0.03)
        (state / config.PRIMARY_FILE).unlink(missing_ok=True)
        (state / config.PAIRING_FILE).unlink()
        await asyncio.sleep(0.05)
        assert control.primary() == "a"
        assert [x["name"] for x in control.status()["accounts"]] == ["a", "b"]
        control.set_connected("main", False)        # its session ending late must not bring it back
        assert [x["name"] for x in control.status()["accounts"]] == ["a", "b"]
        task.cancel()

    asyncio.run(body())
    control.reset()


def test_device_names_saved_checked_and_defaulted(tmp_path):
    assert config.device_names(tmp_path) == {}
    names = config.check_device({"display_name": " 客厅手机 ", "model_id": "my-phone", "model_name": "",
                                 "other": "x"})
    assert names == {"display_name": "客厅手机", "model_id": "my-phone"}
    config.save_json(config.DEVICE_FILE, names, tmp_path)
    assert config.device_names(tmp_path) == names
    for bad in ({"model_id": "My Phone"}, {"model_name": "手机"}, {"display_name": "x" * 65},
                {"display_name": "a\nb"}):
        with pytest.raises(ValueError):
            config.check_device(bad)
    config.save_json(config.DEVICE_FILE, {"model_id": "Bad Id"}, tmp_path)
    assert config.device_names(tmp_path) == {}


def test_new_controller_is_published_at_once():
    two_accounts()
    seen = []
    control.set_status_sink(seen.append)
    seen.clear()
    control.claim("work")
    assert seen and seen[-1]["control"]["holder"] == "work"
    count = len(seen)
    control.claim("work")                       # a renewal is not a change
    assert len(seen) == count


def test_status_snapshots_are_written_one_at_a_time_in_order():
    two_accounts()
    inside, overlaps, written = [0], [], []

    def sink(snapshot):
        inside[0] += 1
        overlaps.append(inside[0])
        total = sum(len(a["recent_commands"]) for a in snapshot["accounts"])
        written.append(total)
        inside[0] -= 1
    control.set_status_sink(sink)
    written.clear()
    threads = [threading.Thread(target=control.record_command, args=("work", "x", True, 1))
               for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert max(overlaps) == 1
    assert written == sorted(written)           # never an older snapshot after a newer one


def test_local_status_is_written_on_linux_too(tmp_path, monkeypatch):
    monkeypatch.setattr(windaemon.host, "WINDOWS", False)
    monkeypatch.setattr(windaemon, "_write_daemon_status", lambda *a, **k: None)
    windaemon._publish_local_status(tmp_path, 1234.0)
    control.register("main", primary=True)
    snapshot = config.load_json("control-status.json", tmp_path)
    assert snapshot["accounts"][0]["name"] == "main"
    assert not list(tmp_path.glob(".control-status.*.tmp"))


def test_control_status_write_does_not_fsync(tmp_path, monkeypatch):
    monkeypatch.setattr(windaemon.os, "fsync", lambda fd: pytest.fail("fsync per command"))
    windaemon._write_control_status(tmp_path, {"accounts": [], "control": None})
    assert config.load_json("control-status.json", tmp_path)["control"] is None


def test_account_notes_are_kept_beside_the_account(tmp_path):
    from musegadget import transfer
    config.set_account_note("main", "  书房那台 ", tmp_path)
    assert config.account_notes(tmp_path) == {"main": "书房那台"}
    assert config.account_dir("main", tmp_path) == tmp_path      # the id never changes
    assert transfer.note("main", "", tmp_path) == {"account": "main", "note": ""}
    assert config.account_notes(tmp_path) == {}
    with pytest.raises(ValueError):
        config.set_account_note("main", "x" * 33, tmp_path)
    with pytest.raises(ValueError):
        config.set_account_note("../evil", "a", tmp_path)
    (tmp_path / config.NOTES_FILE).write_text('{"main": "ok", "bad/name": "x", "work": 3}', encoding="utf-8")
    assert config.account_notes(tmp_path) == {"main": "ok"}


def test_deleting_an_account_drops_its_note(tmp_path):
    from musegadget import transfer
    work = tmp_path / config.ACCOUNTS_DIR / "work"
    work.mkdir(parents=True)
    (work / config.PAIRING_FILE).write_text("{}", encoding="utf-8")
    config.set_account_note("work", "工作号", tmp_path)
    assert transfer.delete("work", tmp_path) == {"deleted": "work"}
    assert config.account_notes(tmp_path) == {}


def test_accounts_show_their_muse_name_numbered_when_repeated(tmp_path):
    from musegadget import transfer
    assert config.display_names([("main", "小弟"), ("work", "小弟"), ("x", "")]) == \
        {"main": "小弟1", "work": "小弟2", "x": "x"}
    (tmp_path / config.PAIRING_FILE).write_text("{}", encoding="utf-8")
    work = tmp_path / config.ACCOUNTS_DIR / "work"
    work.mkdir(parents=True)
    (work / config.PAIRING_FILE).write_text("{}", encoding="utf-8")
    config.save_muse_name("小弟", tmp_path)
    config.save_muse_name("小弟", work)
    config.set_account_note("work", "公司", tmp_path)
    assert config.muse_name(tmp_path) == "小弟"
    assert transfer.names(tmp_path)["accounts"] == [
        {"name": "main", "label": "小弟1", "muse_name": "小弟", "note": ""},
        {"name": "work", "label": "小弟2", "muse_name": "小弟", "note": "公司"}]
    control.reset()
    control.register("main", primary=True, muse_name="小弟")
    control.register("work", note="公司")
    control.set_muse_name("work", "小弟")
    accounts = {a["name"]: a for a in control.status()["accounts"]}
    assert accounts["main"]["label"] == "小弟1" and accounts["work"]["label"] == "小弟2"
    assert accounts["work"]["note"] == "公司"
    control.set_notes({"main": "书房"})
    assert {a["name"]: a["note"] for a in control.status()["accounts"]} == {"main": "书房", "work": ""}
    assert control.claim("main") == ""
    assert control.claim("work").startswith("refused: account 小弟1 has control")
    control.reset()
