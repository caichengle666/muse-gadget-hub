"""A person's mouse and keyboard on a Linux desktop, for ``humaninput``.

One thread of its own, picked by the session:

- X11 (local, xrdp, VNC): XInput2 raw events on the root window, on a private X
  connection. Each event names its source device: Muse types and clicks
  through XTEST, so an event from any other device is a person's; one from the
  XTEST device is a person's only while Muse is not sending (x11vnc feeds a
  remote person's input through XTEST too). Without XInput2: the X idle time
  (MIT-SCREEN-SAVER), polled, minus Muse's own sends.
- Wayland: the kernel's input devices (/dev/input/event*, readable as root),
  keyboards, mice, touchpads and touch screens only, Muse's own uinput devices
  ("Muse Gadget virtual ...") left out.

No desktop yet (an xrdp session not logged in): it tries again every
``RETRY_S`` seconds.
"""

from __future__ import annotations

import glob
import logging
import os
import select
import struct
import threading
import time

log = logging.getLogger(__name__)

RETRY_S = 10.0
IDLE_POLL_S = 0.25
RESCAN_S = 5.0
OWN_DEVICE_PREFIX = "Muse Gadget virtual"

# linux/input-event-codes.h
EV_KEY, EV_REL, EV_ABS = 1, 2, 3
KEY_A, KEY_Z, KEY_SPACE = 30, 44, 57
BTN_LEFT, BTN_TOUCH, BTN_TOOL_FINGER = 0x110, 0x14A, 0x145
KEY_MAX = 0x2FF
INPUT_PROP_ACCELEROMETER = 6
EVENT = struct.Struct("llHHi")      # struct input_event (64-bit timeval)

# XInput2 raw event types (XI2.0)
XI_RAW_KEY_PRESS, XI_RAW_BUTTON_PRESS, XI_RAW_MOTION = 13, 15, 17
_RAW_KINDS = {XI_RAW_KEY_PRESS: "keyboard", XI_RAW_BUTTON_PRESS: "mouse", XI_RAW_MOTION: "mouse_move"}


def _ioc(direction: int, kind: int, number: int, size: int) -> int:
    return (direction << 30) | (size << 16) | (kind << 8) | number


def eviocgname(size: int = 256) -> int:
    return _ioc(2, ord("E"), 0x06, size)


def eviocgbit(ev: int, size: int) -> int:
    return _ioc(2, ord("E"), 0x20 + ev, size)


def eviocgprop(size: int) -> int:
    return _ioc(2, ord("E"), 0x09, size)


def _bit(bits: bytes, number: int) -> bool:
    return number // 8 < len(bits) and bool(bits[number // 8] & (1 << (number % 8)))


def is_person_device(name: str, key_bits: bytes, prop_bits: bytes = b"") -> bool:
    """A keyboard, mouse, touchpad or touch screen that is not Muse's own (pure)."""
    if name.startswith(OWN_DEVICE_PREFIX):
        return False
    if _bit(prop_bits, INPUT_PROP_ACCELEROMETER):
        return False
    keyboard = all(_bit(key_bits, k) for k in (KEY_A, KEY_Z, KEY_SPACE))
    pointer = any(_bit(key_bits, k) for k in (BTN_LEFT, BTN_TOUCH, BTN_TOOL_FINGER))
    return keyboard or pointer


def event_kind(ev_type: int, value: int) -> str | None:
    """What a kernel input event is, None when it is no person's action (pure)."""
    if ev_type == EV_KEY:
        return "keyboard" if value else None        # presses and repeats, not releases
    if ev_type == EV_REL:
        return "mouse"
    if ev_type == EV_ABS:
        return "touch"
    return None


class _Base:
    def __init__(self, note_human, set_source, muse_sending) -> None:
        self.note_human, self.set_source, self.muse_sending = note_human, set_source, muse_sending
        self.stopped = threading.Event()
        self.thread = threading.Thread(target=self._run, name="human-input", daemon=True)

    def start(self):
        self.thread.start()
        return self

    def stop(self) -> None:
        self.stopped.set()

    def _run(self) -> None:
        while not self.stopped.is_set():
            try:
                self.watch()
            except Exception as exc:
                log.info("human input: %s; trying again in %g s", exc, RETRY_S)
                self.set_source(self.name, False, str(exc)[:200])
            if self.stopped.wait(RETRY_S):
                return

    name = "none"

    def watch(self) -> None:
        raise NotImplementedError


