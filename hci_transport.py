"""HCI-direct BLE transport over WinUSB (adapted from the verified probe).

The Bluetooth chip is a dumb radio: HCI commands go over EP0 control
transfers, events on interrupt IN 0x81, ACL on bulk 0x02/0x82. Advertising
rotates the Link setup and musegadgets service UUIDs every 2 s with
manufacturer flags 0x02 until a connection arrives (verified necessary for
the iOS Muse app to list the device, 2026-12-13, Intel 8087:0032).
"""

from __future__ import annotations

import struct
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Callable

from gatt import MG_SERVICE_UUID, SETUP_SERVICE_UUID, AttServer, GattDatabase

HCI_RESET = 0x0C03
HCI_SET_EVENT_MASK = 0x0C01
HCI_READ_LOCAL_VERSION = 0x1001
HCI_READ_BD_ADDR = 0x1009
HCI_READ_BUFFER_SIZE = 0x1005
HCI_LE_SET_EVENT_MASK = 0x2001
HCI_LE_READ_BUFFER_SIZE = 0x2002
HCI_LE_SET_RANDOM_ADDR = 0x2005
HCI_LE_SET_ADV_PARAMS = 0x2006
HCI_LE_SET_ADV_DATA = 0x2008
HCI_LE_SET_SCAN_RSP_DATA = 0x2009
HCI_LE_SET_ADV_ENABLE = 0x200A
HCI_LE_SET_EXT_ADV_PARAMS = 0x2036
HCI_LE_SET_EXT_ADV_DATA = 0x2037
HCI_LE_SET_EXT_SCAN_RSP_DATA = 0x2038
HCI_LE_SET_EXT_ADV_ENABLE = 0x2039
HCI_LE_REMOVE_ADV_SET = 0x203A
HCI_LE_REMOTE_CONN_PARAM_REPLY = 0x2020
HCI_LE_REMOTE_CONN_PARAM_NEG_REPLY = 0x2021
HCI_DISCONNECT = 0x0406
BCM_DOWNLOAD_MINIDRIVER = 0xFC2E   # Broadcom/Cypress: get ready for a PatchRAM download

# Bluetooth SIG company ids, as HCI Read Local Version reports the manufacturer.
MANUFACTURERS = {2: "Intel", 10: "CSR/Qualcomm", 15: "Broadcom", 29: "Qualcomm",
                 70: "MediaTek", 93: "Realtek", 305: "Cypress"}
# Controllers that run firmware their Windows driver loaded and can lose it on
# HCI Reset: the reset is skipped for them unless asked for (Intel 8087:0032,
# 2026-12-13). Every other chip is reset, which clears what the Windows driver
# left behind (advertising sets, accept list); Broadcom and Realtek keep a
# loaded patch across HCI Reset (Linux resets right after loading it).
KEEP_FIRMWARE_MANUFACTURERS = {2}
# Controllers that take a PatchRAM .hcd file (Broadcom/Cypress; Linux btbcm).
PATCHRAM_MANUFACTURERS = {15, 305}
CREDIT_WAIT_S = 2.0



class HciBridgeClosed(ConnectionError):
    """The TCP link to hcibridge.py is gone: nothing more will arrive or go out."""


EP_EVENT_IN = 0x81
EP_ACL_OUT = 0x02
EP_ACL_IN = 0x82


def uuid_le(text: str) -> bytes:
    # Fully little-endian (reversed canonical), per mgcommands.h
    # MG_SERVICE_UUID_LE_BYTES. bytes_le (GUID mixed-endian) is wrong on air.
    return uuid.UUID(text).bytes[::-1]


def _ad(ad_type: int, payload: bytes) -> bytes:
    return bytes([len(payload) + 1, ad_type]) + payload


def build_adv_data(service_uuid: str, flags: int = 0x02,
                   include_mfg: bool | None = None,
                   include_flags: bool = True) -> bytes:
    """Primary packet: flags + service UUID (+ manufacturer FFFF <flags>).

    ESP32 reference (ble_server.c start_advertising): manufacturer data
    only on the Link setup turn; the musegadgets turn carries flags +
    UUID only. Default follows that.

    Linux profile passes include_flags=False: btmon capture of official
    Linux musegadget (BlueZ) shows 23-byte adv data = setup UUID AD +
    manufacturer FFFF 00 AD, no flags AD field.
    """
    if include_mfg is None:
        include_mfg = service_uuid.lower() != MG_SERVICE_UUID
    data = (_ad(0x01, b"\x06") if include_flags else b"") \
        + _ad(0x07, uuid_le(service_uuid))
    if include_mfg:
        data += _ad(0xFF, struct.pack("<HB", 0xFFFF, flags))
    assert len(data) <= 31, len(data)
    return data


def build_scan_rsp_data(name: str) -> bytes:
    """Scan response: complete local name only."""
    data = _ad(0x09, name.encode())
    assert len(data) <= 31, len(data)
    return data


def build_ext_adv_params(own_type: int = 0x00, interval: int = 0x00A0) -> bytes:
    """LE Set Extended Advertising Parameters (handle 0).

    Event properties 0x0013 = connectable | scannable | legacy PDU,
    matching BlueZ's extended advertising instance for the official
    Linux musegadget. Interval is 3-byte LE in 0.625 ms units
    (0xA0 = 100 ms).
    """
    return (
        bytes([0x00])                                   # advertising handle
        + struct.pack("<H", 0x0013)                     # event properties
        + interval.to_bytes(3, "little")                # primary interval min
        + interval.to_bytes(3, "little")                # primary interval max
        + bytes([0x07, own_type, 0x00])                 # channel map, own/peer addr type
        + b"\x00" * 6                                   # peer address
        + bytes([0x00, 0x7F, 0x01, 0x00, 0x01, 0x00, 0x00])
        # filter policy, TX power (no preference), primary PHY 1M,
        # secondary max skip, secondary PHY 1M, SID, scan req notify off
    )


