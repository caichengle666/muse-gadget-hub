import queue
import struct
import threading

import pytest

import gatt
import hci_transport as ht
from gatt import AttServer, build_database


class FakeUsb:
    """pyusb lookalike: records commands/ACL, replays queued events."""

    def __init__(self, reply=None):
        self.reply = reply or (lambda opcode, params: None)
        self.events = queue.Queue()
        self.acl_in = queue.Queue()
        self.commands, self.acl_out = [], []

    def ctrl_transfer(self, _rt, _req, _val, _idx, packet):
        opcode, _len = struct.unpack_from("<HB", packet)
        self.commands.append(opcode)
        event = self.reply(opcode, bytes(packet[3:]))
        if event is not None:
            self.events.put(event)
        return len(packet)

    def read(self, endpoint, size, timeout=1000):
        source = self.events if endpoint == ht.EP_EVENT_IN else self.acl_in
        try:
            return source.get(timeout=0.05)
        except queue.Empty:
            raise TimeoutError("timed out") from None

    def write(self, endpoint, packet, timeout=2000):
        self.acl_out.append(bytes(packet))
        return len(packet)


def complete(opcode, ret=b"\x00"):
    params = bytes([1]) + struct.pack("<H", opcode) + ret
    return bytes([0x0E, len(params)]) + params


def status(opcode, code=0):
    params = bytes([code, 1]) + struct.pack("<H", opcode)
    return bytes([0x0F, len(params)]) + params


def running_transport(dev):
    t = ht.HciTransport(dev, lambda _m: None)
    for loop in (t._event_loop,):
        threading.Thread(target=loop, daemon=True).start()
    return t


def test_cmd_complete_and_status():
    def reply(opcode, _p):
        if opcode == ht.HCI_DISCONNECT:
            return status(opcode)
        return complete(opcode, b"\x00\x42")
    t = running_transport(FakeUsb(reply))
    try:
        assert t.cmd(ht.HCI_READ_BD_ADDR) == b"\x00\x42"
        # Disconnect answers with Command Status, not Command Complete.
        assert t.cmd(ht.HCI_DISCONNECT, b"\x40\x00\x13", timeout=1) == b"\x00"
    finally:
        t.running = False


def test_cmd_timeout_leaves_no_stale_waiter_or_result():
    dev = FakeUsb()
    t = running_transport(dev)
    try:
        with pytest.raises(TimeoutError):
            t.cmd(ht.HCI_LE_SET_ADV_ENABLE, b"\x01", timeout=0.1)
        assert ht.HCI_LE_SET_ADV_ENABLE not in t._cmd_waiters
        # The late reply to the timed-out try must not answer the next one.
        t._handle_event(0x0E, complete(ht.HCI_LE_SET_ADV_ENABLE, b"\x0c")[2:])
        dev.reply = lambda op, _p: complete(op, b"\x00")
        assert t.cmd(ht.HCI_LE_SET_ADV_ENABLE, b"\x01", timeout=1) == b"\x00"
    finally:
        t.running = False


def make_db():
    return build_database(device_name="MuseGadget-ABCDEF" * 3, serial="ABCDEF",
                          firmware="1.0.0", on_setup_rx=lambda v: None,
                          on_mg_control=lambda v: None, on_mg_data=lambda v: None,
                          on_nus_rx=lambda v: None)


def acl(handle, pb, payload):
    return struct.pack("<HH", handle | (pb << 12), len(payload)) + payload


def test_feed_acl_reassembles_fragments():
    dev = FakeUsb()
    t = ht.HciTransport(dev, lambda _m: None)
    seen = []
    t.att = type("A", (), {"handle": lambda self, pdu: seen.append(pdu)})()
    att = b"\x12\x10\x00" + b"x" * 40                     # write request, 43 bytes
    l2 = struct.pack("<HH", len(att), 4) + att
    t._feed_acl(acl(0x40, 0, l2[:27]))
    assert not seen
    t._feed_acl(acl(0x40, 1, l2[27:]))
    assert seen == [att] and t.conn_handle == 0x40


def test_feed_acl_fragmented_smp_not_misparsed():
    dev = FakeUsb()
    logs = []
    t = ht.HciTransport(dev, logs.append)
    seen = []
    t.att = type("A", (), {"handle": lambda self, pdu: seen.append(pdu)})()
    t.conn_handle = 0x40
    smp = b"\x01" + b"\x03\x00\x01\x10\x07\x07" + b"\x00" * 30
    l2 = struct.pack("<HH", len(smp), 6) + smp
    t._feed_acl(acl(0x40, 0, l2[:10]))
    t._feed_acl(acl(0x40, 1, l2[10:]))
    assert not seen                                       # never handed to ATT
    assert any("Pairing Request" in m for m in logs)
    assert dev.acl_out and dev.acl_out[-1].endswith(b"\x05\x05")
    t._feed_acl(acl(0x40, 1, b"orphan continuation"))     # start lost: dropped
    assert not seen


