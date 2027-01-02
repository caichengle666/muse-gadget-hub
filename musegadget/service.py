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
import concurrent.futures
import contextlib
import enum
import logging
import socket
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from musegadget import (__version__, config, control, crashreport, device_guide, link_client, linkstatus,
                        muse_api, network, notify, server_hosts, tls, updater)
from musegadget.executor import Executor
from musegadget.identity import Identity
from musegadget.link_client import (
    DEFAULT_MODEL_ID, DEFAULT_MODEL_NAME, MAX_CONCURRENT_INVOKES,
    DeviceDescription, LinkSession, Outcome, check_model,
)

log = logging.getLogger(__name__)
# Ids of actions started (link_client.InvokeCache), kept across restarts.
ACTION_LEDGER_FILE = "action-ledger.json"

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
# How long a stop waits for a token rotation under way to save its pair (under
# every supervisor's stop timeout, so the process ends before a hard kill).
ROTATION_STOP_WAIT_S = 8.0
# Saving rotated tokens: tried this many times, these seconds apart (~30 s in all).
# Meanwhile the rotated tokens are kept in memory and in the sidecar file.
SAVE_RETRY_DELAYS_S = (1.0, 2.0, 4.0, 8.0, 15.0)
# A refresh refused with 401 unpairs only when it keeps being refused: this many
# refusals spread over at least this long (a single 401 can be a server hiccup or
# a token whose rotation was not saved). The Muse removing the device
# (Outcome.UNPAIRED) unpairs at once.
REVOKE_401_COUNT = 3
REVOKE_401_SPAN_S = 600.0
# A service that crashed is started again after this, doubling up to the max;
# the other accounts keep running meanwhile.
RESTART_MIN_S = 5.0
RESTART_MAX_S = 300.0
RESTART_HEALTHY_S = 600.0   # running this long before a crash starts the backoff over


def select_vm(vms: list[dict], preferred_vm_id: object = None) -> dict | None:
    """The VM to connect to: the one setup named, else the default, else the first."""
    if isinstance(preferred_vm_id, str) and preferred_vm_id:
        for vm in vms:
            if muse_api.vm_session_id(vm) == preferred_vm_id:
                return vm
    return next((v for v in vms if v.get("is_default")), vms[0] if vms else None)


class Rotation(enum.Enum):
    """How a device token rotation (rotate_tokens()) ended."""
    SAVED = "saved"             # the rotated pair is saved
    UNSAVED = "unsaved"         # rotated, but pairing.json could not be written (sidecar tried)
    REFUSED = "refused"         # 401, and no earlier rotation of this token was cut short
    REFUSED_AFTER_CUT = "refused_after_cut"   # 401 after a rotation of this token was cut short
    NOT_USED = "not_used"       # the API never used the token: it can go again
    UNANSWERED = "unanswered"   # the API may have rotated with no answer kept: goes again only later
    REPLACED = "replaced"       # the pairing was removed or replaced meanwhile: nothing saved


