"""Relay keepalive: Cloudflare cut the relay-to-Muse leg after ~120 s idle (2026-12-21)."""
import asyncio
import struct
import time

from musegadget import link_client
from musegadget.link_client import LinkSession


class Transport:
    def __init__(self):
        self.chunks = []

    def encrypt_body_chunk(self, stream_id, data, service=None):
        self.chunks.append((stream_id, data, service))
        return [b"frame"]


class WS:
    def __init__(self):
        self.sent = []

    async def send(self, frame):
        self.sent.append(frame)


def _session():
    s = object.__new__(LinkSession)
    s._send_lock = asyncio.Lock()
    s._closed = False
    s._running = True
    s._owner_guard = None
    s._requests, s._streams = {}, {}
    s._transport, s._ws = Transport(), WS()
    s._stream_id = 7
    s._last_sent = time.monotonic() - 100
    return s


def test_idle_relay_session_sends_empty_control_message():
    async def go():
        s = _session()
        task = asyncio.ensure_future(s._keepalive_loop(interval=0.05))
        await asyncio.sleep(0.18)
        s._running = False
        await asyncio.sleep(0.06)
        task.cancel()
        return s
    s = asyncio.run(go())
    assert 2 <= len(s._transport.chunks) <= 5
    assert s._transport.chunks[0] == (7, struct.pack("<I", 0), link_client.CONTROL_SERVICE)
    assert s._ws.sent


def test_recent_send_postpones_keepalive():
    async def go():
        s = _session()
        s._last_sent = time.monotonic()
        task = asyncio.ensure_future(s._keepalive_loop(interval=0.3))
        await asyncio.sleep(0.1)
        task.cancel()
        return s
    assert asyncio.run(go())._transport.chunks == []


def test_empty_frame_is_a_skipped_keepalive_and_source_gates_on_relay():
    assert link_client.MessageDecoder().feed(struct.pack("<I", 0)) == []
    src = open(link_client.__file__, encoding="utf-8").read()
    assert "self._relay_keepalive = bool(server_hosts.relay())" in src
    assert "if self._relay_keepalive and self._register_device:" in src
    assert link_client.RELAY_KEEPALIVE_S < 100
