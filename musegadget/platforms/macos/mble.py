"""Pairing over the Mac's own Bluetooth: CoreBluetooth's peripheral role
(CBPeripheralManager) advertises as a Muse gadget and serves the same GATT
services the PC version does (gatt.py, ESP32 order; the Android app's GadgetBle
does the same). The setup protocol itself is musegadget.ble_setup; this module
only moves bytes, exactly like the Android app.

How it advertises (the same as the iPhone app's MuseBLEPeripheral, which pairs fine with
no manufacturer data): a short local name (``short_name``: MG-XXXX, like MG-ios) and the
setup service UUID only. A 31-byte advertising packet holds the flags (3), one 128-bit UUID
(18) and at most 8 name bytes; the long MuseGadget-XXXXXX does not fit, CoreBluetooth drops
it, and the phone shows the Mac's own cached Bluetooth name instead, so the Muse app never
lists the Mac (seen 2026-12-31 on a BCM20702 iMac with nRF Connect). Windows / Linux send
the long name in a scan response through raw HCI, which CoreBluetooth does not offer.

What macOS does not allow, and how it is handled:
- manufacturer data in the advertisement: the Android app's GadgetBle sends
  manufacturer data (company 0xFFFF, payload 0x02) as ESP32 gadgets do, but
  CoreBluetooth's peripheral role only advertises the local name and service UUIDs
  (CBAdvertisementDataManufacturerDataKey is refused). So only those are sent (the
  setup and musegadgets UUIDs in turn); a phone that insists on the manufacturer
  data cannot find the Mac, and pairing over USB from another machine or importing
  a pairing is the fallback. This is not worked around here;
- the Device Information service (0x180A) is reserved: skipped when refused;
- a peripheral cannot drop the central, and it is not told when one goes:
  ``disconnect`` stops answering and the phone's own timeout ends the link. A phone
  counts as connected only once it subscribes to the setup TX characteristic (a
  phone that just connects and reads does not silence the Mac); an unsubscribe
  from it counts as the disconnect, and so does a link with no subscriber left and
  no request for IDLE_S seconds (advertising resumes).

The first use asks for the Bluetooth permission (the app or Terminal that runs it):
``open`` waits for the user's answer to that prompt (AUTH_PROMPT_WAIT_S).
"""

from __future__ import annotations

import json
import logging
import queue
import threading
import time
from typing import Callable

log = logging.getLogger(__name__)


def short_name(name: str) -> str:
    """The advertised local name: MG- and the last four characters of the identity's
    suffix (MuseGadget-FC6AE1 -> MG-6AE1), 7 bytes, so it fits beside one 128-bit UUID."""
    tail = name.rsplit("-", 1)[-1][-4:].upper()
    return f"MG-{tail}" if tail else "MG-mac"


def u16(value: int) -> str:
    return f"0000{value:04X}-0000-1000-8000-00805F9B34FB"


SETUP_SERVICE = "7FDD3D1C-38EA-46CF-8B46-314ECF5F240C"
SETUP_RX = "4D593029-28A2-4A6E-A1F0-3C2D5E8F9B01"
SETUP_TX = "D75DC4CA-7B2B-4E9C-8F0A-1D2E3F4A5B6C"
MG_SERVICE = "65E6635D-174A-4AF0-805E-D1EDED7C2A63"
MG_CONTROL = "732CE4AB-9F36-4F11-9147-0BAC4FCE97C4"
MG_DATA = "5B84AFDF-3B31-4FEF-89E6-514A4A97ABB3"
NUS_SERVICE = "6E400001-B5A3-F393-E0A9-E50E24DCCA9E"
NUS_RX = "6E400002-B5A3-F393-E0A9-E50E24DCCA9E"
NUS_TX = "6E400003-B5A3-F393-E0A9-E50E24DCCA9E"
SMP_SERVICE = "8D53DC1D-1DB7-4CD3-868B-8A527460AA84"
SMP_CHAR = "DA2E7828-FBCE-4E01-AE9E-261174997C48"
FACTORY_SERVICE = "9FC8783A-CABC-412C-B3C9-EAC8E168CC9E"
FACTORY_DEVINFO = "132FBE4A-3DE5-423E-96EA-1DCD09170C4C"
FACTORY_BUTTON = "26B985C8-8074-4111-8401-1E74702AD718"
MUSE_SERVICE = "4D475342-0001-4000-8000-6C696E6B6267"
MUSE_STATUS = "4D475342-0002-4000-8000-6C696E6B6267"

