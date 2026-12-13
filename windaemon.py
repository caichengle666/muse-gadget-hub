"""Windows musegadget daemon: keep this PC connected to its Muse.

Run after winpair.py pairing succeeded. Loads identity/pairing/sdk_token
from %LOCALAPPDATA%\\MuseGadgetWin (override: MUSEGADGET_STATE_DIR),
connects to the paired Muse VM over Noise/WSS, registers as the paired
node id (e.g. gadget-xxxxxx) and serves system.run (PowerShell),
file.read/write/list and device.health. Reconnects with backoff and
rotates the device token before it expires. Ctrl+C stops.

    python .\\windaemon.py --proxy http://PROXY_HOST:PORT
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import socket
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from musegadget import __version__, config, identity  # noqa: E402
from musegadget.executor import Executor  # noqa: E402
from musegadget.service import Service  # noqa: E402
from token_wizard import ensure_sdk_token  # noqa: E402

log = logging.getLogger("windaemon")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--proxy", default="",
                    help="HTTP proxy for Muse API + Noise WSS, e.g. "
                         "http://PROXY_HOST:PORT (default: $https_proxy)")
    ap.add_argument("--name", default="",
                    help="display name registered with Muse "
                         "(default: computer name)")
    ap.add_argument("--token-file", default="",
                    help="file containing the Muse SDK token (mgst_...)")
    ap.add_argument("--no-token-prompt", action="store_true",
                    help="do not prompt for an SDK token on first run")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="[%(asctime)s] %(name)s: %(message)s", datefmt="%H:%M:%S")
    if args.proxy:
        os.environ["https_proxy"] = args.proxy
        os.environ["http_proxy"] = args.proxy
    proxy = os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY") or ""

    state = config.state_dir()
    pairing = config.load_json(config.PAIRING_FILE)
    if not pairing:
        print(f"not paired: no pairing.json in {state}\n"
              "run winpair.py first to pair this PC", file=sys.stderr)
        return 2
    problem = config.pairing_problem(pairing)
    if problem is not None:
        print(f"{problem} Run winpair.py --force to pair again.",
              file=sys.stderr)
        return 2
    try:
        sdk_token = ensure_sdk_token(state, args.token_file, prompt=not args.no_token_prompt)
    except ValueError as exc:
        log.warning("running without an SDK token: %s", exc)
        sdk_token = None

    ident = identity.load_or_create()
    log.info("musegadget-windows %s: node_id=%s state=%s proxy=%s",
             __version__, ident.node_id, state, proxy or "(none, direct)")
    log.info("commands run as %s via PowerShell; Ctrl+C to stop",
             os.environ.get("USERNAME", "current user"))
    service = Service(
        identity=ident,
        executor=Executor(),
        sdk_token=sdk_token,
        display_name=args.name or socket.gethostname(),
    )
    try:
        asyncio.run(service.run())
    except KeyboardInterrupt:
        log.info("stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
