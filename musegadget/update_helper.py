"""Runs beside an update: restarts the daemon, rolls back if it fails.

``device.update`` copies this file out of the program folder and starts
it on its own, so the version doing the watching is the one that was
already working. Standard library only: it must run even when the new
program files are broken.

    python update_helper.py STATE_FILE

The state file (JSON) carries what the helper needs: the old daemon's
pid, the program folder, the backup folder, the files the update
created, how to start the daemon and how long the new one has to
connect. The new daemon writes ``started_pid`` when it starts and
``state=confirmed`` once it is registered with Muse.

Dependencies: when the release changes requirements.txt the old process
does not pip install (on Windows its loaded .pyd files would make pip fail
or leave a half-installed package in the shared site-packages). The state
carries ``deps`` instead and this helper installs them after the old
daemon has exited, before starting the new one. It saves ``pip freeze``
first; a rollback reinstalls those pinned versions (best effort: packages
the new release added stay, which the old version ignores).

Timing: the new daemon gets ``confirm_s`` (10 minutes) to register while
it is alive; if it exits first the old version is put back at once. At
the deadline, a network that cannot be reached is not the new version's
fault, so it gets up to ``NETWORK_GRACE_S`` more.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

TASK_NAME = "MuseGadgetWin"           # Windows autostart task
SYSTEMD_UNIT = "muse-gadget.service"   # Linux autostart (system unit, root)
EXIT_WAIT_S = 30
START_WAIT_S = 60                     # for the new daemon to write started_pid
START_WAIT_RUNNING_S = 180            # ...when its process is there but has not written it yet
VERIFY_S = 15                         # after schtasks /Run: the task must be Running by then
RUN_TRIES = 2                         # /Run attempts before starting the process directly
CONFIRM_S = 600                       # the new daemon, while alive, has this long to register
DEAD_GRACE_S = 5                      # a started daemon gone this long (no newer pid): roll back
NETWORK_GRACE_S = 600                 # extra wait while the network cannot be reached
PROBE_EVERY_S = 30
PIP_TIMEOUT_S = 600
POLL_S = 1.0
RETRIES = 10                          # Windows: a reader or writer briefly holds the file
DETACHED = 0x00000008 | 0x00000200 | 0x08000000   # detached, new group, no window


def retry(action, attempts: int = RETRIES, sleep=time.sleep):
    """Run ``action``; a PermissionError (Windows: file open elsewhere) is tried again."""
    for attempt in range(attempts):
        try:
            return action()
        except PermissionError:
            if attempt == attempts - 1:
                raise
            sleep(0.05 * (attempt + 1))


def read(path: Path) -> dict:
    try:
        return json.loads(retry(lambda: path.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return {}


def write(path: Path, data: dict) -> None:
    """Atomically, with a temporary name of this process's own (two writers never share one)."""
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    try:
        retry(lambda: os.replace(tmp, path))
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass


def same_file(a: Path, b: Path) -> bool:
    """Same content (cheap size check first)."""
    try:
        if a.stat().st_size != b.stat().st_size:
            return False
        with open(a, "rb") as fa, open(b, "rb") as fb:
            while True:
                x, y = fa.read(1 << 16), fb.read(1 << 16)
                if x != y:
                    return False
                if not x:
                    return True
    except OSError:
        return False


def replace_file(source: Path, target: Path) -> str:
    """Copy ``source`` over ``target`` atomically: a temporary file beside it, then
    os.replace. A target Windows keeps locked (a running exe) is renamed aside to
    NAME.old first, which Windows allows. "same", "replaced" or "renamed"; raises
    OSError when even that fails."""
    if target.exists() and same_file(source, target):
        return "same"
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{os.getpid()}.new")
    shutil.copy2(source, tmp)
    try:
        try:
            retry(lambda: os.replace(tmp, target), attempts=3)
            return "replaced"
        except PermissionError:
            aside = target.with_name(target.name + ".old")
            try:
                aside.unlink()
            except OSError:
                pass
            os.rename(target, aside)
            os.replace(tmp, target)
            return "renamed"
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass


