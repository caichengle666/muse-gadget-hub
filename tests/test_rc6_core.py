"""rc6 core fixes: link.register clock restarts on control frames and grows after
timeouts, register timeouts keep the proxy, a failed session is recorded once with
its real reason, the inbox belongs to the pairing and to its own account, stop
all catches a kept trigger whose retry is starting, the inbox read is retried."""

import asyncio
import json
import threading
import time
from pathlib import Path

import pytest

from musegadget import (config, control, kept, link_client, linkstatus, network, notify,
                        service as service_mod, transfer, triggers)
from musegadget.identity import Identity
from musegadget.link_client import Outcome
from musegadget.service import Service
from musegadget.triggers import TriggerError

PAIRING = {"access_token": "a", "refresh_token": "r", "access_token_saved_at": 1,
           "node_id": "gadget-abc123", "pairing_id": "p1"}


class Probe:
    def run(self, name, params, timeout_ms):
        return {"ok": True, "payload": {}}

    def specs(self, **_):
        return {}


def _service(directory):
    return Service(identity=Identity("02:00:00:ab:c1:23"), executor=Probe(),
                   account=config.MAIN_ACCOUNT, directory=directory)


@pytest.fixture(autouse=True)
def fresh():
    linkstatus.clear()
    control.reset()
    yield
    linkstatus.clear()
    control.reset()


def _link(register_timeout=None):
    async def connect(url, headers):
        class Ws:
            async def close(self):
                pass
        return Ws()
    return link_client.LinkSession(
        noise_host="muse.test", vm_id="vm", vm_auth_token="t",
        device=link_client.DeviceDescription(node_id="gadget-abc123", display_name="pc",
                                             version="1", commands=[]),
        run_command=lambda *a: {}, connect=connect, register_timeout=register_timeout)


def _stub(monkeypatch, session, reader):
    async def handshake(ws):
        return object()

    async def nothing():
        pass

    monkeypatch.setattr(session, "_handshake", handshake)
    monkeypatch.setattr(session, "_open_control_stream", nothing)
    monkeypatch.setattr(session, "_read_loop", reader)


# 1. the register clock ----------------------------------------------------------

def test_control_frames_restart_the_register_clock(monkeypatch):
    session = _link(register_timeout=0.15)

    async def slow_vm():
        # The VM is waking: frames trickle in, the answer comes after 0.4 s.
        for _ in range(4):
            await asyncio.sleep(0.1)
            session._last_control_frame = time.monotonic()
        session.registered_at = time.monotonic()
        await asyncio.sleep(3600)

    _stub(monkeypatch, session, slow_vm)

    async def go():
        stop = asyncio.Event()
        asyncio.get_running_loop().call_later(0.6, stop.set)
        return await session.run(stop)

    assert asyncio.run(go()) is Outcome.STOPPED
    assert not session.register_timed_out and session.end_reason is None


def test_register_timeout_is_the_sessions_and_marked(monkeypatch):
    session = _link(register_timeout=0.05)

    async def silent():
        await asyncio.sleep(3600)

    _stub(monkeypatch, session, silent)
    started = time.monotonic()
    assert asyncio.run(session.run(asyncio.Event())) is Outcome.CLOSED
    assert time.monotonic() - started < 5
    assert session.register_timed_out
    assert "did not answer link.register" in session.end_reason


class FakeSession:
    """Stands in for LinkSession in Service._session."""
    script: list = []
    made: list = []

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.proxy_used = "http://p:1"
        self.registered_at = None
        self.register_timed_out = False
        self.step = "register"
        self.end_reason = None
        self.registered = asyncio.Event()
        FakeSession.made.append(self)

    async def run(self, stop):
        action = FakeSession.script.pop(0)
        if action == "timeout":
            self.register_timed_out = True
            self.end_reason = "the Muse did not answer link.register in 45s"
            return Outcome.CLOSED
        if action == "online":
            self.registered_at = time.monotonic()
            return Outcome.CLOSED
        raise action


@pytest.fixture
def fake_sessions(monkeypatch):
    FakeSession.script, FakeSession.made = [], []
    monkeypatch.setattr(service_mod, "LinkSession", FakeSession)
    monkeypatch.setattr(service_mod.notify, "attach", lambda *a: None)
    monkeypatch.setattr(service_mod.notify, "detach", lambda *a: None)
    return FakeSession


VM = {"vm_id": "vm1", "vm_auth_token": "t", "session_id": "vm1"}