# CBCharacteristicProperties / CBAttributePermissions
P_READ, P_WRITE_NR, P_WRITE, P_NOTIFY = 0x02, 0x04, 0x08, 0x10
PERM_READ, PERM_WRITE = 0x01, 0x02
ATT_SUCCESS, ATT_INVALID_OFFSET, ATT_UNLIKELY = 0, 7, 14
STATE_UNSUPPORTED, STATE_UNAUTHORIZED, STATE_OFF, STATE_ON = 2, 3, 4, 5
# CBManagerAuthorization (CBManager.authorization, macOS 10.15+)
AUTH_NOT_DETERMINED, AUTH_RESTRICTED, AUTH_DENIED, AUTH_ALLOWED = 0, 1, 2, 3
AUTH_PROMPT_WAIT_S = 120.0
IDLE_S = 8.0
PERMISSION_DENIED = ("Bluetooth permission denied: System Settings → Privacy & Security → "
                     "Bluetooth, allow Muse Gadget (or the Terminal), then pair again")
BLUETOOTH_OFF_FAILURE = "蓝牙被关闭 (Bluetooth was turned off or became unavailable during pairing)"
DEFAULT_MTU = 23
ROTATE_S = 2.0
NOTIFY_WAIT_S = 2.0
MAX_WRITE_BYTES = 4096
MAIN_CALL_WAIT_S = 5.0


def on_main(fn, wait: float = MAIN_CALL_WAIT_S):
    """Run ``fn`` on the main thread and return its result.

    The peripheral manager is made with queue=None, so CoreBluetooth calls its delegate
    on the main queue and expects to be driven from there too: advertising, rotating and
    stopping from a pairing's own thread raced the delegate callbacks. From the main
    thread ``fn`` runs at once (the command line pumps the run loop there)."""
    if threading.current_thread() is threading.main_thread():
        return fn()
    from Foundation import NSOperationQueue
    box: dict = {}
    done = threading.Event()

    def call():
        try:
            box["value"] = fn()
        except BaseException as exc:        # handed back to the caller's thread
            box["error"] = exc
        finally:
            done.set()
    NSOperationQueue.mainQueue().addOperationWithBlock_(call)
    if not done.wait(wait):
        raise BleError("the main thread did not run the Bluetooth call (is its run loop running?)")
    if "error" in box:
        raise box["error"]
    return box.get("value")


def database(name: str, node_id: str, firmware: str) -> list[tuple[str, list[tuple]]]:
    """[(service uuid, [(char uuid, properties, static value or None)])], ESP32 order."""
    info = json.dumps({"node": node_id, "version": firmware, "serial": "(none)", "colour": "(none)",
                       "region": "(none)", "verify": ""}, separators=(",", ":")).encode()
    return [
        (SETUP_SERVICE, [(SETUP_RX, P_WRITE | P_WRITE_NR, None), (SETUP_TX, P_READ | P_NOTIFY, b"")]),
        (FACTORY_SERVICE, [(FACTORY_DEVINFO, P_READ, info), (FACTORY_BUTTON, P_READ | P_NOTIFY, b"\x00")]),
        (MUSE_SERVICE, [(MUSE_STATUS, P_READ | P_NOTIFY, b"{}")]),
        (MG_SERVICE, [(MG_CONTROL, P_WRITE_NR | P_NOTIFY, None), (MG_DATA, P_WRITE_NR | P_NOTIFY, None)]),
        (u16(0x180F), [(u16(0x2A19), P_READ | P_NOTIFY, bytes([100]))]),
        (u16(0x180A), [(u16(0x2A29), P_READ, b"Waveshare"),
                       (u16(0x2A24), P_READ, b"Waveshare ESP32-S3-Touch-AMOLED-1.75C"),
                       (u16(0x2A26), P_READ, firmware.encode()),
                       (u16(0x2A28), P_READ, b"mg1")]),
        (NUS_SERVICE, [(NUS_RX, P_WRITE | P_WRITE_NR, None), (NUS_TX, P_NOTIFY, None)]),
        (SMP_SERVICE, [(SMP_CHAR, P_WRITE | P_WRITE_NR | P_NOTIFY, None)]),
    ]


