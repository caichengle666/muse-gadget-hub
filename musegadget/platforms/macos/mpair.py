"""One pairing over the Mac's own Bluetooth (mble), shared by the command line
(macos/macpair.py) and the Muse Gadget app: the same identity, setup protocol and
provisioning as winpair and the Android app."""

from __future__ import annotations

import logging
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


class PairingRun:
    """Start it, let the phone tap the gadget, call ``confirm()`` when asked; ``done``
    is set on success, ``failed`` holds why it stopped otherwise."""

    def __init__(self, state: Path, sdk_token: str, on_confirm_required: Callable[[], None] = lambda: None,
                 log_line: Callable[[str], None] = log.info, peripheral_factory=None) -> None:
        self.state = Path(state)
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
        self.state.mkdir(parents=True, exist_ok=True)
        if config.load_json(config.IDENTITY_FILE, self.state):
            return identity.load_or_create(self.state)
        return provision.random_identity(self.state)

    def start(self, pump=None) -> str:
        """Open Bluetooth, serve and advertise; the advertised name."""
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
        self.log(f"identity {ident.mac} node_id={ident.setup_node_id}; advertising as {name}")
        return name

    def confirm(self) -> bool:
        """The owner's confirmation (an ESP32 gadget's button press); only while this run
        is still waiting for it (a confirmation dialog may outlive a failed or timed-out run)."""
        if self.cancelled.is_set() or self.done.is_set() or self.failed:
            return False
        return bool(self.controller and self.controller.confirm_press())

    def wait(self, timeout: float = SETUP_WINDOW_S, pump=None, tick: float = mble.ROTATE_S) -> bool:
        """Rotate the advertisement until paired or the window closes (pump: run loop)."""
        end = time.monotonic() + timeout
        sleep = pump or time.sleep
        while not self.done.is_set() and not self.cancelled.is_set() and time.monotonic() < end:
            sleep(tick)
            try:
                self.peripheral.rotate()
            except Exception as exc:
                self.log(f"rotate failed: {exc}")
        if self.cancelled.is_set():
            return False            # a cancel is never a success
        if self.done.is_set():
            sleep(1.5)              # let the phone read auth_ok
        return self.done.is_set()

    def cancel(self) -> None:
        self.phase = "cancelled"
        self.failed = self.failed or "cancelled"
        self.cancelled.set()

    def stop(self) -> None:
        if self.controller is not None:
            try:
                self.controller.stop()
            except Exception:
                pass
        if self.peripheral is not None:
            self.peripheral.stop()