def build_ext_adv_data_cmd(data: bytes) -> bytes:
    """LE Set Extended Advertising/Scan Response Data params (handle 0)."""
    assert len(data) <= 251, len(data)
    return bytes([0x00, 0x03, 0x00, len(data)]) + data
    # handle, operation complete, fragment preference, length


def build_ext_adv_enable(enable: bool) -> bytes:
    """LE Set Extended Advertising Enable params (one set, handle 0)."""
    return bytes([0x01 if enable else 0x00, 0x01, 0x00]) \
        + struct.pack("<HB", 0, 0)                      # duration, max events


KNOWN_ADAPTERS = [
    (0x8087, 0x0032, "Intel Wireless Bluetooth (built-in)"),
    (0x0A12, 0x0001, "CSR8510 dongle"),
    (0x2357, 0x0604, "TP-Link UB500 (RTL8761B)"),
    (0x05AC, 0x828D, "Apple Broadcom BCM20702 (built into Macs)"),
    (0x0BDA, 0x8771, "Realtek RTL8761B dongle"),
]


def conn_params_valid(i_min: int, i_max: int, latency: int, timeout: int) -> bool:
    """LE connection parameters within the Core spec's ranges (Vol 4 Part E 7.8.31)."""
    return (6 <= i_min <= i_max <= 3200 and latency <= 499 and 10 <= timeout <= 3200
            # supervision timeout (10 ms units) > (1 + latency) * max interval (1.25 ms) * 2
            and timeout * 4 > (1 + latency) * i_max)


def is_bluetooth_usb(dev) -> bool:
    """A USB Bluetooth controller by its class codes (E0/01/01, Core Vol 4 Part B),
    on the device or on any interface of a composite device. Apple and Broadcom
    chips (05ac:828d) use vendor class FF/01/01, as Linux btusb matches them."""
    try:
        codes = {(0xE0, 0x01, 0x01)}
        if getattr(dev, "idVendor", None) in (0x05AC, 0x0A5C):
            codes.add((0xFF, 0x01, 0x01))
        if (dev.bDeviceClass, dev.bDeviceSubClass, dev.bDeviceProtocol) in codes:
            return True
        for cfg in dev:
            for intf in cfg:
                if (intf.bInterfaceClass, intf.bInterfaceSubClass,
                        intf.bInterfaceProtocol) in codes:
                    return True
    except Exception:
        return False
    return False


def _usb_backend(log: Callable[[str], None]):
    try:
        import libusb_package
        return libusb_package.get_libusb1_backend()
    except Exception as exc:
        log(f"libusb-package backend unavailable ({exc}); trying default backend")
        return None


def candidate_adapters(log: Callable[[str], None]) -> list:
    """(vid, pid, name) to try: the verified adapters first, then every other USB
    Bluetooth controller libusb can see, so a new chip needs no code change."""
    out = list(KNOWN_ADAPTERS)
    try:
        import usb.core
        found = usb.core.find(find_all=True, backend=_usb_backend(log)) or []
        for dev in found:
            ident = (dev.idVendor, dev.idProduct)
            if is_bluetooth_usb(dev) and all((v, p) != ident for v, p, _ in out):
                out.append((*ident, "USB Bluetooth controller (not yet verified)"))
    except Exception as exc:
        log(f"could not list USB devices ({exc}); trying the verified adapters only")
    return out


def open_device_auto(log: Callable[[str], None]):
    """Open the first Bluetooth controller that answers through WinUSB/libusb;
    return (dev, vid, pid)."""
    tried = candidate_adapters(log)
    for vid, pid, name in tried:
        try:
            dev = open_device(vid, pid, log)
            log(f"auto-detected Bluetooth adapter {vid:04x}:{pid:04x} ({name})")
            return dev, vid, pid
        except SystemExit:
            continue
    if sys.platform == "darwin":
        raise SystemExit(
            "no USB Bluetooth adapter answered through libusb. Tried: "
            + ", ".join(f"{v:04x}:{p:04x}" for v, p, _ in tried)
            + ". On a Mac the built-in Bluetooth cannot be used: plug in a USB Bluetooth "
              "dongle (CSR8510, TP-Link UB500, Realtek RTL8761B...), keep macOS off it with "
              "'sudo nvram bluetoothHostControllerSwitchBehavior=never' (then replug), and pair "
              "with sudo; or pair on another machine and import its pairing (menu 3).")
    raise SystemExit(
        "no Bluetooth adapter found via WinUSB. Tried: "
        + ", ".join(f"{v:04x}:{p:04x}" for v, p, _ in tried)
        + ". Check Zadig WinUSB driver, or pass --vid/--pid explicitly "
          "(Device Manager > Bluetooth > Properties > Details > Hardware Ids).")


def find_patch(vid: int, pid: int, folders: list) -> Path | None:
    """A PatchRAM file for this adapter in ``folders``: any *.hcd whose name holds
    VID-PID (BCM20702A1-05ac-828d.hcd, as Linux firmware packages name them)."""
    tag = f"{vid:04x}-{pid:04x}"
    for folder in folders:
        try:
            for path in sorted(Path(folder).glob("*")):
                if path.suffix.lower() == ".hcd" and tag in path.name.lower():
                    return path
        except OSError:
            continue
    return None


def parse_hcd(data: bytes) -> list:
    """An .hcd file as its HCI commands: [(opcode, params)]."""
    records, i = [], 0
    while i < len(data):
        if i + 3 > len(data):
            raise ValueError("truncated .hcd record header")
        opcode, length = struct.unpack_from("<HB", data, i)
        i += 3
        if i + length > len(data):
            raise ValueError("truncated .hcd record")
        records.append((opcode, bytes(data[i:i + length])))
        i += length
    if not records:
        raise ValueError("empty .hcd file")
    return records