def alive(pid: int) -> bool:
    if not pid:
        return False
    if os.name == "nt":
        import ctypes
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x1000, False, pid)   # QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
            return code.value == 259                        # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def wait_gone(pid: int, seconds: float, sleep=time.sleep, is_alive=alive) -> bool:
    deadline = time.monotonic() + seconds
    while is_alive(pid):
        if time.monotonic() >= deadline:
            return False
        sleep(0.2)
    return True


def kill(pid: int) -> None:
    if not pid or not alive(pid):
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(pid), "/F", "/T"],
                       capture_output=True, creationflags=0x08000000)
    else:
        os.kill(pid, 9)


def _quiet(argv: list[str]) -> int:
    try:
        return subprocess.run(argv, capture_output=True, timeout=30,
                              creationflags=0x08000000 if os.name == "nt" else 0).returncode
    except (OSError, subprocess.TimeoutExpired):
        return -1


def task_exists() -> bool:
    if os.name == "nt":
        return _quiet(["schtasks", "/Query", "/TN", TASK_NAME]) == 0
    return _quiet(["systemctl", "cat", SYSTEMD_UNIT]) == 0


def stop_daemon(pid: int) -> None:
    """End a daemon that failed; under systemd stop the unit so it is not restarted."""
    if os.name != "nt" and task_exists():
        _quiet(["systemctl", "stop", SYSTEMD_UNIT])
    kill(pid)


def task_state() -> str:
    """The autostart task's state: Running/Ready/Disabled... (Windows), active/
    activating/inactive/failed (systemd); "" when unknown."""
    try:
        if os.name == "nt":
            out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                                  f"(Get-ScheduledTask -TaskName '{TASK_NAME}').State"],
                                 capture_output=True, text=True, timeout=30, errors="replace",
                                 creationflags=0x08000000).stdout.strip()
        else:
            out = subprocess.run(["systemctl", "is-active", SYSTEMD_UNIT],
                                 capture_output=True, text=True, timeout=15).stdout.strip()
        return out.splitlines()[-1].strip() if out else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def task_running() -> bool:
    return task_state() in ("Running", "active", "activating")


_started = None      # the Popen of a daemon this helper started itself (its exit code)
_state_file = None   # set by run(): launch() also accepts the new daemon's started_pid
_launch = {}         # how the last launch went (shown in last_rollback)


def _came_up() -> bool:
    if task_running():
        return True
    return bool(_state_file is not None and read(_state_file).get("started_pid"))


def launch(state: dict, sleep=time.sleep) -> str:
    """Start the daemon again: through its autostart task when there is one.

    schtasks /Run answers 0 even when the task ignores it (MultipleInstances
    IgnoreNew while Task Scheduler still counts the old daemon as running), so
    the task must show Running within VERIFY_S; else /Run again, then start
    the process directly."""
    global _started
    _started = None
    _launch.clear()
    if task_exists():
        argv = (["schtasks", "/Run", "/TN", TASK_NAME] if os.name == "nt"
                else ["systemctl", "start", SYSTEMD_UNIT])
        for attempt in range(1, RUN_TRIES + 1):
            _launch.update(launch_via="task", run_tries=attempt)
            if _quiet(argv) == 0:
                deadline = time.monotonic() + VERIFY_S
                while True:
                    if _came_up():
                        _launch["task_state"] = task_state()
                        return "task"
                    if time.monotonic() >= deadline:
                        break
                    sleep(POLL_S)
            else:
                sleep(POLL_S)
        _launch["task_state"] = task_state()
    _launch["launch_via"] = "process"
    flags = DETACHED if os.name == "nt" else 0
    _started = subprocess.Popen(state["argv"], cwd=state["program_dir"], creationflags=flags,
                     start_new_session=os.name != "nt", stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, close_fds=True)
    return "process"


def restore(state: dict) -> list[str]:
    """Put the backed-up files back and remove the ones the update added."""
    program, backup = Path(state["program_dir"]), Path(state["backup_dir"])
    problems = []
    for rel in state.get("created", []):
        try:
            (program / rel).unlink(missing_ok=True)
        except OSError as exc:
            problems.append(f"{rel}: {exc}")
    for path in sorted(backup.rglob("*")):
        if path.is_file() and path != backup / FREEZE_FILE:
            rel = path.relative_to(backup)
            try:
                replace_file(path, program / rel)
            except OSError as exc:
                problems.append(f"{rel}: {exc}")
    return problems


# --- dependencies ------------------------------------------------------------

