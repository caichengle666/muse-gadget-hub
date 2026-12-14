"""Complete GATT database + ATT server for the Muse app (Windows HCI port).

Services, in handle order:
  GAP 0x1800 (device name, appearance, peripheral preferred conn params)
  GATT 0x1801 (service changed + CCCD)
  Device Information 0x180A (manufacturer/model/serial/HW/FW/SW revision)
  Battery 0x180F (level 100, read+notify+CCCD)
  musegadgets 65e6635d-... (Control/Data: write-without-response+notify+CCCD)
  Link setup 7fdd3d1c-... (RX write/write-without-response, TX read+notify+CCCD)
  Nordic UART 6e400001-... (RX write, TX notify+CCCD) -- required by mgcommands.h

ATT opcodes handled: Exchange MTU, Find Information, Find By Type Value,
Read By Type, Read, Read Blob, Read Multiple, Read By Group Type,
Write Request, Write Command, Prepare Write, Execute Write (Signed Write
Command is logged and dropped: there is no bonding key). Every request
is logged.
"""

from __future__ import annotations

import struct
import threading
import uuid
from dataclasses import dataclass, field
from typing import Callable

SETUP_SERVICE_UUID = "7fdd3d1c-38ea-46cf-8b46-314ecf5f240c"
SETUP_RX_UUID = "4d593029-28a2-4a6e-a1f0-3c2d5e8f9b01"
SETUP_TX_UUID = "d75dc4ca-7b2b-4e9c-8f0a-1d2e3f4a5b6c"
MG_SERVICE_UUID = "65e6635d-174a-4af0-805e-d1eded7c2a63"
MG_CONTROL_UUID = "732ce4ab-9f36-4f11-9147-0bac4fce97c4"
MG_DATA_UUID = "5b84afdf-3b31-4fef-89e6-514a4a97abb3"
NUS_SERVICE_UUID = "6e400001-b5a3-f393-e0a9-e50e24dcca9e"
NUS_RX_UUID = "6e400002-b5a3-f393-e0a9-e50e24dcca9e"
NUS_TX_UUID = "6e400003-b5a3-f393-e0a9-e50e24dcca9e"
# MCUmgr SMP (BLE firmware update), last service on ESP32 gadgets
# (mg_ble.c SMP_SVC_DEF, append-only handle layout).
SMP_SERVICE_UUID = "8d53dc1d-1db7-4cd3-868b-8a527460aa84"
# Factory test (esp32/main/factory_test.c) and Muse basic service
# (esp32/main/ble_basic.c BASIC_UUID: 4d475342-000X-4000-8000-6c696e6b6267).
FACTORY_SERVICE_UUID = "9fc8783a-cabc-412c-b3c9-eac8e168cc9e"
FACTORY_DEVINFO_UUID = "132fbe4a-3de5-423e-96ea-1dcd09170c4c"
FACTORY_BUTTON_UUID = "26b985c8-8074-4111-8401-1e74702ad718"
MUSE_SERVICE_UUID = "4d475342-0001-4000-8000-6c696e6b6267"
MUSE_STATUS_UUID = "4d475342-0002-4000-8000-6c696e6b6267"
SMP_CHAR_UUID = "da2e7828-fbce-4e01-ae9e-261174997c48"

# Characteristic properties
P_READ, P_WRITE_NR, P_WRITE, P_NOTIFY, P_INDICATE = 0x02, 0x04, 0x08, 0x10, 0x20

# ATT error codes
ERR_INVALID_HANDLE = 0x01
ERR_READ_NOT_PERMITTED = 0x02
ERR_WRITE_NOT_PERMITTED = 0x03
ERR_INVALID_PDU = 0x04
ERR_REQUEST_NOT_SUPPORTED = 0x06
ERR_INVALID_OFFSET = 0x07
ERR_PREPARE_QUEUE_FULL = 0x09
ERR_ATTRIBUTE_NOT_FOUND = 0x0A
ERR_INVALID_ATTRIBUTE_VALUE_LENGTH = 0x0D
# Prepared writes held until Execute Write; the setup protocol's longest
# write is far below this.
MAX_PREPARE_QUEUE = 64
MAX_PREPARE_BYTES = 4096


