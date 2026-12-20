"""The connection log: each account's step, attempts and last failure."""

import asyncio
import urllib.error

import pytest

from musegadget import link_client, linkstatus, muse_api


@pytest.fixture(autouse=True)
def fresh():
    linkstatus.clear()
    yield
    linkstatus.clear()


def test_steps_attempts_and_failures(caplog):
    caplog.set_level("INFO", logger="musegadget.link")
    linkstatus.attempt("main")
    linkstatus.step("main", "connect", "muse.test via direct")
    linkstatus.failed("main", "connect", "OSError: refused")
    linkstatus.attempt("main")
    linkstatus.step("main", "handshake")
    e = linkstatus.get("main")
    assert e["step"] == "handshake" and e["attempt"] == 2 and e["failures"] == 1
    assert e["last_error"]["reason"] == "OSError: refused"
    assert "加密握手" in e["text"] and "第 2 次" in e["text"] and "OSError: refused" in e["text"]
    assert "link[main] attempt 1 failed at connect: OSError: refused" in caplog.text
    linkstatus.step("main", "online")
    e = linkstatus.get("main")
    assert e["failures"] == 0 and e["text"].startswith("在线") and "上次失败" not in e["text"]
    assert set(linkstatus.snapshot()) == {"main"}


def test_with_error_reports_why_a_call_failed(monkeypatch):
    def boom(*a, **k):
        raise urllib.error.URLError("no route")
    monkeypatch.setattr(muse_api, "_open", boom)
    (vms, status), why = muse_api.with_error(muse_api.fetch_vms_with_status, "tok", "https://api.test")
    assert vms == [] and status is None and "no route" in why
    assert muse_api.with_error(lambda: 1) == (1, None)


def _session(connect):
    return link_client.LinkSession(
        noise_host="muse.test", vm_id="vm", vm_auth_token="t",
        device=link_client.DeviceDescription(node_id="gadget-abc123", display_name="pc",
                                             version="1", commands=[]),
        run_command=lambda *a: {}, connect=connect)


def test_session_steps_reach_on_step():
    async def connect(url, headers):
        raise OSError("refused")
    session = _session(connect)
    seen = []
    session.on_step = lambda name, detail="": seen.append((name, detail))
    with pytest.raises(OSError):
        asyncio.run(session.run(asyncio.Event()))
    assert seen[0][0] == "connect" and seen[0][1].startswith("muse.test via ")
    assert session.step == "connect"


def test_unanswered_register_ends_the_session(monkeypatch):
    class Ws:
        async def close(self):
            pass

    async def connect(url, headers):
        return Ws()

    session = _session(connect)

    async def handshake(ws):
        return object()

    async def nothing():
        pass

    async def silent():
        await asyncio.sleep(3600)

    monkeypatch.setattr(link_client, "REGISTER_TIMEOUT_S", 0.05)
    monkeypatch.setattr(session, "_handshake", handshake)
    monkeypatch.setattr(session, "_open_control_stream", nothing)
    monkeypatch.setattr(session, "_read_loop", silent)
    steps = []
    session.on_step = lambda name, detail="": steps.append(name)
    outcome = asyncio.run(session.run(asyncio.Event()))
    assert outcome is link_client.Outcome.CLOSED
    assert steps == ["connect", "handshake", "register"]
    assert "did not answer link.register" in session.end_reason
