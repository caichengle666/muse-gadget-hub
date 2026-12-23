"""Tell Muse, once, that the daemon crashed, and show the last crash in device.health.

Adapted from the upstream SDK's ``error_report.py`` (protocols/ERROR_REPORT.md):
the report is one ``link.error_report`` message on the control stream, sent
after the next successful ``link.register``, and it is kept until a send
succeeds. Muse already knows which device the stream belongs to.

What counts as a crash here:

* an exception that ends the whole daemon run (``watch_run``);
* an exception that ends one account's connection loop, which ``service.supervise``
  catches and restarts (``record_fault``): the process lives on, but something broke;
* a Kotlin/JVM crash of the Android app, which the app writes to ``JVM_CRASH_FILE``
  before the process dies (``App.kt``); read on the next start;
* only when asked for (``unclean_counts=True``): a run that vanished while the
  machine stayed up, as ``unclean_exit``. Off by default: the control center and
  the scripts stop the daemon by ending its process, and Android ends app
  processes all the time, so a vanished run is usually a normal stop.

Not a crash: a stop, a reboot or power cut (another boot), and a run of another
version that ended without a fault: installing an update ends the old process
without letting it finish its run.

The report names the exception's type and where it was raised (file name, line,
function). It never carries the exception's message, a path, a log line or
anything else that could name the device, its network or its owner.
"""

from __future__ import annotations

import contextlib
import logging
import os
import threading
import time
import traceback
from pathlib import Path
from typing import Iterator

from musegadget import config

log = logging.getLogger(__name__)

RECORD_FILE = "crash.json"           # in the state root, shared by every account
JVM_CRASH_FILE = "jvm-crash.json"    # written by the Android app's crash handler
ENABLE_ENV = "MUSEGADGET_ERROR_REPORT"   # "0": nothing is recorded or sent
SCHEMA_VERSION = 1
MAX_VERSION_CHARS = 31
MAX_CAUSE_CHARS = 47
MAX_DETAIL_CHARS = 95
BOOT_TOLERANCE_S = 120               # Windows: boot time read from the tick count drifts a little

_BOOT_ID = Path("/proc/sys/kernel/random/boot_id")
_lock = threading.Lock()
_sending = False                      # one session at a time sends the pending report
_started = time.monotonic()
_root: Path | None = None             # this run's state dir (begin_run); None: no run watched


def enabled() -> bool:
    return os.environ.get(ENABLE_ENV) != "0"


def _dir(directory: Path | None) -> Path:
    return directory or _root or config.state_dir()


def _active(directory: Path | None) -> bool:
    """Whether there is a record to write to: a directory given, or a run begun."""
    return enabled() and (directory is not None or _root is not None)


def run_version() -> str:
    """This build: the version plus its commit when known, so a rebuild or an
    update of the same version is not read as the same program crashing."""
    from musegadget import __version__, build_info
    try:
        commit = str(build_info().get("commit") or "")[:8]
    except Exception:
        commit = ""
    return f"{__version__}+{commit}" if commit else __version__


# -- the run record ------------------------------------------------------------

@contextlib.contextmanager
def watch_run(version: str, directory: Path | None = None, *,
              unclean_counts: bool = False) -> Iterator[None]:
    """Wrap the daemon's whole run: an exception that escapes it is a crash.
    KeyboardInterrupt and SystemExit are clean exits. ``unclean_counts``: whether
    a run that vanished counts."""
    if not enabled():
        yield
        return
    begin_run(version, directory, unclean_counts=unclean_counts)
    crashed = False
    try:
        yield
    except Exception as exc:
        crashed = True
        record_fault(exc, directory, ends_run=True)
        raise
    finally:
        if not crashed:
            end_run(directory)


