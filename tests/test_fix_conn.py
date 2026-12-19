"""Connection robustness: unpairing keeps the owner's files, one account's crash
leaves the others running, rotated tokens survive a failed save, proxy failover
acts on the proxy that failed, re-paired accounts show again, icacls runs once
without a window, and commands run off the default thread pool."""

import asyncio
import json
import os
import subprocess
import threading
import time

import pytest

from musegadget import config, control, link_client, muse_api, network, service as service_mod
from musegadget.identity import Identity
from musegadget.service import Service

PAIRING = {"access_token": "a", "refresh_token": "r", "access_token_saved_at": 1,
           "node_id": "gadget-abc123", "pairing_id": "p1"}


class Probe:
    def run(self, name, params, timeout_ms):
        return {"ok": True, "payload": {"thread": threading.current_thread().name}}

    def specs(self, **_):
        return {}


def _service(directory, account=config.MAIN_ACCOUNT):
    return Service(identity=Identity("02:00:00:ab:c1:23"), executor=Probe(),
                   account=account, directory=directory)


@pytest.fixture(autouse=True)
def clean_control():
    control.reset()
    yield
    control.reset()


# 1. Unpairing removes only what the pairing owns -----------------------------

def test_forget_owner_keeps_the_owners_files_in_the_state_root(state):
    config.save_json(config.PAIRING_FILE, PAIRING, state)
    config.save_json(config.PAIRING_SIDECAR, PAIRING, state)
    config.save_json(config.MUSE_FILE, {"muse_name": "x"}, state)
    kept = ["notes.json", "primary.txt", "triggers.json", "update.json", "github_token",
            "device.json", "guard.json", "control-status.json", "daemon-status.json",
            "windaemon.log", config.IDENTITY_FILE, config.SDK_TOKEN_FILE]
    for name in kept:
        (state / name).write_text("{}", encoding="utf-8")
    (state / config.ACCOUNTS_DIR / "work").mkdir(parents=True)
    assert config.forget_owner(state, pairing=PAIRING)
    for name in kept:
        assert (state / name).is_file(), name
    assert (state / config.ACCOUNTS_DIR / "work").is_dir()
    for name in (config.PAIRING_FILE, config.PAIRING_SIDECAR, config.MUSE_FILE):
        assert not (state / name).exists(), name


def test_forget_owner_leaves_a_new_pairing_alone(state):
    config.save_json(config.PAIRING_FILE, {**PAIRING, "pairing_id": "p2"}, state)
    assert not config.forget_owner(state, pairing=PAIRING)
    assert (state / config.PAIRING_FILE).is_file()


def test_forget_owner_matches_rotated_tokens_held_in_memory(state):
    config.save_json(config.PAIRING_FILE, PAIRING, state)
    rotated = {**PAIRING, "access_token": "a2", "refresh_token": "r2", "access_token_saved_at": 9}
    assert config.forget_owner(state, pairing=rotated)
    assert not (state / config.PAIRING_FILE).exists()


# 2. One account's crash does not stop the others ----------------------------

def test_a_crashing_account_is_restarted_and_the_others_keep_running(monkeypatch, caplog):
    monkeypatch.setattr(service_mod, "RESTART_MIN_S", 0.01)
    runs = {"bad": 0, "good": 0}

    class Fake:
        def __init__(self, account, crashes):
            self.account, self.crashes = account, crashes
            self._stop = asyncio.Event()

        async def run(self):
            runs[self.account] += 1
            if runs[self.account] <= self.crashes:
                raise PermissionError("pairing.json is locked")
            await asyncio.sleep(0.05)

    async def body():
        await asyncio.gather(service_mod.supervise(Fake("bad", 2)),
                             service_mod.supervise(Fake("good", 0)))

    with caplog.at_level("ERROR"):
        asyncio.run(body())
    assert runs == {"bad": 3, "good": 1}
    assert "account bad: the connection loop failed" in caplog.text
    assert "PermissionError" in caplog.text


def test_supervise_backoff_doubles_to_the_max(monkeypatch):
    waits = []

    class Fake:
        account = "x"

        def __init__(self):
            self._stop = asyncio.Event()

        async def run(self):
            if len(waits) >= 8:
                self._stop.set()
                return
            raise OSError("boom")

    async def fake_wait_for(awaitable, timeout):
        waits.append(timeout)
        awaitable.close()
        raise asyncio.TimeoutError

    monkeypatch.setattr(service_mod.asyncio, "wait_for", fake_wait_for)
    asyncio.run(service_mod.supervise(Fake()))
    assert waits == [5, 10, 20, 40, 80, 160, 300, 300]