def mg_control_answers(data: bytes) -> list[bytes]:
    """Answers to a musegadgets control write, as winpair and the Android app give."""
    if bytes(data)[:1] != bytes([10]):          # mg_command_request_status
        return []
    return [bytes([8, 0]),                                  # change_data_type: unknown
            bytes([16, 1, 2, 9, 10, 63, 65, 30]),           # supported_features
            bytes([16, 0xFE, 30, 8, 9, 11, 18, 19, 20])]    # device_action sub-features


def canonical(uuid: str) -> str:
    """CBUUID strings: '180F' for a 16-bit UUID, the full form otherwise."""
    text = str(uuid).upper()
    if len(text) == 4:
        return u16(int(text, 16))
    return text


def assemble(writes: list[tuple[str, int, bytes]]) -> dict[str, bytes]:
    """CoreBluetooth hands a long write over as several requests with offsets:
    one value per characteristic, in offset order (gatt.py _execute_write)."""
    out: dict[str, bytearray] = {}
    for uuid, offset, value in writes:
        if offset < 0 or offset + len(value) > MAX_WRITE_BYTES:
            raise ValueError("write too long")
        buf = out.setdefault(uuid, bytearray())
        if len(buf) < offset + len(value):
            buf.extend(b"\x00" * (offset + len(value) - len(buf)))
        buf[offset:offset + len(value)] = value
    return {k: bytes(v) for k, v in out.items()}


class BleError(Exception):
    """Bluetooth on this Mac cannot serve the pairing."""


