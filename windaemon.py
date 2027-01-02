"""musegadget daemon (Windows and Linux): keep this computer connected to its Muse.

Run after winpair.py pairing succeeded. Loads identity/pairing/sdk_token
from %LOCALAPPDATA%\\MuseGadgetWin or /var/lib/muse-gadget (override: --state-dir or
MUSEGADGET_STATE_DIR), plus each account paired with winpair.py --account
NAME (accounts\\NAME there); connects every account to its Muse VM over
Noise/WSS in this one process (one account at a time drives the mouse and
keyboard: control.py),
registers as the paired node id (e.g. gadget-xxxxxx) and serves
system.run (PowerShell on Windows, bash on Linux), file.*, code.run, device.health,
device.update, on Windows also ui.*, screen.*, input.*, trigger.*, routine.*,
browser.*, and the owner's own commands from the commands folder
in the state dir (one JSON file each, read at start); guard.json there names a
program of the owner's that may refuse commands first. Reconnects with backoff and rotates the device token
before it expires. Logs go to the console and to windaemon.log in the
state dir. Ctrl+C stops.

    python .\\windaemon.py --proxy http://PROXY_HOST:PORT   (or socks5://[user:pass@]HOST:PORT)
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import logging.handlers
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))


# --- an update cut off while replacing files: undone before anything else loads ------
# Standard library only (plus update_helper, loaded from its file, itself stdlib
# only): the program's own modules may be a mix of two versions until this ran.

UPDATE_STATE_FILE = "update.json"


def early_state_dir(argv: list[str]) -> Path:
    """The state dir as config.state_dir() will see it, without importing config."""
    for i, arg in enumerate(argv):
        if arg == "--state-dir" and i + 1 < len(argv) and argv[i + 1]:
            return Path(argv[i + 1])
        if arg.startswith("--state-dir=") and len(arg) > len("--state-dir="):
            return Path(arg.split("=", 1)[1])
    override = os.environ.get("MUSEGADGET_STATE_DIR")
    if override:
        return Path(override)
    local = os.environ.get("LOCALAPPDATA")
    return Path(local) / "MuseGadgetWin" if local else Path("/var/lib/muse-gadget")


def _load_update_helper():
    """musegadget/update_helper.py on its own (not through the package)."""
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "_musegadget_early_update_helper", HERE / "musegadget" / "update_helper.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def recover_interrupted_update(state: Path) -> bool:
    """True when an interrupted update was just undone (start again afresh)."""
    try:
        return _load_update_helper().recover_applying(Path(state) / UPDATE_STATE_FILE) is not None
    except Exception:       # never stop the daemon from starting; on_start tries again
        return False


DETACHED_PROCESS, CREATE_NEW_PROCESS_GROUP, CREATE_NO_WINDOW = 0x00000008, 0x00000200, 0x08000000


def restart_process(argv: list[str], windows: bool | None = None, popen=None,
                    exit_=None, execv=None) -> None:
    """Replace this process with ``argv``. Windows: os.execv breaks arguments with
    spaces (C:\\Program Files\\...), so start it detached and exit instead."""
    windows = os.name == "nt" if windows is None else windows
    if windows:
        (popen or subprocess.Popen)(
            argv, cwd=str(HERE), close_fds=True, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW)
        (exit_ or os._exit)(0)
    else:
        (execv or os.execv)(argv[0], argv)


def own_argv(argv: list[str]) -> list[str]:
    return [sys.executable, str(Path(__file__).resolve()), *argv]


if __name__ == "__main__" and recover_interrupted_update(early_state_dir(sys.argv[1:])):
    restart_process(own_argv(sys.argv[1:]))


from musegadget import (__version__, autoupdate, capabilities, commands, config, control,  # noqa: E402
                        crashreport, host, kept, guard, identity, msglog, network, server_hosts,
                        triggers, updater, waitauth)
from musegadget.platforms.windows import session  # noqa: E402
from musegadget.executor import Executor  # noqa: E402
from musegadget.screen import set_dpi_aware  # noqa: E402
from musegadget.service import Service, log_loop_exceptions, log_uncaught, supervise  # noqa: E402
from token_wizard import ensure_sdk_token  # noqa: E402

log = logging.getLogger("windaemon")
LOG_FILE = "windaemon.log"


CAPTURED_LOGS = ("launchd.log", "app-daemon.log")    # where a Mac's launchd / app keep our stderr
CAPTURED_MAX = 1 << 20
CAPTURED_KEEP = 256 << 10


def trim_captured_logs(state: Path, max_bytes: int = CAPTURED_MAX, keep: int = CAPTURED_KEEP) -> None:
    """Keep the stdout/stderr files launchd and the Mac app write for us from growing
    for ever: past ``max_bytes`` only the last ``keep`` bytes stay (in place, so the
    writer's append-mode descriptor keeps working)."""
    for name in CAPTURED_LOGS:
        path = state / name
        try:
            if path.stat().st_size <= max_bytes:
                continue
            with open(path, "r+b") as f:
                f.seek(-keep, 2)
                tail = f.read()
                f.seek(0)
                f.write(tail)
                f.truncate()
        except OSError:
            continue


def setup_logging(state: Path, verbose: bool) -> None:
    """Console when there is one (not under pythonw) plus a rotating file.

    On a Mac, stderr is a console only in Terminal: under launchd or the app it is a
    file (launchd.log, app-daemon.log), and logging there too wrote every line twice
    into a file nothing rotates. That file keeps only what bypasses logging (crashes)."""
    handlers: list[logging.Handler] = []
    console = sys.stderr is not None
    if console and sys.platform == "darwin":
        try:
            console = sys.stderr.isatty()
        except (AttributeError, ValueError):
            console = False
        trim_captured_logs(state)
    if console:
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


def _clean_downloads() -> None:
    """file.download's partial files untouched for a day (its own registry only)."""
    try:
        from musegadget import download
        download.cleanup_stale()
    except Exception:
        logging.getLogger("musegadget").exception("could not clean old partial downloads")


def _stop_children() -> None:
    """Every system.run still running (its tree) and every file.download job
    (partial kept for a resume), so no thread waits out its timeout at exit."""
    try:
        from musegadget import executor
        executor.kill_children()
    except Exception:
        pass


def _sigterm_as_interrupt():
    """POSIX: SIGTERM (systemd stop, kill) ends the run like Ctrl+C, so main's
    finally cleans up. Only the main thread may set a handler. Returns a function
    that puts the old handler back."""
    import signal
    import threading
    if os.name == "nt" or threading.current_thread() is not threading.main_thread():
        return lambda: None

    def stop(_signum, _frame):
        raise KeyboardInterrupt
    try:
        old = signal.signal(signal.SIGTERM, stop)
    except (ValueError, OSError):
        return lambda: None

    def restore():
        try:
            signal.signal(signal.SIGTERM, old if old is not None else signal.SIG_DFL)
        except (ValueError, OSError):
            pass
    return restore


DAEMON_LOCK_FILE = "daemon.lock"
LOCK_WAIT_S = 10.0              # a restart on Windows starts the new process before the old one exits
NO_LOCK_ENV = "MUSEGADGET_NO_DAEMON_LOCK"
EXIT_ALREADY_RUNNING = 3


class AlreadyRunning(Exception):
    """Another daemon holds the state dir's daemon.lock."""


def acquire_daemon_lock(state: Path, wait: float | None = None, sleep=time.sleep):
    """One daemon per state dir on every platform: an exclusive, non-blocking lock on
    <state>/daemon.lock (flock on POSIX, msvcrt.locking on Windows), tried for ``wait``
    seconds. The open file (keep it for the daemon's life) or None when the lock cannot
    be taken at all (no fcntl/msvcrt, e.g. Android's embedded Python, or an odd file
    system): then the daemon runs unguarded, as before. AlreadyRunning when held."""
    if os.environ.get(NO_LOCK_ENV) == "1":
        return None
    wait = LOCK_WAIT_S if wait is None else wait
    try:
        state.mkdir(parents=True, exist_ok=True)
        handle = open(state / DAEMON_LOCK_FILE, "a+b")
    except OSError:
        return None
    end = time.monotonic() + wait
    while True:
        try:
            if os.name == "nt":
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (BlockingIOError, PermissionError) as exc:
            if time.monotonic() >= end:
                handle.close()
                raise AlreadyRunning(str(state / DAEMON_LOCK_FILE)) from exc
            sleep(0.25)
            continue
        except OSError as exc:
            import errno
            if exc.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK) and time.monotonic() < end:
                sleep(0.25)
                continue
            if exc.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                handle.close()
                raise AlreadyRunning(str(state / DAEMON_LOCK_FILE)) from exc
            handle.close()
            return None
        except Exception:           # ImportError (no fcntl/msvcrt) and the like
            handle.close()
            return None
        try:
            handle.seek(0)
            handle.truncate()
            handle.write(str(os.getpid()).encode())
            handle.flush()
        except OSError:
            pass
        return handle