def test_register_limit_grows_45_90_180_and_resets(fake_sessions, tmp_path, monkeypatch):
    monkeypatch.setattr(service_mod.muse_api, "vm_session_id", lambda vm: "vm1")
    svc = _service(tmp_path)
    fake_sessions.script = ["timeout", "timeout", "timeout", "timeout", "online", "timeout"]

    async def go():
        for _ in range(6):
            await svc._session(VM, PAIRING)

    asyncio.run(go())
    limits = [s.kwargs["register_timeout"] for s in fake_sessions.made]
    base = link_client.REGISTER_TIMEOUT_S
    assert base == 45.0
    assert limits == [base, 2 * base, 4 * base, 4 * base, 4 * base, base]
    assert svc._last_register_timed_out


def test_a_raised_session_error_is_recorded_once_with_its_reason(fake_sessions, tmp_path,
                                                                monkeypatch):
    monkeypatch.setattr(service_mod.muse_api, "vm_session_id", lambda vm: "vm1")
    calls = []
    real = linkstatus.failed
    monkeypatch.setattr(service_mod.linkstatus, "failed",
                        lambda *a, **k: (calls.append(a), real(*a, **k)))
    svc = _service(tmp_path)
    fake_sessions.script = [OSError("proxy reset the tunnel")]
    outcome, _ = asyncio.run(svc._session(VM, PAIRING))
    assert outcome is Outcome.CLOSED
    assert len(calls) == 1
    assert calls[0][2] == "OSError: proxy reset the tunnel"
    assert linkstatus.get("main")["last_error"]["reason"] == "OSError: proxy reset the tunnel"


# 2. a register timeout keeps the proxy -------------------------------------------

def _drive_run(monkeypatch, svc, outcomes):
    """Run Service.run with every outside call stubbed; returns the _failover calls."""
    failovers = []
    config.save_json(config.PAIRING_FILE, PAIRING, svc.directory)
    monkeypatch.setattr(svc, "_pairing", lambda: dict(PAIRING))

    async def refreshed(pairing, force=False):
        return pairing
    monkeypatch.setattr(svc, "_maybe_refresh", refreshed)
    monkeypatch.setattr(service_mod.muse_api, "with_error",
                        lambda *a, **k: (([VM], 200), None))
    monkeypatch.setattr(network, "set_target", lambda *a: None)
    monkeypatch.setattr(network, "rerank_if_stale", lambda: None)
    monkeypatch.setattr(network, "current", lambda: "http://p:1")
    monkeypatch.setattr(network, "pool", lambda: ["http://p:1", "http://p:2"])

    async def failover(reason, keep_if_alive=False, used=None):
        failovers.append((reason, keep_if_alive, used))
        return False
    monkeypatch.setattr(svc, "_failover", failover)

    async def session(vm, pairing):
        timed_out = outcomes.pop(0)
        svc._last_proxy = "http://p:1"
        svc._last_register_timed_out = timed_out
        if not outcomes:
            svc.stop()
        return Outcome.CLOSED, 0.0
    monkeypatch.setattr(svc, "_session", session)

    async def sleep(seconds):
        pass
    monkeypatch.setattr(svc, "_sleep", sleep)
    asyncio.run(svc.run())
    return failovers


def test_register_timeout_does_not_bench_the_proxy(tmp_path, monkeypatch):
    svc = _service(tmp_path)
    failovers = _drive_run(monkeypatch, svc, [True, False])
    assert failovers[0] == ("", True, "http://p:1")        # only checked, not benched
    assert failovers[1] == ("Muse link failed or timed out", False, "http://p:1")


# 3. the inbox belongs to the pairing -------------------------------------------------

def test_inbox_is_owned_by_the_pairing(tmp_path):
    assert config.INBOX_FILE in config.PAIRING_OWNED_FILES
    config.save_json(config.PAIRING_FILE, PAIRING, tmp_path)
    config.save_json(config.INBOX_FILE, {"chat": "old-muse-chat"}, tmp_path)
    assert config.forget_owner(tmp_path, pairing=PAIRING)
    assert not (tmp_path / config.INBOX_FILE).exists()


def test_a_new_pairing_drops_the_old_inbox(tmp_path):
    config.save_json(config.INBOX_FILE, {"chat": "old-muse-chat"}, tmp_path)
    config.save_pairing(dict(PAIRING), tmp_path)
    assert not (tmp_path / config.INBOX_FILE).exists()