def test_uncaught_exceptions_go_to_the_log(monkeypatch, caplog):
    monkeypatch.setattr("sys.excepthook", None)
    monkeypatch.setattr(threading, "excepthook", threading.excepthook)
    service_mod.log_uncaught()
    import sys
    with caplog.at_level("ERROR"):
        try:
            raise RuntimeError("main thread")
        except RuntimeError:
            sys.excepthook(*sys.exc_info())
        t = threading.Thread(target=lambda: 1 / 0, name="worker-x")
        t.start()
        t.join()

        async def body():
            service_mod.log_loop_exceptions()
            asyncio.get_running_loop().call_exception_handler(
                {"message": "task exception was never retrieved", "exception": ValueError("v")})
        asyncio.run(body())
    assert "RuntimeError: main thread" in caplog.text
    assert "thread worker-x" in caplog.text and "ZeroDivisionError" in caplog.text
    assert "never retrieved" in caplog.text and "ValueError: v" in caplog.text


# 3. Rotated tokens survive a failed save; one 401 does not unpair ------------

def _rotate(monkeypatch, tokens, status=200):
    monkeypatch.setattr(muse_api, "refresh_device_token",
                        lambda *a, **k: (tokens, status))


def test_rotation_save_failure_keeps_the_tokens_and_retries(state, monkeypatch):
    monkeypatch.setattr(service_mod, "SAVE_RETRY_DELAYS_S", (0.01, 0.01, 0.01))
    config.save_json(config.PAIRING_FILE, PAIRING, state)
    _rotate(monkeypatch, {"access_token": "a2", "refresh_token": "r2"})
    real_save = config.save_json
    failing = {"n": 2}

    def flaky_save(name, data, directory=None):
        if name == config.PAIRING_FILE and failing["n"] > 0:
            failing["n"] -= 1
            raise PermissionError("held by a scanner")
        return real_save(name, data, directory)

    monkeypatch.setattr(config, "save_json", flaky_save)
    svc = _service(state)

    async def body():
        rotated = await svc._maybe_refresh(dict(PAIRING), force=True)
        assert rotated["refresh_token"] == "r2"
        # Not saved yet: the service still uses the rotated tokens, and so does
        # a restart (the sidecar beside pairing.json).
        assert svc._pairing()["refresh_token"] == "r2"
        assert config.load_pairing(state)["refresh_token"] == "r2"
        assert config.load_json(config.PAIRING_FILE, state)["refresh_token"] == "r"
        await svc._persist_task

    asyncio.run(body())
    assert config.load_json(config.PAIRING_FILE, state)["refresh_token"] == "r2"
    assert not (state / config.PAIRING_SIDECAR).exists()
    assert svc._rotated is None


def test_sidecar_is_used_only_when_newer_and_the_same_pairing(state):
    config.save_json(config.PAIRING_FILE, PAIRING, state)
    newer = {**PAIRING, "refresh_token": "r2", "access_token_saved_at": 50}
    config.save_json(config.PAIRING_SIDECAR, newer, state)
    assert config.load_pairing(state) == newer
    config.save_json(config.PAIRING_SIDECAR, {**newer, "pairing_id": "other"}, state)
    assert config.load_pairing(state) == PAIRING
    config.save_json(config.PAIRING_SIDECAR, {**newer, "access_token_saved_at": 0}, state)
    assert config.load_pairing(state) == PAIRING
    (state / config.PAIRING_FILE).unlink()
    assert config.load_pairing(state) is None       # unpaired: a stale sidecar means nothing


def test_one_refresh_401_does_not_unpair_but_repeated_ones_do(state, monkeypatch):
    config.save_json(config.PAIRING_FILE, PAIRING, state)
    (state / "notes.json").write_text("{}", encoding="utf-8")
    _rotate(monkeypatch, None, 401)
    now = [1000.0]
    monkeypatch.setattr(service_mod.time, "monotonic", lambda: now[0])
    svc = _service(state)

    async def attempt():
        return await svc._maybe_refresh(dict(PAIRING), force=True)

    assert asyncio.run(attempt()) is None
    assert (state / config.PAIRING_FILE).is_file()
    now[0] += 300
    assert asyncio.run(attempt()) is None
    assert (state / config.PAIRING_FILE).is_file()
    now[0] += 299                                   # 3 refusals but within 10 min
    asyncio.run(attempt())
    assert (state / config.PAIRING_FILE).is_file()
    now[0] += 301
    asyncio.run(attempt())                          # refused for over 10 min: revoked
    assert not (state / config.PAIRING_FILE).exists()
    assert (state / "notes.json").is_file()