def uuid_bytes(text: str) -> bytes:
    """UUID in over-the-air little-endian order (16-bit stays 2 bytes)."""
    if len(text) == 4:
        return struct.pack("<H", int(text, 16))
    # BLE sends 128-bit UUIDs fully little-endian (canonical bytes reversed).
    # uuid.UUID.bytes_le is GUID mixed-endian and is WRONG on air: it made
    # every 128-bit service/characteristic UUID unrecognisable to the app
    # (listed by name, then disconnected as 'firmware update needed').
    return uuid.UUID(text).bytes[::-1]


def uuid16(value: int) -> bytes:
    return struct.pack("<H", value)


@dataclass
class Attribute:
    handle: int
    type_uuid: bytes          # over-the-air bytes (2 or 16)
    value: bytes = b""
    readable: bool = True
    writable: bool = False
    on_write: Callable[[bytes], None] | None = None


@dataclass
class Characteristic:
    uuid_text: str
    props: int
    value: bytes = b""
    on_write: Callable[[bytes], None] | None = None
    cccd: bool = False
    decl_handle: int = 0
    value_handle: int = 0
    cccd_handle: int = 0


@dataclass
class Service:
    uuid_text: str
    characteristics: list[Characteristic] = field(default_factory=list)
    start_handle: int = 0
    end_handle: int = 0


class GattDatabase:
    def __init__(self, services: list[Service]):
        self.services = services
        self.attributes: dict[int, Attribute] = {}
        self._by_value_handle: dict[int, Characteristic] = {}
        handle = 0x0001
        for svc in services:
            svc.start_handle = handle
            self.attributes[handle] = Attribute(
                handle, uuid16(0x2800), uuid_bytes(svc.uuid_text))
            handle += 1
            for ch in svc.characteristics:
                ch.decl_handle = handle
                decl = bytes([ch.props]) + struct.pack("<H", handle + 1) + uuid_bytes(ch.uuid_text)
                self.attributes[handle] = Attribute(handle, uuid16(0x2803), decl)
                handle += 1
                ch.value_handle = handle
                self.attributes[handle] = Attribute(
                    handle, uuid_bytes(ch.uuid_text), ch.value,
                    readable=bool(ch.props & P_READ),
                    writable=bool(ch.props & (P_WRITE | P_WRITE_NR)),
                    on_write=ch.on_write)
                self._by_value_handle[handle] = ch
                handle += 1
                if ch.cccd:
                    ch.cccd_handle = handle
                    self.attributes[handle] = Attribute(
                        handle, uuid16(0x2902), b"\x00\x00", writable=True)
                    handle += 1
            svc.end_handle = handle - 1
        self.max_handle = handle - 1

    def characteristic(self, uuid_text: str) -> Characteristic:
        for svc in self.services:
            for ch in svc.characteristics:
                if ch.uuid_text == uuid_text:
                    return ch
        raise KeyError(uuid_text)