class Peripheral:
    """The GATT server and advertiser. ``on_setup_write(bytes)`` gets setup RX writes,
    ``on_disconnect()`` the end of the link; ``send_packets`` notifies setup TX."""

    def __init__(self, name: str, node_id: str, firmware: str,
                 on_setup_write: Callable[[bytes], None], on_disconnect: Callable[[], None] = lambda: None,
                 log_line: Callable[[str], None] = log.info) -> None:
        self.name, self.node_id, self.firmware = name, node_id, firmware
        self.adv_name = short_name(name)        # what the phone lists (see the module doc)
        self.on_setup_write, self.on_disconnect = on_setup_write, on_disconnect
        self.log = log_line
        self.state = -1
        self.state_changed = threading.Event()
        self.ready = threading.Event()
        self.ready.set()
        self.lock = threading.Lock()
        self.chars: dict[str, object] = {}
        self.values: dict[str, bytes] = {}
        self.pending = 0
        self.added = threading.Event()
        self.add_errors: list[str] = []
        self.central = None
        self.mtu_value = DEFAULT_MTU
        self.connected = False
        self.subscribed_to: set[str] = set()    # characteristics a central subscribed to
        self.last_request = 0.0                 # monotonic time of the last read/write/subscribe
        self.opened = False
        self.failure = ""                       # why serving stopped (Bluetooth turned off); PairingRun.wait checks it
        self.advertising = False
        self.turn = 0
        self.manager = None
        self.cb = None
        self.setup_queue: queue.Queue = queue.Queue()
        self.setup_lock = threading.Lock()      # not self.lock: notify holds that while it calls the main queue
        self.setup_worker: threading.Thread | None = None

    # -- CoreBluetooth objects ---------------------------------------------------------

    def _load(self):
        try:
            import CoreBluetooth
            import Foundation
        except ImportError:
            raise BleError("pairing with the Mac's Bluetooth needs pyobjc-framework-CoreBluetooth: "
                           "pip install pyobjc-framework-CoreBluetooth") from None
        return CoreBluetooth, Foundation

    def open(self, timeout: float = 10.0, pump=None) -> None:
        """Create the peripheral manager and wait until Bluetooth is on."""
        cb, foundation = self._load()
        self.cb, self.foundation = cb, foundation
        delegate = _make_delegate(self, foundation)
        self.delegate = delegate
        auth = self.authorization()
        if auth in (AUTH_RESTRICTED, AUTH_DENIED):
            raise BleError(PERMISSION_DENIED)
        asking = auth == AUTH_NOT_DETERMINED
        if asking:
            self.log("allow the Bluetooth prompt (macOS asks once whether Muse Gadget may use "
                     f"Bluetooth); waiting up to {AUTH_PROMPT_WAIT_S:g} s")
            timeout = max(timeout, AUTH_PROMPT_WAIT_S)
        self.manager = cb.CBPeripheralManager.alloc().initWithDelegate_queue_(delegate, None)

        def settled() -> bool:
            if self.state in (STATE_ON, STATE_OFF, STATE_UNSUPPORTED):
                return True
            if self.state == STATE_UNAUTHORIZED:
                # while the prompt is up the state may read unauthorized: wait for the answer
                return not asking or self.authorization() != AUTH_NOT_DETERMINED
            return False
        self._wait(settled, timeout, pump)
        if self.state == STATE_UNAUTHORIZED or self.authorization() in (AUTH_RESTRICTED, AUTH_DENIED):
            raise BleError(PERMISSION_DENIED)
        if asking and self.state != STATE_ON and self.authorization() == AUTH_NOT_DETERMINED:
            raise BleError("the Bluetooth permission prompt was not answered: allow Muse Gadget "
                           "to use Bluetooth, then pair again")
        if self.state == STATE_UNSUPPORTED:
            raise BleError("this Mac cannot act as a Bluetooth LE peripheral")
        if self.state == STATE_OFF:
            raise BleError("Bluetooth is off: turn it on in Control Center, then pair again")
        if self.state != STATE_ON:
            raise BleError("Bluetooth did not get ready (no answer from CoreBluetooth)")
        self.opened = True

    def authorization(self) -> int:
        """CBManager.authorization (a class method, macOS 10.15+); allowed when unknown."""
        cls = getattr(self.cb, "CBPeripheralManager", None) if self.cb is not None else None
        fn = getattr(cls, "authorization", None) if cls is not None else None
        if fn is None:
            return AUTH_ALLOWED
        try:
            return int(fn())
        except Exception:
            return AUTH_ALLOWED

    def state_update(self, state: int) -> None:
        """peripheralManagerDidUpdateState: Bluetooth leaving "on" after open ends the run."""
        self.state = int(state)
        self.state_changed.set()
        if self.opened and self.state != STATE_ON and not self.failure:
            self.failure = BLUETOOTH_OFF_FAILURE
            self.connected = False
            self.advertising = False
            self.log(f"Bluetooth left the powered-on state (state {self.state}): pairing stops")
    @staticmethod
    def _wait(done, timeout: float, pump) -> None:
        end = time.monotonic() + timeout
        while not done() and time.monotonic() < end:
            (pump or (lambda s: time.sleep(s)))(0.1)

    def serve(self, timeout: float = 10.0, pump=None) -> None:
        """Add every service (one at a time, as CoreBluetooth wants)."""
        cb, foundation = self.cb, self.foundation
        for service_uuid, chars in database(self.name, self.node_id, self.firmware):
            service = cb.CBMutableService.alloc().initWithType_primary_(
                cb.CBUUID.UUIDWithString_(service_uuid), True)
            made = []
            for uuid, props, value in chars:
                perms = (PERM_READ if props & P_READ else 0) | (PERM_WRITE if props & (P_WRITE | P_WRITE_NR) else 0)
                ch = cb.CBMutableCharacteristic.alloc().initWithType_properties_value_permissions_(
                    cb.CBUUID.UUIDWithString_(uuid), props, None, perms)   # dynamic: reads come to us
                self.chars[uuid] = ch
                self.values[uuid] = value or b""
                made.append(ch)
            service.setCharacteristics_(made)
            self.added.clear()
            self.manager.addService_(service)
            self._wait(self.added.is_set, timeout, pump)
            if not self.added.is_set():
                raise BleError(f"CoreBluetooth did not confirm GATT service {service_uuid} "
                               f"within {timeout:g} s; pairing stopped")
            if self.add_errors and self.add_errors[-1].startswith(service_uuid):
                if service_uuid == u16(0x180A) or service_uuid == u16(0x180F):
                    self.log(f"macOS keeps service {service_uuid[4:8]} for itself; skipped")
                    continue
                raise BleError(f"could not add GATT service {self.add_errors[-1]}")
        self.log(f"GATT served as {self.name} ({len(self.chars)} characteristics)")

    # -- advertising -----------------------------------------------------------------

    def advertise(self, setup_turn: bool = True) -> None:
        """The short name and the setup UUID, as the iPhone app does: one 128-bit UUID and
        the name fit one packet. ``setup_turn`` is kept for callers; both turns send setup."""
        cb = self.cb
        uuid = SETUP_SERVICE

        def go():
            if self.connected:
                return                          # a phone came in meanwhile: stay quiet
            if self.advertising:
                self.manager.stopAdvertising()
            self.manager.startAdvertising_({
                cb.CBAdvertisementDataLocalNameKey: self.adv_name,
                cb.CBAdvertisementDataServiceUUIDsKey: [cb.CBUUID.UUIDWithString_(uuid)],
            })
            self.advertising = True
        self.call(go)

    def call(self, fn):
        """``fn`` on the manager's thread (see on_main)."""
        return on_main(fn)

    def rotate(self) -> None:
        """While nobody is connected: the setup and musegadgets UUIDs in turn. A phone
        that left without an unsubscribe (no subscriber left, no request for IDLE_S)
        no longer counts as connected, and advertising resumes."""
        if self.failure:
            return
        if self.connected and not self._has_subscribers() \
                and time.monotonic() - self.last_request >= IDLE_S:
            self.connected = False
            self.subscribed_to.clear()
            self.log(f"phone gone (no subscriber, nothing for {IDLE_S:g} s): advertising again")
            try:
                self.on_disconnect()
            except Exception:
                log.exception("disconnect handler failed")
        if not self.connected:
            self.turn += 1
            self.advertise(self.turn % 2 == 0)

    def _has_subscribers(self) -> bool:
        """Whether any central still subscribes: CoreBluetooth's own list for the setup TX
        characteristic when it answers, else what the delegate reported."""
        ch = self.chars.get(SETUP_TX)
        fn = getattr(ch, "subscribedCentrals", None) if ch is not None else None
        if fn is not None:
            try:
                centrals = self.call(fn)
                if centrals is not None:
                    return len(list(centrals)) > 0
            except Exception:
                pass
        return bool(self.subscribed_to)

    def stop(self) -> None:
        if self.manager is None:
            return

        def go():
            if self.state != STATE_ON:
                return                  # CoreBluetooth refuses (and logs) calls while not powered on
            self.manager.stopAdvertising()
            self.manager.removeAllServices()
        try:
            self.call(go)
        except Exception:
            pass
        self.advertising = False

    # -- ble_setup's Transport -------------------------------------------------------

    def mtu(self) -> int:
        return self.mtu_value

    def send_packets(self, packets: list[bytes]) -> None:
        ch = self.chars.get(SETUP_TX)
        if ch is None:
            raise BleError("pairing is not running")
        for packet in packets:
            self.values[SETUP_TX] = bytes(packet)     # a read after the notification sees it too
            self.notify(ch, bytes(packet))

    def notify(self, ch, data: bytes) -> bool:
        payload = self.foundation.NSData.dataWithBytes_length_(data, len(data))
        end = time.monotonic() + NOTIFY_WAIT_S
        while time.monotonic() < end:
            with self.lock:
                self.ready.clear()
                if self.call(lambda: self.manager.updateValue_forCharacteristic_onSubscribedCentrals_(
                        payload, ch, None)):
                    return True
            self.ready.wait(0.25)              # the queue is full: wait for "ready to update"
        raise BleError("the phone pairing with us did not take a notification")

    def disconnect(self, delay: float) -> None:
        """CoreBluetooth cannot drop a central: stop advertising and let the phone time out."""
        def later():
            time.sleep(delay)
            self.log("setup asked to disconnect (the phone ends the link)")
        threading.Thread(target=later, daemon=True).start()

    # -- delegate events -------------------------------------------------------------

    def _seen(self, central) -> None:
        """Any request from a central: note it (MTU, time). Only a subscribe to the setup
        TX characteristic makes the phone count as connected (see subscribed)."""
        if central is None:
            return
        self.last_request = time.monotonic()
        self.central = central
        try:
            self.mtu_value = int(central.maximumUpdateValueLength()) + 3
        except Exception:
            pass

    def handle_read(self, uuid: str, offset: int) -> tuple[int, bytes]:
        value = self.values.get(uuid, b"")
        if offset > len(value):
            return ATT_INVALID_OFFSET, b""
        return ATT_SUCCESS, value[offset:]

    def handle_writes(self, writes: list[tuple[str, int, bytes]]) -> int:
        try:
            values = assemble(writes)
        except ValueError:
            return ATT_INVALID_OFFSET
        for uuid, value in values.items():
            self.deliver(uuid, value)
        return ATT_SUCCESS

    def deliver(self, uuid: str, value: bytes) -> None:
        if uuid == SETUP_RX:
            # The setup chunks must reach the assembler in the order the phone wrote them,
            # so they go through one FIFO worker (a thread per write could reorder them).
            # Not inline: the delegate runs on the main queue, and answering a write
            # notifies and waits for "ready to update", which also comes on the main queue.
            self.setup_queue.put(value)
            with self.setup_lock:
                if self.setup_worker is None or not self.setup_worker.is_alive():
                    self.setup_worker = threading.Thread(target=self._setup_loop, daemon=True,
                                                         name="mble-setup-rx")
                    self.setup_worker.start()
        elif uuid == MG_CONTROL:
            ch = self.chars.get(MG_CONTROL)
            answers = mg_control_answers(value)

            def send():
                for answer in answers:
                    try:
                        self.notify(ch, answer)
                    except BleError:
                        return
            if answers:
                threading.Thread(target=send, daemon=True).start()

    def _setup_loop(self) -> None:
        """Hand setup RX writes to ``on_setup_write`` one at a time, in arrival order."""
        while True:
            try:
                value = self.setup_queue.get(timeout=30.0)
            except queue.Empty:
                with self.setup_lock:
                    if self.setup_queue.empty():
                        self.setup_worker = None
                        return
                continue
            try:
                self.on_setup_write(value)
            except Exception:
                log.exception("setup write handler failed")

    def subscribed(self, uuid: str, central) -> None:
        self._seen(central)
        self.subscribed_to.add(uuid)
        if uuid == SETUP_TX and not self.connected:
            self.connected = True
            self.log("phone connected")
            try:
                self.manager.stopAdvertising()
                self.advertising = False
            except Exception:
                pass

    def unsubscribed(self, uuid: str) -> None:
        self.subscribed_to.discard(uuid)
        self.last_request = time.monotonic()
        if uuid == SETUP_TX and self.connected:
            self.connected = False
            self.log("phone disconnected")
            self.on_disconnect()