def release_daemon_lock(handle) -> None:
    if handle is None:
        return
    try:
        if os.name == "nt":
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    except Exception:
        pass
    try:
        handle.close()
    except OSError:
        pass


MAC_EXTRA_PATH = ("/opt/homebrew/bin", "/usr/local/bin")


def mac_path(path: str) -> str:
    """macOS: Homebrew's bin folders on PATH. An app started from Finder (and its daemon
    child) gets launchd's bare /usr/bin:/bin:/usr/sbin:/sbin."""
    parts = [p for p in path.split(os.pathsep) if p]
    missing = [p for p in MAC_EXTRA_PATH if p not in parts]
    return os.pathsep.join(missing + parts)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--proxy", default="",
                    help="proxy for Muse API + Noise WSS + updates: http://HOST:PORT, "
                         "socks5://[user:pass@]HOST:PORT or direct; several, comma separated, "
                         "make a pool that uses the fastest and fails over (default: proxy.txt next "
                         "to this script, then $https_proxy)")
    ap.add_argument("--name", default="",
                    help="display name registered with Muse "
                         "(default: display_name in device.json, then the computer name)")
    ap.add_argument("--state-dir", default="",
                    help="state directory (default %%LOCALAPPDATA%%\\MuseGadgetWin, "
                         "/var/lib/muse-gadget on Linux, or $MUSEGADGET_STATE_DIR)")
    ap.add_argument("--token-file", default="",
                    help="file containing the Muse SDK token (mgst_...)")
    ap.add_argument("--no-token-prompt", action="store_true",
                    help="do not prompt for an SDK token on first run")
    ap.add_argument("--primary", default="",
                    help="account whose commands take the mouse and keyboard at once "
                         "(default: the one in primary.txt in the state dir, else main, "
                         "else the first)")
    ap.add_argument("--autostart", action="store_true",
                    help="started by the Windows logon task (install-autostart.ps1): nothing "
                         "paired exits 0, like under the macOS login item")
    ap.add_argument("--report", action="store_true",
                    help="print a redacted device report (no token, device id, IP or account) "
                         "and a link to file it on GitHub, then exit")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args(argv)

    if args.state_dir:
        os.environ[config.STATE_DIR_ENV] = args.state_dir
    if args.report:
        from musegadget import devicereport
        report = devicereport.report()
        print(report["text"])
        print("在浏览器里打开下面的链接，看过内容再提交 / Open this link, check the text, then submit:")
        print(report["url"])
        return 0
    state = config.state_dir()
    if recover_interrupted_update(state):   # before proxy, pairing and logging setup
        restart_process(own_argv(sys.argv[1:] if argv is None else list(argv)))
        return 0                            # (only reached when restart is faked)
    if sys.platform == "darwin":
        os.environ["PATH"] = mac_path(os.environ.get("PATH", "/usr/bin:/bin:/usr/sbin:/sbin"))
    try:
        lock = acquire_daemon_lock(state)
    except AlreadyRunning as exc:
        message = (f"another Muse Gadget daemon is already running for {state} (it holds {exc}); "
                   "this one exits. Stop the other one first (menu bar / Task Scheduler / systemd).")
        print(message, file=sys.stderr)       # logging is not set up yet (the log is the other daemon's)
        return EXIT_ALREADY_RUNNING
    try:
        return _main(args, argv, state)
    finally:
        release_daemon_lock(lock)