def rotate_tokens(pairing: dict, node_id: str, api: str, sdk_token: str | None,
                  directory: Path | None = None,
                  current: Callable[[], dict | None] | None = None):
    """Rotate ``pairing``'s device tokens, blocking: journal the rotation, send
    the one refresh request, and save the rotated pair the moment it arrives,
    from this thread, so a stopping or cancelled service can't lose it.

    Returns ``(Rotation, rotated or None, HTTP status, why it failed)``. Never
    raises for the network or the disk. ``current``: the pairing in force (the
    service's view, which includes rotated tokens not yet saved)."""
    current = current or (lambda: config.load_pairing(directory))
    cut_before = False
    if directory is not None and not Path(directory).is_dir():
        # The account was deleted: owner_lock would create its folder again (an
        # empty account that pickers then list as unfinished).
        return Rotation.REPLACED, None, None, None
    with config.owner_lock(directory):
        if current() != pairing:
            return Rotation.REPLACED, None, None, None
        try:
            cut_before = config.begin_rotation(pairing, directory)
        except OSError as exc:
            # No journal (a scanner holds the folder): rotate anyway, as the
            # access token would otherwise run out; only the trace is missing.
            log.warning("token rotation journal not saved (%s)", type(exc).__name__)
    (tokens, status), error = muse_api.with_error(
        muse_api.refresh_device_token, pairing["refresh_token"], node_id, api, sdk_token)
    if tokens:
        rotated = {
            **pairing,
            "access_token": tokens["access_token"],
            "refresh_token": tokens["refresh_token"],
            "access_token_saved_at": int(time.time()),
            "pairing_id": config.pairing_owner(pairing),
        }
        try:
            with config.owner_lock(directory):
                if current() != pairing:
                    return Rotation.REPLACED, None, status, None
                try:
                    config.save_json(config.PAIRING_FILE, rotated, directory)
                except OSError:
                    with contextlib.suppress(OSError):
                        config.save_json(config.PAIRING_SIDECAR, rotated, directory)
                    config.end_rotation(directory)
                    return Rotation.UNSAVED, rotated, status, None
                config.delete_json(config.PAIRING_SIDECAR, directory)
                config.end_rotation(directory)
        except OSError:
            # The lock could not be had (held ~10 s elsewhere): the refresh token is
            # spent, so keep the new pair in the sidecar and in memory, never drop it.
            log.warning("owner lock busy: rotated tokens kept in the sidecar")
            with contextlib.suppress(OSError):
                config.save_json(config.PAIRING_SIDECAR, rotated, directory)
            return Rotation.UNSAVED, rotated, status, None
        return Rotation.SAVED, rotated, status, None
    if status == 401:
        with config.owner_lock(directory):
            if current() == pairing:
                if cut_before:
                    # Keep the trace (later refusals are still "after a cut"),
                    # but nothing is held back any more: the token was refused.
                    with contextlib.suppress(OSError):
                        record = config.rotation_journal(pairing, directory) or {}
                        config.save_json(config.ROTATION_FILE,
                                         {**record, "refused_at": int(time.time())}, directory)
                else:
                    config.end_rotation(directory)
        return ((Rotation.REFUSED_AFTER_CUT if cut_before else Rotation.REFUSED),
                None, status, error)
    if muse_api.may_have_rotated(status):
        return Rotation.UNANSWERED, None, status, error
    if not cut_before:
        with config.owner_lock(directory):
            if current() == pairing:
                config.end_rotation(directory)   # provably unused: no trace needed
    return Rotation.NOT_USED, None, status, error


def _rotation_thread(*args) -> concurrent.futures.Future:
    """rotate_tokens() on a daemon thread of its own: cancelling what awaits it
    never cancels the rotation, and a stop past ROTATION_STOP_WAIT_S ends the
    process without waiting for it."""
    future: concurrent.futures.Future = concurrent.futures.Future()
    future.set_running_or_notify_cancel()

    def run() -> None:
        try:
            future.set_result(rotate_tokens(*args))
        except BaseException as exc:
            future.set_exception(exc)

    threading.Thread(target=run, name="musegadget-token-rotation", daemon=True).start()
    return future


async def _finish_rotation(result: asyncio.Future) -> bool:
    """Give a rotation under way at most ROTATION_STOP_WAIT_S to save its pair."""
    if not result.done():
        log.info("stopping: waiting up to %.0f s for the token rotation under way",
                 ROTATION_STOP_WAIT_S)
        await asyncio.wait({result}, timeout=ROTATION_STOP_WAIT_S)
    if not result.done():
        log.warning("stopped with the token rotation still under way; "
                    "the saved pair is the one before it")
        return False
    return True