def test_refresh_401_uses_newer_tokens_saved_meanwhile(state, monkeypatch):
    newer = {**PAIRING, "refresh_token": "r2", "access_token_saved_at": 50}
    config.save_json(config.PAIRING_FILE, PAIRING, state)
    config.save_json(config.PAIRING_SIDECAR, newer, state)
    _rotate(monkeypatch, None, 401)
    svc = _service(state)
    assert asyncio.run(svc._maybe_refresh(dict(PAIRING), force=True)) == newer
    assert svc._refresh_401s == []


def test_a_successful_refresh_clears_the_401_count(state, monkeypatch):
    config.save_json(config.PAIRING_FILE, PAIRING, state)
    svc = _service(state)
    svc._refresh_401s = [1.0, 2.0]
    _rotate(monkeypatch, {"access_token": "a2", "refresh_token": "r2"})
    assert asyncio.run(svc._maybe_refresh(dict(PAIRING), force=True))["refresh_token"] == "r2"
    assert svc._refresh_401s == []
    assert config.load_json(config.PAIRING_FILE, state)["refresh_token"] == "r2"


# 4. Failover acts on the proxy the failed connection used --------------------

@pytest.fixture
def pool(monkeypatch):
    times = {"http://a:1": 10, "http://b:1": 20, "http://c:1": 30}

    def probe(entry):
        ms = times[entry.url]
        if ms is None:
            entry.latency_ms, entry.error = None, "refused"
            entry.failed_at = time.monotonic()
        else:
            entry.latency_ms, entry.error = ms, ""
    monkeypatch.setattr(network, "_probe", probe)
    network.apply_proxy("http://a:1,http://b:1,http://c:1")
    yield times
    network.apply_proxy("", probe=False)


def test_two_accounts_failing_over_do_not_switch_back(pool):
    assert network.current() == "http://a:1"
    # Both accounts' links went through a; the first moves the pool to b.
    assert network.failover("timed out", "http://a:1") == "http://b:1"
    # The second reports the same failure of a: b stays, a stays benched.
    assert network.failover("timed out", "http://a:1") == "http://b:1"
    benched = {e["proxy"]: e for e in network.pool()}
    assert "skipped_s" in benched["http://a:1"] and "skipped_s" not in benched["http://b:1"]


def test_check_of_a_proxy_no_longer_current_changes_nothing(pool):
    network.failover("down", "http://a:1")
    pool["http://b:1"] = None                       # would fail if it were probed
    assert network.check("http://a:1") == "http://b:1"


def test_service_failover_passes_the_proxy_used(pool):
    network.failover("down", "http://a:1")          # another account moved to b
    assert asyncio.run(Service._failover("down", used="http://a:1")) is True
    assert network.current() == "http://b:1"


def test_link_session_records_its_proxy(pool):
    async def connect(url, headers):
        raise OSError("refused")

    session = link_client.LinkSession(
        noise_host="muse.test", vm_id="vm", vm_auth_token="t",
        device=link_client.DeviceDescription(node_id="gadget-abc123", display_name="pc",
                                             version="1", commands=[]),
        run_command=lambda *a: {}, connect=connect)
    with pytest.raises(OSError):
        asyncio.run(session.run(asyncio.Event()))
    assert session.proxy_used == "http://a:1"


# 5. A re-paired account shows in the status again ----------------------------

def _pair(root, name):
    directory = config.account_dir(name, root)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / config.PAIRING_FILE).write_text(json.dumps(PAIRING), encoding="utf-8")


def test_a_re_paired_account_is_registered_again(state):
    for name in ("main", "a"):
        control.register(name, primary=name == "main")
        _pair(state, name)

    async def body():
        task = asyncio.ensure_future(control.watch_accounts(state, ["main", "a"], poll_s=0.01))
        await asyncio.sleep(0.03)
        (config.account_dir("a", state) / config.PAIRING_FILE).unlink()
        await asyncio.sleep(0.05)
        assert [x["name"] for x in control.status()["accounts"]] == ["main"]
        control.set_connected("a", True)            # late event while unpaired: ignored
        assert [x["name"] for x in control.status()["accounts"]] == ["main"]
        _pair(state, "a")
        await asyncio.sleep(0.05)
        assert [x["name"] for x in control.status()["accounts"]] == ["main", "a"]
        control.set_connected("a", True)
        assert control.connected()["a"] is True
        task.cancel()

    asyncio.run(body())