def begin_run(version: str, directory: Path | None = None, *,
              unclean_counts: bool = False) -> dict | None:
    """Start this run's record; turn the previous run's into a pending report
    when it crashed. Returns the new pending report, if any."""
    global _started, _root
    if not enabled():
        return None
    _root = _dir(directory)
    directory = _root
    _started = time.monotonic()
    with _lock:
        saved = _load(directory)
        previous = saved.get("run")
        reason = _how_it_ended(previous, version, unclean_counts)
        report = None
        jvm = _take_jvm_crash(directory)
        if jvm is not None:
            reason, previous = "unhandled_exception", {**(previous if isinstance(previous, dict) else {}),
                                                       "fault": jvm}
        count = 0
        if reason is not None:
            count = _count(previous) + 1
            report = _report(reason, previous, count)
            saved["pending"] = report
            saved["last_crash"] = {**report, "at": int(time.time()), "sent": False}
            log.warning("the previous run ended in %s (%d in a row)", reason, count)
        saved["run"] = {"boot": _boot_marker(), "pid": os.getpid(), "version": version,
                        "count": count}
        _save(saved, directory)
        return report


def end_run(directory: Path | None = None) -> None:
    """A clean stop: the run record goes (the last crash stays for device.health)."""
    if not _active(directory):
        return
    with _lock:
        saved = _load(directory)
        if saved.pop("run", None) is None:
            return
        _save(saved, directory)


def record_fault(exc: BaseException, directory: Path | None = None, *,
                 ends_run: bool = False) -> None:
    """Note an exception: with ``ends_run`` it ends the run (reported on the
    next start); otherwise the daemon goes on (an account's loop restarts), so
    it is reported on the next registration of this run."""
    if not _active(directory):
        return
    fault = fault_of(exc)
    with _lock:
        saved = _load(directory)
        run = saved.get("run")
        if ends_run:
            if not isinstance(run, dict):
                return
            run["fault"] = fault
            run["uptime_seconds"] = max(0, int(time.monotonic() - _started))
        else:
            count = (saved.get("pending") or {}).get("consecutive_count", 0) if isinstance(
                saved.get("pending"), dict) else 0
            report = _report("unhandled_exception",
                             {"fault": fault, "version": (run or {}).get("version"),
                              "uptime_seconds": max(0, int(time.monotonic() - _started))},
                             (count if type(count) is int else 0) + 1)
            saved["pending"] = report
            saved["last_crash"] = {**report, "at": int(time.time()), "sent": False}
        _save(saved, directory)


def fault_of(exc: BaseException) -> dict:
    fault = {"cause": _printable(type(exc).__name__, MAX_CAUSE_CHARS)}
    frames = traceback.extract_tb(exc.__traceback__)
    if frames:
        raised = frames[-1]
        fault["detail"] = _printable(f"{Path(raised.filename).name}:{raised.lineno} in {raised.name}",
                                     MAX_DETAIL_CHARS)
    return fault


def _report(reason: str, previous: object, count: int) -> dict:
    previous = previous if isinstance(previous, dict) else {}
    report: dict = {"schema_version": SCHEMA_VERSION, "kind": "crash", "reason": reason,
                    "consecutive_count": max(1, count)}
    version = previous.get("version")
    if isinstance(version, str) and version:
        report["version"] = _printable(version, MAX_VERSION_CHARS)
    uptime = previous.get("uptime_seconds")
    if reason == "unhandled_exception":
        if type(uptime) is int and uptime >= 0:
            report["uptime_seconds"] = uptime
        fault = previous.get("fault")
        if isinstance(fault, dict):
            report["fault"] = {k: _printable(str(v), MAX_DETAIL_CHARS if k == "detail" else MAX_CAUSE_CHARS)
                               for k, v in fault.items() if k in ("cause", "detail") and v}
    return report


def _how_it_ended(run: object, version: str, unclean_counts: bool) -> str | None:
    """Why the run that left this record counts as a crash; None if it doesn't."""
    if not isinstance(run, dict):
        return None
    if isinstance(run.get("fault"), dict):
        return "unhandled_exception"
    if not unclean_counts:
        return None
    if run.get("version") != version:
        return None     # an update ended it
    pid = run.get("pid")
    if type(pid) is not int or pid <= 0 or not _same_boot(run.get("boot")):
        return None     # another boot: a shutdown, a reboot or a power cut
    if pid != os.getpid() and _is_running(pid):
        return None     # another daemon is still running from this state
    return "unclean_exit"


