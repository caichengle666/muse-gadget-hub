"""What the Android app calls in Python: pairing and the daemon.

The app (Kotlin) owns Bluetooth and the screen; Python owns the Muse
protocols. Pairing: ``pair_start`` makes the identity and the setup
controller and returns the name to advertise; the app's GATT server
feeds ``pair_write`` / ``pair_mg_control`` / ``pair_disconnect`` and
sends what Python asks through the bridge (``ble_notify``,
``ble_disconnect``). The daemon: ``run`` blocks on the app's service
thread until ``stop``; every paired account connects at once, as on a PC.

Everything here takes and returns plain str/int/bool/list/dict values,
so Chaquopy passes them across unchanged.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import logging.handlers
import os
import threading
from pathlib import Path

from musegadget import (__version__, capabilities, config, control, droid, identity, network,
                        provision, transfer)
from musegadget.ble_setup import SetupController
from musegadget.pairing import POLICY_BUTTON, PairingSession

log = logging.getLogger(__name__)

LOG_FILE = "muse-gadget.log"
FIRMWARE = "1.0.0"          # what ESP32 gadgets report (winpair's gadget profile)
BLE_MTU_DEFAULT = 23

_lock = threading.Lock()
_pair: dict = {}            # the one pairing in progress
_run: dict = {}             # the daemon: loop and services


class _LogcatHandler(logging.Handler):
    """Python's log in logcat under the app's own tag (MuseGadget)."""

    TAG = "MuseGadget"

    def __init__(self, log_class) -> None:
        super().__init__()
        self._log = log_class

    @classmethod
    def make(cls):
        try:
            from java import jclass     # Chaquopy; absent off the phone
            return cls(jclass("android.util.Log"))
        except Exception:
            return None

    def emit(self, record: logging.LogRecord) -> None:
        try:
            text = f"{record.name}: {record.getMessage()}"
            if record.exc_info:
                text += "\n" + logging.Formatter().formatException(record.exc_info)
            level = record.levelno
            write = (self._log.e if level >= logging.ERROR else self._log.w if level >= logging.WARNING
                     else self._log.i)
            write(self.TAG, text[:3500])
        except Exception:
            pass


def setup(state_dir: str, proxy: str = "") -> dict:
    """Once at app start: state dir, log file, proxy pool."""
    os.environ[config.STATE_DIR_ENV] = state_dir
    state = Path(state_dir)
    state.mkdir(parents=True, exist_ok=True)
    handlers: list[logging.Handler] = [logging.StreamHandler()]
    logcat = _LogcatHandler.make()
    if logcat is not None:
        handlers.append(logcat)     # `adb logcat -s MuseGadget` shows the daemon's log too
    try:
        handlers.append(logging.handlers.RotatingFileHandler(
            state / LOG_FILE, maxBytes=1 << 20, backupCount=2, encoding="utf-8"))
    except OSError:
        pass
    logging.basicConfig(level=logging.INFO, format="[%(asctime)s] %(name)s: %(message)s",
                        datefmt="%H:%M:%S", handlers=handlers, force=True)
    from musegadget.service import log_uncaught
    log_uncaught()      # thread crashes go to the log file, not only logcat
    try:
        network.apply_proxy(proxy, state)
    except network.ProxyError as exc:
        return {"error": str(exc)}
    return {"version": __version__, "state_dir": state_dir, "log": str(state / LOG_FILE)}


def clear_log() -> dict:
    """Empty the log file and drop its rotated copies (the handler keeps appending to the same file)."""
    state = config.state_dir()
    freed = 0
    for name in (LOG_FILE, LOG_FILE + ".1", LOG_FILE + ".2"):
        path = state / name
        try:
            freed += path.stat().st_size
            if name == LOG_FILE:
                with open(path, "w", encoding="utf-8"):
                    pass
            else:
                path.unlink()
        except FileNotFoundError:
            continue
        except OSError as exc:
            return {"error": str(exc)}
    log.info("log cleared by the owner")
    return {"cleared": True, "freed_bytes": freed}


def _account_dir(account: str) -> Path:
    return config.account_dir(account or config.MAIN_ACCOUNT, config.state_dir())


def accounts() -> list:
    """Every account folder: name, paired, node id, whether it has an SDK token."""
    root = config.state_dir()
    names = [config.MAIN_ACCOUNT]
    folder = root / config.ACCOUNTS_DIR
    if folder.is_dir():
        names += sorted(p.name for p in folder.iterdir() if p.is_dir())
    view = {a["name"]: a for a in config.account_view(names, root)}
    out = []
    for name in names:
        directory = config.account_dir(name, root)
        pairing = config.load_json(config.PAIRING_FILE, directory)
        try:
            token = bool(config.sdk_token(directory, use_env=False))
        except ValueError:
            token = False
        out.append({"name": name, "label": view[name]["label"], "note": view[name]["note"], "paired": bool(pairing) and config.pairing_problem(pairing) is None,
                    "node_id": (pairing or {}).get("node_id", ""), "sdk_token": token})
    # A folder is not an account (main's folder is the whole state dir): list only accounts that
    # can run, i.e. hold a pairing or an SDK token (an empty list shows "no account yet").
    out = [a for a in out if a["paired"] or a["sdk_token"] or config.load_json(
        config.PAIRING_FILE, config.account_dir(a["name"], root))]
    return out


def save_token(account: str, token: str) -> dict:
    """Save the Muse SDK token (mgst_...) for an account."""
    from token_wizard import save_token as save, valid_token
    token = (token or "").strip()
    if not valid_token(token):
        return {"error": "not a 48-character mgst_ SDK token"}
    try:
        save(_account_dir(account), token)
    except (OSError, ValueError) as exc:
        return {"error": str(exc)}
    return {"saved": True}


def import_file(account: str, text: str, force: bool = False) -> dict:
    """Take one file copied from another device: an SDK token or a pairing.json.
    A pairing moves with its owner, so it stops working where it came from.
    ``force``: take a pairing even when this device holds newer tokens for it
    (the owner chose to overwrite them with the older file)."""
    result = transfer.import_text(_account_dir(account), text, force=bool(force))
    # Never the contents: which account, what kind, or why it was refused.
    log.info("import into %s: %s", account or config.MAIN_ACCOUNT,
             result.get("imported") or ("error: " + str(result.get("error"))))
    return result


def export_file(account: str, kind: str) -> dict:
    """Export one credential file for the current account; never log its contents."""
    return transfer.export_text(_account_dir(account), kind)


def set_note(account: str, text: str) -> dict:
    """Set the owner's note on an account (empty removes it)."""
    from musegadget import transfer
    return transfer.note(account or config.MAIN_ACCOUNT, text, config.state_dir())


