#!/usr/bin/env python3
"""Pair this Mac as a musegadget with the Mac's own Bluetooth (CoreBluetooth).

No USB adapter, no sudo: the Mac advertises MG-XXXX (short, like the iPhone app's MG-ios) and serves the
gadget's GATT services; tap it in the Muse app (Add Device), then press Enter
here when asked to confirm. identity.json + pairing.json land in the state dir
(~/Library/Application Support/MuseGadget by default).

    python3 macos/macpair.py                 # main account
    python3 macos/macpair.py --account work  # one more Muse account
    python3 macos/macpair.py --usb           # a USB Bluetooth dongle instead (winpair.py, sudo)
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from token_wizard import ensure_sdk_token       # noqa: E402
from musegadget import config, network, server_hosts  # noqa: E402


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--account", default="", help="pair one more Muse account under this name")
    ap.add_argument("--state-dir", default="", help="state directory (default ~/Library/Application Support/MuseGadget)")
    ap.add_argument("--proxy", default="", help="proxy for the Muse API (as winpair.py)")
    ap.add_argument("--timeout", type=int, default=600, help="seconds to keep the setup window open")
    ap.add_argument("--force", action="store_true", help="pair even if already paired")
    ap.add_argument("--token-file", default="", help="file containing the Muse SDK token (mgst_...)")
    ap.add_argument("--no-token-prompt", action="store_true")
    ap.add_argument("--usb", action="store_true", help="use a USB Bluetooth dongle (winpair.py; needs sudo)")
    args, rest = ap.parse_known_args(argv)
    if args.usb:
        import runpy
        sys.argv = [str(ROOT / "winpair.py"), *(a for a in (argv if argv is not None else sys.argv[1:])
                                                if a != "--usb")]
        runpy.run_path(str(ROOT / "winpair.py"), run_name="__main__")
        return 0
    if rest:
        ap.error(f"unknown arguments: {' '.join(rest)}")
    if args.state_dir:
        os.environ[config.STATE_DIR_ENV] = args.state_dir
    logging.basicConfig(level=logging.INFO, format="[%(asctime)s] %(name)s: %(message)s",
                        datefmt="%H:%M:%S", stream=sys.stdout)
    try:
        proxy = network.apply_proxy(args.proxy, ROOT)
        server_hosts.apply_relay(None, ROOT)
    except (network.ProxyError, server_hosts.RelayError) as exc:
        log(str(exc))
        return 2
    log(f"proxy: {network.shown(proxy) or '(none, direct)'}; online check: {network.is_online()}")
    state = config.state_dir()
    if args.account:
        try:
            state = config.account_dir(args.account, state)
        except ValueError as exc:
            log(f"--account: {exc}")
            return 2
    state.mkdir(parents=True, exist_ok=True)
    if config.load_json(config.PAIRING_FILE, state) and not args.force:
        print("Already paired (pairing.json exists). Use --force to pair again.")
        return 0
    try:
        sdk_token = ensure_sdk_token(state, args.token_file, prompt=not args.no_token_prompt,
                                     use_env=args.account in ("", config.MAIN_ACCOUNT))
    except ValueError as exc:
        print(f"SDK token problem: {exc}")
        return 2
    if not sdk_token:
        print("No SDK token: get one in the Muse app (Settings > Devices > Developer mode) "
              "or https://gadgets.muse.ai, then run again.")
        return 2

    from musegadget.platforms.macos import mble, mpair
    # --force: pair again as a new device; the old pairing is set aside and goes only when
    # the new one succeeds (put back otherwise)
    run = mpair.PairingRun(state, sdk_token, log_line=log, replace=args.force, on_confirm_required=lambda: print(
        "\n*** Pairing confirm required: press Enter here to confirm.", flush=True))
    try:
        name = run.start(pump=mble.pump_run_loop)
    except (mble.BleError, Exception) as exc:
        print(f"Bluetooth: {exc}")
        return 1

    def enter_presses() -> None:
        while not run.done.is_set():
            try:
                input()
            except EOFError:
                return
            if run.confirm():
                print("*** confirmed", flush=True)

    threading.Thread(target=enter_presses, daemon=True).start()
    print(f"\nOpen the Muse app > Add Device and tap {name}. Setup window: {args.timeout}s. "
          "Ctrl+C to stop.\n", flush=True)
    try:
        ok = run.wait(args.timeout, pump=mble.pump_run_loop)
    except KeyboardInterrupt:
        ok = False
    finally:
        run.stop()
    if ok:
        print(f"\nPAIRED. node_id={run.ident.setup_node_id}\nState saved in {state}. "
              "Next: start the daemon (Muse Gadget app, or ./macos/muse-gadget-mac.sh 8 / 10).")
        return 0
    print(f"\nSetup window closed without pairing{': ' + run.failed if run.failed else ''}. "
          "Check: Bluetooth on and allowed, the phone tapping this Mac, the SDK token, the network.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