def test_set_connected_registers_a_paired_account_at_once(state):
    control.register("main", primary=True)
    _pair(state, "main")
    _pair(state, "a")
    config.set_account_note("a", "laptop", state)

    async def body():
        task = asyncio.ensure_future(control.watch_accounts(state, ["main", "a"], poll_s=60))
        await asyncio.sleep(0)
        control.set_connected("a", True)            # before the next poll
        accounts = {x["name"]: x for x in control.status()["accounts"]}
        assert accounts["a"]["connected"] and accounts["a"]["note"] == "laptop"
        control.set_connected("ghost", True)        # never one of this daemon's accounts
        assert "ghost" not in control.connected()
        task.cancel()

    asyncio.run(body())


def test_without_a_watcher_unknown_accounts_stay_unknown():
    control.set_connected("nobody", True)
    assert control.connected() == {}


# 6. icacls: no console window, once per file ---------------------------------

def test_icacls_runs_hidden_and_only_once_per_file(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(config.os, "name", "nt")
    monkeypatch.setenv("USERNAME", "me")
    monkeypatch.setattr(config, "_acl_done", set())
    monkeypatch.setattr(config.subprocess, "run",
                        lambda args, **kw: calls.append((args, kw)))
    directory = tmp_path / "s"
    directory.mkdir()
    for _ in range(5):
        config.save_json("pairing.json", {"x": 1}, directory)
    files = [c for c in calls if c[0][1].endswith("pairing.json")]
    assert len(files) == 1
    assert all(kw["creationflags"] == 0x08000000 for _, kw in calls)
    assert all(kw["stdin"] is subprocess.DEVNULL for _, kw in calls)


def test_icacls_failure_never_fails_a_save(tmp_path, monkeypatch):
    monkeypatch.setattr(config.os, "name", "nt")
    monkeypatch.setenv("USERNAME", "me")
    monkeypatch.setattr(config, "_acl_done", set())

    def slow(*a, **k):
        raise subprocess.TimeoutExpired("icacls", 15)
    monkeypatch.setattr(config.subprocess, "run", slow)
    directory = tmp_path / "s"
    directory.mkdir()
    config.save_json("notes.json", {"a": "b"}, directory)
    assert json.loads((directory / "notes.json").read_text()) == {"a": "b"}


# 7. Commands run on their own threads ----------------------------------------

def test_commands_do_not_use_the_default_pool(state):
    svc = _service(state)
    pool = svc.command_pool()
    assert pool is svc.command_pool()
    assert pool._max_workers == link_client.MAX_CONCURRENT_INVOKES
    assert _service(state, "work").command_pool() is not pool

    sent = []

    async def body():
        loop = asyncio.get_running_loop()
        default_used = []

        from concurrent.futures import ThreadPoolExecutor

        class Spy(ThreadPoolExecutor):
            def submit(self, *a, **k):
                default_used.append(a)
                return super().submit(*a, **k)
        loop.set_default_executor(Spy(max_workers=1))
        session = link_client.LinkSession(
            noise_host="muse.test", vm_id="vm", vm_auth_token="t",
            device=svc.describe(), run_command=svc.run_command, command_pool=pool)

        async def send(message):
            sent.append(message)
        session.send = send
        await session._invoke({"id": "1", "command": "x", "params": {}})
        assert default_used == []

    asyncio.run(body())
    assert sent[0]["ok"] is True
    assert sent[0]["payload"]["thread"].startswith("command-main")


def test_hung_commands_leave_the_default_pool_free(state):
    release = threading.Event()

    class Hang(Probe):
        def run(self, name, params, timeout_ms):
            release.wait(5)
            return {"ok": True, "payload": {}}

    svcs = [Service(identity=Identity("02:00:00:ab:c1:23"), executor=Hang(),
                    account=n, directory=state) for n in ("main", "work")]

    async def body():
        loop = asyncio.get_running_loop()
        from concurrent.futures import ThreadPoolExecutor
        loop.set_default_executor(ThreadPoolExecutor(max_workers=1))
        sessions = []
        for svc in svcs:
            s = link_client.LinkSession(
                noise_host="muse.test", vm_id="vm", vm_auth_token="t",
                device=svc.describe(), run_command=svc.run_command,
                command_pool=svc.command_pool(), invoke_slots=svc._invoke_slots)

            async def send(message):
                pass
            s.send = send
            sessions.append(s)
        tasks = [asyncio.ensure_future(s._invoke({"id": str(i), "command": "x", "params": {}}))
                 for s in sessions for i in range(link_client.MAX_CONCURRENT_INVOKES)]
        await asyncio.sleep(0.05)
        # Every command thread is busy; maintenance still gets a thread at once.
        assert await asyncio.wait_for(asyncio.to_thread(lambda: "ok"), 1) == "ok"
        release.set()
        await asyncio.gather(*tasks)

    asyncio.run(body())