def _main(args, argv, state: Path) -> int:
    updater.mark_started()  # before anything slow: the update helper waits for this
    daemon_started_at = time.time()
    setup_logging(state, args.verbose)
    log_uncaught()      # under pythonw there is no stderr: crashes go to the log file
    msglog.use_dir(state)       # AI 对话 (ai-chat.json), kept across restarts
    _clean_downloads()
    _publish_local_status(state, daemon_started_at)
    # One DPI mode for the whole process, before any UIA, capture or input
    # call: otherwise ui.* coordinates are scaled until the first screen.capture.
    if host.WINDOWS:
        set_dpi_aware()
    try:
        proxy = network.apply_proxy(args.proxy, HERE)
        server_hosts.apply_relay(None, HERE)    # relay.txt beside proxy.txt
    except (network.ProxyError, server_hosts.RelayError) as exc:
        log.error("%s", exc)
        return 2

    found = config.accounts(state)
    if not found:
        log.error("not paired: no pairing.json in %s; run winpair.py first", state)
        return _not_paired_exit(autostart=args.autostart)
    paired = []
    for name, directory in found:
        problem = config.pairing_problem(config.load_json(config.PAIRING_FILE, directory))
        if problem is None:
            paired.append((name, directory))
        else:
            again = "" if name == config.MAIN_ACCOUNT else f" --account {name}"
            log.error("account %s: %s Run winpair.py%s --force to pair again.",
                      name, problem, again)
    if not paired:
        return _not_paired_exit(autostart=args.autostart)
    names = [name for name, _ in paired]
    if args.primary and args.primary not in names:
        log.error("--primary %s: no such paired account (%s)", args.primary, ", ".join(names))
        return 2
    chosen = config.primary_account(state)
    if chosen and chosen not in names:
        log.warning("%s names %s, which is not paired; using %s",
                    config.PRIMARY_FILE, chosen, names[0])
        chosen = ""
    primary = args.primary or chosen or names[0]

    if updater.on_start():  # a pending program update: this is the new version running
        # An update cut off while replacing files was undone; what this process
        # loaded may be a mix of both versions, so start the restored one afresh.
        log.warning("an interrupted update was undone; starting again")
        restart = updater.restart_argv()
        logging.shutdown()
        restart_process(restart)
        return 0
    log.info("musegadget (%s) %s: state=%s proxy=%s", host.name(), __version__, state,
             network.shown(proxy) or "(none, direct)")
    for entry in network.pool():
        log.info("proxy pool: %s", entry)
    try:        # OCR packages missing: installed in the background (find_spec: milliseconds)
        from musegadget import ocr
        ocr.check_install(state)
    except Exception:
        log.exception("OCR package check failed")
    log.info("commands run as %s via %s; Ctrl+C to stop",
             os.environ.get("USERNAME") or os.environ.get("USER") or "current user",
             "PowerShell" if host.WINDOWS else "bash")
    if host.MACOS:      # what this very process may do (the rights belong to the app's signature)
        try:
            from musegadget.platforms.macos import macsession
            facts = macsession.facts()
            log.info("macOS permissions for %s: screen_recording=%s accessibility=%s",
                     facts.get("process"), facts.get("screen_recording"), facts.get("accessibility"))
            if facts.get("fix"):
                log.warning("%s", facts["fix"])
        except Exception:
            log.debug("macOS permission check failed", exc_info=True)
    executor = Executor(drop_ins=commands.load(commands.commands_dir(state)),
                        guard=guard.load(state))
    try:        # a person at the mouse/keyboard: Muse's actions wait (own thread, never fails startup)
        from musegadget import humaninput
        humaninput.start(windows=executor.windows, desktop=executor.desktop)
    except Exception:
        log.exception("human input watching did not start")
    device_names = config.device_names(state)
    if args.name:
        device_names["display_name"] = args.name
    device_names.setdefault("display_name", socket.gethostname())
    notes = config.account_notes(state)
    services = []
    for name, directory in paired:
        sdk_token = _sdk_token(name, directory, args)
        ident = identity.load_or_create(directory)
        control.register(name, primary=name == primary, note=notes.get(name, ""),
                         muse_name=config.muse_name(directory))
        log.info("account %s: node_id=%s%s", name, ident.node_id,
                 " (primary)" if name == primary and len(paired) > 1 else "")
        services.append(Service(
            identity=ident,
            executor=executor,
            sdk_token=sdk_token,
            **device_names,
            guide_capabilities=capabilities.read,
            account=name,
            directory=directory,
        ))
    # Keep the display on while the daemon runs: a sleeping display (and the
    # idle lock after it) blacks out captures and blocks input. Set to 0 to allow.
    if session.keep_awake_wanted() and session.keep_awake():
        log.info("keeping the display awake (%s=0 to allow sleep)", session.KEEP_AWAKE_ENV)
    waitauth.reopen()
    kept.restore()              # trigger.start keep=true ones from last time
    autoupdate.start()          # newest final release, checked in the background (idle only)
    restore_sigterm = _sigterm_as_interrupt()
    try:
        # A crash of this run is told to Muse once, after the next registration.
        with crashreport.watch_run(crashreport.run_version(), state):
            asyncio.run(_run_all(services, (state, names), follow_file=not args.primary,
                                 status_state=state,
                                 daemon_started_at=daemon_started_at))
    except KeyboardInterrupt:
        log.info("stopped")
    finally:
        waitauth.cancel()       # a wait_auth in a command thread would hold the exit up to 600 s
        autoupdate.stop()
        triggers.stop_all()     # let go of any key a trigger still holds
        _stop_children()        # system.run trees end; file.download jobs keep their part
        if session.awake():
            session.keep_awake(False)
        restore_sigterm()
    return 0