def open_device(vid: int, pid: int, log: Callable[[str], None]):
    import usb.core
    import usb.util

    dev = usb.core.find(idVendor=vid, idProduct=pid, backend=_usb_backend(log))
    if dev is None:
        raise SystemExit(
            f"adapter {vid:04x}:{pid:04x} not found. Check: plugged in? "
            "Zadig WinUSB driver installed for it? (Windows' own Bluetooth "
            "driver hides it from libusb.)")
    try:
        if dev.is_kernel_driver_active(0):
            dev.detach_kernel_driver(0)
    except Exception:
        pass  # not applicable on Windows
    try:
        dev.set_configuration()
    except Exception as exc:
        log(f"set_configuration skipped ({exc}); device already configured")
    try:
        usb.util.claim_interface(dev, 0)
    except Exception as exc:
        log(f"claim_interface skipped ({exc}); trying endpoints directly")
    return dev


class HciTransport:
    """SetupController Transport + ATT server host over one HCI controller."""

    def __init__(self, dev, log: Callable[[str], None]):
        self.dev = dev
        self.log = log
        self.acl_mtu = 27
        # Host flow control: the controller holds only so many ACL packets; send
        # one more only when Number Of Completed Packets frees a buffer.
        self.acl_buffers = 0         # 0: not read from the controller yet, no flow control
        self._credits: threading.BoundedSemaphore | None = None
        self.bd_addr = ""
        self.conn_handle: int | None = None
        self.att: AttServer | None = None
        self.on_disconnect: Callable[[], None] = lambda: None
        self._cmd_waiters: dict[int, threading.Event] = {}
        self._cmd_results: dict[int, bytes] = {}
        self._lock = threading.Lock()
        self._write_lock = threading.Lock()
        self.running = True
        self.closing = False
        self.dead = ""               # why the HCI link is gone (bridge closed); "" while alive
        self._rx_buf = bytearray()
        self._adv_mode, self._adv_flags = "rotate", 0x02
        self._ext_adv = False        # this run advertises with the extended commands
        self._ext_mode = False       # the controller refused a legacy command with 0x0C
        self._no_ext = False         # the controller does not know the extended commands (BT 4.x)
        self._readvertise = False    # a disconnect ended advertising (non-rotate modes)

    # -- HCI commands ------------------------------------------------------
    def cmd(self, opcode: int, params: bytes = b"", timeout: float = 5.0) -> bytes:
        """Send an HCI command; return its Command Complete return parameters,
        or the one status byte of a Command Status (e.g. HCI Disconnect)."""
        if self.dead:
            raise HciBridgeClosed(self.dead)
        ev = threading.Event()
        with self._lock:
            self._cmd_results.pop(opcode, None)  # a late reply to an earlier try
            self._cmd_waiters[opcode] = ev
        packet = struct.pack("<HB", opcode, len(params)) + params
        try:
            self.dev.ctrl_transfer(0x20, 0x00, 0, 0, packet)
            if not ev.wait(timeout):
                raise TimeoutError(f"HCI opcode 0x{opcode:04X} timed out")
            if self.dead:
                raise HciBridgeClosed(self.dead)
        finally:
            with self._lock:
                if self._cmd_waiters.get(opcode) is ev:
                    del self._cmd_waiters[opcode]
        with self._lock:
            return self._cmd_results.pop(opcode, b"")

    def cmd_checked(self, opcode: int, params: bytes = b"", what: str = "") -> bytes:
        ret = self.cmd(opcode, params)
        status = ret[0] if ret else 0xFF
        self.log(f"{what or hex(opcode)}: status=0x{status:02X} ret={ret.hex()}")
        if status != 0:
            raise RuntimeError(f"{what} failed, HCI status 0x{status:02X}")
        return ret

    # The full LE mask (ff x 8) includes bit 5, LE Remote Connection Parameter
    # Request (BT 4.1+): every such request is answered (_on_conn_param_request),
    # or the link times out (0x22/0x3B) when an iPhone asks for new parameters.
    # BT4.0 LE event mask, bits 0-4 only: connection complete,
    # advertising report, connection update, read remote features,
    # LTK request. Bits 9/12/13 (enhanced connection complete, data
    # length, PHY) are BT4.2+/5 and CSR8510 rejects them with 0x12.
    LE_EVENT_MASK_BT40 = bytes([0x1F, 0, 0, 0, 0, 0, 0, 0])

    def start(self, *, no_reset: bool | None = None, patch: Path | None = None) -> str:
        """Init controller, return BD address string 'aa:bb:..' lowercase.

        ``no_reset`` None decides by the chip's manufacturer (Read Local Version,
        KEEP_FIRMWARE_MANUFACTURERS). ``patch``: a PatchRAM .hcd loaded first on a
        Broadcom/Cypress chip, then the chip is reset to run it."""
        try:
            return self._start(no_reset=no_reset, patch=patch)
        except BaseException:
            # Reader threads must not spam read errors after a failed
            # start (CSR8510 LE Set Event Mask 0x12, 2026-12-13); the
            # USB interface / bridge socket is released for the next try.
            self.closing = True
            self.running = False
            self._release()
            raise

    def manufacturer(self) -> int:
        """The controller's manufacturer id (Read Local Version), without a reset."""
        ret = self.cmd_checked(HCI_READ_LOCAL_VERSION, what="Read Local Version")
        return struct.unpack_from("<H", ret, 5)[0]

    def load_patchram(self, path: Path) -> None:
        """Broadcom PatchRAM download, as Linux btbcm does it: Download Minidriver,
        every record of the .hcd (the last one launches it), wait, then reset."""
        records = parse_hcd(Path(path).read_bytes())
        self.log(f"loading firmware patch {Path(path).name} ({len(records)} records)")
        self.cmd_checked(BCM_DOWNLOAD_MINIDRIVER, what="Download Minidriver")
        time.sleep(0.05)
        for opcode, params in records:
            ret = self.cmd(opcode, params)
            status = ret[0] if ret else 0xFF
            if status != 0:
                raise RuntimeError(f"firmware patch record 0x{opcode:04X} failed "
                                   f"(HCI status 0x{status:02X})")
        time.sleep(0.25)
        self.cmd_checked(HCI_RESET, what="HCI Reset (run the patch)")
        time.sleep(0.2)

    def _start(self, *, no_reset: bool | None, patch: Path | None = None) -> str:
        threading.Thread(target=self._event_loop, daemon=True).start()
        threading.Thread(target=self._acl_loop, daemon=True).start()
        maker = None
        if no_reset is None or patch is not None:
            maker = self.manufacturer()
            self.log(f"controller made by {MANUFACTURERS.get(maker, f'company {maker}')}")
        patched = False
        if patch is not None:
            if maker in PATCHRAM_MANUFACTURERS:
                self.load_patchram(patch)
                patched = True
            else:
                self.log(f"ignoring {Path(patch).name}: .hcd patches are for Broadcom/Cypress chips")
        if no_reset is None:
            no_reset = maker in KEEP_FIRMWARE_MANUFACTURERS
            if no_reset:
                self.log("this chip keeps driver-loaded firmware: skipping HCI Reset "
                         "(--reset forces one)")
        if patched:
            pass                    # load_patchram already reset the chip
        elif no_reset:
            self.log("skipping HCI Reset")
        else:
            self.cmd_checked(HCI_RESET, what="HCI Reset")
            time.sleep(0.2)
        ret = self.cmd_checked(HCI_READ_LOCAL_VERSION, what="Read Local Version")
        self.log(f"  HCI version={ret[1]} revision={struct.unpack_from('<H', ret, 2)[0]} "
                 f"LMP version={ret[4]} manufacturer={struct.unpack_from('<H', ret, 5)[0]}")
        ret = self.cmd_checked(HCI_READ_BD_ADDR, what="Read BD_ADDR")
        self.bd_addr = ":".join(f"{b:02x}" for b in reversed(ret[1:7]))
        self.log(f"  BD_ADDR {self.bd_addr.upper()}")
        # Event masks are best-effort, never fatal: old BT4.0 chips
        # (CSR8510 0a12:0001) reject unsupported/reserved bits with
        # 0x12, and the controller default mask already enables LE
        # connection complete, which is all pairing strictly needs.
        try:
            self.cmd_checked(HCI_SET_EVENT_MASK,
                             b"\xff\xff\xff\xff\xff\xff\xff\x3f",
                             what="Set Event Mask")
        except RuntimeError as exc:
            self.log(f"warning: {exc}; continuing with default mask")
        for mask, what in ((b"\xff" * 8, "LE Set Event Mask"),
                           (self.LE_EVENT_MASK_BT40,
                            "LE Set Event Mask (BT4.0)")):
            try:
                self.cmd_checked(HCI_LE_SET_EVENT_MASK, mask, what=what)
                break
            except RuntimeError as exc:
                self.log(f"warning: {exc}; "
                         + ("retrying BT4.0 mask" if mask == b"\xff" * 8
                            else "continuing with default mask"))
        ret = self.cmd_checked(HCI_LE_READ_BUFFER_SIZE, what="LE Read Buffer Size")
        length, buffers = struct.unpack_from("<H", ret, 1)[0], ret[3]
        if not length or not buffers:    # LE shares the controller's BR/EDR buffers
            shared = self.cmd_checked(HCI_READ_BUFFER_SIZE, what="Read Buffer Size")
            length, buffers = struct.unpack_from("<H", shared, 1)[0], struct.unpack_from("<H", shared, 4)[0]
        self.acl_mtu = max(27, min(length or 27, 251))
        self.acl_buffers = max(1, buffers)
        self._reset_credits()
        self.log(f"  LE ACL packet length={self.acl_mtu}, buffers={self.acl_buffers}")
        return self.bd_addr

    # -- advertising ---------------------------------------------------------
    def _quiet_cmd(self, what: str, opcode: int, params: bytes) -> int | None:
        """Send, log, never raise; the status (None on timeout/error)."""
        try:
            ret = self.cmd(opcode, params, timeout=2)
        except Exception as exc:
            self.log(f"{what}: ignored error ({exc})")
            return None
        status = ret[0] if ret else 0xFF
        note = {0x01: " (unknown command: not supported, fine)",
                0x0C: " (disallowed in this mode, fine)"}.get(status, "")
        self.log(f"{what}: status=0x{status:02X}{note}")
        return status

    def _disable_all_advertising(self) -> None:
        """Best-effort quiesce before (re)configuring advertising.

        A previous run may have left legacy advertising enabled, or ext
        adv set 0 created/enabled; LE Set Ext Adv Params then fails with
        0x0C Command Disallowed (Intel 8087:0032, 2026-12-13). Disable
        legacy; the extended commands (disable and remove set 0) only when
        this run uses them or the controller refuses legacy ones with 0x0C
        (it was left in extended mode, e.g. by BlueZ without a reset): a
        controller that never saw them is not pushed into extended mode.
        0x01/0x0C answers are expected and ignored.
        """
        legacy = self._quiet_cmd("LE Set Adv Enable (disable legacy)",
                                 HCI_LE_SET_ADV_ENABLE, b"\x00")
        if legacy == 0x0C and not self._no_ext:
            self._ext_mode = True
        if not (self._ext_adv or self._ext_mode):
            return
        ext = self._quiet_cmd("LE Set Ext Adv Enable (disable set 0)",
                              HCI_LE_SET_EXT_ADV_ENABLE, build_ext_adv_enable(False))
        if ext == 0x01:
            # A BT 4.x controller (Broadcom BCM20702 05ac:828d, 2026-12-18) answers a
            # legacy disable with 0x0C when nothing is advertising; without the
            # extended commands it cannot be in extended mode: stay with legacy.
            self._no_ext = True
            self._ext_mode = self._ext_adv = False
            self.log("controller has no extended advertising (BT 4.x); "
                     "the 0x0C above only meant nothing was advertising: using legacy advertising")
            return
        self._quiet_cmd("LE Remove Advertising Set (set 0)", HCI_LE_REMOVE_ADV_SET, b"\x00")

    def advertise(self, name: str, mode: str = "rotate", flags: int = 0x02,
                  random_addr: str = "", ext_adv: bool = False) -> None:
        self._adv_mode, self._adv_flags = mode, flags
        self._ext_adv = ext_adv or self._ext_mode
        self._disable_all_advertising()
        if self._no_ext and ext_adv:
            self.log("--ext-adv ignored: this controller has no extended advertising")
            ext_adv = False
        if self._ext_mode and not ext_adv:
            ext_adv = self._ext_adv = True
            self.log("controller is in extended advertising mode (legacy disallowed); "
                     "using extended advertising")
        self.log("advertising disabled before reconfiguring")
        own_type = 0x00
        if random_addr:
            raw = bytes(int(x, 16) for x in reversed(random_addr.split(":")))
            assert len(raw) == 6
            self.cmd_checked(HCI_LE_SET_RANDOM_ADDR, raw, what="LE Set Random Address")
            own_type = 0x01
            self.bd_addr = random_addr.lower()
            self.log(f"*** advertising from random static address {random_addr.upper()} "
                     "(bypasses iOS GATT cache for the public BD address)")
        adv = build_adv_data(MG_SERVICE_UUID if mode == "mg" else SETUP_SERVICE_UUID, flags,
                             include_flags=not (mode == "setup" and flags == 0x00))
        rsp = build_scan_rsp_data(name)
        if ext_adv:
            try:
                self.cmd_checked(HCI_LE_SET_EXT_ADV_PARAMS,
                                 build_ext_adv_params(own_type),
                                 what="LE Set Ext Adv Params")
            except RuntimeError as exc:
                if "0x0C" not in str(exc):
                    raise
                self.log("ext adv params 0x0C; disabling/removing and retrying once")
                self._disable_all_advertising()
                self.cmd_checked(HCI_LE_SET_EXT_ADV_PARAMS,
                                 build_ext_adv_params(own_type),
                                 what="LE Set Ext Adv Params (retry)")
            self.cmd_checked(HCI_LE_SET_EXT_ADV_DATA, build_ext_adv_data_cmd(adv),
                             what=f"LE Set Ext Adv Data ({adv.hex()})")
            self.cmd_checked(HCI_LE_SET_EXT_SCAN_RSP_DATA, build_ext_adv_data_cmd(rsp),
                             what=f"LE Set Ext Scan Rsp Data ({rsp.hex()})")
            self.cmd_checked(HCI_LE_SET_EXT_ADV_ENABLE, build_ext_adv_enable(True),
                             what="LE Set Ext Adv Enable")
        else:
            params = struct.pack("<HHB", 0x00A0, 0x00A0, 0x00) + bytes([own_type, 0x00]) + b"\x00" * 6 + b"\x07\x00"
            try:
                self.cmd_checked(HCI_LE_SET_ADV_PARAMS, params, what="LE Set Adv Params")
            except RuntimeError as exc:
                if "0x0C" not in str(exc):
                    raise
                self.log("adv params 0x0C (advertising still on?); disabling and retrying once")
                self._quiet_cmd("LE Set Adv Enable (disable legacy)", HCI_LE_SET_ADV_ENABLE, b"\x00")
                time.sleep(0.1)
                try:
                    self.cmd_checked(HCI_LE_SET_ADV_PARAMS, params, what="LE Set Adv Params (retry)")
                except RuntimeError as again:
                    raise RuntimeError(f"{again}: the controller keeps refusing to set up advertising; "
                                       "pair again with HCI Reset forced (--reset)") from again
            self.cmd_checked(HCI_LE_SET_ADV_DATA,
                             bytes([len(adv)]) + adv.ljust(31, b"\x00"),
                             what=f"LE Set Adv Data ({adv.hex()})")
            self.cmd_checked(HCI_LE_SET_SCAN_RSP_DATA,
                             bytes([len(rsp)]) + rsp.ljust(31, b"\x00"),
                             what=f"LE Set Scan Rsp Data ({rsp.hex()})")
            self.cmd_checked(HCI_LE_SET_ADV_ENABLE, b"\x01", what="LE Set Adv Enable")
        self.log(f"*** ADVERTISING as {name} (mode={mode} flags=0x{flags:02X}"
                 f"{' ext-adv' if ext_adv else ''})")

    def rotate_once(self, beat: int) -> None:
        """Called every beat while nobody is connected: rotate the advertised service
        (rotate mode); in the other modes start advertising again after a disconnect
        (a connection ends advertising in the controller)."""
        if self.conn_handle is not None:
            return
        if self._adv_mode != "rotate":
            if self._readvertise:
                if self._ext_adv:
                    self.cmd(HCI_LE_SET_EXT_ADV_ENABLE, build_ext_adv_enable(True), timeout=2)
                else:
                    self.cmd(HCI_LE_SET_ADV_ENABLE, b"\x01", timeout=2)
                self._readvertise = False
                self.log("advertising resumed after the disconnect")
            return
        svc = MG_SERVICE_UUID if beat % 2 else SETUP_SERVICE_UUID
        adv = build_adv_data(svc, self._adv_flags)
        if self._ext_adv:
            self.cmd(HCI_LE_SET_EXT_ADV_ENABLE, build_ext_adv_enable(False), timeout=2)
            self.cmd(HCI_LE_SET_EXT_ADV_DATA, build_ext_adv_data_cmd(adv), timeout=2)
            self.cmd(HCI_LE_SET_EXT_ADV_ENABLE, build_ext_adv_enable(True), timeout=2)
        else:
            self.cmd(HCI_LE_SET_ADV_ENABLE, b"\x00", timeout=2)
            self.cmd(HCI_LE_SET_ADV_DATA, bytes([len(adv)]) + adv.ljust(31, b"\x00"), timeout=2)
            self.cmd(HCI_LE_SET_ADV_ENABLE, b"\x01", timeout=2)
        self.log(f"rotated advertisement to {svc}")

    def stop_advertising(self) -> None:
        self._disable_all_advertising()

    # -- reader threads --------------------------------------------------------
    def _event_loop(self) -> None:
        while self.running:
            try:
                data = bytes(self.dev.read(EP_EVENT_IN, 256, timeout=1000))
            except HciBridgeClosed as exc:
                self._link_lost(exc)
                return
            except Exception as exc:
                if "tim" in str(exc).lower() or getattr(exc, "errno", None) in (110, 10060):
                    continue
                self._read_error("event", exc)
                continue
            if len(data) >= 2:
                try:
                    self._handle_event(data[0], data[2:2 + data[1]])
                except Exception as exc:  # never kill the event reader thread
                    try:
                        self.log(f"event handler error: {exc!r}")
                    except Exception:
                        pass

    def _handle_event(self, code: int, params: bytes) -> None:
        if code == 0x0E and len(params) >= 3:            # Command Complete
            self._complete(struct.unpack_from("<H", params, 1)[0], params[3:])
        elif code == 0x0F and len(params) >= 4:          # Command Status
            self._complete(struct.unpack_from("<H", params, 2)[0], params[:1])
        elif code == 0x3E and params:                    # LE Meta
            sub = params[0]
            if sub in (0x01, 0x0A) and len(params) >= 12:  # (Enhanced) Conn Complete
                status = params[1]
                handle = struct.unpack_from("<H", params, 2)[0] & 0x0FFF
                peer_off = 6  # both legacy and enhanced: addr follows role+type
                peer = ":".join(f"{b:02X}" for b in reversed(params[peer_off:peer_off + 6]))
                if status != 0:
                    # No link was made, so no Disconnection Complete will follow: keep
                    # conn_handle as it was (None) or rotate_once would stop for good. The
                    # controller ended advertising; the next beat turns it back on (rotate
                    # mode re-enables every beat, the others through _readvertise). Not from
                    # here: this is the event reader, which must stay free for Command Complete.
                    self.log(f"*** LE connection failed status=0x{status:02X} peer={peer}; "
                             "advertising again")
                    if self.conn_handle is None:
                        self._readvertise = True
                    return
                self.conn_handle = handle
                self.log(f"*** LE CONNECTED status={status} handle=0x{self.conn_handle:03X} peer={peer}")
                self._reset_credits()
                if self.att is not None:
                    self.att.mtu = 23
                    self.att._prepare.clear()
            elif sub == 0x06 and len(params) >= 11:      # Remote Connection Parameter Request
                self._on_conn_param_request(params)
            elif sub == 0x07:                            # Data Length Change
                self.log(f"LE data length change {params.hex()}")
            else:
                self.log(f"LE meta event sub=0x{sub:02X} {params.hex()}")
        elif code == 0x05 and len(params) >= 4:          # Disconnection Complete
            handle = struct.unpack_from("<H", params, 1)[0] & 0x0FFF
            self.log(f"*** DISCONNECTED handle=0x{handle:03X} reason=0x{params[3]:02X}")
            if handle == self.conn_handle:
                self.conn_handle = None
                self._readvertise = True     # non-rotate modes: rotate_once restarts it
                self._reset_credits()
                self.on_disconnect()
        elif code == 0x13 and params and self._credits is not None:   # Num Completed Packets
            done = sum(struct.unpack_from("<H", params, 1 + 4 * i + 2)[0]
                       for i in range(params[0]) if len(params) >= 1 + 4 * i + 4)
            for _ in range(done):
                try:
                    self._credits.release()
                except ValueError:       # completions for packets sent before a reset
                    break
        else:
            self.log(f"HCI event 0x{code:02X} {params.hex()}")

    def _on_conn_param_request(self, params: bytes) -> None:
        """Accept the parameters the central asks for (valid ones); refuse others
        with 0x3B. Sent from its own thread: this runs on the event reader, which
        must stay free to deliver the reply's Command Complete."""
        handle, i_min, i_max, latency, timeout = struct.unpack_from("<HHHHH", params, 1)
        handle &= 0x0FFF
        if conn_params_valid(i_min, i_max, latency, timeout):
            opcode = HCI_LE_REMOTE_CONN_PARAM_REPLY
            body = struct.pack("<HHHHHHH", handle, i_min, i_max, latency, timeout, 0, 0)
            what = (f"LE Remote Conn Param Reply (interval {i_min}-{i_max}, "
                    f"latency {latency}, timeout {timeout})")
        else:
            opcode = HCI_LE_REMOTE_CONN_PARAM_NEG_REPLY
            body = struct.pack("<HB", handle, 0x3B)   # Unacceptable Connection Parameters
            what = f"LE Remote Conn Param Negative Reply ({params[3:11].hex()})"
        threading.Thread(target=self._quiet_cmd, args=(what, opcode, body),
                         name="hci-conn-param", daemon=True).start()

    def _complete(self, opcode: int, result: bytes) -> None:
        with self._lock:
            ev = self._cmd_waiters.pop(opcode, None)
            if ev:
                self._cmd_results[opcode] = result
        if ev:
            ev.set()

    def _read_error(self, what: str, exc: Exception) -> None:
        """Log a non-timeout USB read error and pause, so an unplugged
        adapter does not spin the reader thread at full CPU."""
        if self.running and not self.closing:
            self.log(f"{what} read error: {exc}")
        time.sleep(0.5)

    def _link_lost(self, exc: Exception) -> None:
        """The HCI bridge is gone for good: stop the readers, fail waiting and
        later commands with the reason instead of letting them time out, and
        end a connection that can no longer carry anything."""
        with self._lock:
            first = not self.dead
            self.dead = str(exc) or "HCI bridge connection closed"
            waiters = list(self._cmd_waiters.values())
        self.running = False
        for ev in waiters:
            ev.set()
        if not first:
            return
        if not self.closing:
            self.log(f"*** HCI LINK LOST: {self.dead}")
        if self.conn_handle is not None:
            self.conn_handle = None
            try:
                self.on_disconnect()
            except Exception as err:
                self.log(f"on_disconnect after link loss: {err!r}")

    def _acl_loop(self) -> None:
        while self.running:
            try:
                data = bytes(self.dev.read(EP_ACL_IN, 1024, timeout=1000))
            except HciBridgeClosed as exc:
                self._link_lost(exc)
                return
            except Exception as exc:
                if "tim" in str(exc).lower() or getattr(exc, "errno", None) in (110, 10060):
                    continue
                self._read_error("ACL", exc)
                continue
            try:
                self._feed_acl(data)
            except Exception as exc:  # never kill the ACL reader thread
                try:
                    self.log(f"ACL handler error: {exc!r}")
                except Exception:
                    pass

    def _feed_acl(self, data: bytes) -> None:
        """Reassemble L2CAP frames from ACL fragments, then dispatch by CID."""
        if len(data) < 4:
            return
        handle_flags, dlen = struct.unpack_from("<HH", data, 0)
        handle = handle_flags & 0x0FFF
        pb = (handle_flags >> 12) & 0x3
        payload = data[4:4 + dlen]
        if pb == 0x01:                       # continuation fragment
            if not self._rx_buf:
                return                       # its start was lost; drop it
            self._rx_buf += payload
        else:                                # start of a new L2CAP frame
            self._rx_buf = bytearray(payload)
        if len(self._rx_buf) < 4:
            return
        l2len, cid = struct.unpack_from("<HH", self._rx_buf, 0)
        if len(self._rx_buf) < 4 + l2len:
            return                           # wait for more fragments
        frame = bytes(self._rx_buf[4:4 + l2len])
        self._rx_buf = bytearray()
        if cid == 0x0004:
            if self.conn_handle is None:
                self.conn_handle = handle
            if self.att is not None:
                self.att.handle(frame)
            return
        names = {0x0006: "SMP", 0x0005: "LE signaling", 0x0007: "BR/EDR SMP"}
        self.log(f"*** L2CAP {names.get(cid, 'non-ATT')} cid=0x{cid:04X} "
                 f"len={l2len} data={frame.hex()}")
        if cid == 0x0006 and frame[:1] == b"\x01":
            self.log("*** SMP Pairing Request received; replying Pairing Failed "
                     "(0x05 Pairing Not Supported) -- setup protocol needs no bonding")
            self.send_l2cap(0x0006, bytes([0x05, 0x05]))

    # -- sending -----------------------------------------------------------------
    def _reset_credits(self) -> None:
        """Every controller buffer free again (a new or lost connection)."""
        if self.acl_buffers:
            self._credits = threading.BoundedSemaphore(self.acl_buffers)

    def send_l2cap(self, cid: int, payload: bytes) -> None:
        handle = self.conn_handle
        if handle is None:
            self.log(f"L2CAP send on cid 0x{cid:04X} dropped: no connection")
            return
        l2cap = struct.pack("<HH", len(payload), cid) + payload
        with self._write_lock:
            first = True
            while l2cap:
                chunk, l2cap = l2cap[:self.acl_mtu], l2cap[self.acl_mtu:]
                pb = 0x00 if first else 0x01
                first = False
                pkt = struct.pack("<HH", handle | (pb << 12), len(chunk)) + chunk
                credits = self._credits
                if credits is not None and not credits.acquire(timeout=CREDIT_WAIT_S):
                    self.log("controller freed no ACL buffer in time; sending anyway")
                self.dev.write(EP_ACL_OUT, pkt, timeout=2000)

    def send_att(self, att: bytes) -> None:
        self.send_l2cap(0x0004, att)

    # -- SetupController Transport protocol ---------------------------------------
    _setup_tx_handle = 0

    def bind_gatt(self, db: GattDatabase, max_mtu: int = 247) -> AttServer:
        self.att = AttServer(db, self.send_att, self.log, max_mtu=max_mtu)
        from gatt import SETUP_TX_UUID
        self._setup_tx_handle = db.characteristic(SETUP_TX_UUID).value_handle
        return self.att

    def send_packets(self, packets: list[bytes]) -> None:
        for packet in packets:
            self.att.notify(self._setup_tx_handle, packet)
            time.sleep(0.05)    # CHUNK_STAGGER_S, as ble_framing expects pacing

    def mtu(self) -> int:
        return self.att.mtu if self.att else 23

    def disconnect(self, delay: float) -> None:
        def _later() -> None:
            time.sleep(delay)
            handle = self.conn_handle
            if handle is not None:
                try:
                    self.cmd(HCI_DISCONNECT,
                             struct.pack("<HB", handle, 0x13), timeout=2)
                except Exception as exc:
                    self.log(f"disconnect command failed: {exc}")
        threading.Thread(target=_later, daemon=True).start()

    def close(self) -> None:
        if self.closing:
            return
        self.closing = True
        try:
            self.stop_advertising()
        except Exception:
            pass
        self.running = False
        self._release()

    def _release(self) -> None:
        try:
            import usb.util
            usb.util.dispose_resources(self.dev)
        except Exception:
            pass
        try:
            self.dev.close()    # TcpHciDevice; pyusb devices have no close
        except Exception:
            pass


