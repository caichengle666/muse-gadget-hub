import asyncio
import json

from musegadget import capabilities, device_guide
from musegadget.link_client import DeviceDescription, LinkSession


def test_read_off_windows_is_just_the_time(monkeypatch):
    from musegadget.platforms.linux import xsession
    monkeypatch.setattr(capabilities.os, "name", "posix")
    monkeypatch.setattr(xsession, "desktop", lambda *a, **k: None)   # headless, whatever the host has
    out = capabilities.read()
    assert list(out) == ["local_time"] and "T" in out["local_time"]


def test_read_on_a_linux_desktop_reports_accessibility(monkeypatch):
    from musegadget.platforms.linux import xatspi, xsession
    monkeypatch.setattr(capabilities.os, "name", "posix")
    monkeypatch.setattr(xsession, "desktop", lambda *a, **k: object())
    monkeypatch.setattr(xatspi, "availability", lambda: {"available": False})
    assert capabilities.read()["accessibility"] == {"available": False}


def _session(caps, sent):
    device = DeviceDescription("gadget-abcdef", "PC", "1", {}, guide=device_guide.default_guide())
    session = LinkSession(noise_host="h.example", vm_id="vm", vm_auth_token="t", device=device,
                          run_command=lambda *a: {"ok": True, "payload": {}},
                          guide_capabilities=caps)

    async def send(message):
        sent.append(message)
    session.send = send
    return session


def test_guide_carries_live_capabilities():
    sent = []
    asyncio.run(_session(lambda: {"elevated": True}, sent)._invoke(
        {"id": "1", "method": "link.invoke", "command": "device.guide"}))
    payload = sent[0]["payload"]
    assert payload["format"] == "markdown" and payload["capabilities"] == {"elevated": True}


def test_guide_without_or_with_broken_capabilities():
    def broken():
        raise OSError("no desktop")
    for caps in (None, broken, lambda: {"bad": object()}, lambda: "not a dict"):
        sent = []
        asyncio.run(_session(caps, sent)._invoke(
            {"id": "1", "method": "link.invoke", "command": "device.guide"}))
        assert sent[0]["ok"] and "capabilities" not in sent[0]["payload"]
        json.dumps(sent[0])


def test_guide_stays_within_limits():
    guide = device_guide.default_guide()
    assert len(guide.encode()) <= 2048 and "capabilities" in guide