def _make_delegate(owner: Peripheral, foundation):
    """The CBPeripheralManagerDelegate, defined on first use (it needs pyobjc)."""
    import objc  # noqa: F401  (pyobjc registers the protocol methods by name)

    global _Delegate
    if _Delegate is None:
        class MuseGadgetPeripheralDelegate(foundation.NSObject):
            def initWithOwner_(self, peripheral):
                self = objc.super(MuseGadgetPeripheralDelegate, self).init()
                if self is None:
                    return None
                self.peripheral = peripheral
                return self

            def peripheralManagerDidUpdateState_(self, manager):
                self.peripheral.state_update(int(manager.state()))

            def peripheralManager_didAddService_error_(self, manager, service, error):
                if error is not None:
                    self.peripheral.add_errors.append(f"{canonical(service.UUID().UUIDString())}: {error}")
                self.peripheral.added.set()

            def peripheralManagerDidStartAdvertising_error_(self, manager, error):
                if error is not None:
                    self.peripheral.log(f"advertising failed: {error}")

            def peripheralManager_central_didSubscribeToCharacteristic_(self, manager, central, ch):
                self.peripheral.subscribed(canonical(ch.UUID().UUIDString()), central)

            def peripheralManager_central_didUnsubscribeFromCharacteristic_(self, manager, central, ch):
                self.peripheral.unsubscribed(canonical(ch.UUID().UUIDString()))

            def peripheralManager_didReceiveReadRequest_(self, manager, request):
                self.peripheral._seen(request.central())
                status, value = self.peripheral.handle_read(
                    canonical(request.characteristic().UUID().UUIDString()), int(request.offset()))
                if status == ATT_SUCCESS:
                    request.setValue_(foundation.NSData.dataWithBytes_length_(value, len(value)))
                manager.respondToRequest_withResult_(request, status)

            def peripheralManager_didReceiveWriteRequests_(self, manager, requests):
                requests = list(requests)
                if not requests:
                    return
                self.peripheral._seen(requests[0].central())
                writes = []
                for r in requests:
                    data = r.value()
                    writes.append((canonical(r.characteristic().UUID().UUIDString()), int(r.offset()),
                                   bytes(data) if data is not None else b""))
                status = self.peripheral.handle_writes(writes)
                manager.respondToRequest_withResult_(requests[0], status)

            def peripheralManagerIsReadyToUpdateSubscribers_(self, manager):
                self.peripheral.ready.set()

        _Delegate = MuseGadgetPeripheralDelegate
    return _Delegate.alloc().initWithOwner_(owner)


_Delegate = None


def pump_run_loop(seconds: float) -> None:
    """Let CoreBluetooth deliver its callbacks (main queue) for a while: for a command
    line run, where nothing else runs the main run loop."""
    from Foundation import NSDate, NSRunLoop
    NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(seconds))
