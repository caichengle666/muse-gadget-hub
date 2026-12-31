"""One pairing over the Mac's own Bluetooth (mble), shared by the command line
(macos/macpair.py) and the Muse Gadget app: the same identity, setup protocol and
provisioning as winpair and the Android app."""

from __future__ import annotations

import logging
import os
import shutil
import threading
import time
from pathlib import Path
from typing import Callable

from musegadget import config, identity, provision
from musegadget.ble_setup import SetupController
from musegadget.pairing import POLICY_BUTTON, PairingSession
from musegadget.platforms.macos import mble

log = logging.getLogger(__name__)

FIRMWARE = "1.0.0"          # what ESP32 gadgets report (winpair's gadget profile)
SETUP_WINDOW_S = 600
ASIDE_DIR = ".pairing-before-repair"
# what transfer.forget removes: the files that make this folder one paired device
PAIRING_FILES = (config.PAIRING_FILE, config.PAIRING_SIDECAR, config.IDENTITY_FILE,
                 config.MUSE_FILE, config.INBOX_FILE)


def set_aside(state: Path) -> None:
    """Pairing again as a new device: the current pairing moves aside (not deleted) until
    the new one succeeds; ``settle_aside`` drops it then or puts it back."""
    state = Path(state)
    aside = state / ASIDE_DIR
    with config.owner_lock(state):
        shutil.rmtree(aside, ignore_errors=True)
        aside.mkdir(parents=True)
        for name in PAIRING_FILES:
            try:
                os.replace(state / name, aside / name)
            except FileNotFoundError:
                pass


def settle_aside(state: Path) -> str:
    """After a re-pairing (or at the start of the next one, after a crash): a new
    pairing.json means it succeeded and the old pairing goes; without one the old
    pairing comes back whole. "" when nothing was aside, else "dropped" / "restored"."""
    state = Path(state)
    aside = state / ASIDE_DIR
    if not aside.is_dir():
        return ""
    with config.owner_lock(state):
        if config.load_json(config.PAIRING_FILE, state):
            shutil.rmtree(aside, ignore_errors=True)
            return "dropped"
        for name in PAIRING_FILES:
            try:
                os.replace(aside / name, state / name)
            except FileNotFoundError:
                try:
                    (state / name).unlink()       # e.g. the new run's identity: not the old device's
                except FileNotFoundError:
                    pass
        shutil.rmtree(aside, ignore_errors=True)
        return "restored"


# The setup protocol's own steps (RX action / TX status / confirm_required, from
# musegadget.ble_setup and .pairing) go to the pairing output and to <state>/winpair.log,
# as winpair.py does on Windows and Linux: without them a stalled pairing says nothing.
SETUP_LOGGERS = ("musegadget.ble_setup", "musegadget.pairing", "musegadget.provision",
                 "musegadget.platforms.macos.mble")
PAIR_LOG = "winpair.log"


class _LineHandler(logging.Handler):
    def __init__(self, line: Callable[[str], None], path: Path | None) -> None:
        super().__init__(logging.INFO)
        self.line, self.path = line, path

    def emit(self, record: logging.LogRecord) -> None:
        try:
            text = record.getMessage()
            if record.exc_info:
                text += f" ({record.exc_info[1]})"
            self.line(text)
            if self.path is not None:
                with open(self.path, "a", encoding="utf-8") as f:
                    f.write(time.strftime("[%H:%M:%S] ") + record.name.rsplit(".", 1)[-1] + ": " + text + "\n")
        except Exception:
            pass


