"""Windows musegadget daemon: keep this PC connected to its Muse.

Run after winpair.py pairing succeeded. Loads identity/pairing/sdk_token
from %LOCALAPPDATA%\\MuseGadgetWin (override: --state-dir or
MUSEGADGET_STATE_DIR), connects to the paired Muse VM over Noise/WSS,
registers as the paired node id (e.g. gadget-xxxxxx) and serves
system.run (PowerShell), file.*, ui.*, screen.*, input.*, trigger.*,
routine.*, device.health, device.update, and the owner's own commands from the commands folder
in the state dir (one JSON file each, read at start); guard.json there names a
program of the owner's that may refuse commands first. Reconnects with backoff and rotates the device token
before it expires. Logs go to the console and to windaemon.log in the
state dir. Ctrl+C stops.

    python .\\windaemon.py --proxy http://PROXY_HOST:PORT   (or socks5://[user:pass@]HOST:PORT)
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import logging.handlers
import os
import socket
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from musegadget import (__version__, capabilities, commands, config, guard,  # noqa: E402
                        identity, network, session, triggers, updater)
from musegadget.executor import Executor  # noqa: E402
from musegadget.screen import set_dpi_aware  # noqa: E402
from musegadget.service import Service  # noqa: E402
from token_wizard import ensure_sdk_token  # noqa: E402

log = logging.getLogger("windaemon")
LOG_FILE = "windaemon.log"


def setup_logging(state: Path, verbose: bool) -> None:
    """Console when there is one (not under pythonw) plus a rotating file."""
    handlers: list[logging.Handler] = []
    if sys.stderr is not None:
        handlers.append(logging.StreamHandler())
    try:
        state.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.handlers.RotatingFileHandler(
            state / LOG_FILE, maxBytes=1 << 20, backupCount=2, encoding="utf-8"))
    except OSError:
        pass
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="[%(asctime)s] %(name)s: %(message)s", datefmt="%H:%M:%S",
        handlers=handlers or [logging.NullHandler()], force=True)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--proxy", default="",
                    help="proxy for Muse API + Noise WSS + updates: http://HOST:PORT, "
                         "socks5://[user:pass@]HOST:PORT or direct; several, comma separated, "
                         "make a pool that uses the fastest and fails over (default: proxy.txt next "
                         "to this script, then $https_proxy)")
    ap.add_argument("--name", default="",
                    help="display name registered with Muse "
                         "(default: computer name)")
    ap.add_argument("--state-dir", default="",
                    help="state directory (default %%LOCALAPPDATA%%\\MuseGadgetWin "
                         "or $MUSEGADGET_STATE_DIR)")
    ap.add_argument("--token-file", default="",
                    help="file containing the Muse SDK token (mgst_...)")
    ap.add_argument("--no-token-prompt", action="store_true",
                    help="do not prompt for an SDK token on first run")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args(argv)

    if args.state_dir:
        os.environ[config.STATE_DIR_ENV] = args.state_dir
    state = config.state_dir()
    setup_logging(state, args.verbose)
    # One DPI mode for the whole process, before any UIA, capture or input
    # call: otherwise ui.* coordinates are scaled until the first screen.capture.
    set_dpi_aware()
    try:
        proxy = network.apply_proxy(args.proxy, HERE)
    except network.ProxyError as exc:
        log.error("%s", exc)
        return 2

    pairing = config.load_json(config.PAIRING_FILE)
    if not pairing:
        log.error("not paired: no pairing.json in %s; run winpair.py first", state)
        return 2
    problem = config.pairing_problem(pairing)
    if problem is not None:
        log.error("%s Run winpair.py --force to pair again.", problem)
        return 2
    try:
        sdk_token = ensure_sdk_token(state, args.token_file, prompt=not args.no_token_prompt)
    except ValueError as exc:
        log.warning("running without an SDK token: %s", exc)
        sdk_token = None

    updater.on_start()      # a pending program update: this is the new version running
    ident = identity.load_or_create()
    log.info("musegadget-windows %s: node_id=%s state=%s proxy=%s",
             __version__, ident.node_id, state, network.shown(proxy) or "(none, direct)")
    for entry in network.pool():
        log.info("proxy pool: %s", entry)
    log.info("commands run as %s via PowerShell; Ctrl+C to stop",
             os.environ.get("USERNAME", "current user"))
    drop_ins = commands.load(commands.commands_dir(state))
    service = Service(
        identity=ident,
        executor=Executor(drop_ins=drop_ins, guard=guard.load(state)),
        sdk_token=sdk_token,
        display_name=args.name or socket.gethostname(),
        guide_capabilities=capabilities.read,
    )
    # Keep the display on while the daemon runs: a sleeping display (and the
    # idle lock after it) blacks out captures and blocks input. Set to 0 to allow.
    if session.keep_awake_wanted() and session.keep_awake():
        log.info("keeping the display awake (%s=0 to allow sleep)", session.KEEP_AWAKE_ENV)
    try:
        asyncio.run(service.run())
    except KeyboardInterrupt:
        log.info("stopped")
    finally:
        triggers.stop_all()     # let go of any key a trigger still holds
        if session.awake():
            session.keep_awake(False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
