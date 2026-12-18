"""Any USB Bluetooth chip pairs without a code change: found by class codes,
reset or not by its maker, a Broadcom firmware patch picked up by file name."""

import struct
from types import SimpleNamespace

import pytest

import hci_transport
from hci_transport import HciTransport


def _usb(cls=(0, 0, 0), interfaces=()):
    cfg = [SimpleNamespace(bInterfaceClass=a, bInterfaceSubClass=b, bInterfaceProtocol=c)
           for a, b, c in interfaces]
    return type("Dev", (), {"bDeviceClass": cls[0], "bDeviceSubClass": cls[1],
                            "bDeviceProtocol": cls[2], "__iter__": lambda self: iter([cfg])})()


def test_bluetooth_controllers_are_found_by_class_codes():
    assert hci_transport.is_bluetooth_usb(_usb((0xE0, 1, 1)))
    assert hci_transport.is_bluetooth_usb(_usb((0xEF, 2, 1), [(0xFF, 0, 0), (0xE0, 1, 1)]))
    assert not hci_transport.is_bluetooth_usb(_usb((0, 0, 0), [(3, 1, 2)]))      # a keyboard


def test_patch_found_by_vid_pid_and_parsed(tmp_path):
    (tmp_path / "other-0a5c-21e8.hcd").write_bytes(b"x")
    patch = tmp_path / "BCM20702A1-05AC-828D.HCD"
    patch.write_bytes(struct.pack("<HB", 0xFC4C, 2) + b"\x01\x02" + struct.pack("<HB", 0xFC4E, 0))
    assert hci_transport.find_patch(0x05AC, 0x828D, [tmp_path / "missing", tmp_path]) == patch
    assert hci_transport.find_patch(0x8087, 0x0032, [tmp_path]) is None
    assert hci_transport.parse_hcd(patch.read_bytes()) == [(0xFC4C, b"\x01\x02"), (0xFC4E, b"")]
    with pytest.raises(ValueError):
        hci_transport.parse_hcd(b"\x4c\xfc\x05\x00")


def _fake(monkeypatch, maker):
    sent = []

    def cmd(self, opcode, params=b"", timeout=5.0):
        sent.append(opcode)
        if opcode == hci_transport.HCI_READ_LOCAL_VERSION:
            return bytes([0, 6, 0, 0, 6]) + struct.pack("<HH", maker, 0)
        if opcode == hci_transport.HCI_READ_BD_ADDR:
            return bytes([0, 1, 2, 3, 4, 5, 6])
        if opcode == hci_transport.HCI_LE_READ_BUFFER_SIZE:
            return bytes([0]) + struct.pack("<H", 27) + bytes([8])
        return bytes([0]) + bytes(8)

    monkeypatch.setattr(HciTransport, "cmd", cmd)
    monkeypatch.setattr(HciTransport, "_event_loop", lambda self: None)
    monkeypatch.setattr(HciTransport, "_acl_loop", lambda self: None)
    monkeypatch.setattr(hci_transport.time, "sleep", lambda s: None)
    return HciTransport(SimpleNamespace(), lambda m: None), sent


@pytest.mark.parametrize("maker, resets", [(2, False), (15, True), (93, True), (10, True), (999, True)])
def test_reset_follows_the_chips_maker(monkeypatch, maker, resets):
    transport, sent = _fake(monkeypatch, maker)
    transport.start()
    assert (hci_transport.HCI_RESET in sent) is resets


def test_explicit_choice_wins(monkeypatch):
    transport, sent = _fake(monkeypatch, 2)
    transport.start(no_reset=False)
    assert hci_transport.HCI_RESET in sent
    transport, sent = _fake(monkeypatch, 15)
    transport.start(no_reset=True)
    assert hci_transport.HCI_RESET not in sent


def test_broadcom_patch_is_loaded_then_the_chip_reset(monkeypatch, tmp_path):
    patch = tmp_path / "BCM20702A1-05ac-828d.hcd"
    patch.write_bytes(struct.pack("<HB", 0xFC4C, 1) + b"\x00" + struct.pack("<HB", 0xFC4E, 0))
    transport, sent = _fake(monkeypatch, 15)
    transport.start(patch=patch)
    i = sent.index(hci_transport.BCM_DOWNLOAD_MINIDRIVER)
    assert sent[i + 1:i + 4] == [0xFC4C, 0xFC4E, hci_transport.HCI_RESET]
    assert sent.count(hci_transport.HCI_RESET) == 1
    transport, sent = _fake(monkeypatch, 2)                  # not a Broadcom chip: ignored
    transport.start(patch=patch)
    assert hci_transport.BCM_DOWNLOAD_MINIDRIVER not in sent


def test_bt4_controller_answering_0x0c_to_disable_stays_on_legacy(monkeypatch):
    """BCM20702 05ac:828d (2026-12-18): legacy disable -> 0x0C, extended commands
    unknown (0x01). Advertising must go on with the legacy commands."""
    sent = []

    def cmd(self, opcode, params=b"", timeout=5.0):
        sent.append(opcode)
        if opcode == hci_transport.HCI_LE_SET_ADV_ENABLE and params == b"\x00":
            return b"\x0c"
        if opcode in (hci_transport.HCI_LE_SET_EXT_ADV_ENABLE, hci_transport.HCI_LE_REMOVE_ADV_SET,
                      hci_transport.HCI_LE_SET_EXT_ADV_PARAMS):
            return b"\x01"
        return b"\x00"

    monkeypatch.setattr(HciTransport, "cmd", cmd)
    transport = HciTransport(SimpleNamespace(), lambda m: None)
    transport.advertise("MuseGadget-E37C28", random_addr="c8:63:df:8a:7f:54")
    assert hci_transport.HCI_LE_SET_EXT_ADV_PARAMS not in sent
    assert hci_transport.HCI_LE_SET_ADV_PARAMS in sent and sent[-1] == hci_transport.HCI_LE_SET_ADV_ENABLE
    sent.clear()
    transport.advertise("MuseGadget-E37C28")                   # a re-advertise skips the probe
    assert hci_transport.HCI_LE_SET_EXT_ADV_ENABLE not in sent


def test_apple_broadcom_vendor_class_counts_as_bluetooth():
    apple = _usb((0xFF, 1, 1)); apple.idVendor = 0x05AC
    assert hci_transport.is_bluetooth_usb(apple)
    other = _usb((0xFF, 1, 1)); other.idVendor = 0x1234          # vendor class elsewhere: not ours
    assert not hci_transport.is_bluetooth_usb(other)