def _take_jvm_crash(directory: Path | None) -> dict | None:
    """The Android app's last JVM crash ({cause, detail}), removed once read."""
    path = _dir(directory) / JVM_CRASH_FILE
    try:
        data = config.load_json(JVM_CRASH_FILE, _dir(directory))
    except OSError:
        return None
    if data is None:
        return None
    with contextlib.suppress(OSError):
        path.unlink()
    cause = data.get("cause")
    if not isinstance(cause, str) or not cause:
        return None
    fault = {"cause": _printable(cause, MAX_CAUSE_CHARS)}
    if isinstance(data.get("detail"), str) and data["detail"]:
        fault["detail"] = _printable(data["detail"], MAX_DETAIL_CHARS)
    return fault


# -- sending -------------------------------------------------------------------

def claim_pending(directory: Path | None = None) -> dict | None:
    """The ``link.error_report`` message to send, claimed by one session; None
    when there is none or another session is sending it. Call ``sent`` or
    ``release`` afterwards."""
    global _sending
    if not _active(directory):
        return None
    with _lock:
        if _sending:
            return None
        report = _load(directory).get("pending")
        if not isinstance(report, dict):
            return None
        _sending = True
        return {"method": "link.error_report", "report": report}


def sent(directory: Path | None = None) -> None:
    global _sending
    with _lock:
        _sending = False
        if not _active(directory):
            return
        saved = _load(directory)
        if saved.pop("pending", None) is not None:
            if isinstance(saved.get("last_crash"), dict):
                saved["last_crash"]["sent"] = True
            _save(saved, directory)


def release() -> None:
    """The send failed: the report stays for the next session."""
    global _sending
    with _lock:
        _sending = False


def last_crash(directory: Path | None = None) -> dict | None:
    """For device.health: the last crash's summary (already redacted), with when
    it was found (``at``, Unix time) and whether Muse has been told."""
    saved = _load(directory)
    crash = saved.get("last_crash")
    return crash if isinstance(crash, dict) else None


# -- helpers -------------------------------------------------------------------

def _count(run: object) -> int:
    count = run.get("count") if isinstance(run, dict) else None
    return count if type(count) is int and count >= 0 else 0


def _printable(text: str, limit: int) -> str:
    return "".join(c if " " <= c <= "~" else " " for c in str(text))[:limit]


def _boot_marker():
    """What tells this boot from another: the Linux boot id, else the boot time
    (Windows, rounded to seconds); "" when unknown (then no unclean_exit)."""
    try:
        return _BOOT_ID.read_text(encoding="ascii").strip()
    except (OSError, ValueError):
        pass
    if os.name == "nt":
        try:
            import ctypes
            tick = ctypes.windll.kernel32.GetTickCount64
            tick.restype = ctypes.c_ulonglong
            return int(time.time() - tick() / 1000)
        except Exception:
            return ""
    return ""


def _same_boot(saved: object) -> bool:
    now = _boot_marker()
    if not saved or not now:
        return False
    if isinstance(saved, int) and isinstance(now, int):
        return abs(saved - now) <= BOOT_TOLERANCE_S
    return saved == now


def _is_running(pid: int) -> bool:
    if os.name == "nt":
        # Never os.kill(pid, 0) on Windows: it terminates the process.
        try:
            import ctypes
            kernel32 = ctypes.windll.kernel32
            handle = kernel32.OpenProcess(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
            if not handle:
                return False
            try:
                code = ctypes.c_ulong()
                if kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return code.value == 259    # STILL_ACTIVE
                return True
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True     # it exists but belongs to another account
    return True


def _load(directory: Path | None) -> dict:
    try:
        return config.load_json(RECORD_FILE, _dir(directory)) or {}
    except OSError:
        return {}


def _save(saved: dict, directory: Path | None) -> None:
    try:
        if saved:
            config.save_json(RECORD_FILE, saved, _dir(directory))
        else:
            config.delete_json(RECORD_FILE, _dir(directory))
    except OSError as exc:
        log.warning("could not save the crash record: %s", type(exc).__name__)