def test_importing_another_pairing_drops_the_inbox_but_the_same_keeps_it(tmp_path):
    config.save_json(config.INBOX_FILE, {"chat": "c"}, tmp_path)
    newer = {**PAIRING, "access_token_saved_at": 5}
    assert transfer.import_text(tmp_path, json.dumps(newer)) == {
        "imported": "pairing", "node_id": "gadget-abc123"}
    assert not (tmp_path / config.INBOX_FILE).exists()       # was unpaired: another pairing
    config.save_json(config.INBOX_FILE, {"chat": "c"}, tmp_path)
    newest = {**PAIRING, "access_token_saved_at": 9}
    assert "imported" in transfer.import_text(tmp_path, json.dumps(newest))
    assert (tmp_path / config.INBOX_FILE).exists()           # same pairing, newer tokens
    assert "error" in transfer.import_text(tmp_path, json.dumps(newer))
    assert "imported" in transfer.import_text(tmp_path, json.dumps(newer), force=True)
    assert transfer.forget(tmp_path) == {"forgotten": True}
    assert not (tmp_path / config.INBOX_FILE).exists()


def test_inbox_read_is_retried_once(monkeypatch, tmp_path):
    monkeypatch.setenv("MUSEGADGET_STATE_DIR", str(tmp_path))
    config.set_inbox_chat("main", "side-1")
    real = config.load_json
    failures = [PermissionError("being replaced")]

    def flaky(name, directory=None):
        if name == config.INBOX_FILE and failures:
            raise failures.pop()
        return real(name, directory)
    monkeypatch.setattr(config, "load_json", flaky)
    naps = []
    assert config.inbox_chat("main", sleep=naps.append) == "side-1"
    assert naps == [config.INBOX_READ_RETRY_S]
    failures[:] = [PermissionError("x"), PermissionError("y")]
    assert config.inbox_chat("main", sleep=naps.append) is None


# 4. only your own inbox ----------------------------------------------------------------

def test_an_account_may_show_but_not_change_anothers_inbox(monkeypatch, tmp_path):
    monkeypatch.setenv("MUSEGADGET_STATE_DIR", str(tmp_path))
    control.register("main", primary=True, muse_name="龙王")
    control.register("dev1", muse_name="小马哥")
    control.set_connected("main", True)
    control.set_connected("dev1", True)
    with control.acting_as("dev1"):
        triggers.message_inbox({"chat": "side-3"})
    with control.acting_as("main"):
        with pytest.raises(TriggerError, match="only change its own inbox"):
            triggers.message_inbox({"account": "小马哥", "chat": "elsewhere"})
        with pytest.raises(TriggerError, match="only change its own inbox"):
            triggers.message_inbox({"account": "dev1", "clear": True})
        assert triggers.message_inbox({"account": "dev1"})["chat"] == "side-3"
        assert triggers.message_inbox({"account": "main", "chat": "mine"})["set"]
    assert config.inbox_chat("dev1") == "side-3" and config.inbox_chat("main") == "mine"


# 5. stop all and a kept retry that is starting ---------------------------------------------

def test_stop_all_forgets_a_kept_trigger_whose_retry_is_starting(monkeypatch, tmp_path):
    monkeypatch.setenv("MUSEGADGET_STATE_DIR", str(tmp_path))
    monkeypatch.setattr(kept, "_closed", False)
    kept.remember("k1", {"when": "every 1h", "notify": "x"}, None)
    assert kept.is_saved("k1")
    entered, release = threading.Event(), threading.Event()
    started = []

    def start_kept(entry, quiet=False):
        entered.set()
        release.wait(5)
        started.append(entry["id"])
    monkeypatch.setattr(triggers, "start_kept", start_kept)
    stops = []
    real_stop = triggers.stop

    def stop(params, reason="trigger.stop"):
        if params.get("id"):
            stops.append(params["id"])
            return {"stopped": []}
        return real_stop(params, reason)
    entry = kept.load()[0]
    worker = threading.Thread(target=kept._attempt, args=(entry,))
    worker.start()
    assert entered.wait(5)
    assert "k1" not in kept.waiting_ids()          # neither waiting nor running yet
    real_stop({"all": True})
    assert not kept.is_saved("k1")
    monkeypatch.setattr(triggers, "stop", stop)
    release.set()
    worker.join(5)
    assert started == ["k1"] and stops == ["k1"]   # the late start stops itself
