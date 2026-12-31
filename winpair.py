#!/usr/bin/env python3
"""Pair this computer (Windows or Linux) as a musegadget over HCI-direct Bluetooth.

Opens the Bluetooth chip via WinUSB (Zadig) on Windows, or the kernel's HCI
user channel on Linux (sudo; BlueZ gets the adapter back afterwards), advertises
MuseGadget-<BD last 6> rotating the Link setup / musegadgets UUIDs,
serves a complete GATT database, and runs the official SDK pairing
state machine (vendored in ./musegadget) so the Muse phone app can
provision this PC. On success identity.json + pairing.json land in the
state dir (%LOCALAPPDATA%\\MuseGadgetWin or /var/lib/muse-gadget by
default). The daemon executor is a later step; this program only pairs.

Example (Intel built-in Bluetooth):
    python winpair.py --vid 8087 --pid 0032 --no-reset --proxy http://PROXY_HOST:PORT
    (a SOCKS5 proxy works too: --proxy socks5://[user:pass@]HOST:PORT)
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gatt import MG_CONTROL_UUID, build_database          # noqa: E402
from hci_transport import (HciTransport, TcpHciDevice, find_patch, open_device,  # noqa: E402
                           open_device_auto)
from token_wizard import ensure_sdk_token       # noqa: E402
from musegadget import __version__, config, identity, network, provision, server_hosts  # noqa: E402
from musegadget.ble_setup import SetupController  # noqa: E402
from musegadget.pairing import PairingSession             # noqa: E402

SETUP_WINDOW_S = 600
HERE = Path(__file__).resolve().parent
# winpair.log lives in the state dir (the GUI's 清除日志 clears it there). Older
# versions wrote it beside this script; that file is left alone (the GUI clears
# both). LOG_FILE is resolved on first use, after --state-dir is applied.
LEGACY_LOG_FILE = HERE / "winpair.log"
LOG_FILE: Path | None = None


def _log_path() -> Path:
    global LOG_FILE
    if LOG_FILE is None:
        try:
            state = config.state_dir()
            state.mkdir(parents=True, exist_ok=True)
            LOG_FILE = state / "winpair.log"
        except Exception:
            LOG_FILE = LEGACY_LOG_FILE
    return LOG_FILE


_log_file_ok = True


def log(msg: str) -> None:
    """Console + best-effort file log. Never raise: this runs in the ACL
    reader thread via gatt/transport callbacks, and a locked or read-only
    winpair.log (e.g. open in another process on Windows) must not kill
    pairing. File logging disables itself after the first failure."""
    global _log_file_ok
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    try:
        print(line, flush=True)
    except OSError:
        pass
    if not _log_file_ok:
        return
    try:
        with open(_log_path(), "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        _log_file_ok = False


def reconcile_identity(state: Path, bd_addr: str) -> identity.Identity:
    """Identity MAC := BD address, so node id / name / BD suffix all agree.

    An existing unpaired identity with a different MAC is rewritten (it was
    never provisioned); a paired one with a different MAC aborts, since its
    tokens were issued for that node id.
    """
    stored = config.load_json(config.IDENTITY_FILE, state) or {}
    mac = stored.get("mac")
    pairing = config.load_json(config.PAIRING_FILE, state)
    if isinstance(mac, str) and mac.lower() == bd_addr.lower():
        return identity.load_or_create(state)
    if pairing:
        raise SystemExit(
            f"state dir {state} already holds a pairing for identity {mac}, "
            f"but this Bluetooth chip is {bd_addr}. Pair with the original "
            "chip, or move the state dir aside to pair as a new device.")
    if mac:
        log(f"rewriting unpaired identity {mac} -> BD address {bd_addr}")
    config.save_json(config.IDENTITY_FILE, {"mac": bd_addr.lower()}, state)
    return identity.load_or_create(state)


def random_identity(state: Path) -> identity.Identity:
    """Fresh random identity, like official Linux musegadget (unrelated to
    the Bluetooth BD address); a paired state aborts."""
    try:
        ident = provision.random_identity(state)
    except provision.AlreadyPaired as exc:
        raise SystemExit(str(exc)) from None
    log(f"random identity {ident.mac} (official Linux style, unrelated to BD address)")
    return ident


verify_and_save = provision.verify_and_save


def parse_host_port(text: str) -> tuple[str, int] | None:
    """'host:port' or '[v6]:port' -> (host, port); None when malformed."""
    host, _, port = text.rpartition(":")
    host = host[1:-1] if host.startswith("[") and host.endswith("]") else host
    if not host or not port.isdigit() or not 0 < int(port) < 65536:
        return None
    return host, int(port)


# The account folder this run made (--account x with no folder yet): a run that ends without
# pairing (failure, timeout, Ctrl+C) removes it again, so 添加账号 can retry the same name.
_MADE_HERE: list = []


def main(argv: list[str] | None = None) -> int:
    _MADE_HERE.clear()
    code = 1
    try:
        code = _main(argv)
        return code
    finally:
        if code != 0 and _MADE_HERE:
            from musegadget import transfer
            if transfer.discard_unfinished_dir(_MADE_HERE[0]):
                print(f"account folder {_MADE_HERE[0].name} removed (pairing did not complete)", flush=True)


def _main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--vid", default="", help="USB vendor id hex; empty = auto-detect "
                    "(verified adapters first, then any USB Bluetooth controller)")
    ap.add_argument("--pid", default="", help="USB product id hex; empty = auto-detect")
    ap.add_argument("--hci", type=int, default=-1,
                    help="Linux: adapter index (hci0 = 0); default the first one not busy")
    ap.add_argument("--no-reset", action="store_true",
                    help="skip HCI Reset (on Windows the default follows the chip's maker: "
                         "Intel keeps driver-loaded firmware and is not reset; Linux resets "
                         "unless this is given)")
    ap.add_argument("--reset", action="store_true",
                    help="Windows: send HCI Reset whatever the chip's maker")
    ap.add_argument("--hcd", default="",
                    help="Broadcom/Cypress PatchRAM firmware (.hcd) to load before pairing "
                         "(default: a *VID-PID*.hcd in the firmware folder next to this "
                         "script or in the state dir)")
    ap.add_argument("--state-dir", default="",
                    help="state directory (default %%LOCALAPPDATA%%\\MuseGadgetWin, "
                         "/var/lib/muse-gadget on Linux, or $MUSEGADGET_STATE_DIR)")
    ap.add_argument("--proxy", default="",
                    help="proxy for Muse API: http://HOST:PORT, socks5://[user:pass@]HOST:PORT or direct, "
                         "several comma separated "
                         "(default: proxy.txt next to this script, then $https_proxy)")
    ap.add_argument("--timeout", type=int, default=SETUP_WINDOW_S,
                    help="seconds to keep the setup window open (default 600)")
    ap.add_argument("--force", action="store_true", help="pair even if already paired")
    ap.add_argument("--account", default="",
                    help="pair one more Muse account with this PC under this name "
                         "(letters, digits, - or _): its own folder accounts\\NAME in the "
                         "state dir and its own random identity; windaemon.py runs all accounts")
    ap.add_argument("--profile", choices=["linux", "gadget"], default="",
                    help="gadget (default): BLE-gadget path -- hyphen name, rotating "
                         "UUIDs, flags 02, full ESP32 GATT incl. SMP, MTU 256. "
                         "linux (experimental): HomeLink path -- name MuseGadgetXXXXXX "
                         "no hyphen, setup UUID only, flags 00, GATT GAP+GATT+setup, "
                         "MTU 256")
    ap.add_argument("--adv-mode", choices=["rotate", "setup", "mg"], default="",
                    help="advertisement override (default from --profile)")
    ap.add_argument("--adv-flags", default="",
                    help="manufacturer flags byte hex override (default from --profile)")
    ap.add_argument("--fw-version", default="",
                    help="firmware version override (default from --profile)")
    ap.add_argument("--gatt-profile", choices=["esp32", "legacy", "linux"], default="",
                    help="GATT layout override (default from --profile)")
    ap.add_argument("--random-addr", action="store_true",
                    help="advertise from a static random address derived from the BD "
                         "address (same name suffix); bypasses iOS GATT cache")
    ap.add_argument("--ext-adv", action="store_true",
                    help="use LE extended advertising commands (legacy PDU, "
                         "connectable+scannable) like BlueZ's advertising instance")
    ap.add_argument("--random-identity", action="store_true",
                    help="generate a fresh random locally administered identity "
                         "MAC like official Linux musegadget (name/node suffix "
                         "unrelated to the BD address); aborts if already paired")
    ap.add_argument("--bridge", default="",
                    help="HCI relay bridge host:port (hcibridge.py on a machine "
                         "with Bluetooth); pair a Bluetooth-less VPS through a "
                         "local radio. Identity/pairing land on this machine. "
                         "Defaults --profile gadget and --random-addr.")
    ap.add_argument("--bridge-token", default="",
                    help="shared secret for --bridge (required with it)")
    ap.add_argument("--token-file", default="",
                    help="file containing the Muse SDK token (mgst_...); "
                         "saved into the state dir")
    ap.add_argument("--no-token-prompt", action="store_true",
                    help="do not prompt for an SDK token on first run")
    args = ap.parse_args(argv)
    if args.bridge and not args.bridge_token:
        ap.error("--bridge requires --bridge-token")
    bridge = parse_host_port(args.bridge) if args.bridge else None
    if args.bridge and bridge is None:
        ap.error("--bridge must be host:port")
    if bool(args.vid) != bool(args.pid):
        ap.error("--vid and --pid go together (or leave both empty to auto-detect)")
    try:
        usb_id = (int(args.vid, 16), int(args.pid, 16)) if args.vid else None
        adv_flags = int(args.adv_flags, 16) if args.adv_flags else None
    except ValueError:
        ap.error("--vid, --pid and --adv-flags are hex numbers")
    if adv_flags is not None and not 0 <= adv_flags <= 0xFF:
        ap.error("--adv-flags is one byte (00-FF)")
    if not args.profile:
        args.profile = "gadget"  # proven pairing form; linux profile is experimental
    if args.bridge:
        args.random_addr = True   # BD suffix name, bypass iOS GATT cache
        args.no_reset = True       # radio chip keeps driver-loaded firmware

    if args.state_dir:
        # Every module (identity, config, the winpair.log path) reads the state dir from here.
        os.environ[config.STATE_DIR_ENV] = args.state_dir
    logging.basicConfig(level=logging.INFO, format="[%(asctime)s] %(name)s: %(message)s",
                        datefmt="%H:%M:%S", stream=sys.stdout)
    try:
        proxy = network.apply_proxy(args.proxy, HERE)
        server_hosts.apply_relay(None, HERE)    # relay.txt beside proxy.txt
    except (network.ProxyError, server_hosts.RelayError) as exc:
        log(str(exc))
        return 2
    log(f"proxy: {network.shown(proxy) or '(none, direct)'}; "
        f"relay: {server_hosts.relay() or '(none, official servers)'}; online check: {network.is_online()}")

    state = config.state_dir()
    if args.account:
        try:
            state = config.account_dir(args.account, state)
        except ValueError as exc:
            log(f"--account: {exc}")
            return 2
    if args.account and not state.exists():
        _MADE_HERE.append(state)
    state.mkdir(parents=True, exist_ok=True)
    log(f"state dir: {state}")

    if config.load_json(config.PAIRING_FILE, state) and not args.force:
        print("Already paired (pairing.json exists). Use --force to pair again.")
        return 0
    try:
        sdk_token = ensure_sdk_token(state, args.token_file, prompt=not args.no_token_prompt,
                                     use_env=args.account in ("", config.MAIN_ACCOUNT))
    except ValueError as exc:
        print(f"SDK token problem: {exc}")
        return 2
    log(f"SDK token: {config.sdk_token_fingerprint(sdk_token)}"
        + ("" if sdk_token else "  <-- none; pairing may be refused by the app/server"))

    if bridge:
        dev = TcpHciDevice(*bridge, args.bridge_token, log)
    elif os.name != "nt" and sys.platform != "darwin" and not usb_id:
        import hci_linux
        found = hci_linux.adapters()
        if args.hci < 0 and not found:
            log("no Bluetooth adapter: pair through another machine's radio with --bridge")
            return 2
        if args.hci >= 0:
            dev = hci_linux.LinuxHciDevice(args.hci, log)
        else:
            index, sock = hci_linux.open_free_adapter(found, log)
            dev = hci_linux.LinuxHciDevice(index, log, sock=sock)
        # HCI Reset by default (--no-reset opts out): it clears what BlueZ/the kernel
        # left in the controller (extended advertising mode, advertising sets, accept
        # list, address resolution). The kernel resets the chip on every power-up
        # too, after loading its firmware, so the reset keeps that firmware.
    else:
        if usb_id:
            dev = open_device(*usb_id, log)
            log(f"opened {args.vid}:{args.pid}")
            _vid, _pid = usb_id
        else:
            dev, _vid, _pid = open_device_auto(log)
        # Any chip works without a code change: whether to reset follows its maker
        # (HciTransport.start), and a firmware patch is picked up by file name.
        if args.no_reset:
            reset_choice = True
        elif args.reset:
            reset_choice = False
        else:
            reset_choice = None
        if args.hcd:
            patch = Path(args.hcd)
        else:
            patch = find_patch(_vid, _pid, [HERE / "firmware", config.state_dir() / "firmware"])
        if patch is not None:
            log(f"firmware patch for {_vid:04x}:{_pid:04x}: {patch}")
    transport = HciTransport(dev, log)
    if bridge or (os.name != "nt" and sys.platform != "darwin" and not usb_id):
        bd_addr = transport.start(no_reset=args.no_reset)
    else:
        bd_addr = transport.start(no_reset=reset_choice, patch=patch)

    linux = args.profile == "linux"
    adv_mode = args.adv_mode or ("setup" if linux else "rotate")
    if adv_flags is None:
        adv_flags = 0x00 if linux else 0x02
    gatt_profile = args.gatt_profile or ("linux" if linux else "esp32")
    max_mtu = 256  # ESP32 base sdkconfig CONFIG_BT_NIMBLE_ATT_PREFERRED_MTU
    # ESP32 gadgets report version.txt (1.0.0) in DIS firmware revision;
    # Linux musegadget reports the SDK __version__.
    fw_version = args.fw_version or (__version__ if linux else "1.0.0")
    random_addr = ""
    if args.random_addr:
        octets = [int(x, 16) for x in bd_addr.split(":")]
        octets[0] = 0xC0 | (octets[0] & 0x3F)   # static random, keep suffix bytes
        random_addr = ":".join(f"{b:02x}" for b in octets)
        log(f"random static address {random_addr.upper()} (BD {bd_addr.upper()})")
        bd_addr = random_addr
    log(f"profile={args.profile} adv-mode={adv_mode} adv-flags=0x{adv_flags:02X} "
        f"fw-version={fw_version} gatt-profile={gatt_profile} max-mtu={max_mtu}")
    if args.account and args.account != config.MAIN_ACCOUNT:
        # The chip's address is the main account's identity: another account needs its own.
        ident = (identity.load_or_create(state)
                 if config.load_json(config.IDENTITY_FILE, state) else random_identity(state))
    elif args.random_identity:
        ident = random_identity(state)
    else:
        ident = reconcile_identity(state, bd_addr)
    name = ident.ble_name if linux else ident.advertised_name
    log(f"identity mac={ident.mac} node_id={ident.setup_node_id} advertised name={name}")

    completed = threading.Event()
    controller_holder: dict[str, SetupController] = {}

    def on_mg_control(value: bytes) -> None:
        log(f"*** MG CONTROL write: {value.hex()}")
        if value[:1] == bytes([10]):       # mg_command_request_status
            # mg_proto.c send_features: change_data_type first, then the
            # command list (base commands always listed), then typed
            # sub-feature lists. We honor request_status/device_action
            # (battery/clock stubs below); mic/settings listed as in the
            # base set every gadget declares.
            att = transport.att
            handle = db.characteristic(MG_CONTROL_UUID).value_handle
            att.notify(handle, bytes([8, 0]))    # change_data_type: unknown
            # supported_features: start_mic, stop_mic, set_mic_gain,
            # request_status, get_settings, set_settings, device_action
            att.notify(handle, bytes([16, 1, 2, 9, 10, 63, 65, 30]))
            # sub_feature device_action: battery status req/report,
            # throughput_test, set/get/report unix time
            att.notify(handle, bytes([16, 0xFE, 30, 8, 9, 11, 18, 19, 20]))
            log("*** MG status answered (change_data_type + supported_features)")

    def on_mg_data(value: bytes) -> None:
        log(f"*** MG DATA write ({len(value)}B): {value[:32].hex()}")

    def on_nus_rx(value: bytes) -> None:
        log(f"*** NUS RX: {value!r}")

    db = build_database(
        device_name=name,
        serial=ident.suffix.upper(),
        firmware=fw_version,
        on_setup_rx=lambda packet: controller_holder["c"].on_write(packet),
        on_mg_control=on_mg_control,
        on_mg_data=on_mg_data,
        on_nus_rx=on_nus_rx,
        profile=gatt_profile,
        node_id=ident.setup_node_id,
    )
    transport.bind_gatt(db, max_mtu=max_mtu)
    log(f"GATT database: {len(db.services)} services, handles 0x0001-0x{db.max_handle:04X}")

    from musegadget.pairing import POLICY_APP, POLICY_BUTTON
    pairing = PairingSession(
        node_id=ident.setup_node_id,
        device_id=ident.device_id,
        mac=ident.mac,
        firmware_version=fw_version,
        sdk_token=sdk_token,
        # BLE gadget profile: confirm_press (protocols/README.md);
        # linux profile: confirm_app.
        policy=POLICY_APP if linux else POLICY_BUTTON,
    )
    controller = SetupController(
        pairing=pairing,
        identity=ident,
        version=fw_version,
        transport=transport,
        network=provision.Network(),
        provision=lambda creds, commit: verify_and_save(
            creds, commit, ident.setup_node_id, sdk_token, state),
        on_complete=completed.set,
        gadget=not linux,
        on_confirm_required=lambda: print(
            "\n*** Pairing confirm required: press Enter on this PC "
            "to confirm (physical press).", flush=True),
    )
    if not linux:
        def _enter_press() -> None:
            while not completed.is_set():
                try:
                    input()
                except EOFError:
                    return
                if controller.confirm_press():
                    print("*** press confirmed", flush=True)
        threading.Thread(target=_enter_press, name="enter-press",
                         daemon=True).start()
    controller_holder["c"] = controller
    transport.on_disconnect = controller.on_disconnect
    controller.start()

    deadline = time.monotonic() + args.timeout
    beat = 0
    try:
        transport.advertise(name, mode=adv_mode, flags=adv_flags,
                            random_addr=random_addr, ext_adv=args.ext_adv)
        print(f"\nOpen the Muse app > Add Device and tap {name}. "
              f"Setup window: {args.timeout}s. Ctrl+C to stop.\n", flush=True)
        while not completed.is_set() and time.monotonic() < deadline:
            time.sleep(2)
            beat += 1
            if getattr(transport, "dead", ""):
                print(f"\nBluetooth link lost: {transport.dead}. Setup stopped; "
                      "check the HCI bridge and run pairing again.", flush=True)
                return 1
            if transport.conn_handle is None:
                try:
                    transport.rotate_once(beat)
                except Exception as exc:
                    log(f"rotate failed: {exc}")
            if beat % 15 == 0:
                log(f"heartbeat: conn_handle={transport.conn_handle}")
        if completed.is_set():
            time.sleep(1.5)     # let the phone read auth_ok
            print(f"\nPAIRED. node_id={ident.setup_node_id}")
            print(f"State saved in {state} (identity.json, pairing.json).")
            if os.name == "nt":
                print("Next: Muse-Gadget.bat 10 (autostart) or 8 (or python windaemon.py"
                      + (f" --state-dir \"{state}\"" if args.state_dir else "")
                      + ") to go online. Bluetooth is not needed any more: to get "
                      "Windows Bluetooth back, uninstall the adapter in Device "
                      "Manager with 'delete the driver' ticked, then reboot.")
            elif sys.platform == "darwin":
                print("Next: ./macos/muse-gadget-mac.sh, item 10 (autostart) or 8, to go online. "
                      "The USB Bluetooth adapter is not needed any more: unplug it.")
            else:
                print("Next: ./muse-gadget.sh, item 10 (autostart) or 8, to go online. "
                      "Bluetooth is back with BlueZ and not needed any more.")
            return 0
        print(f"\nSetup window closed without pairing. Check {_log_path()}; "
              "common causes: app not tapping the device, proxy unreachable, "
              "or no SDK token in the state dir.")
        return 1
    except KeyboardInterrupt:
        print("\nstopped by user")
        return 130
    finally:
        controller.stop()
        transport.close()


if __name__ == "__main__":
    sys.exit(main())