def set_primary(account: str) -> dict:
    """Make a paired account the primary one (primary.txt); a running daemon follows the file."""
    root = config.state_dir()
    name = account or config.MAIN_ACCOUNT
    listed = {a["name"]: a for a in accounts()}
    if name not in listed:
        return {"error": f"no account {name}"}
    if not listed[name]["paired"]:
        return {"error": "not paired"}
    try:
        (root / config.PRIMARY_FILE).write_text(name + "\n", encoding="utf-8")
    except OSError as exc:
        return {"error": str(exc)}
    log.info("primary account set to %s", name)
    return {"primary": name}


def delete_account(account: str) -> dict:
    """Remove an account from this device (main: pairing and token; others: the whole folder).
    A running daemon drops it within seconds; the next account takes over as primary."""
    name = account or config.MAIN_ACCOUNT
    result = transfer.delete(name, config.state_dir())
    if "error" not in result:
        from musegadget import linkstatus
        linkstatus.forget(name)
        log.info("account %s deleted", name)
    return result


def forget(account: str) -> dict:
    """Remove an account's pairing (it pairs again as a new device); when it was
    the primary, the next account takes over."""
    root = config.state_dir()
    name = account or config.MAIN_ACCOUNT
    order = [n for n, _ in config.accounts(root)]
    was_primary = config.effective_primary(order, root) == name
    result = transfer.forget(_account_dir(account))
    if "error" not in result:
        from musegadget import linkstatus
        linkstatus.forget(name)         # its old connection line must not stay on the screen
        heir = transfer.hand_over_primary(name, order, was_primary, root)
        if heir:
            result["primary"] = heir
    return result


# ---------------------------------------------------------------------------
# Pairing
# ---------------------------------------------------------------------------

class _Transport:
    """ble_setup's transport, over the app's GATT server."""

    def __init__(self) -> None:
        self.mtu_value = BLE_MTU_DEFAULT

    def send_packets(self, packets: list[bytes]) -> None:
        droid.call("ble_notify", packets=[base64.b64encode(p).decode("ascii") for p in packets])

    def mtu(self) -> int:
        return self.mtu_value

    def disconnect(self, delay: float) -> None:
        droid.call("ble_disconnect", delay_ms=int(delay * 1000))