# -- TCP HCI relay (VPS pairing via a local radio) ---------------------------
# Frame: type byte + 2-byte LE length + payload.
#   0x00 auth (client->bridge, payload = shared token, must be first frame)
#   0x01 HCI command (client->bridge, payload = opcode+len+params)
#   0x02 ACL (client->bridge)   0x04 HCI event (bridge->client)
#   0x05 ACL (bridge->client)   0x06 auth ok / 0x07 auth fail (bridge->client)
FRAME_AUTH, FRAME_CMD, FRAME_ACL_OUT = 0x00, 0x01, 0x02
FRAME_EVENT, FRAME_ACL_IN, FRAME_AUTH_OK, FRAME_AUTH_FAIL = 0x04, 0x05, 0x06, 0x07


def encode_frame(ftype: int, payload: bytes) -> bytes:
    return bytes([ftype]) + struct.pack("<H", len(payload)) + payload


def read_frame(sock) -> tuple[int, bytes] | None:
    """Read one frame; None on clean EOF."""
    header = _recv_exact(sock, 3)
    if header is None:
        return None
    length = struct.unpack_from("<H", header, 1)[0]
    payload = _recv_exact(sock, length) if length else b""
    if payload is None:
        return None
    return header[0], payload


def _recv_exact(sock, n: int) -> bytes | None:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            return None
        buf += chunk
    return bytes(buf)