class XSource(_Base):
    """X11: XInput2 raw events, else the X idle time."""

    name = "x11"

    def watch(self) -> None:
        from musegadget.platforms.linux import xsession
        d = xsession.open_private()
        try:
            try:
                xtest_ids = self._select_raw(d)
            except Exception as exc:
                log.info("XInput2 raw events unavailable (%s); using the X idle time", exc)
                self._idle(d)
                return
            self.set_source("x11_xinput2", True)
            while not self.stopped.is_set():
                event = d.next_event()
                kind = _RAW_KINDS.get(getattr(event, "evtype", None))
                if kind is None:
                    continue
                source = getattr(getattr(event, "data", None), "sourceid", None)
                if source in xtest_ids and self.muse_sending():
                    continue        # Muse's own XTEST input
                self.note_human(kind)
        finally:
            try:
                d.close()
            except Exception:
                pass

    def _select_raw(self, d) -> set:
        from Xlib.ext import xinput
        from Xlib.protocol import rq
        if not d.has_extension("XInputExtension"):
            raise RuntimeError("no XInput extension")
        version = d.xinput_query_version()
        if (version.major_version, version.minor_version) < (2, 0):
            raise RuntimeError("XInput older than 2.0")
        opcode = d.query_extension("XInputExtension").major_opcode
        raw = rq.Struct(xinput.DEVICEID("deviceid"), rq.Card32("time"), rq.Card32("detail"),
                        xinput.DEVICEID("sourceid"), rq.Card16("valuators_len"),
                        rq.Card32("flags"), rq.Pad(4))
        for evtype in _RAW_KINDS:
            d.ge_add_event_data(opcode, evtype, raw)
        mask = (1 << XI_RAW_KEY_PRESS) | (1 << XI_RAW_BUTTON_PRESS) | (1 << XI_RAW_MOTION)
        d.screen().root.xinput_select_events([(xinput.AllMasterDevices, mask)])
        d.flush()
        devices = d.xinput_query_device(xinput.AllDevices).devices
        return {dev.deviceid for dev in devices if "XTEST" in str(dev.name)}

    def _idle(self, d) -> None:
        if not d.has_extension("MIT-SCREEN-SAVER"):
            raise RuntimeError("neither XInput2 nor MIT-SCREEN-SAVER on this X server")
        root = d.screen().root
        self.set_source("x11_idle_time", True, "X idle time minus Muse's own input")
        seen = None
        while not self.stopped.wait(IDLE_POLL_S):
            idle_ms = root.screensaver_query_info().idle
            at = time.monotonic() - idle_ms / 1000
            if seen is not None and at - seen > 0.05 and not self.muse_sending(at):
                self.note_human("input", at)
            seen = at


class EvdevSource(_Base):
    """Wayland: the kernel input devices, Muse's uinput devices left out."""

    name = "wayland_evdev"

    def watch(self) -> None:
        if not os.access("/dev/input", os.R_OK):
            raise RuntimeError("/dev/input is not readable (the daemon needs root)")
        files: dict = {}
        try:
            rescan = 0.0
            while not self.stopped.is_set():
                if time.monotonic() >= rescan:
                    self._rescan(files)
                    rescan = time.monotonic() + RESCAN_S
                    if not files:
                        raise RuntimeError("no readable keyboard, mouse or touch device in "
                                           "/dev/input (the daemon needs root)")
                    self.set_source("wayland_evdev", True)
                ready, _w, _x = select.select(list(files), [], [], 1.0)
                for fd in ready:
                    self._read(fd, files)
        finally:
            for fd in files:
                try:
                    os.close(fd)
                except OSError:
                    pass

    def _rescan(self, files: dict) -> None:
        import fcntl
        known = set(files.values())
        for path in sorted(glob.glob("/dev/input/event*")):
            if path in known:
                continue
            try:
                fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
            except OSError:
                continue
            try:
                name = bytearray(256)
                fcntl.ioctl(fd, eviocgname(256), name)
                keys = bytearray(KEY_MAX // 8 + 1)
                fcntl.ioctl(fd, eviocgbit(EV_KEY, len(keys)), keys)
                props = bytearray(4)
                try:
                    fcntl.ioctl(fd, eviocgprop(len(props)), props)
                except OSError:
                    pass
                title = bytes(name).split(b"\0", 1)[0].decode("utf-8", "replace")
                if is_person_device(title, bytes(keys), bytes(props)):
                    files[fd] = path
                    continue
            except OSError:
                pass
            os.close(fd)

    def _read(self, fd: int, files: dict) -> None:
        try:
            data = os.read(fd, EVENT.size * 64)
        except BlockingIOError:
            return
        except OSError:             # unplugged
            files.pop(fd, None)
            os.close(fd)
            return
        for offset in range(0, len(data) - EVENT.size + 1, EVENT.size):
            _s, _us, ev_type, _code, value = EVENT.unpack_from(data, offset)
            kind = event_kind(ev_type, value)
            if kind:
                self.note_human(kind)
                return          # one note per read is plenty


class AutoSource(XSource, EvdevSource):
    """X11 or Wayland, decided again at each (re)start: the session can change."""

    def watch(self) -> None:
        from musegadget.platforms.linux import wayland
        if wayland.active():
            self.name = EvdevSource.name
            EvdevSource.watch(self)
        else:
            self.name = XSource.name
            XSource.watch(self)


def start(note_human, set_source, muse_sending):
    set_source("x11", False, "starting")
    return AutoSource(note_human, set_source, muse_sending).start()