def build_database(*, device_name: str, serial: str, firmware: str,
                   on_setup_rx: Callable[[bytes], None],
                   on_mg_control: Callable[[bytes], None],
                   on_mg_data: Callable[[bytes], None],
                   on_nus_rx: Callable[[bytes], None],
                   profile: str = "esp32",
                   node_id: str = "") -> GattDatabase:
    """profile="esp32" mirrors the ESP32 reference registration order
    (ble_server.c ble_svc_gap/gatt_init + s_svcs, factory_test_svcs,
    companions, mg_ble.c s_svcs): GAP, GATT, Link setup, factory test,
    Muse basic, musegadgets, Battery, DIS (manufacturer/model/
    firmware/software only), NUS, SMP last. profile="legacy" is the earlier winpair order (DIS/Battery
    before the Muse services, no SMP), kept for A/B testing: on
    2026-12-13 the iOS app disconnected after service discovery with
    "firmware update needed" against the legacy layout."""
    if profile not in ("esp32", "legacy", "linux"):
        raise ValueError(f"unknown gatt profile: {profile}")
    gap = Service("1800", [
        Characteristic("2a00", P_READ, device_name.encode()),
        Characteristic("2a01", P_READ, struct.pack("<H", 0)),          # appearance: unknown
        Characteristic("2a04", P_READ, struct.pack("<HHHH", 6, 12, 0, 500)),
    ])
    gatt = Service("1801", [
        Characteristic("2a05", P_INDICATE, b"\x00\x00\xff\xff", cccd=True),
    ])
    dis = Service("180a", [
        Characteristic("2a29", P_READ, b"Muse"),
        Characteristic("2a24", P_READ, b"Windows PC"),
        Characteristic("2a25", P_READ, serial.encode()),
        Characteristic("2a27", P_READ, b"1"),
        Characteristic("2a26", P_READ, firmware.encode()),
        Characteristic("2a28", P_READ, b"mg1"),
    ])
    battery = Service("180f", [
        Characteristic("2a19", P_READ | P_NOTIFY, bytes([100]), cccd=True),
    ])
    mg = Service(MG_SERVICE_UUID, [
        Characteristic(MG_CONTROL_UUID, P_WRITE_NR | P_NOTIFY, on_write=on_mg_control, cccd=True),
        Characteristic(MG_DATA_UUID, P_WRITE_NR | P_NOTIFY, on_write=on_mg_data, cccd=True),
    ])
    setup = Service(SETUP_SERVICE_UUID, [
        Characteristic(SETUP_RX_UUID, P_WRITE | P_WRITE_NR, on_write=on_setup_rx),
        Characteristic(SETUP_TX_UUID, P_READ | P_NOTIFY, cccd=True),
    ])
    nus = Service(NUS_SERVICE_UUID, [
        Characteristic(NUS_RX_UUID, P_WRITE | P_WRITE_NR, on_write=on_nus_rx),
        Characteristic(NUS_TX_UUID, P_NOTIFY, cccd=True),
    ])
    if profile == "linux":
        # Linux/HomeLink path (BlueZ musegadget, and the MuseBridge ESP32
        # front-end that paired successfully): GAP+GATT+setup only, no
        # musegadgets/DIS/Battery/NUS, so the app does not take the
        # BLE-gadget firmware-validation path.
        return GattDatabase([gap, gatt, setup])
    if profile == "legacy":
        return GattDatabase([gap, gatt, dis, battery, mg, setup, nus])
    # Factory test (factory_test.c s_ft_chrs): device info JSON read,
    # button read+notify. Stub values; verify signature empty.
    import json as _json
    ft_info = _json.dumps({
        "node": node_id, "version": firmware, "serial": "(none)",
        "colour": "(none)", "region": "(none)", "verify": "",
    }, separators=(",", ":")).encode()
    factory = Service(FACTORY_SERVICE_UUID, [
        Characteristic(FACTORY_DEVINFO_UUID, P_READ, ft_info),
        Characteristic(FACTORY_BUTTON_UUID, P_READ | P_NOTIFY, b"\x00", cccd=True),
    ])
    # Muse basic companion (ble_basic.c s_chrs): status read+notify.
    muse = Service(MUSE_SERVICE_UUID, [
        Characteristic(MUSE_STATUS_UUID, P_READ | P_NOTIFY, b"{}", cccd=True),
    ])
    # ESP32 DIS has exactly four characteristics (mg_ble.c dis_access):
    # manufacturer (Kconfig MUSE_GADGET_BLE_MANUFACTURER), model
    # (muse_board_t.name via mg_glue model()), firmware (app version,
    # esp32/version.txt MAJOR.MINOR.PATCH), software "mg<spec>".
    # Real board combo: Waveshare ESP32-S3-Touch-AMOLED-1.75C
    # (board_waveshare_s3_175c.c .name; Kconfig manufacturer "Waveshare"
    # for MUSE_BOARD_WAVESHARE_S3_175C). No serial/hardware revision.
    dis_esp32 = Service("180a", [
        Characteristic("2a29", P_READ, b"Waveshare"),
        Characteristic("2a24", P_READ, b"Waveshare ESP32-S3-Touch-AMOLED-1.75C"),
        Characteristic("2a26", P_READ, firmware.encode()),
        Characteristic("2a28", P_READ, b"mg1"),
    ])
    smp = Service(SMP_SERVICE_UUID, [
        Characteristic(SMP_CHAR_UUID, P_WRITE | P_WRITE_NR | P_NOTIFY,
                       on_write=lambda v: None, cccd=True),
    ])
    return GattDatabase([gap, gatt, setup, factory, muse, mg, battery,
                         dis_esp32, nus, smp])