# The macOS app's login item (launchd) labels, old and new: launchd names the job in
# XPC_SERVICE_NAME.
LAUNCHD_LABELS = ("com.musegadget.hub.daemon", "com.musegadget.daemon")


def _not_paired_exit(environ=None, autostart: bool = False) -> int:
    """Exit code when no account is paired: 2, except 0 under the macOS login item, whose
    KeepAlive (SuccessfulExit false) would start it again every minute, each time only to
    fail with "not paired" (all accounts deleted with the login item on). systemd units
    have RestartPreventExitStatus=2 for the same reason.

    Windows logon task (install-autostart.ps1, RestartCount 999 / 1 min): Task Scheduler's
    RestartOnFailure retries only a task that fails to *run* (a start condition not met or
    an action that cannot start, MS-TSCH 2.5.4.2), not an action that ran and exited
    non-zero, so exit 2 never looped there (checked 2027-01-03). The task passes
    --autostart anyway and gets 0, so its Last Run Result does not read as a failure and
    nothing could restart it if Windows ever changed that rule."""
    environ = os.environ if environ is None else environ
    if autostart:
        return 0
    return 0 if environ.get("XPC_SERVICE_NAME", "") in LAUNCHD_LABELS else 2


def _sdk_token(name: str, directory: Path, args) -> str | None:
    """The main account may prompt; the others read their own folder only."""
    try:
        if name == config.MAIN_ACCOUNT:
            return ensure_sdk_token(directory, args.token_file, prompt=not args.no_token_prompt)
        return config.sdk_token(directory, use_env=False)
    except ValueError as exc:
        log.warning("account %s runs without an SDK token: %s", name, exc)
        return None