def reconnect_delay(outcome: "Outcome", healthy: bool, backoff: "Backoff") -> float:
    """How long to wait before the next connection: HEALTHY_RECONNECT_S (about a
    second) after a link that had been working (up HEALTHY_SESSION_S or longer)
    simply dropped, else the growing backoff."""
    if healthy and outcome is Outcome.CLOSED:
        return HEALTHY_RECONNECT_S
    return backoff.next_delay()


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
    # Commands run on this account's own threads (as many as it may run at once),
    # so hung commands never take the default pool that reconnecting needs
    # (asyncio.to_thread: API calls, proxy timing, DNS).
    _command_pool: concurrent.futures.ThreadPoolExecutor | None = field(
        default=None, init=False, repr=False)
    # Recent link.invoke ids and results: a repeat after a lost result (often on
    # the next session) gets the earlier result instead of running again.
    _invoke_cache: link_client.InvokeCache = field(
        default_factory=link_client.InvokeCache, init=False, repr=False)
    _rotated: dict | None = field(default=None, init=False, repr=False)   # not saved yet
    _persist_task: asyncio.Task | None = field(default=None, init=False, repr=False)
    _refresh_401s: list = field(default_factory=list, init=False, repr=False)
    _refresh_error: str | None = field(default=None, init=False, repr=False)
    _last_proxy: str | None = field(default=None, init=False, repr=False)
    # link.register timeouts in a row; each one doubles the next session's
    # limit (45 -> 90 -> 180 s) for a VM slow to wake. Reset once registered.
    _register_timeouts: int = field(default=0, init=False, repr=False)
    _last_register_timed_out: bool = field(default=False, init=False, repr=False)

    def __post_init__(self) -> None:
        check_model(self.model_id, self.model_name, self.guide)
        try:        # action ids survive a restart (replay_refused), per account folder
            ledger = (self.directory or config.state_dir()) / ACTION_LEDGER_FILE
        except Exception:
            ledger = None
        self._invoke_cache = link_client.InvokeCache(ledger=ledger)

    def command_pool(self) -> concurrent.futures.ThreadPoolExecutor:
        if self._command_pool is None:
            self._command_pool = concurrent.futures.ThreadPoolExecutor(
                max_workers=MAX_CONCURRENT_INVOKES,
                thread_name_prefix=f"command-{self.account}")
        return self._command_pool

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
        acct = self.account
        parked = False
        while not self._stop.is_set():
            pairing = self._pairing()
            if not pairing and control.deleted(acct):
                # Deleted on this device while the daemon runs: wait quietly until it is
                # paired again, with no connection line, attempt count or log line every
                # 30 s (the status, device.health and the Android screen kept showing a
                # 未配对 line for it, and the log a not-paired line, for as long as the
                # daemon ran).
                linkstatus.forget(acct)
                if not parked:
                    parked = True
                    log.info("account %s was deleted; its connection loop waits until it is paired again", acct)
                await self._sleep(UNPAIRED_POLL_S)
                continue
            parked = False
            linkstatus.attempt(acct)
            if not pairing:
                linkstatus.step(acct, "not_paired")
                log.info("not paired; run winpair.py to set up")
                await self._sleep(UNPAIRED_POLL_S)
                continue
            problem = config.pairing_problem(pairing)
            if problem is not None:
                linkstatus.failed(acct, "not_paired", str(problem))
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

            if self._rotated is not None and (self._persist_task is None
                                              or self._persist_task.done()):
                self._persist_task = asyncio.ensure_future(self._persist_rotated())
            api = muse_api.api_root(pairing.get("api_url_v2", ""))
            network.set_target(*server_hosts.connect_target(
                server_hosts.noise_host(pairing.get("noise_host"))))
            await asyncio.to_thread(network.rerank_if_stale)
            api_proxy = network.current()
            linkstatus.step(acct, "api", f"{server_hosts.api_connect_root(api)} "
                                         f"via {link_client._via(api_proxy)}")
            (vms, status), fetch_error = await asyncio.to_thread(
                muse_api.with_error, muse_api.fetch_vms_with_status, pairing["access_token"], api)
            if not self._still(config.pairing_owner(pairing)):
                continue
            if status != 200 or not vms:
                linkstatus.failed(acct, "api", fetch_error or (
                    "no answer" if status is None else f"HTTP {status}, {len(vms)} Muse VM(s)"))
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
                    and await self._failover("Muse API did not answer", used=api_proxy)):
                quick_switches += 1
                continue                # another proxy answered: try it right away
            vm = select_vm(vms, pairing.get("preferred_vm_id"))
            if vm is None:
                log.warning("no VM available; retrying")
                await self._sleep(backoff.next_delay())
                continue

            linkstatus.step(acct, "vm", f"{vm.get('vm_name') or vm.get('vm_id')} ({len(vms)} found)")
            outcome, lasted = await self._session(vm, pairing)
            if (self._owner_gone
                    or not self._still(config.pairing_owner(pairing))) \
                    and not self._stop.is_set():
                continue
            if outcome is Outcome.STOPPED:
                return
            if outcome is Outcome.UNPAIRED:
                self._rotated = None
                config.forget_owner(self.directory, pairing=pairing)
                log.warning("pairing removed; run winpair.py to set up again")
                continue
            healthy = lasted >= HEALTHY_SESSION_S
            if healthy:
                backoff.reset()
                quick_switches = 0
            if outcome in (Outcome.AUTH_REJECTED, Outcome.FORBIDDEN):
                backoff.floor = AUTH_BACKOFF_MIN_S
            elif outcome is Outcome.CLOSED and self._last_register_timed_out:
                # The VM answered the connection but not link.register (waking
                # from sleep): the proxy worked, so keep it while it answers.
                await self._failover("", keep_if_alive=True, used=self._last_proxy)
            elif outcome is Outcome.CLOSED:
                # A link that never came up moves to the next proxy; one that had
                # been working keeps its proxy if the proxy still answers.
                switched = await self._failover(
                    "" if healthy else "Muse link failed or timed out", keep_if_alive=healthy,
                    used=self._last_proxy)
                if switched and quick_switches < len(network.pool()):
                    quick_switches += 1
                    healthy = True      # reconnect through the new proxy at once
            delay = reconnect_delay(outcome, healthy, backoff)
            linkstatus.step(acct, "wait", f"{delay:.0f}s")
            log.info("reconnecting in %.0fs", delay)
            await self._sleep(delay)

    @staticmethod
    async def _failover(reason: str, keep_if_alive: bool = False,
                        used: str | None = None) -> bool:
        """Let the proxy pool move on after a failure through ``used`` (the proxy
        the failed connection went through; None: the current one). True when
        another proxy than ``used`` is current now: retry through it at once.
        When another account already moved the pool on, the proxy now in use is
        left alone and only ``used`` sits out."""
        before = network.current() if used is None else used
        if keep_if_alive:
            after = await asyncio.to_thread(network.check, before)
        else:
            after = await asyncio.to_thread(network.failover, reason, before)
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
            command_pool=self.command_pool(),
            register_timeout=self.register_timeout(),
            invoke_cache=self._invoke_cache,
        )
        self._last_register_timed_out = False
        log.info("connecting to %s as %s",
                 vm.get("vm_name") or vm.get("vm_id"), self.identity.node_id)
        started = time.monotonic()
        self._owner = owner
        self._current = session
        session.on_muse_name = self._muse_named
        session.on_step = lambda name, detail="": linkstatus.step(self.account, name, detail)
        notify.attach(asyncio.get_running_loop(), session, self.account)
        stop = asyncio.Event()
        watcher = asyncio.ensure_future(self._watch_owner(session, stop))
        reporter = asyncio.ensure_future(self._after_register(session))
        try:
            outcome = await session.run(stop)
        except Exception as exc:
            log.warning("session failed: %s: %s", type(exc).__name__, exc)
            # Recorded once, below, with this reason (not "session ended: closed").
            if session.end_reason is None:
                session.end_reason = (f"{type(exc).__name__}: {exc}" if str(exc)
                                      else type(exc).__name__)
            outcome = Outcome.CLOSED
        finally:
            notify.detach(session)
            control.set_connected(self.account, False)
            self._current = None
            watcher.cancel()
            reporter.cancel()
            await asyncio.gather(watcher, reporter, return_exceptions=True)
        self._last_proxy = session.proxy_used
        self._last_register_timed_out = bool(getattr(session, "register_timed_out", False))
        if session.registered_at is not None:
            self._register_timeouts = 0
        elif self._last_register_timed_out:
            self._register_timeouts += 1
            log.info("next link.register may take up to %.0fs", self.register_timeout())
        lasted = time.monotonic() - (session.registered_at or time.monotonic())
        log.info("session ended: %s after %.0fs",
                 outcome.value, time.monotonic() - started)
        if outcome is Outcome.STOPPED:
            linkstatus.step(self.account, "stopped")
        else:
            linkstatus.failed(self.account, session.step or "connect",
                              session.end_reason or f"session ended: {outcome.value}")
        return outcome, lasted

    def register_timeout(self) -> float:
        """How long the next link.register may go unanswered: REGISTER_TIMEOUT_S,
        doubled for each timeout in a row, at most four times it (45/90/180 s)."""
        return link_client.REGISTER_TIMEOUT_S * (2 ** min(self._register_timeouts, 2))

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
        await self._report_crash(session)
        try:
            await asyncio.to_thread(updater.on_registered)
        except Exception:
            log.exception("reporting the update failed")

    @staticmethod
    async def _report_crash(session: LinkSession) -> None:
        """Send the pending crash report (crashreport) once; it stays saved until
        a send succeeds, so a session that ends first leaves it for the next."""
        try:
            message = crashreport.claim_pending()
        except Exception:
            return
        if message is None:
            return
        try:
            await session.send(message)
        except BaseException as exc:
            crashreport.release()
            if not isinstance(exc, Exception):
                raise
            log.info("could not report the previous crash: %s", type(exc).__name__)
            return
        crashreport.sent()
        log.info("reported the previous crash to the Muse")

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
        """Return current pairing, rotating tokens first if they are due.

        The rotation runs on a thread of its own that saves the rotated pair the
        moment it arrives (rotate_tokens), so a stop or a cancelled session can't
        lose it. A rotation that may have reached the API with no answer kept
        leaves its journal (config.ROTATION_FILE): that refresh token is not sent
        again for TOKEN_RETRY_S, even after a restart, because the server takes a
        token one rotation behind but never two.
        """
        if not force and pairing.get("access_token_saved_at", 0) \
                > time.time() - TOKEN_REFRESH_AGE_S:
            return pairing
        if not force and time.monotonic() - self._last_refresh_attempt < TOKEN_RETRY_S:
            return pairing
        journal = config.rotation_journal(pairing, self.directory)
        if journal is not None and "refused_at" not in journal:
            started = journal.get("started_at")
            if type(started) in (int, float) and 0 <= time.time() - started < TOKEN_RETRY_S:
                # Sent again now, a rotation the API took but whose answer was
                # lost would use up the one step behind the server allows.
                linkstatus.step(self.account, "token", "waiting after an unanswered renewal")
                return None if force else pairing
        self._last_refresh_attempt = time.monotonic()
        linkstatus.step(self.account, "token", "forced" if force else "due")
        result = await self._await_rotation(_rotation_thread(
            pairing, self.identity.node_id,
            muse_api.api_root(pairing.get("api_url_v2", "")), self.sdk_token,
            self.directory, self._pairing))
        if result is None:
            return None         # stopping: the rotation saves its own pair if it lands
        outcome, rotated, status, self._refresh_error = result
        if outcome in (Rotation.SAVED, Rotation.UNSAVED):
            self._refresh_401s.clear()
            if outcome is Rotation.UNSAVED:
                # The old refresh token is spent: from here on only the rotated
                # one works, so it is never dropped because a save failed.
                log.warning("could not save the rotated device token; "
                            "keeping it and trying again")
                self._rotated = rotated
                if self._persist_task is None or self._persist_task.done():
                    self._persist_task = asyncio.ensure_future(self._persist_rotated())
            elif self._rotated is not None and \
                    config.pairing_owner(self._rotated) == config.pairing_owner(rotated):
                self._rotated = None
            log.info("device token rotated")
            return rotated
        if outcome is Rotation.REPLACED:
            latest = self._pairing()
            if latest is not None and config.pairing_owner(latest) == config.pairing_owner(pairing):
                return latest           # newer tokens were saved meanwhile: use them
            log.warning("pairing changed while its token rotated; not saving the rotated one")
            return None
        linkstatus.failed(self.account, "token", self._refresh_error
                          or ("no answer" if status in (None, muse_api.NO_ANSWER)
                              else f"HTTP {status}"))
        if outcome is Rotation.UNANSWERED:
            log.warning("token renewal had no answer the device could keep; "
                        "its token goes again in %d min", TOKEN_RETRY_S // 60)
            return None if force else pairing
        if outcome in (Rotation.REFUSED, Rotation.REFUSED_AFTER_CUT):
            latest = self._pairing()
            if latest is not None and latest != pairing \
                    and config.pairing_owner(latest) == config.pairing_owner(pairing):
                return latest           # newer tokens were saved meanwhile: use them
            now = time.monotonic()
            self._refresh_401s.append(now)
            del self._refresh_401s[:-REVOKE_401_COUNT]
            if (len(self._refresh_401s) >= REVOKE_401_COUNT
                    and now - self._refresh_401s[0] >= REVOKE_401_SPAN_S):
                self._refresh_401s.clear()
                self._rotated = None
                config.forget_owner(self.directory, pairing=pairing)
                log.error("pairing revoked%s; run winpair.py to set up again",
                          " after a token renewal was cut short twice"
                          if outcome is Rotation.REFUSED_AFTER_CUT else "")
                return None
            log.warning("device token refresh refused (401, %d of %d before unpairing); "
                        "trying again later", len(self._refresh_401s), REVOKE_401_COUNT)
            return None
        return None if force else pairing     # NOT_USED: the current token still works

    async def _await_rotation(self, rotation: concurrent.futures.Future):
        """The rotation's result; once the service stops (or this is cancelled)
        it waits at most ROTATION_STOP_WAIT_S more, then gives up on it (None).
        The rotation saves its own pair either way."""
        result = asyncio.wrap_future(rotation)
        stopping = asyncio.ensure_future(self._stop.wait())
        try:
            await asyncio.wait({result, stopping}, return_when=asyncio.FIRST_COMPLETED)
        except asyncio.CancelledError:
            await _finish_rotation(result)
            raise
        finally:
            stopping.cancel()
        if not result.done() and not await _finish_rotation(result):
            return None
        return result.result()

    def _save_rotated(self, rotated: dict) -> None:
        """Save rotated tokens (under the owner lock): pairing.json, else the
        sidecar; OSError when pairing.json could not be written."""
        try:
            config.save_json(config.PAIRING_FILE, rotated, self.directory)
        except OSError:
            with contextlib.suppress(OSError):
                config.save_json(config.PAIRING_SIDECAR, rotated, self.directory)
            raise
        if self._rotated is rotated:
            self._rotated = None
        config.delete_json(config.PAIRING_SIDECAR, self.directory)

    async def _persist_rotated(self) -> None:
        """Retry saving the rotated tokens kept in memory, with backoff."""
        for delay in SAVE_RETRY_DELAYS_S:
            await self._sleep_stop_only(delay)
            rotated = self._rotated
            if rotated is None:
                return
            try:
                with config.owner_lock(self.directory):
                    saved = config.load_json(config.PAIRING_FILE, self.directory)
                    if config.pairing_owner(saved) != config.pairing_owner(rotated):
                        self._rotated = None    # unpaired or paired again meanwhile
                        return
                    if saved == rotated or self._rotated is not rotated:
                        return
                    self._save_rotated(rotated)
                log.info("rotated device token saved")
                return
            except OSError as exc:
                log.warning("saving the rotated device token failed again: %s", exc)
        log.error("could not save the rotated device token; using it from memory "
                  "and trying again at the next reconnect")

    async def _sleep_stop_only(self, seconds: float) -> None:
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(self._stop.wait(), seconds)

    def _pairing(self) -> dict | None:
        """The pairing in force: the saved one, or the rotated tokens of it this
        service holds (or wrote to the sidecar) when they could not be saved."""
        saved = config.load_pairing(self.directory)
        rotated = self._rotated
        if (rotated is not None and saved is not None
                and config.pairing_owner(saved) == config.pairing_owner(rotated)
                and saved.get("access_token_saved_at", 0)
                < rotated.get("access_token_saved_at", 0)):
            return rotated
        return saved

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


async def supervise(service: Service) -> None:
    """Run ``service`` until it stops; when it crashes, log it and start it again
    after a backoff (5 s doubling to 5 min) without touching the other accounts."""
    stop = getattr(service, "_stop", None)
    account = getattr(service, "account", "?")
    delay = RESTART_MIN_S
    while stop is None or not stop.is_set():
        started = time.monotonic()
        try:
            await service.run()
            return
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if time.monotonic() - started >= RESTART_HEALTHY_S:
                delay = RESTART_MIN_S
            with contextlib.suppress(Exception):
                crashreport.record_fault(exc)     # told to Muse on the next registration
            log.exception("account %s: the connection loop failed; starting it again in %.0fs",
                          account, delay)
        with contextlib.suppress(Exception):
            control.set_connected(account, False)
        if stop is None:
            await asyncio.sleep(delay)
        else:
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(stop.wait(), delay)
        delay = min(delay * 2, RESTART_MAX_S)


_crash_log = logging.getLogger("musegadget.crash")


def log_uncaught() -> None:
    """Uncaught exceptions in the main thread and in other threads go to the log
    (under pythonw there is no stderr to print them on)."""
    def main_hook(kind, value, tb):
        if issubclass(kind, KeyboardInterrupt):
            sys.__excepthook__(kind, value, tb)
            return
        _crash_log.critical("uncaught exception", exc_info=(kind, value, tb))

    def thread_hook(args):
        if args.exc_type is SystemExit:
            return
        name = args.thread.name if args.thread is not None else "?"
        _crash_log.error("uncaught exception in thread %s", name,
                         exc_info=(args.exc_type, args.exc_value, args.exc_traceback))

    sys.excepthook = main_hook
    threading.excepthook = thread_hook


def log_loop_exceptions(loop: asyncio.AbstractEventLoop | None = None) -> None:
    """Exceptions the event loop catches (a task nobody awaited) go to the log."""
    loop = loop or asyncio.get_running_loop()

    def handler(loop, context):
        exc = context.get("exception")
        message = context.get("message") or "event loop error"
        if exc is not None:
            _crash_log.error("%s", message, exc_info=(type(exc), exc, exc.__traceback__))
        else:
            _crash_log.error("%s", message)

    loop.set_exception_handler(handler)