FREEZE_FILE = "pip-freeze.txt"        # in the backup folder, never copied back


def _pip(python: str, args: list[str], timeout: float = PIP_TIMEOUT_S):
    try:
        return subprocess.run([python, "-m", "pip", *args, "--disable-pip-version-check"],
                              capture_output=True, text=True, timeout=timeout,
                              encoding="utf-8", errors="replace",
                              creationflags=0x08000000 if os.name == "nt" else 0)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return subprocess.CompletedProcess(args, -1, "", str(exc))


def install_deps(state: dict, pip=_pip) -> str:
    """The new requirements, installed now that the old daemon is gone; "" or the error."""
    deps = state.get("deps") or {}
    if not deps:
        return ""
    python, backup = deps["python"], Path(state["backup_dir"])
    frozen = pip(python, ["freeze"])
    if frozen.returncode == 0:
        # Pinned lines only: local paths and editable installs cannot be reinstalled.
        lines = [line for line in frozen.stdout.splitlines()
                 if "==" in line and not line.startswith("-e") and " @ " not in line]
        backup.mkdir(parents=True, exist_ok=True)
        (backup / FREEZE_FILE).write_text("\n".join(lines) + "\n", encoding="utf-8")
    done = pip(python, ["install", "--no-warn-script-location", "-r", deps["requirements"]])
    if done.returncode != 0:
        return "installing the new dependencies failed: " + (done.stderr or done.stdout)[-800:]
    return ""


def restore_deps(state: dict, pip=_pip) -> list[str]:
    """Back to the versions pip had before the update (best effort)."""
    deps = state.get("deps") or {}
    frozen = Path(state.get("backup_dir") or ".") / FREEZE_FILE
    if not deps or not frozen.is_file():
        return []
    done = pip(deps["python"], ["install", "--no-warn-script-location", "-r", str(frozen)])
    return [] if done.returncode == 0 else ["dependencies: " + (done.stderr or done.stdout)[-300:]]


def reachable(probe, timeout: float = 5.0) -> bool:
    """Can this computer open a TCP connection to [host, port] (no probe: assume yes)."""
    if not probe:
        return True
    try:
        socket.create_connection((probe[0], int(probe[1])), timeout=timeout).close()
        return True
    except (OSError, ValueError, IndexError):
        return False


def wait_for(state_file: Path, test, seconds: float, sleep=time.sleep) -> dict | None:
    deadline = time.monotonic() + seconds
    while True:
        state = read(state_file)
        if test(state):
            return state
        if time.monotonic() >= deadline:
            return None
        sleep(POLL_S)


def watch(state_file: Path, seconds: float, sleep=time.sleep, is_alive=None,
          is_reachable=None, clock=time.monotonic) -> tuple[str, str]:
    """Wait for the started daemon to confirm: ("confirmed", "") or ("failed", reason).

    A daemon that exits (and no newer one has written its pid) fails at once;
    one that is alive gets ``seconds``, and up to NETWORK_GRACE_S more while
    the network cannot be reached."""
    is_alive = is_alive or alive
    is_reachable = is_reachable or reachable
    deadline = clock() + seconds
    hard_deadline = deadline + NETWORK_GRACE_S
    dead_since = None
    while True:
        state = read(state_file)
        if state.get("state") == "confirmed":
            return "confirmed", ""
        pid = int(state.get("started_pid") or 0)
        now = clock()
        if pid and not is_alive(pid):
            dead_since = now if dead_since is None else dead_since
            if now - dead_since >= DEAD_GRACE_S:
                return "failed", "the new version exited before it connected to Muse"
        else:
            dead_since = None
        if now >= deadline:
            if read(state_file).get("state") == "confirmed":     # confirmed just now
                return "confirmed", ""
            if now < hard_deadline and pid and is_alive(pid) \
                    and not is_reachable(state.get("probe")):
                deadline = min(now + PROBE_EVERY_S, hard_deadline)    # not its fault: wait
                continue
            return "failed", "the new version did not connect to Muse in time"
        sleep(POLL_S)


# --- why it failed ------------------------------------------------------------

LOG_TAIL_LINES = 20
LOG_LINE_CHARS = 300


