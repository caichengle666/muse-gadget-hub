"""Kernel virtual input devices (/dev/uinput): a keyboard and an absolute pointer.

The kernel sees them as real devices, so every Wayland compositor (GNOME,
KDE, wlroots) takes their input like a USB keyboard and a tablet-style
mouse, without any protocol of its own. Needs root (the daemon is) or
write access to /dev/uinput; the ``uinput`` module is loaded on demand.

The pointer reports absolute X/Y over 0..ABS_MAX, which compositors map
onto the whole desktop (all monitors' bounding box), like a VM's tablet.
Only plain structs and ioctls: no python-evdev needed.
"""

from __future__ import annotations

import errno
import logging
import os
import struct
import subprocess
import threading
import time

from musegadget.platforms.linux.wayland import keymap

log = logging.getLogger(__name__)

PATHS = ("/dev/uinput", "/dev/input/uinput")
EV_SYN, EV_KEY, EV_REL, EV_ABS = 0x00, 0x01, 0x02, 0x03
SYN_REPORT = 0
REL_HWHEEL, REL_WHEEL = 0x06, 0x08
ABS_X, ABS_Y = 0x00, 0x01
ABS_MAX = 32767
BUS_USB = 0x03
VENDOR = 0x1D6B                  # Linux Foundation (as virtual devices commonly use)
NAME_MAX = 80                    # UINPUT_MAX_NAME_SIZE
ABS_CNT = 64
SETTLE_S = 0.6                   # the compositor opens a new device asynchronously (udev, libinput)

# struct input_event { struct timeval time; __u16 type; __u16 code; __s32 value; }
EVENT = struct.Struct("@llHHi")


def _ioc(direction: int, nr: int, size: int) -> int:
    return (direction << 30) | (size << 16) | (ord("U") << 8) | nr


_IOW = 1
UI_DEV_CREATE = _ioc(0, 1, 0)
UI_DEV_DESTROY = _ioc(0, 2, 0)
SETUP = struct.Struct("@HHHH80sI")              # struct uinput_setup
ABS_SETUP = struct.Struct("@HxxiiiiII")         # struct uinput_abs_setup (code, absinfo)
UI_DEV_SETUP = _ioc(_IOW, 3, SETUP.size)
UI_ABS_SETUP = _ioc(_IOW, 4, ABS_SETUP.size)
UI_SET_EVBIT = _ioc(_IOW, 100, 4)
UI_SET_KEYBIT = _ioc(_IOW, 101, 4)
UI_SET_RELBIT = _ioc(_IOW, 102, 4)
UI_SET_ABSBIT = _ioc(_IOW, 103, 4)


class UinputError(Exception):
    """The virtual device could not be made or written."""


def pack(type_: int, code: int, value: int) -> bytes:
    """One input_event (the kernel stamps the time)."""
    return EVENT.pack(0, 0, type_, code, value)


def frame(events: list[tuple[int, int, int]]) -> bytes:
    """Events followed by the SYN_REPORT that makes them one report."""
    return b"".join(pack(*e) for e in events) + pack(EV_SYN, SYN_REPORT, 0)


def setup_struct(name: str, product: int, version: int = 1) -> bytes:
    raw = name.encode("utf-8")[:NAME_MAX - 1]
    return SETUP.pack(BUS_USB, VENDOR, product, version, raw, 0)


def abs_setup_struct(code: int, minimum: int, maximum: int) -> bytes:
    # absinfo: value, minimum, maximum, fuzz, flat, resolution
    return ABS_SETUP.pack(code, 0, minimum, maximum, 0, 0, 0)


def legacy_struct(name: str, product: int, absmax: dict | None = None) -> bytes:
    """struct uinput_user_dev, written to the device on kernels before 4.5."""
    raw = name.encode("utf-8")[:NAME_MAX - 1].ljust(NAME_MAX, b"\0")
    maxes, mins, zeros = [0] * ABS_CNT, [0] * ABS_CNT, [0] * ABS_CNT
    for code, (lo, hi) in (absmax or {}).items():
        mins[code], maxes[code] = lo, hi
    return (raw + struct.pack("@HHHH", BUS_USB, VENDOR, product, 1) + struct.pack("@I", 0)
            + struct.pack(f"@{ABS_CNT}i", *maxes) + struct.pack(f"@{ABS_CNT}i", *mins)
            + struct.pack(f"@{ABS_CNT}i", *zeros) + struct.pack(f"@{ABS_CNT}i", *zeros))


def device_path() -> str | None:
    for path in PATHS:
        if os.path.exists(path):
            return path
    return None


