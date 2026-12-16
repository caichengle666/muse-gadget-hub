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
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

TASK_NAME = "MuseGadgetWin"           # Windows autostart task
SYSTEMD_UNIT = "muse-gadget.service"   # Linux autostart (system unit, root)
EXIT_WAIT_S = 30
START_WAIT_S = 60
POLL_S = 1.0
DETACHED = 0x00000008 | 0x00000200 | 0x08000000   # detached, new group, no window


def read(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def write(path: Path, data: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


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


def launch(state: dict) -> str:
    """Start the daemon again: through its autostart task when there is one."""
    if task_exists():
        argv = (["schtasks", "/Run", "/TN", TASK_NAME] if os.name == "nt"
                else ["systemctl", "start", SYSTEMD_UNIT])
        if _quiet(argv) == 0:
            return "task"
    flags = DETACHED if os.name == "nt" else 0
    subprocess.Popen(state["argv"], cwd=state["program_dir"], creationflags=flags,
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
        if path.is_file():
            rel = path.relative_to(backup)
            target = program / rel
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, target)
            except OSError as exc:
                problems.append(f"{rel}: {exc}")
    return problems


def wait_for(state_file: Path, test, seconds: float, sleep=time.sleep) -> dict | None:
    deadline = time.monotonic() + seconds
    while True:
        state = read(state_file)
        if test(state):
            return state
        if time.monotonic() >= deadline:
            return None
        sleep(POLL_S)


def run(state_file: Path, sleep=time.sleep) -> str:
    state = read(state_file)
    if not state:
        return "no state"
    if not wait_gone(int(state.get("old_pid") or 0), EXIT_WAIT_S, sleep):
        kill(int(state["old_pid"]))
    launch(state)       # the new daemon writes to the state file from here on
    started = wait_for(state_file, lambda s: s.get("started_pid"), START_WAIT_S, sleep)
    if started is not None:
        confirmed = wait_for(state_file, lambda s: s.get("state") == "confirmed",
                             float(state.get("confirm_s") or 120), sleep)
        if confirmed is not None:
            return "confirmed"
    state = read(state_file)
    stop_daemon(int(state.get("started_pid") or 0))
    problems = restore(state)
    state.update(state="rolled_back", reported=False, started_pid=None,
                 reason=("the new version did not start" if started is None
                         else "the new version did not connect to Muse in time"))
    if problems:
        state["restore_problems"] = problems[:20]
    write(state_file, state)
    launch(state)
    return "rolled_back"


if __name__ == "__main__":
    sys.exit(0 if run(Path(sys.argv[1])) == "confirmed" else 1)
