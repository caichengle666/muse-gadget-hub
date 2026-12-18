"""Linux Bluetooth for winpair: the kernel's HCI user channel.

The adapter is taken away from BlueZ for the pairing (brought down, then
bound with HCI_CHANNEL_USER), so the same HCI-direct code as on Windows
drives it: no Zadig, no driver swap. Closing the socket gives the adapter
back to the kernel and bluetoothd. Needs root (CAP_NET_ADMIN).

``LinuxHciDevice`` has the pyusb-shaped surface HciTransport uses:
ctrl_transfer (HCI command), read(EP_EVENT_IN / EP_ACL_IN), write(EP_ACL_OUT).
"""

from __future__ import annotations

import ctypes
import ctypes.util
import errno
import fcntl
import os
import queue
import socket
import struct
import threading
import time
from pathlib import Path
from typing import Callable

from hci_transport import EP_ACL_IN, EP_EVENT_IN

AF_BLUETOOTH = 31
BTPROTO_HCI = 1
HCI_CHANNEL_USER = 1
HCIDEVDOWN = 0x400448CA          # _IOW('H', 202, int)
PKT_COMMAND, PKT_ACL, PKT_EVENT = 0x01, 0x02, 0x04
BIND_TRIES = 5


def adapters(sysfs: str = "/sys/class/bluetooth") -> list[int]:
    """Indexes of the Bluetooth adapters the kernel knows (hci0 -> 0)."""
    found = []
    for path in Path(sysfs).glob("hci*"):
        suffix = path.name[3:]
        if suffix.isdigit():
            found.append(int(suffix))
    return sorted(found)


def _bind_user_channel(fd: int, index: int) -> None:
    # Python's socket.bind only takes the device for BTPROTO_HCI, not the channel.
    libc = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
    address = struct.pack("<HHH", AF_BLUETOOTH, index, HCI_CHANNEL_USER)
    if libc.bind(fd, ctypes.c_char_p(address), len(address)) != 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


BUSY_HINT = ("bluetoothd keeps using it. Stop it first: sudo systemctl stop bluetooth "
             "(sudo systemctl start bluetooth afterwards), then pair again")


def _need_root() -> None:
    if hasattr(os, "geteuid") and os.geteuid() != 0:
        raise SystemExit("pairing on Linux takes the Bluetooth adapter from BlueZ: run it with sudo")


def _take(index: int, log: Callable[[str], None]) -> socket.socket:
    """Bring hci<index> down and bind the user channel; OSError (EBUSY after retries)."""
    last: OSError | None = None
    for _ in range(BIND_TRIES):
        sock = socket.socket(AF_BLUETOOTH, socket.SOCK_RAW | socket.SOCK_CLOEXEC, BTPROTO_HCI)
        try:
            try:
                fcntl.ioctl(sock.fileno(), HCIDEVDOWN, index)
            except OSError as exc:
                if exc.errno == errno.ENODEV:
                    raise SystemExit(f"no Bluetooth adapter hci{index}") from None
            _bind_user_channel(sock.fileno(), index)
            log(f"took hci{index} from BlueZ (HCI user channel)")
            return sock
        except OSError as exc:
            sock.close()
            last = exc
            if exc.errno != errno.EBUSY:
                break
            time.sleep(0.5)     # bluetoothd powered it back up in between
    raise last


def _explain(index: int, exc: OSError) -> str:
    if exc.errno == errno.EBUSY:
        return f"hci{index} is busy: {BUSY_HINT}."
    return (f"could not take hci{index} from BlueZ: {exc}. "
            "Is it blocked (rfkill unblock bluetooth)? Is another pairing running?")


def open_user_channel(index: int, log: Callable[[str], None]) -> socket.socket:
    _need_root()
    try:
        return _take(index, log)
    except OSError as exc:
        raise SystemExit(_explain(index, exc)) from None


def open_free_adapter(indexes: list[int], log: Callable[[str], None],
                      take=None) -> tuple[int, socket.socket]:
    """The first adapter that is not busy, in index order: (index, socket)."""
    _need_root()
    take = take or _take
    busy = []
    for index in indexes:
        try:
            return index, take(index, log)
        except OSError as exc:
            if exc.errno != errno.EBUSY:
                raise SystemExit(_explain(index, exc)) from None
            busy.append(f"hci{index}")
            log(f"hci{index} is busy; trying the next adapter")
    raise SystemExit(f"every Bluetooth adapter is busy ({', '.join(busy) or 'none found'}): "
                     f"{BUSY_HINT}.")


class LinuxHciDevice:
    def __init__(self, index: int, log: Callable[[str], None], sock: socket.socket | None = None):
        self.log = log
        self.sock = sock or open_user_channel(index, log)
        self._queues = {EP_EVENT_IN: queue.Queue(), EP_ACL_IN: queue.Queue()}
        self._send_lock = threading.Lock()
        self._closed = False
        threading.Thread(target=self._reader, name="hci-reader", daemon=True).start()

    def _reader(self) -> None:
        while not self._closed:
            try:
                packet = self.sock.recv(4096)
            except OSError as exc:
                if not self._closed:
                    self.log(f"HCI socket closed: {exc}")
                return
            if not packet:
                return
            kind, body = packet[0], packet[1:]
            if kind == PKT_EVENT:
                self._queues[EP_EVENT_IN].put(body)
            elif kind == PKT_ACL:
                self._queues[EP_ACL_IN].put(body)

    def _send(self, kind: int, packet) -> int:
        with self._send_lock:
            self.sock.send(bytes([kind]) + bytes(packet))
        return len(packet)

    def ctrl_transfer(self, bm_request_type, b_request, w_value, w_index, packet):
        return self._send(PKT_COMMAND, packet)

    def write(self, endpoint: int, packet, timeout: int = 2000):
        return self._send(PKT_ACL, packet)

    def read(self, endpoint: int, size: int, timeout: int = 1000):
        try:
            return self._queues[endpoint].get(timeout=timeout / 1000)
        except queue.Empty:
            raise TimeoutError("timed out") from None

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.sock.close()       # the kernel hands the adapter back to bluetoothd