def exit_code() -> int | None:
    """The failed daemon's exit code: from the process this helper started, else
    the autostart task's last result; None when it is still running or unknown."""
    if _started is not None:
        return _started.poll()
    try:
        if os.name == "nt":
            # Locale-independent (schtasks prints translated column names).
            out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                                  f"(Get-ScheduledTaskInfo -TaskName '{TASK_NAME}').LastTaskResult"],
                                 capture_output=True, text=True, timeout=30, errors="replace",
                                 creationflags=0x08000000).stdout.strip()
            return int(out) if out.lstrip("-").isdigit() else None
        out = subprocess.run(["systemctl", "show", "-p", "ExecMainStatus", "--value", SYSTEMD_UNIT],
                             capture_output=True, text=True, timeout=15).stdout.strip()
        return int(out) if out else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def log_tail(path, lines: int = LOG_TAIL_LINES) -> list[str]:
    """The last lines of the daemon's log (what the new version said before it failed)."""
    if not path:
        return []
    try:
        with open(path, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - 64 * 1024))
            text = handle.read().decode("utf-8", "replace")
    except OSError:
        return []
    out = [line[:LOG_LINE_CHARS] for line in text.splitlines()[1 if size > 64 * 1024 else 0:] if line.strip()]
    return out[-lines:]


def failure(state: dict, kind: str, reason: str) -> dict:
    """What device.health shows about a rollback: kind, reason, exit code, log tail."""
    out = {"kind": kind, "reason": reason, "at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
           "from": state.get("from"), "to": state.get("to")}
    if _launch:
        out.update({k: v for k, v in _launch.items() if k != "task_state"})
        out["task_state_at_launch"] = _launch.get("task_state", "")
        out["task_state"] = task_state() if task_exists() else ""
    if kind in ("exited", "timeout", "not_started"):
        code = exit_code() if kind != "timeout" else None     # a timed-out one still runs
        if code is not None:
            out["exit_code"] = code
        tail = log_tail(state.get("log_file"))
        if tail:
            out["log_tail"] = tail
    return out


def roll_back(state_file: Path, reason: str, kind: str = "") -> str:
    state = read(state_file)
    if state.get("state") == "confirmed":
        return "confirmed"
    details = failure(state, kind or "failed", reason)      # before the old version logs again
    stop_daemon(int(state.get("started_pid") or 0))
    problems = restore(state) + restore_deps(state)
    state.update(state="rolled_back", reported=False, started_pid=None, reason=reason,
                 rollback=details)
    if problems:
        state["restore_problems"] = problems[:20]
        details["restore_problems"] = problems[:20]
    write(state_file, state)
    launch(state)
    return "rolled_back"


def still_starting() -> bool:
    """A daemon process is there (the task runs, or the one started directly lives)."""
    if _started is not None and _started.poll() is None:
        return True
    return task_running()


def run(state_file: Path, sleep=time.sleep) -> str:
    state = read(state_file)
    if not state:
        return "no state"
    if not wait_gone(int(state.get("old_pid") or 0), EXIT_WAIT_S, sleep):
        kill(int(state["old_pid"]))
    if state.get("state") == "applying":      # files were being replaced when it stopped
        return roll_back(state_file, "the update was interrupted while replacing files", "interrupted")
    problem = install_deps(state)
    if problem:
        return roll_back(state_file, problem, "dependencies")
    global _state_file
    _state_file = state_file
    launch(state)       # the new daemon writes to the state file from here on
    up = lambda s: s.get("started_pid") or s.get("state") == "confirmed"     # noqa: E731
    started = wait_for(state_file, up, START_WAIT_S, sleep)
    if started is None and still_starting():
        # A process is there but slow to get going (a slow disk, antivirus): more time.
        started = wait_for(state_file, up, max(0, START_WAIT_RUNNING_S - START_WAIT_S), sleep)
    if started is None:
        waited = START_WAIT_RUNNING_S if still_starting() else START_WAIT_S
        return roll_back(state_file, f"the new version did not start within {waited} s",
                         "not_started")
    outcome, reason = watch(state_file, float(state.get("confirm_s") or CONFIRM_S), sleep)
    if outcome == "confirmed":
        return "confirmed"
    return roll_back(state_file, reason, "exited" if "exited" in reason else "timeout")


if __name__ == "__main__":
    sys.exit(0 if run(Path(sys.argv[1])) == "confirmed" else 1)