PRIMARY_POLL_S = 2.0
DAEMON_STATUS_FILE = "daemon-status.json"


def _publish_local_status(state: Path, daemon_started_at: float) -> None:
    """control-status.json and daemon-status.json in the state dir, on every platform:
    written on each change of accounts, controller or commands, and every 2 s."""
    control.set_status_sink(lambda snapshot: _write_control_status(state, snapshot, daemon_started_at))


def _write_control_status(state: Path, snapshot: dict, daemon_started_at: float | None = None) -> None:
    data = dict(snapshot)
    data["updated_at"] = int(time.time())
    config._make_dir(state)  # files inherit the state directory's restricted ACL
    fd, temporary = tempfile.mkstemp(prefix=".control-status.", suffix=".tmp", dir=state)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(data, stream, ensure_ascii=False)
        # No fsync: this runs on every command; the atomic rename is what readers need.
        os.replace(temporary, state / "control-status.json")
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise
    if daemon_started_at is not None:
        try:
            _write_daemon_status(state, daemon_started_at, data["updated_at"])
        except OSError:
            log.debug("could not write local daemon diagnostics", exc_info=True)


def _write_daemon_status(state: Path, daemon_started_at: float,
                         updated_at: int | None = None) -> None:
    """Persist a small, secret-free snapshot for the local Windows dashboard."""
    proxy = network.current()
    data = {
        "schema_version": 1,
        "updated_at": int(time.time()) if updated_at is None else int(updated_at),
        "pid": os.getpid(),
        "started_at": int(daemon_started_at),
        "version": __version__,
        "hostname": socket.gethostname(),
        "proxy": network.shown(proxy) if proxy and proxy != network.DIRECT else "direct",
        "proxies": network.pool(),
    }
    if server_hosts.relay():
        data["relay"] = server_hosts.relay()    # the owner's relay domain (no secret in it)
    config._make_dir(state)
    fd, temporary = tempfile.mkstemp(prefix=".daemon-status.", suffix=".tmp", dir=state)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(data, stream, ensure_ascii=False)
        os.replace(temporary, state / DAEMON_STATUS_FILE)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