def load_module(run=subprocess.run) -> None:
    """modprobe uinput when the device node is missing (best effort)."""
    if device_path():
        return
    try:
        run(["modprobe", "uinput"], capture_output=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        pass
    for _ in range(20):         # udev makes the node a moment later
        if device_path():
            return
        time.sleep(0.05)


def availability() -> dict:
    """{available, reason?} without making a device."""
    path = device_path()
    if path is None:
        root = hasattr(os, "geteuid") and os.geteuid() == 0
        release = os.uname().release
        module = any(os.path.exists(f"/lib/modules/{release}/{p}") for p in (
            "kernel/drivers/input/misc/uinput.ko", "kernel/drivers/input/misc/uinput.ko.zst",
            "kernel/drivers/input/misc/uinput.ko.xz", "kernel/drivers/input/misc/uinput.ko.gz"))
        try:
            with open(f"/lib/modules/{release}/modules.builtin", encoding="utf-8") as f:
                module = module or "uinput.ko" in f.read()
        except OSError:
            pass
        if root and module:
            return {"available": True, "note": "the uinput module loads on first use"}
        return {"available": False, "reason": "/dev/uinput is missing (kernel module uinput: "
                                              "sudo modprobe uinput)"}
    if not os.access(path, os.W_OK):
        return {"available": False, "reason": f"no write access to {path} (the daemon must run "
                                              "as root, as the systemd service does)"}
    return {"available": True}


class Device:
    """One uinput device, made on first use and kept (a compositor needs a
    moment to pick up a new device, so making one per click would lose input)."""

    def __init__(self, name: str, product: int, keys=(), rel=(), absolute: dict | None = None,
                 opener=os.open, ioctl=None, writer=os.write, closer=os.close, sleep=time.sleep):
        self.name, self.product = name, product
        self.keys, self.rel, self.absolute = tuple(keys), tuple(rel), dict(absolute or {})
        self._open, self._write, self._close, self._sleep = opener, writer, closer, sleep
        if ioctl is None:
            import fcntl
            ioctl = fcntl.ioctl
        self._ioctl = ioctl
        self.fd: int | None = None
        self.lock = threading.RLock()

    def _set(self, request: int, value: int) -> None:
        self._ioctl(self.fd, request, value)

    def open(self) -> None:
        load_module()
        path = device_path()
        if path is None:
            raise UinputError("/dev/uinput is missing; load the kernel module: sudo modprobe uinput")
        try:
            self.fd = self._open(path, os.O_WRONLY | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0))
        except PermissionError:
            raise UinputError(f"no permission to open {path}: the daemon must run as root "
                              "(the systemd service does)") from None
        except OSError as exc:
            raise UinputError(f"could not open {path}: {exc.strerror or exc}") from None
        try:
            if self.keys:
                self._set(UI_SET_EVBIT, EV_KEY)
                for code in self.keys:
                    self._set(UI_SET_KEYBIT, code)
            if self.rel:
                self._set(UI_SET_EVBIT, EV_REL)
                for code in self.rel:
                    self._set(UI_SET_RELBIT, code)
            if self.absolute:
                self._set(UI_SET_EVBIT, EV_ABS)
                for code in self.absolute:
                    self._set(UI_SET_ABSBIT, code)
            try:
                for code, (lo, hi) in self.absolute.items():
                    self._ioctl(self.fd, UI_ABS_SETUP, abs_setup_struct(code, lo, hi))
                self._ioctl(self.fd, UI_DEV_SETUP, setup_struct(self.name, self.product))
            except OSError as exc:
                if exc.errno not in (errno.EINVAL, errno.ENOTTY):
                    raise
                # Kernel before 4.5: describe the device by writing uinput_user_dev.
                self._write(self.fd, legacy_struct(self.name, self.product, self.absolute))
            self._ioctl(self.fd, UI_DEV_CREATE, 0)
        except OSError as exc:
            self.close()
            raise UinputError(f"could not create the virtual {self.name}: {exc.strerror or exc}") from None
        log.info("uinput: created %s", self.name)
        self._sleep(SETTLE_S)

    def emit(self, events: list[tuple[int, int, int]]) -> None:
        """Send one report; reopen once when the device went away."""
        data = frame(events)
        with self.lock:
            for attempt in (0, 1):
                if self.fd is None:
                    self.open()
                try:
                    self._write(self.fd, data)
                    return
                except BlockingIOError:
                    self._sleep(0.01)
                    self._write(self.fd, data)
                    return
                except OSError as exc:
                    self.close()
                    if attempt:
                        raise UinputError(f"virtual {self.name}: {exc.strerror or exc}") from None

    def close(self) -> None:
        with self.lock:
            if self.fd is not None:
                try:
                    self._ioctl(self.fd, UI_DEV_DESTROY, 0)
                except OSError:
                    pass
                try:
                    self._close(self.fd)
                except OSError:
                    pass
                self.fd = None


KEYBOARD_KEYS = tuple(sorted(set(keymap.KEY.values())))
POINTER_KEYS = (keymap.BTN_LEFT, keymap.BTN_RIGHT, keymap.BTN_MIDDLE)


def make_keyboard(**kw) -> Device:
    return Device("Muse Gadget virtual keyboard", 0x4D47, keys=KEYBOARD_KEYS, **kw)


def make_pointer(**kw) -> Device:
    return Device("Muse Gadget virtual pointer", 0x4D48, keys=POINTER_KEYS,
                  rel=(REL_WHEEL, REL_HWHEEL),
                  absolute={ABS_X: (0, ABS_MAX), ABS_Y: (0, ABS_MAX)}, **kw)


def to_abs(value: float, origin: int, size: int) -> int:
    """A desktop coordinate as the pointer's absolute value (0..ABS_MAX over the desktop)."""
    if size <= 1:
        return 0
    scaled = round((float(value) - origin) * ABS_MAX / (size - 1))
    return max(0, min(ABS_MAX, scaled))