def test_send_att_fragments_by_acl_mtu():
    dev = FakeUsb()
    t = ht.HciTransport(dev, lambda _m: None)
    t.conn_handle = 0x41
    t.send_att(b"\x1b" + b"z" * 60)
    assert len(dev.acl_out) == 3
    flags = [struct.unpack_from("<H", p)[0] >> 12 for p in dev.acl_out]
    assert flags == [0, 1, 1]


def test_send_waits_for_completed_packets(monkeypatch):
    import threading
    monkeypatch.setattr(ht, "CREDIT_WAIT_S", 0.05)
    dev = FakeUsb()
    logs = []
    t = ht.HciTransport(dev, logs.append)
    t.conn_handle, t.acl_buffers = 0x41, 2
    t._reset_credits()
    t.send_att(b"\x1b" + b"z" * 60)                       # 3 fragments, 2 buffers
    assert len(dev.acl_out) == 3 and any("no ACL buffer" in m for m in logs)
    logs.clear()
    t._reset_credits()
    t._handle_event(0x13, struct.pack("<BHH", 1, 0x41, 5))  # more than sent: capped
    sender = threading.Thread(target=t.send_att, args=(b"\x1b" + b"z" * 30,))
    sender.start()
    sender.join(1)
    assert not logs and len(dev.acl_out) == 5


def test_adv_packets():
    adv = ht.build_adv_data(gatt.SETUP_SERVICE_UUID, 0x02)
    assert adv[:3] == b"\x02\x01\x06" and adv.endswith(b"\xff\xff\xff\x02")
    assert ht.uuid_le(gatt.SETUP_SERVICE_UUID) in adv
    mg = ht.build_adv_data(gatt.MG_SERVICE_UUID, 0x02)
    assert b"\xff\xff" not in mg[-4:]
    assert ht.build_scan_rsp_data("MuseGadget-ABCDEF")[1] == 0x09


class Att:
    def __init__(self, **kw):
        self.sent = []
        self.db = make_db()
        self.server = AttServer(self.db, self.sent.append, lambda _m: None, **kw)


def test_read_by_type_truncates_long_value():
    a = Att()
    a.server.handle(b"\x08\x01\x00\xff\xff" + gatt.uuid16(0x2A00))
    resp = a.sent[-1]
    assert resp[0] == 0x09 and resp[1] == 23 - 2
    assert len(resp) <= a.server.mtu


def test_mtu_exchange_and_signed_write_dropped():
    a = Att(max_mtu=256)
    a.server.handle(b"\x02" + struct.pack("<H", 517))
    assert a.server.mtu == 256 and a.sent[-1] == b"\x03\x00\x01"
    rx = a.db.characteristic(gatt.SETUP_RX_UUID).value_handle
    count = len(a.sent)
    a.server.handle(b"\xd2" + struct.pack("<H", rx) + b"data" + b"\x00" * 12)
    assert len(a.sent) == count                           # no reply, no write


def test_prepare_queue_limit_and_execute():
    got = []
    a = Att()
    rx = a.db.characteristic(gatt.SETUP_RX_UUID)
    rx_attr = a.db.attributes[rx.value_handle]
    rx_attr.on_write = got.append
    a.server.handle(b"\x16" + struct.pack("<HH", rx.value_handle, 0) + b"hello ")
    a.server.handle(b"\x16" + struct.pack("<HH", rx.value_handle, 6) + b"world")
    a.server.handle(b"\x18\x01")
    assert got == [b"hello world"] and a.sent[-1] == b"\x19"
    for i in range(gatt.MAX_PREPARE_QUEUE):
        a.server.handle(b"\x16" + struct.pack("<HH", rx.value_handle, i) + b"x")
    a.server.handle(b"\x16" + struct.pack("<HH", rx.value_handle, 99) + b"x")
    assert a.sent[-1][0] == 0x01 and a.sent[-1][-1] == gatt.ERR_PREPARE_QUEUE_FULL
    a.server.handle(b"\x18\x00")                          # cancel clears the queue
    assert a.server._prepare == []


def test_cccd_write_and_discovery():
    a = Att()
    a.server.handle(b"\x10\x01\x00\xff\xff" + gatt.uuid16(0x2800))
    assert a.sent[-1][0] == 0x11
    tx = a.db.characteristic(gatt.SETUP_TX_UUID).value_handle
    a.server.handle(b"\x12" + struct.pack("<H", tx + 1) + b"\x01\x00")
    assert a.sent[-1] == b"\x13"


# --- Linux + iPhone pairing fixes ----------------------------------------------

def _meta(sub, body):
    params = bytes([sub]) + body
    return params


def _wait_for(predicate, seconds=2.0):
    import time
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.01)
    return False


def test_remote_connection_parameter_request_is_accepted():
    sent = {}

    def reply(opcode, params):
        sent[opcode] = params
        return complete(opcode, b"\x00\x40\x00")
    t = running_transport(FakeUsb(reply))
    try:
        # handle 0x40, interval 24-40, latency 0, timeout 500 (iOS-like)
        t._handle_event(0x3E, _meta(0x06, struct.pack("<HHHHH", 0x40, 24, 40, 0, 500)))
        assert _wait_for(lambda: ht.HCI_LE_REMOTE_CONN_PARAM_REPLY in sent)
        assert sent[ht.HCI_LE_REMOTE_CONN_PARAM_REPLY] == struct.pack(
            "<HHHHHHH", 0x40, 24, 40, 0, 500, 0, 0)
    finally:
        t.running = False