def pair_start(account: str = "", force: bool = False) -> dict:
    """Get a pairing ready: {name, node_id, serial, firmware} for the app to advertise."""
    with _lock:
        if _pair:
            _pair["controller"].stop()
            _pair.clear()
        try:
            directory = _account_dir(account)
        except ValueError as exc:
            return {"error": str(exc)}
        directory.mkdir(parents=True, exist_ok=True)
        if config.load_json(config.PAIRING_FILE, directory) and not force:
            return {"error": "already paired"}
        try:
            sdk_token = config.sdk_token(directory, use_env=False)
        except ValueError as exc:
            return {"error": f"SDK token: {exc}"}
        if not sdk_token:
            return {"error": "no SDK token: save the mgst_ token first"}
        if force:
            forget(account)
        ident = (identity.load_or_create(directory)
                 if config.load_json(config.IDENTITY_FILE, directory)
                 else provision.random_identity(directory))
        transport = _Transport()
        state = {"phase": "waiting", "message": ""}
        session = PairingSession(node_id=ident.setup_node_id, device_id=ident.device_id,
                                 mac=ident.mac, firmware_version=FIRMWARE,
                                 sdk_token=sdk_token, policy=POLICY_BUTTON)

        def done() -> None:
            state["phase"] = "paired"

        def confirm() -> None:
            state["phase"] = "confirm"

        controller = SetupController(
            pairing=session, identity=ident, version=FIRMWARE, transport=transport,
            network=provision.Network(),
            provision=lambda creds, commit: _provision(creds, commit, ident, sdk_token,
                                                       directory, state),
            on_complete=done, gadget=True, on_confirm_required=confirm)
        controller.start()
        _pair.update(controller=controller, transport=transport, state=state,
                     account=account or config.MAIN_ACCOUNT)
        log.info("pairing ready: %s (%s)", ident.advertised_name, ident.setup_node_id)
        return {"name": ident.advertised_name, "node_id": ident.setup_node_id,
                "serial": ident.suffix.upper(), "firmware": FIRMWARE}


def _provision(creds, commit, ident, sdk_token, directory, state) -> None:
    state["phase"] = "provisioning"
    try:
        provision.verify_and_save(creds, commit, ident.setup_node_id, sdk_token, directory)
    except Exception as exc:
        state.update(phase="failed", message=str(getattr(exc, "status", exc)))
        raise


def _current():
    with _lock:
        return _pair.get("controller"), _pair.get("transport")


def pair_write(data: bytes) -> None:
    controller, _ = _current()
    if controller is not None:
        controller.on_write(bytes(data))


def pair_mtu(mtu: int) -> None:
    _, transport = _current()
    if transport is not None:
        transport.mtu_value = int(mtu)


def pair_disconnect() -> None:
    controller, _ = _current()
    if controller is not None:
        controller.on_disconnect()


def pair_confirm() -> bool:
    """The owner tapped Confirm in the app (the gadget's physical press)."""
    controller, _ = _current()
    return bool(controller and controller.confirm_press())


def pair_mg_control(data: bytes) -> list:
    """Answers to a musegadgets control write (base64 notifications), as winpair does."""
    data = bytes(data)
    if data[:1] != bytes([10]):         # mg_command_request_status
        return []
    answers = [bytes([8, 0]),                                  # change_data_type: unknown
               bytes([16, 1, 2, 9, 10, 63, 65, 30]),           # supported_features
               bytes([16, 0xFE, 30, 8, 9, 11, 18, 19, 20])]    # device_action sub-features
    return [base64.b64encode(a).decode("ascii") for a in answers]


def pair_status() -> dict:
    with _lock:
        if not _pair:
            return {"phase": "idle"}
        return dict(_pair["state"], account=_pair["account"])


def pair_stop() -> None:
    with _lock:
        if _pair:
            _pair["controller"].stop()
            _pair.clear()


# ---------------------------------------------------------------------------
# The daemon
# ---------------------------------------------------------------------------

def run(display_name: str) -> dict:
    """Connect every paired account until ``stop``; blocks (the app's service thread)."""
    from musegadget import commands, guard, kept, triggers
    from musegadget.executor import Executor
    from musegadget.service import Service

    state = config.state_dir()
    paired = [(name, d) for name, d in config.accounts(state)
              if config.pairing_problem(config.load_json(config.PAIRING_FILE, d)) is None]
    if not paired:
        return {"error": "not paired"}
    accounts_on = [name for name, _ in paired]
    primary = config.primary_account(state)
    primary = primary if primary in accounts_on else accounts_on[0]
    executor = Executor(drop_ins=commands.load(commands.commands_dir(state)),
                        guard=guard.load(state), windows=False, android=True)
    names = config.device_names(state)
    names.setdefault("display_name", display_name)
    notes = config.account_notes(state)
    services = []
    for name, directory in paired:
        control.register(name, primary=name == primary, note=notes.get(name, ""),
                         muse_name=config.muse_name(directory))
        try:
            token = config.sdk_token(directory, use_env=False)
        except ValueError:
            token = None
        services.append(Service(identity=identity.load_or_create(directory), executor=executor,
                                sdk_token=token, **names,
                                guide_capabilities=capabilities.read, account=name,
                                directory=directory))
    log.info("musegadget (android) %s: %s", __version__, ", ".join(accounts_on))
    loop = asyncio.new_event_loop()
    with _lock:
        _run.update(loop=loop, services=services)
    kept.restore()              # trigger.start keep=true ones from last time
    try:
        loop.run_until_complete(_run_all(services, state, accounts_on))
    finally:
        triggers.stop_all()
        with _lock:
            _run.clear()
        loop.close()
    return {"stopped": True}


