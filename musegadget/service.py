# Copyright (c) Meta Platforms, Inc. and affiliates.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Keep a paired Windows device connected to its Muse.

Windows port of the Linux SDK's service.py reconnect loop: fetch the leased
VMs with the device token, connect to the selected VM over Noise/WSS, serve
commands until the session ends, back off exponentially on failure, rotate
the device token before it expires. The local message socket, crash
reporting and chat-reply following are not ported. Windows port: one
Service per Muse account, each with its own state folder (``directory``),
all in one process and sharing one executor.
"""

from __future__ import annotations

import asyncio
import logging
import socket
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from musegadget import (__version__, config, control, device_guide, muse_api, network, notify,
                        server_hosts, tls, updater)
from musegadget.executor import Executor
from musegadget.identity import Identity
from musegadget.link_client import (
    DEFAULT_MODEL_ID, DEFAULT_MODEL_NAME, MAX_CONCURRENT_INVOKES,
    DeviceDescription, LinkSession, Outcome, check_model,
)

log = logging.getLogger(__name__)

BACKOFF_BASE_S = 2.0
BACKOFF_MAX_S = 60.0
AUTH_BACKOFF_MIN_S = 15.0
HEALTHY_SESSION_S = 30.0
HEALTHY_RECONNECT_S = 1.0
UNPAIRED_POLL_S = 30.0
OWNER_POLL_S = 1.0
# Device access tokens live about 4 hours; rotate at 3.
TOKEN_REFRESH_AGE_S = 3 * 3600
TOKEN_RETRY_S = 300


def select_vm(vms: list[dict], preferred_vm_id: object = None) -> dict | None:
    """The VM to connect to: the one setup named, else the default, else the first."""
    if isinstance(preferred_vm_id, str) and preferred_vm_id:
        for vm in vms:
            if muse_api.vm_session_id(vm) == preferred_vm_id:
                return vm
    return next((v for v in vms if v.get("is_default")), vms[0] if vms else None)


@dataclass
class Backoff:
    failures: int = 0
    floor: float = 0.0

    def next_delay(self) -> float:
        delay = min(BACKOFF_BASE_S * 2.0 ** min(self.failures, 16), BACKOFF_MAX_S)
        self.failures += 1
        return max(delay, self.floor)

    def reset(self) -> None:
        self.failures = 0
        self.floor = 0.0


@dataclass
class Service:
    identity: Identity
    executor: Executor
    sdk_token: str | None = None
    display_name: str = field(default_factory=socket.gethostname)
    model_id: str = DEFAULT_MODEL_ID
    model_name: str = DEFAULT_MODEL_NAME
    guide: str | None = field(default_factory=device_guide.default_guide)
    # Windows port: live state device.guide returns as capabilities (None: none).
    guide_capabilities: Callable[[], dict] | None = None
    # Windows port: the account this service connects, and its state folder.
    account: str = config.MAIN_ACCOUNT
    directory: Path | None = None
    _stop: asyncio.Event = field(default_factory=asyncio.Event)
    _poke: asyncio.Event = field(default_factory=asyncio.Event)   # cut a retry wait short
    _last_refresh_attempt: float = float("-inf")
    _sdk_token_change_warned: bool = False
    _current: LinkSession | None = None
    _owner: object = None
    _owner_gone: bool = False
    _invoke_slots: asyncio.Semaphore = field(
        default_factory=lambda: asyncio.Semaphore(MAX_CONCURRENT_INVOKES),
        init=False, repr=False)

    def __post_init__(self) -> None:
        check_model(self.model_id, self.model_name, self.guide)

    def stop(self) -> None:
        self._stop.set()

    def poke(self) -> None:
        """Retry now instead of after the current wait (the network came back)."""
        self._poke.set()

    async def run(self) -> None:
        self.describe()  # raises ValueError on an invalid description
        tls.client_context()
        backoff = Backoff()
        token_rejected = False
        quick_switches = 0      # proxy switches retried at once since the link last worked
        while not self._stop.is_set():
            pairing = self._pairing()
            if not pairing:
                log.info("not paired; run winpair.py to set up")
                await self._sleep(UNPAIRED_POLL_S)
                continue
            problem = config.pairing_problem(pairing)
            if problem is not None:
                log.warning("%s Run winpair.py --force to pair again.", problem)
                await self._sleep(UNPAIRED_POLL_S)
                continue
            self.identity = self.identity.for_pairing(pairing)
            self._warn_if_sdk_token_changed(pairing)
            refreshed = await self._maybe_refresh(pairing)
            if refreshed is None:
                if self._pairing() == pairing:
                    await self._sleep(TOKEN_RETRY_S)
                continue
            pairing = refreshed

            api = muse_api.api_root(pairing.get("api_url_v2", ""))
            network.set_target(server_hosts.noise_host(pairing.get("noise_host")))
            await asyncio.to_thread(network.rerank_if_stale)
            vms, status = await asyncio.to_thread(
                muse_api.fetch_vms_with_status, pairing["access_token"], api)
            if not self._still(config.pairing_owner(pairing)):
                continue
            if status == 401:
                log.warning("device token rejected by the API; refreshing")
                if await self._maybe_refresh(pairing, force=True) is None:
                    if self._pairing() == pairing:
                        await self._sleep(TOKEN_RETRY_S)
                elif token_rejected:
                    backoff.floor = AUTH_BACKOFF_MIN_S
                    await self._sleep(backoff.next_delay())
                token_rejected = True
                continue
            token_rejected = False
            if (status is None and quick_switches < len(network.pool())
                    and await self._failover("Muse API did not answer")):
                quick_switches += 1
                continue                # another proxy answered: try it right away
            vm = select_vm(vms, pairing.get("preferred_vm_id"))
            if vm is None:
                log.warning("no VM available; retrying")
                await self._sleep(backoff.next_delay())
                continue

            outcome, lasted = await self._session(vm, pairing)
            if (self._owner_gone
                    or not self._still(config.pairing_owner(pairing))) \
                    and not self._stop.is_set():
                continue
            if outcome is Outcome.STOPPED:
                return
            if outcome is Outcome.UNPAIRED:
                config.forget_owner(self.directory, pairing=pairing)
                log.warning("pairing removed; run winpair.py to set up again")
                continue
            healthy = lasted >= HEALTHY_SESSION_S
            if healthy:
                backoff.reset()
                quick_switches = 0
            if outcome in (Outcome.AUTH_REJECTED, Outcome.FORBIDDEN):
                backoff.floor = AUTH_BACKOFF_MIN_S
            elif outcome is Outcome.CLOSED:
                # A link that never came up moves to the next proxy; one that had
                # been working keeps its proxy if the proxy still answers.
                switched = await self._failover(
                    "" if healthy else "Muse link failed or timed out", keep_if_alive=healthy)
                if switched and quick_switches < len(network.pool()):
                    quick_switches += 1
                    healthy = True      # reconnect through the new proxy at once
            delay = (HEALTHY_RECONNECT_S
                     if healthy and outcome is Outcome.CLOSED
                     else backoff.next_delay())
            log.info("reconnecting in %.0fs", delay)
            await self._sleep(delay)

    @staticmethod
    async def _failover(reason: str, keep_if_alive: bool = False) -> bool:
        """Let the proxy pool move on after a failure; True when it switched."""
        before = network.current()
        if keep_if_alive:
            after = await asyncio.to_thread(network.check)
        else:
            after = await asyncio.to_thread(network.failover, reason)
        return after != before

    def describe(self) -> DeviceDescription:
        model = {"model_id": self.model_id, "model_name": self.model_name,
                 "guide": self.guide}
        return DeviceDescription(
            node_id=self.identity.node_id,
            display_name=self.display_name,
            version=__version__,
            commands=self.executor.specs(
                node_id=self.identity.node_id,
                display_name=self.display_name, version=__version__, **model),
            **model)

    def run_command(self, name: str, params: dict,
                    timeout_ms: int | None = None) -> dict:
        """Handle one command from Muse, in a worker thread."""
        with control.acting_as(self.account):
            return self.executor.run(name, params, timeout_ms)

    async def _session(self, vm: dict, pairing: dict) -> tuple[Outcome, float]:
        self._owner_gone = False
        if not muse_api.vm_session_id(vm):
            log.warning("the VM chosen has no id a session can name; trying again later")
            return Outcome.CLOSED, 0.0
        owner = config.pairing_owner(pairing)
        session = LinkSession(
            noise_host=server_hosts.noise_host(pairing.get("noise_host")),
            vm_id=muse_api.vm_session_id(vm),
            vm_auth_token=vm["vm_auth_token"],
            device=self.describe(),
            run_command=self.run_command,
            invoke_slots=self._invoke_slots,
            owner_guard=lambda: self._still(owner),
            guide_capabilities=self.guide_capabilities,
        )
        log.info("connecting to %s as %s",
                 vm.get("vm_name") or vm.get("vm_id"), self.identity.node_id)
        started = time.monotonic()
        self._owner = owner
        self._current = session
        session.on_muse_name = self._muse_named
        notify.attach(asyncio.get_running_loop(), session, self.account)
        stop = asyncio.Event()
        watcher = asyncio.ensure_future(self._watch_owner(session, stop))
        reporter = asyncio.ensure_future(self._after_register(session))
        try:
            outcome = await session.run(stop)
        except Exception as exc:
            log.warning("session failed: %s: %s", type(exc).__name__, exc)
            outcome = Outcome.CLOSED
        finally:
            notify.detach(session)
            control.set_connected(self.account, False)
            self._current = None
            watcher.cancel()
            reporter.cancel()
            await asyncio.gather(watcher, reporter, return_exceptions=True)
        lasted = time.monotonic() - (session.registered_at or time.monotonic())
        log.info("session ended: %s after %.0fs",
                 outcome.value, time.monotonic() - started)
        return outcome, lasted

    def _muse_named(self, name: str) -> None:
        """The VM said its Muse's name: show it as this account's name."""
        control.set_muse_name(self.account, name)
        try:
            config.save_muse_name(name, self.directory or config.account_dir(self.account))
        except (OSError, ValueError):
            log.debug("could not keep the Muse's name", exc_info=True)

    async def _after_register(self, session: LinkSession) -> None:
        """Once registered: confirm or report a program update."""
        await session.registered.wait()
        control.set_connected(self.account, True)
        try:
            await asyncio.to_thread(updater.on_registered)
        except Exception:
            log.exception("reporting the update failed")

    async def _watch_owner(self, session: LinkSession,
                           stop: asyncio.Event) -> None:
        while True:
            if self._stop.is_set():
                stop.set()
                return
            if not self._still(self._owner):
                self._owner_gone = True
                if self._current is session:
                    self._current = None
                log.warning("pairing removed or replaced; ending the session")
                stop.set()
                return
            try:
                await asyncio.wait_for(self._stop.wait(), OWNER_POLL_S)
            except asyncio.TimeoutError:
                pass

    def _warn_if_sdk_token_changed(self, pairing: dict) -> None:
        paired = pairing.get("sdk_token_hint")
        if self._sdk_token_change_warned or paired is None:
            return
        if paired != config.sdk_token_hint(self.sdk_token):
            self._sdk_token_change_warned = True
            log.warning("paired with another SDK token, not this one; "
                        "run winpair.py --force to use it")

    async def _maybe_refresh(self, pairing: dict,
                             force: bool = False) -> dict | None:
        """Return current pairing, rotating tokens first if they are due."""
        if not force and pairing.get("access_token_saved_at", 0) \
                > time.time() - TOKEN_REFRESH_AGE_S:
            return pairing
        if not force and time.monotonic() - self._last_refresh_attempt < TOKEN_RETRY_S:
            return pairing
        self._last_refresh_attempt = time.monotonic()
        tokens, status = await asyncio.to_thread(
            muse_api.refresh_device_token,
            pairing["refresh_token"], self.identity.node_id,
            muse_api.api_root(pairing.get("api_url_v2", "")),
            self.sdk_token)
        if tokens:
            rotated = {
                **pairing,
                "access_token": tokens["access_token"],
                "refresh_token": tokens["refresh_token"],
                "access_token_saved_at": int(time.time()),
                "pairing_id": config.pairing_owner(pairing),
            }
            with config.owner_lock(self.directory):
                if self._pairing() != pairing:
                    log.warning("pairing changed while its token rotated; "
                                "not saving the rotated one")
                    return None
                config.save_json(config.PAIRING_FILE, rotated, self.directory)
            log.info("device token rotated")
            return rotated
        if status == 401:
            config.forget_owner(self.directory, pairing=pairing)
            log.error("pairing revoked; run winpair.py to set up again")
            return None
        return None if force else pairing

    def _pairing(self) -> dict | None:
        return config.load_json(config.PAIRING_FILE, self.directory)

    def _still(self, owner: object) -> bool:
        return config.pairing_is(owner, self.directory)

    async def _sleep(self, seconds: float) -> None:
        self._poke.clear()
        waits = [asyncio.ensure_future(e.wait()) for e in (self._stop, self._poke)]
        try:
            await asyncio.wait(waits, timeout=seconds, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for w in waits:
                w.cancel()