class TcpHciDevice:
    """pyusb-device lookalike backed by hcibridge.py over TCP.

    HciTransport only uses ctrl_transfer (HCI commands), read(EP_EVENT_IN /
    EP_ACL_IN) and write(EP_ACL_OUT); those map to relay frames. Identity
    and pairing state stay on this machine (the VPS); only raw HCI packets
    cross the wire.
    """

    def __init__(self, host: str, port: int, token: str,
                 log: Callable[[str], None]):
        import queue
        import socket
        self.log = log
        self._queues = {EP_EVENT_IN: queue.Queue(), EP_ACL_IN: queue.Queue()}
        self._send_lock = threading.Lock()
        self.closed_reason = ""      # set when the bridge connection ends; reads then raise
        # The 10 s timeout also covers the auth reply, so a busy or silent
        # bridge fails fast instead of hanging winpair.
        self.sock = socket.create_connection((host, port), timeout=10)
        try:
            self._send_frame(FRAME_AUTH, token.encode())
            reply = read_frame(self.sock)
        except OSError:
            reply = None
        if not reply or reply[0] != FRAME_AUTH_OK:
            self.sock.close()
            raise SystemExit("bridge auth failed (wrong --bridge-token, or bridge busy?)")
        self.sock.settimeout(None)
        log(f"connected to HCI bridge {host}:{port}")
        threading.Thread(target=self._reader, daemon=True).start()

    def _send_frame(self, ftype: int, payload: bytes) -> None:
        if self.closed_reason:
            raise HciBridgeClosed(self.closed_reason)
        try:
            with self._send_lock:
                self.sock.sendall(encode_frame(ftype, payload))
        except OSError as exc:
            self._mark_closed(f"HCI bridge connection lost: {exc}")
            raise HciBridgeClosed(self.closed_reason) from exc

    def _mark_closed(self, reason: str) -> None:
        """Remember why the bridge is gone and wake every blocked read."""
        if self.closed_reason:
            return
        self.closed_reason = reason
        for q in self._queues.values():
            q.put(None)

    def _reader(self) -> None:
        reason = "HCI bridge closed the connection"
        try:
            while True:
                frame = read_frame(self.sock)
                if frame is None:
                    break
                ftype, payload = frame
                if ftype == FRAME_EVENT:
                    self._queues[EP_EVENT_IN].put(payload)
                elif ftype == FRAME_ACL_IN:
                    self._queues[EP_ACL_IN].put(payload)
        except Exception as exc:
            reason = f"HCI bridge connection lost: {exc}"
        if not self.closed_reason:
            self.log(f"bridge connection ended: {reason}")
        self._mark_closed(reason)

    # pyusb-shaped surface used by HciTransport
    def ctrl_transfer(self, bm_request_type, b_request, w_value, w_index, packet):
        self._send_frame(FRAME_CMD, bytes(packet))
        return len(packet)

    def read(self, endpoint: int, size: int, timeout: int = 1000):
        import queue
        q = self._queues[endpoint]
        try:
            item = q.get(timeout=timeout / 1000)
        except queue.Empty:
            if self.closed_reason:
                raise HciBridgeClosed(self.closed_reason) from None
            raise TimeoutError("timed out") from None
        if item is None:                 # the closed marker: leave it for the next read
            q.put(None)
            raise HciBridgeClosed(self.closed_reason or "HCI bridge connection closed")
        return item

    def write(self, endpoint: int, packet, timeout: int = 2000):
        self._send_frame(FRAME_ACL_OUT, bytes(packet))
        return len(packet)

    def close(self) -> None:
        # shutdown first: close() alone does not wake the reader blocked in
        # recv, so the bridge never saw EOF and stayed busy forever.
        import socket
        self._mark_closed("HCI bridge connection closed")
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self.sock.close()
        except Exception:
            pass