class PairingRun:
    """Start it, let the phone tap the gadget, call ``confirm()`` when asked; ``done``
    is set on success, ``failed`` holds why it stopped otherwise."""

    def __init__(self, state: Path, sdk_token: str, on_confirm_required: Callable[[], None] = lambda: None,
                 log_line: Callable[[str], None] = log.info, peripheral_factory=None,
                 replace: bool = False) -> None:
        self.state = Path(state)
        self.replace = replace          # pair again as a new device; the old pairing goes only on success
        self.aside = False
        self.sdk_token = sdk_token
        self.on_confirm_required = on_confirm_required
        self.log = log_line
        self.done = threading.Event()
        self.cancelled = threading.Event()
        self.failed = ""
        self.phase = "starting"
        self.peripheral_factory = peripheral_factory or mble.Peripheral
        self.controller = None
        self.peripheral = None
        self.ident = None

    def identity(self) -> identity.Identity:
        """A paired account keeps its identity (its tokens name that node id); otherwise every
        pairing gets a fresh random one, like winpair --random-identity on Windows and Linux:
        nothing was issued for an unpaired identity, and a new name also sidesteps the phone's
        cache of an earlier attempt."""
        self.state.mkdir(parents=True, exist_ok=True)
        if config.load_json(config.PAIRING_FILE, self.state) and config.load_json(config.IDENTITY_FILE, self.state):
            return identity.load_or_create(self.state)
        return provision.random_identity(self.state)

    def _attach_log(self) -> None:
        if getattr(self, "_handler", None) is not None:
            return
        root = self.state.parent.parent if self.state.parent.name == config.ACCOUNTS_DIR else self.state
        self._handler = _LineHandler(self.log, root / PAIR_LOG)
        for name in SETUP_LOGGERS:
            lg = logging.getLogger(name)
            lg.addHandler(self._handler)
            if lg.getEffectiveLevel() > logging.INFO:
                lg.setLevel(logging.INFO)

    def _detach_log(self) -> None:
        handler, self._handler = getattr(self, "_handler", None), None
        if handler is not None:
            for name in SETUP_LOGGERS:
                logging.getLogger(name).removeHandler(handler)

    def start(self, pump=None) -> str:
        """Open Bluetooth, serve and advertise; the advertised name. A start that fails
        stops what it opened (no advertising left behind) and puts an old pairing back."""
        self._attach_log()
        try:
            return self._start(pump)
        except BaseException:
            self.stop()
            raise

    def _start(self, pump) -> str:
        settle_aside(self.state)            # a re-pairing that never finished (the app quit)
        if self.replace and config.load_json(config.PAIRING_FILE, self.state):
            set_aside(self.state)
            self.aside = True
        ident = self.ident = self.identity()
        name = ident.advertised_name
        session = PairingSession(node_id=ident.setup_node_id, device_id=ident.device_id, mac=ident.mac,
                                 firmware_version=FIRMWARE, sdk_token=self.sdk_token, policy=POLICY_BUTTON)
        holder: dict = {}
        peripheral = self.peripheral = self.peripheral_factory(
            name, ident.setup_node_id, FIRMWARE,
            on_setup_write=lambda data: holder["c"].on_write(data),
            on_disconnect=lambda: holder["c"].on_disconnect(),
            log_line=self.log)

        def confirm_required() -> None:
            self.phase = "confirm"
            self.on_confirm_required()

        def provisioned(creds, commit) -> None:
            self.phase = "provisioning"
            try:
                provision.verify_and_save(creds, commit, ident.setup_node_id, self.sdk_token, self.state)
            except Exception as exc:
                self.failed = str(getattr(exc, "status", exc))
                raise

        def completed() -> None:
            self.phase = "paired"
            self.done.set()

        controller = self.controller = SetupController(
            pairing=session, identity=ident, version=FIRMWARE, transport=peripheral,
            network=provision.Network(), provision=provisioned, on_complete=completed,
            gadget=True, on_confirm_required=confirm_required)
        holder["c"] = controller
        peripheral.open(pump=pump)
        peripheral.serve(pump=pump)
        controller.start()
        peripheral.advertise(True)
        self.phase = "waiting"
        # The phone lists the short advertised name (mble.short_name), not the identity's.
        shown = getattr(peripheral, "adv_name", name)
        self.log(f"identity {ident.mac} node_id={ident.setup_node_id}; advertising as {shown}")
        return shown

    def confirm(self) -> bool:
        """The owner's confirmation (an ESP32 gadget's button press); only while this run
        is still waiting for it (a confirmation dialog may outlive a failed or timed-out run)."""
        if self.cancelled.is_set() or self.done.is_set() or self.failed:
            return False
        if self.controller is None or self.phase != "confirm":
            return False
        if threading.current_thread() is not threading.main_thread():
            return bool(self.controller.confirm_press())
        # From the main thread (the 确认配对 button): the press answers the phone with an
        # encrypted notification, and CoreBluetooth's "ready to update" for it arrives on the
        # main queue. Sending from here blocked that queue, the notification never went out
        # and the phone kept waiting at 按下设备按钮 (seen 2026-12-31). So send it off-thread.
        controller = self.controller

        def press() -> None:
            try:
                if not controller.confirm_press():
                    self.log("确认没有生效：配对程序已不在等待确认")
            except Exception as exc:
                self.log(f"确认没发出去：{exc}")
        self.phase = "confirming"
        threading.Thread(target=press, daemon=True, name="mpair-confirm").start()
        return True

    def wait(self, timeout: float = SETUP_WINDOW_S, pump=None, tick: float = mble.ROTATE_S) -> bool:
        """Rotate the advertisement until paired or the window closes (pump: run loop)."""
        end = time.monotonic() + timeout
        sleep = pump or time.sleep
        while not self.done.is_set() and not self.cancelled.is_set() and time.monotonic() < end:
            if self._bluetooth_failed():
                return False
            sleep(tick)
            try:
                self.peripheral.rotate()
            except Exception as exc:
                self.log(f"rotate failed: {exc}")
        if self.cancelled.is_set():
            return False            # a cancel is never a success
        if not self.done.is_set() and self._bluetooth_failed():
            return False
        if self.done.is_set():
            sleep(1.5)              # let the phone read auth_ok
        return self.done.is_set()

    def _bluetooth_failed(self) -> bool:
        """The peripheral lost Bluetooth (turned off mid-run): stop with its reason."""
        failure = getattr(self.peripheral, "failure", "") or ""
        if not failure or not isinstance(failure, str):
            return False
        if not self.failed:
            self.failed = failure
            self.phase = "failed"
            self.log(f"pairing stopped: {failure}")
        return True

    def cancel(self) -> None:
        self.phase = "cancelled"
        self.failed = self.failed or "cancelled"
        self.cancelled.set()

    def stop(self) -> None:
        self._detach_log()
        if self.controller is not None:
            try:
                self.controller.stop()
            except Exception:
                pass
        if self.peripheral is not None:
            try:
                self.peripheral.stop()
            except Exception as exc:
                self.log(f"stop failed: {exc}")
        if self.aside:
            self.aside = False
            outcome = settle_aside(self.state)
            if outcome == "restored":
                self.log("the earlier pairing is kept (the new one did not complete)")
