"""r10 droid fixes: the HCI bridge (TCP) closing marks the transport dead
(B14), plus source-level checks of the Android/GUI fixes that have no
Python runtime here."""
import re
import socket
import struct
import threading
import time
from pathlib import Path

import pytest

import hci_transport as ht

ROOT = Path(__file__).resolve().parents[1]
KT = ROOT / "android/app/src/main/java/com/musegadget/hub"
GUI = ROOT / "windows/Muse-Gadget-Gui.cpp"


def _bridge(token=b"tok"):
    """A one-client fake hcibridge: accepts auth, then hands back the socket."""
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    box = {}

    def serve():
        conn, _ = srv.accept()
        frame = ht.read_frame(conn)
        assert frame == (ht.FRAME_AUTH, token)
        conn.sendall(ht.encode_frame(ht.FRAME_AUTH_OK, b""))
        box["conn"] = conn

    th = threading.Thread(target=serve, daemon=True)
    th.start()
    return srv, srv.getsockname()[1], box, th


def _device():
    srv, port, box, th = _bridge()
    logs = []
    dev = ht.TcpHciDevice("127.0.0.1", port, "tok", logs.append)
    th.join(2)
    return srv, dev, box["conn"], logs


def test_bridge_eof_makes_reads_raise_not_time_out():
    srv, dev, conn, logs = _device()
    try:
        conn.sendall(ht.encode_frame(ht.FRAME_EVENT, b"\x0e\x00"))
        assert dev.read(ht.EP_EVENT_IN, 256, timeout=2000) == b"\x0e\x00"
        conn.close()                       # the bridge goes away
        t0 = time.monotonic()
        with pytest.raises(ht.HciBridgeClosed):
            dev.read(ht.EP_EVENT_IN, 256, timeout=5000)
        assert time.monotonic() - t0 < 2   # woken at once, not after the timeout
        # Every later read on either endpoint, and every send, says so too.
        for ep in (ht.EP_EVENT_IN, ht.EP_ACL_IN, ht.EP_EVENT_IN):
            with pytest.raises(ht.HciBridgeClosed):
                dev.read(ep, 256, timeout=50)
        with pytest.raises(ht.HciBridgeClosed):
            dev.ctrl_transfer(0x20, 0, 0, 0, b"\x03\x0c\x00")
        with pytest.raises(ht.HciBridgeClosed):
            dev.write(ht.EP_ACL_OUT, b"\x00")
        assert any("closed the connection" in m for m in logs)
        assert isinstance(ht.HciBridgeClosed("x"), ConnectionError)
    finally:
        dev.close()
        srv.close()


def test_transport_marks_itself_dead_when_bridge_closes():
    srv, dev, conn, _ = _device()
    logs = []
    t = ht.HciTransport(dev, logs.append)
    disconnects = []
    t.on_disconnect = lambda: disconnects.append(1)
    t.conn_handle = 0x40
    readers = [threading.Thread(target=t._event_loop, daemon=True),
               threading.Thread(target=t._acl_loop, daemon=True)]
    for r in readers:
        r.start()
    # A command waiting for its reply is failed with the reason, not timed out.
    result = {}

    def waiter():
        try:
            t.cmd(ht.HCI_READ_BD_ADDR, timeout=10)
        except Exception as exc:       # noqa: BLE001
            result["exc"] = exc

    w = threading.Thread(target=waiter, daemon=True)
    w.start()
    time.sleep(0.2)
    t0 = time.monotonic()
    conn.close()
    w.join(5)
    for r in readers:
        r.join(5)
    try:
        assert time.monotonic() - t0 < 4
        assert isinstance(result.get("exc"), ht.HciBridgeClosed)
        assert not any(r.is_alive() for r in readers)
        assert t.running is False and t.dead
        assert t.conn_handle is None and disconnects == [1]
        assert sum("HCI LINK LOST" in m for m in logs) == 1
        with pytest.raises(ht.HciBridgeClosed):
            t.cmd(ht.HCI_READ_BD_ADDR, timeout=0.1)
    finally:
        t.close()
        srv.close()


def test_local_close_is_quiet():
    srv, dev, conn, logs = _device()
    dev.close()
    time.sleep(0.2)
    with pytest.raises(ht.HciBridgeClosed):
        dev.read(ht.EP_EVENT_IN, 256, timeout=50)
    assert not any("ended" in m for m in logs)
    conn.close()
    srv.close()


# -- Android / GUI: source checks (no Kotlin or Windows runtime in CI) ---------

def _src(name):
    return (KT / name).read_text(encoding="utf-8")


def test_nodes_class_outside_keepref():
    src = _src("Nodes.kt")
    assert re.search(r'if \(keepRef\) o\.put\("ref", keep\(n\)\)\n\s+o\.put\("class"', src)


def test_gadgetble_prepare_cap_and_service_status():
    src = _src("GadgetBle.kt")
    assert "MAX_PREPARE_BYTES = 4096" in src and "MAX_PREPARE_QUEUE = 64" in src
    import gatt
    assert gatt.MAX_PREPARE_BYTES == 4096 and gatt.MAX_PREPARE_QUEUE == 64
    assert "addedStatus = status" in src
    assert "addedStatus != BluetoothGatt.GATT_SUCCESS" in src


def test_pairing_start_stop_off_main_thread():
    src = _src("MainActivity.kt")
    start = src[src.index("private fun startPairing()"):src.index("private fun confirmPairing()")]
    assert "pairOps.post" in start and "catch (e: Exception)" in start
    assert start.index("pairOps.post") < start.index('Py.call("pair_start"')
    assert start.index("pairOps.post") < start.index("GadgetBle.start(")
    stop = src[src.index("private fun stopPairing("):src.index("override fun onRequestPermissionsResult")]
    assert stop.index("pairOps.post") < stop.index("GadgetBle.stop(") < stop.index('Py.raw("pair_stop")')
    idle = src[src.index('ps.optString("phase") == "idle"'):src.index('} else if (pairing && ps != null)')]
    assert "GadgetBle.stop(" in idle


def test_clipboard_get_serialized():
    assert "ClipActivity.lock.tryLock" in _src("Phone.kt")
    assert "val lock = ReentrantLock()" in _src("ClipActivity.kt")


def test_projection_rechecks_visibility_after_wait():
    src = _src("ProjectionService.kt")
    cap = src[src.index("private fun capture()"):src.index("fun screenshot(")]
    assert cap.count("if (!contentVisible) throw BridgeError(HIDDEN)") >= 3
    # the last check comes after every wait (the first frame, a frame newer than the indicator's hide)
    assert cap.rindex("if (!contentVisible) throw BridgeError(HIDDEN)") > cap.rindex("Thread.sleep(")


def test_gui_spawns_with_explicit_handle_list():
    src = GUI.read_text(encoding="utf-8")
    assert "PROC_THREAD_ATTRIBUTE_HANDLE_LIST" in src
    assert "EXTENDED_STARTUPINFO_PRESENT" in src
