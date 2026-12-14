"""hcibridge.py <-> TcpHciDevice: the TCP HCI relay used to pair a VPS."""
import socket
import threading
import time

import pytest

import hcibridge
import hci_transport as ht

TOKEN = "s3cret-token"


class Radio:
    """USB radio stub: records commands/ACL, hands out queued reads."""

    def __init__(self, reads=None):
        self.commands, self.acl_out = [], []
        self.reads = dict(reads or {})

    def ctrl_transfer(self, *args):
        self.commands.append(bytes(args[-1]))

    def write(self, ep, payload, timeout=0):
        self.acl_out.append((ep, bytes(payload)))

    def read(self, ep, size, timeout=1000):
        queue = self.reads.get(ep)
        if queue:
            return queue.pop(0)
        time.sleep(0.02)
        raise TimeoutError("timed out")


def serve(bridge):
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)

    def loop():
        while True:
            try:
                conn, addr = srv.accept()
            except OSError:
                return
            bridge.serve_client(conn, addr)
    threading.Thread(target=loop, daemon=True).start()
    return srv, srv.getsockname()[1]


def wait_for(predicate, seconds=2.0):
    deadline = time.time() + seconds
    while not predicate() and time.time() < deadline:
        time.sleep(0.01)
    return predicate()


@pytest.fixture
def relay():
    radio = Radio()
    bridge = hcibridge.Bridge(radio, TOKEN)
    srv, port = serve(bridge)
    yield radio, bridge, port
    bridge.running = False
    srv.close()


def test_frame_roundtrip_and_eof():
    a, b = socket.socketpair()
    a.sendall(ht.encode_frame(ht.FRAME_CMD, b"\x03\x0c\x00") + ht.encode_frame(ht.FRAME_AUTH_OK, b""))
    assert ht.read_frame(b) == (ht.FRAME_CMD, b"\x03\x0c\x00")
    assert ht.read_frame(b) == (ht.FRAME_AUTH_OK, b"")
    a.sendall(ht.encode_frame(ht.FRAME_ACL_OUT, b"xyz")[:4])   # cut mid-frame
    a.close()
    assert ht.read_frame(b) is None
    b.close()


def test_commands_and_acl_reach_radio(relay):
    radio, _bridge, port = relay
    dev = ht.TcpHciDevice("127.0.0.1", port, TOKEN, lambda _m: None)
    dev.ctrl_transfer(0x20, 0, 0, 0, b"\x03\x0c\x00")
    dev.write(ht.EP_ACL_OUT, b"\x40\x00\x01\x00\xaa")
    assert wait_for(lambda: radio.commands and radio.acl_out)
    assert radio.commands == [b"\x03\x0c\x00"]
    assert radio.acl_out == [(ht.EP_ACL_OUT, b"\x40\x00\x01\x00\xaa")]
    dev.close()


def test_events_and_acl_flow_back_to_client(relay):
    radio, bridge, port = relay
    dev = ht.TcpHciDevice("127.0.0.1", port, TOKEN, lambda _m: None)
    assert wait_for(lambda: bridge.client is not None)
    radio.reads = {ht.EP_EVENT_IN: [b"\x0e\x04\x01\x03\x0c\x00"],
                   ht.EP_ACL_IN: [b"\x40\x20\x01\x00\xbb"]}
    for ep, ftype in ((ht.EP_EVENT_IN, ht.FRAME_EVENT), (ht.EP_ACL_IN, ht.FRAME_ACL_IN)):
        threading.Thread(target=bridge._usb_reader, args=(ep, ftype), daemon=True).start()
    assert bytes(dev.read(ht.EP_EVENT_IN, 256, timeout=2000)) == b"\x0e\x04\x01\x03\x0c\x00"
    assert bytes(dev.read(ht.EP_ACL_IN, 1024, timeout=2000)) == b"\x40\x20\x01\x00\xbb"
    with pytest.raises(TimeoutError):
        dev.read(ht.EP_EVENT_IN, 256, timeout=50)
    dev.close()


def test_bad_tokens_rejected_without_killing_bridge(relay):
    radio, _bridge, port = relay
    with pytest.raises(SystemExit):
        ht.TcpHciDevice("127.0.0.1", port, "wrong-token", lambda _m: None)
    with pytest.raises(SystemExit):        # non-ASCII: compared as bytes, no crash
        ht.TcpHciDevice("127.0.0.1", port, "令牌令牌令牌", lambda _m: None)
    dev = ht.TcpHciDevice("127.0.0.1", port, TOKEN, lambda _m: None)
    dev.close()


def test_next_client_after_close(relay):
    """close() must wake the reader so the bridge frees its single slot."""
    radio, bridge, port = relay
    for _ in range(3):
        dev = ht.TcpHciDevice("127.0.0.1", port, TOKEN, lambda _m: None)
        dev.close()
        assert wait_for(lambda: bridge.client is None)


def test_silent_client_does_not_block(monkeypatch):
    monkeypatch.setattr(hcibridge, "AUTH_TIMEOUT_S", 0.3)
    bridge = hcibridge.Bridge(Radio(), TOKEN)
    srv, port = serve(bridge)
    try:
        silent = socket.create_connection(("127.0.0.1", port))
        start = time.time()
        dev = ht.TcpHciDevice("127.0.0.1", port, TOKEN, lambda _m: None)
        assert time.time() - start < 3
        dev.close()
        silent.close()
    finally:
        srv.close()


def test_transport_start_failure_releases_bridge(relay):
    """A failed HciTransport.start must close the socket, freeing the bridge."""
    _radio, bridge, port = relay
    dev = ht.TcpHciDevice("127.0.0.1", port, TOKEN, lambda _m: None)
    transport = ht.HciTransport(dev, lambda _m: None)
    transport.cmd = lambda *a, **k: (_ for _ in ()).throw(TimeoutError("no radio"))
    with pytest.raises(TimeoutError):
        transport.start(no_reset=True)
    assert wait_for(lambda: bridge.client is None)