def test_invalid_connection_parameters_get_a_negative_reply():
    sent = {}

    def reply(opcode, params):
        sent[opcode] = params
        return complete(opcode, b"\x00\x40\x00")
    t = running_transport(FakeUsb(reply))
    try:
        # timeout too short for interval 3200 with latency 10
        t._handle_event(0x3E, _meta(0x06, struct.pack("<HHHHH", 0x40, 6, 3200, 10, 100)))
        assert _wait_for(lambda: ht.HCI_LE_REMOTE_CONN_PARAM_NEG_REPLY in sent)
        assert sent[ht.HCI_LE_REMOTE_CONN_PARAM_NEG_REPLY] == b"\x40\x00\x3b"
    finally:
        t.running = False


def test_conn_params_valid():
    assert ht.conn_params_valid(6, 6, 0, 10)
    assert not ht.conn_params_valid(40, 24, 0, 500)     # min > max
    assert not ht.conn_params_valid(24, 40, 500, 3200)  # latency out of range
    assert not ht.conn_params_valid(24, 3200, 4, 3200)  # timeout too short for it


def test_quiesce_skips_extended_commands_on_a_legacy_controller():
    dev = FakeUsb(lambda op, _p: complete(op, b"\x00"))
    t = running_transport(dev)
    try:
        t._disable_all_advertising()
        assert dev.commands == [ht.HCI_LE_SET_ADV_ENABLE]
    finally:
        t.running = False


def test_quiesce_and_advertise_switch_to_extended_when_legacy_is_disallowed():
    def reply(opcode, _p):
        return complete(opcode, b"\x0c" if opcode in (ht.HCI_LE_SET_ADV_ENABLE,
                                                       ht.HCI_LE_REMOVE_ADV_SET) else b"\x00")
    dev = FakeUsb(reply)
    t = running_transport(dev)
    try:
        t.advertise("MuseGadget-ABCDEF", mode="setup")
        assert ht.HCI_LE_SET_EXT_ADV_ENABLE in dev.commands
        assert ht.HCI_LE_SET_ADV_PARAMS not in dev.commands        # never legacy again
        assert ht.HCI_LE_SET_EXT_ADV_PARAMS in dev.commands and t._ext_adv
    finally:
        t.running = False


def test_non_rotate_mode_advertises_again_after_disconnect():
    dev = FakeUsb(lambda op, _p: complete(op, b"\x00"))
    t = running_transport(dev)
    try:
        t.advertise("MuseGadget-ABCDEF", mode="setup", flags=0x00)
        t._handle_event(0x3E, bytes([0x01, 0x00]) + struct.pack("<H", 0x40) + bytes(16))
        dev.commands.clear()
        t.rotate_once(1)
        assert dev.commands == []                              # connected: nothing
        t._handle_event(0x05, b"\x00" + struct.pack("<H", 0x40) + b"\x13")
        t.rotate_once(2)
        assert dev.commands == [ht.HCI_LE_SET_ADV_ENABLE]
        t.rotate_once(3)
        assert dev.commands == [ht.HCI_LE_SET_ADV_ENABLE]      # once per disconnect
    finally:
        t.running = False


def _conn_complete(status, handle=0x40):
    # sub 0x01: status, handle, role (slave), peer addr type, peer addr, interval, latency, timeout, sca
    return _meta(0x01, bytes([status]) + struct.pack("<HBB", handle, 1, 0)
                 + bytes([1, 2, 3, 4, 5, 6]) + struct.pack("<HHHB", 24, 0, 500, 0))


def test_failed_connection_keeps_no_handle_and_advertising_resumes():
    logs = []
    dev = FakeUsb(lambda opcode, _p: complete(opcode))
    t = ht.HciTransport(dev, logs.append)
    threading.Thread(target=t._event_loop, daemon=True).start()
    try:
        t._adv_mode = "setup"                   # non-rotate: only _readvertise turns it back on
        t._handle_event(0x3E, _conn_complete(0x3E))   # Connection Failed to be Established
        assert t.conn_handle is None
        assert t._readvertise
        assert any("connection failed" in m for m in logs)
        t.rotate_once(1)
        assert ht.HCI_LE_SET_ADV_ENABLE in dev.commands
        assert not t._readvertise
        # rotate mode keeps rotating after a failed connection too
        t._adv_mode = "rotate"
        dev.commands.clear()
        t._handle_event(0x3E, _conn_complete(0x3E))
        t.rotate_once(2)
        assert ht.HCI_LE_SET_ADV_DATA in dev.commands
    finally:
        t.running = False


def test_successful_connection_still_sets_handle():
    t = ht.HciTransport(FakeUsb(), lambda _m: None)
    t._handle_event(0x3E, _conn_complete(0x00, 0x41))
    assert t.conn_handle == 0x41
    t.rotate_once(1)                            # connected: nothing to do