async def _run_all(services: list, state: Path | None = None, names: list | None = None) -> None:
    # gather() must be created inside the loop: the service thread has no current loop.
    # Each account apart: one that crashes is logged and started again.
    from musegadget.service import log_loop_exceptions, supervise
    log_loop_exceptions()
    # Notes, primary.txt and deleted accounts apply while running, as on a PC.
    watcher = (asyncio.ensure_future(control.watch_accounts(state, names))
               if state is not None and names else None)
    try:
        await asyncio.gather(*(supervise(s) for s in services))
    finally:
        if watcher is not None:
            watcher.cancel()
            await asyncio.gather(watcher, return_exceptions=True)


def stop() -> None:
    with _lock:
        loop, services = _run.get("loop"), list(_run.get("services") or ())
    if loop is not None:
        for service in services:
            loop.call_soon_threadsafe(service.stop)


def network_up() -> None:
    """The phone's network came back: every account retries at once."""
    with _lock:
        loop, services = _run.get("loop"), list(_run.get("services") or ())
    if loop is not None:
        for service in services:
            loop.call_soon_threadsafe(service.poke)


def running() -> bool:
    with _lock:
        return bool(_run)


def device() -> dict:
    """The names Muse shows for this phone: the owner's, and the defaults."""
    from musegadget.link_client import DEFAULT_MODEL_ID, DEFAULT_MODEL_NAME
    return {"saved": config.device_names(), "model_id": DEFAULT_MODEL_ID, "model_name": DEFAULT_MODEL_NAME}


def save_device(display_name: str = "", model_id: str = "", model_name: str = "") -> dict:
    """Save the owner's names (empty = default); they apply the next time it goes online."""
    try:
        names = config.check_device({"display_name": display_name, "model_id": model_id,
                                     "model_name": model_name})
        config.save_json(config.DEVICE_FILE, names)
    except (OSError, ValueError) as exc:
        return {"error": str(exc)}
    return {"saved": names}


def status() -> dict:
    """For the app's screen: running, accounts and who holds the controls."""
    from musegadget import linkstatus
    connected = control.connected()
    on = running()
    # Only the accounts this run connects: a removed or forgotten one (unregistered while
    # running) or a run that ended leaves no connection line behind.
    link = {name: e for name, e in linkstatus.snapshot().items() if on and name in connected}
    return {"running": on, "accounts": accounts(), "control": control.status(),
            "online": [name for name, up in connected.items() if up],
            "link": link}


APK_ASSET = "muse-gadget-android.apk"            # arm64-v8a + x86_64
APK_ASSET_32 = "muse-gadget-android-armv7.apk"  # armeabi-v7a (Python 3.11)


def apk_asset(pointer_bytes: int | None = None) -> str:
    """The release APK this app updates from: the 32-bit one when it runs as a 32-bit process."""
    import struct
    return APK_ASSET_32 if (pointer_bytes or struct.calcsize("P")) == 4 else APK_ASSET


def apk_update(folder: str, download: bool = False, get=None) -> dict:
    """The newest release's APK: whether it is newer, and with ``download`` its
    verified copy in ``folder`` for the app to install."""
    from musegadget import updater
    try:
        get = get or updater._get
        asset = apk_asset()
        release = updater.fetch_release(get=get, assets=(asset,))
        newer = (not updater.is_prerelease(release["tag"])     # never auto-offer a pre-release
                 and updater.version_tuple(release["tag"]) > updater.version_tuple(__version__))
        out = {"current": __version__, "latest": updater.plain_version(release["tag"]), "newer": newer,
               "notes": release["notes"]}
        if download and newer:
            out["path"] = str(updater.download(release, Path(folder) / asset, get))
    except updater.UpdateError as exc:
        return {"error": str(exc)}
    return out