async def _watch_control_status(state: Path, daemon_started_at: float | None = None) -> None:
    next_proxy_probe = 0.0
    proxy_probe_task = None
    while True:
        try:
            control.publish()   # through the sink: ordered with the writes on each change
            now = time.monotonic()
            if (daemon_started_at is not None and network.current() and now >= next_proxy_probe
                    and (proxy_probe_task is None or proxy_probe_task.done())):
                next_proxy_probe = now + 60.0
                proxy_probe_task = asyncio.create_task(asyncio.to_thread(network.probe_current))
                proxy_probe_task.add_done_callback(_log_proxy_probe_failure)
        except OSError:
            log.debug("could not write local account status", exc_info=True)
        await asyncio.sleep(2)


def _log_proxy_probe_failure(task: asyncio.Task) -> None:
    if task.cancelled():
        return
    try:
        task.result()
    except Exception:
        log.debug("could not update proxy latency", exc_info=True)


async def _run_all(services: list, watch: tuple | None = None,
                   status_state: Path | None = None,
                   daemon_started_at: float | None = None,
                   follow_file: bool = True) -> None:
    """Every account's service; with ``watch`` (state dir, account names) and
    several accounts, a change to primary.txt (unless ``follow_file`` is off: the
    --primary flag) or an account deleted applies at once, no restart."""
    watcher = (asyncio.ensure_future(_watch_primary(*watch, follow_file=follow_file))
               if watch is not None else None)
    status_watcher = (asyncio.ensure_future(_watch_control_status(status_state, daemon_started_at))
                      if status_state is not None else None)
    log_loop_exceptions()
    try:
        # Each account apart: one that crashes is logged and started again
        # (service.supervise) while the others stay connected.
        await asyncio.gather(*(supervise(service) for service in services))
    finally:
        if watcher is not None:
            watcher.cancel()
            await asyncio.gather(watcher, return_exceptions=True)
        if status_watcher is not None:
            status_watcher.cancel()
            await asyncio.gather(status_watcher, return_exceptions=True)


async def _watch_primary(state: Path, names: list, follow_file: bool = True) -> None:
    """See control.watch_accounts (shared with the Android app)."""
    await control.watch_accounts(state, names, follow_file=follow_file, poll_s=PRIMARY_POLL_S)


if __name__ == "__main__":
    sys.exit(main())