class AttServer:
    """ATT request handler bound to one connection's send callback."""

    def __init__(self, db: GattDatabase, send_att: Callable[[bytes], None],
                 log: Callable[[str], None], max_mtu: int = 247):
        self.db = db
        self._send = send_att
        self.log = log
        self.max_mtu = max_mtu
        self.mtu = 23
        self._prepare: list[tuple[int, int, bytes]] = []
        self._lock = threading.Lock()

    # -- helpers ---------------------------------------------------------
    def _error(self, req_op: int, handle: int, err: int) -> None:
        self._send(bytes([0x01, req_op]) + struct.pack("<H", handle) + bytes([err]))

    def _truncate(self, data: bytes) -> bytes:
        return data[: max(0, self.mtu - 1)]

    def notify(self, value_handle: int, value: bytes) -> None:
        self._send(bytes([0x1B]) + struct.pack("<H", value_handle) + value)

    def _send_service_changed(self) -> None:
        sc = self.db.characteristic("2a05")
        self.indicate(sc.value_handle, struct.pack("<HH", 0x0001, 0xFFFF))
        self.log("*** Service Changed indication sent (full range)")

    def indicate(self, value_handle: int, value: bytes) -> None:
        self._send(bytes([0x1D]) + struct.pack("<H", value_handle) + value)

    # -- main entry --------------------------------------------------------
    def handle(self, att: bytes) -> None:
        if not att:
            return
        op = att[0]
        try:
            self.log(f"ATT req op=0x{op:02X} {att.hex()}")
            with self._lock:
                self._dispatch(op, att)
        except Exception as exc:  # never kill the ACL reader thread
            try:
                self.log(f"ATT handler error op=0x{op:02X}: {exc!r}")
                self._error(op, 0x0000, ERR_INVALID_PDU)
            except Exception:
                pass

    def _dispatch(self, op: int, att: bytes) -> None:
        if op == 0x02:      # Exchange MTU
            client = struct.unpack_from("<H", att, 1)[0] if len(att) >= 3 else 23
            self.mtu = max(23, min(client, self.max_mtu))
            self.log(f"*** MTU exchange: client={client}, agreed={self.mtu}")
            self._send(b"\x03" + struct.pack("<H", self.max_mtu))
        elif op == 0x10:    # Read By Group Type
            self._read_by_group_type(att)
        elif op == 0x08:    # Read By Type
            self._read_by_type(att)
        elif op == 0x04:    # Find Information
            self._find_information(att)
        elif op == 0x06:    # Find By Type Value
            self._find_by_type_value(att)
        elif op == 0x0A:    # Read
            self._read(att, blob=False)
        elif op == 0x0C:    # Read Blob
            self._read(att, blob=True)
        elif op == 0x0E:    # Read Multiple
            self._read_multiple(att)
        elif op in (0x12, 0x52):         # Write Request / Write Command
            self._write(att, respond=(op == 0x12))
        elif op == 0xD2:    # Signed Write Command: no bonding, no key; drop it
            self.log("signed write ignored (no bonding)")
        elif op == 0x16:    # Prepare Write
            self._prepare_write(att)
        elif op == 0x18:    # Execute Write
            self._execute_write(att)
        elif op == 0x1E:    # Handle Value Confirmation (indication ack)
            self.log("*** indication confirmed by client")
        else:
            self._error(op, 0x0000, ERR_REQUEST_NOT_SUPPORTED)

    # -- discovery ---------------------------------------------------------
    def _read_by_group_type(self, att: bytes) -> None:
        start, end = struct.unpack_from("<HH", att, 1)
        group_type = att[5:]
        if group_type != uuid16(0x2800):
            self._error(0x10, start, ERR_ATTRIBUTE_NOT_FOUND)
            return
        entries = []
        for svc in self.db.services:
            if start <= svc.start_handle <= end:
                entries.append(struct.pack("<HH", svc.start_handle, svc.end_handle)
                               + uuid_bytes(svc.uuid_text))
        if not entries:
            self._error(0x10, start, ERR_ATTRIBUTE_NOT_FOUND)
            return
        # One response: same entry length, fit in MTU-2.
        entry_len = len(entries[0])
        body = b""
        for e in entries:
            if len(e) != entry_len or len(body) + entry_len > self.mtu - 2:
                break
            body += e
        self._send(bytes([0x11, entry_len]) + body)
        self.log(f"*** service discovery: {len(body) // entry_len} service(s) from 0x{start:04X}")

    def _read_by_type(self, att: bytes) -> None:
        start, end = struct.unpack_from("<HH", att, 1)
        type_uuid = att[5:]
        entries = []
        # An entry's length fits one byte and the response: a long value
        # (e.g. the device name) is truncated, as the spec allows.
        max_value = min(self.mtu - 4, 253)
        for h in sorted(self.db.attributes):
            attr = self.db.attributes[h]
            if start <= h <= end and attr.type_uuid == type_uuid:
                entries.append(struct.pack("<H", h) + attr.value[:max_value])
        if not entries:
            self._error(0x08, start, ERR_ATTRIBUTE_NOT_FOUND)
            return
        entry_len = len(entries[0])
        body = b""
        for e in entries:
            if len(e) != entry_len or len(body) + entry_len > self.mtu - 2:
                break
            body += e
        self._send(bytes([0x09, entry_len]) + body)
        self.log(f"*** read-by-type {type_uuid.hex()}: {len(body) // entry_len} entr(ies)")

    def _find_information(self, att: bytes) -> None:
        start, end = struct.unpack_from("<HH", att, 1)
        picked = [(h, self.db.attributes[h].type_uuid)
                  for h in sorted(self.db.attributes) if start <= h <= end]
        if not picked:
            self._error(0x04, start, ERR_ATTRIBUTE_NOT_FOUND)
            return
        fmt = 0x02 if len(picked[0][1]) == 16 else 0x01
        size = 16 if fmt == 2 else 2
        body = b""
        for h, u in picked:
            if len(u) != size or len(body) + 2 + size > self.mtu - 2:
                break
            body += struct.pack("<H", h) + u
        self._send(bytes([0x05, fmt]) + body)

    def _find_by_type_value(self, att: bytes) -> None:
        start, end, type_uuid = struct.unpack_from("<HHH", att, 1)
        value = att[7:]
        if type_uuid != 0x2800:
            self._error(0x06, start, ERR_ATTRIBUTE_NOT_FOUND)
            return
        body = b""
        for svc in self.db.services:
            if start <= svc.start_handle <= end and uuid_bytes(svc.uuid_text) == value:
                body += struct.pack("<HH", svc.start_handle, svc.end_handle)
        if not body:
            self._error(0x06, start, ERR_ATTRIBUTE_NOT_FOUND)
            return
        self._send(b"\x07" + self._truncate(body))

    # -- reads ---------------------------------------------------------------
    def _read(self, att: bytes, *, blob: bool) -> None:
        handle = struct.unpack_from("<H", att, 1)[0]
        offset = struct.unpack_from("<H", att, 3)[0] if blob and len(att) >= 5 else 0
        attr = self.db.attributes.get(handle)
        if attr is None:
            self._error(0x0C if blob else 0x0A, handle, ERR_INVALID_HANDLE)
            return
        if not attr.readable:
            self._error(0x0C if blob else 0x0A, handle, ERR_READ_NOT_PERMITTED)
            return
        if offset > len(attr.value):
            self._error(0x0C, handle, ERR_INVALID_OFFSET)
            return
        self._send(bytes([0x0D if blob else 0x0B]) + self._truncate(attr.value[offset:]))

    def _read_multiple(self, att: bytes) -> None:
        handles = [struct.unpack_from("<H", att, i)[0]
                   for i in range(1, len(att) - 1, 2)]
        body = b""
        for h in handles:
            attr = self.db.attributes.get(h)
            if attr is None or not attr.readable:
                self._error(0x0E, h, ERR_INVALID_HANDLE)
                return
            body += attr.value
        self._send(b"\x0F" + self._truncate(body))

    # -- writes ----------------------------------------------------------------
    def _apply_write(self, handle: int, value: bytes) -> int:
        """Returns 0 on success or an ATT error code."""
        attr = self.db.attributes.get(handle)
        if attr is None:
            return ERR_INVALID_HANDLE
        if not attr.writable:
            return ERR_WRITE_NOT_PERMITTED
        if attr.type_uuid == uuid16(0x2902):       # CCCD
            if len(value) != 2:
                return ERR_INVALID_ATTRIBUTE_VALUE_LENGTH
            attr.value = value
            self.log(f"*** CCCD 0x{handle:04X} = {value.hex()} "
                     f"({'notify ON' if value[0] & 1 else 'off'})")
            # Do NOT send a Service Changed indication on subscribe: iOS
            # subscribes to it first during discovery, and an immediate
            # full-range indication made the Muse app disconnect with a
            # "firmware update needed" error (verified 2026-12-13).
            return 0
        ch = self.db._by_value_handle.get(handle)
        if ch is not None:
            ch.value = value
        attr.value = value
        if attr.on_write is not None:
            attr.on_write(value)
        else:
            self.log(f"write 0x{handle:04X}: {value.hex()}")
        return 0

    def _write(self, att: bytes, *, respond: bool) -> None:
        handle = struct.unpack_from("<H", att, 1)[0]
        value = att[3:]
        err = self._apply_write(handle, value)
        if respond:
            if err:
                self._error(0x12, handle, err)
            else:
                self._send(b"\x13")

    def _prepare_write(self, att: bytes) -> None:
        handle, offset = struct.unpack_from("<HH", att, 1)
        value = att[5:]
        attr = self.db.attributes.get(handle)
        if attr is None:
            self._error(0x16, handle, ERR_INVALID_HANDLE)
            return
        if not attr.writable:
            self._error(0x16, handle, ERR_WRITE_NOT_PERMITTED)
            return
        if (len(self._prepare) >= MAX_PREPARE_QUEUE
                or sum(len(v) for _, _, v in self._prepare) + len(value) > MAX_PREPARE_BYTES):
            self._error(0x16, handle, ERR_PREPARE_QUEUE_FULL)
            return
        self._prepare.append((handle, offset, value))
        self._send(b"\x17" + att[1:])   # echo handle/offset/value

    def _execute_write(self, att: bytes) -> None:
        flags = att[1] if len(att) > 1 else 0
        queued, self._prepare = self._prepare, []
        if flags == 0x01:
            # Assemble per handle in offset order, then apply once each.
            assembled: dict[int, bytearray] = {}
            for handle, offset, value in queued:
                buf = assembled.setdefault(handle, bytearray())
                if len(buf) < offset:
                    buf.extend(b"\x00" * (offset - len(buf)))
                buf[offset:offset + len(value)] = value
            for handle, buf in assembled.items():
                err = self._apply_write(handle, bytes(buf))
                if err:
                    self._error(0x18, handle, err)
                    return
        self._send(b"\x19")
