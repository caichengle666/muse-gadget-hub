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

Coming up means a NEW daemon wrote ``started_pid`` (not the old pid, and alive).
The autostart task showing Running is not enough: children the old daemon
left behind (a browser it started) keep the task Running, and with
MultipleInstances IgnoreNew Task Scheduler then ignores /Run. Such
leftovers are ended (never this helper or what it started) and the daemon
is started again. A rollback's launch is checked the same way.

pip: one at a time across processes. ``pip.lock`` in the state dir names the
process running pip; the daemon's background OCR install takes it too.

Timing: the new daemon gets ``confirm_s`` (10 minutes) to register while
it is alive; if it exits first the old version is put back at once. At
the deadline, a network that cannot be reached is not the new version's
fault, so it gets up to ``NETWORK_GRACE_S`` more.
"""

from __future__ import annotations

import datetime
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


# --- processes -----------------------------------------------------------------

def process_table() -> dict:
    """{pid: parent pid} of every process (psutil when installed, else the OS)."""
    try:
        import psutil
        return {p.info["pid"]: int(p.info.get("ppid") or 0)
                for p in psutil.process_iter(["pid", "ppid"])}
    except Exception:
        pass
    table = {}
    if os.name == "nt":
        try:
            out = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command",
                 "Get-CimInstance Win32_Process | ForEach-Object "
                 "{ \"$($_.ProcessId) $($_.ParentProcessId)\" }"],
                capture_output=True, text=True, timeout=30, errors="replace",
                creationflags=0x08000000).stdout
        except (OSError, subprocess.SubprocessError):
            return {}
        for line in out.splitlines():
            parts = line.split()
            if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
                table[int(parts[0])] = int(parts[1])
        return table
    try:
        entries = os.listdir("/proc")
    except OSError:
        return {}
    for entry in entries:
        if entry.isdigit():
            try:
                with open(f"/proc/{entry}/stat", "rb") as handle:
                    stat = handle.read().decode("utf-8", "replace")
                table[int(entry)] = int(stat.rsplit(")", 1)[1].split()[1])
            except (OSError, IndexError, ValueError):
                pass
    return table


def descendants(pid: int, table: dict, skip=()) -> list:
    """Children, grandchildren... of ``pid`` (parents first); a pid in ``skip``
    and everything under it is left out."""
    children = {}
    for child, parent in table.items():
        if child != parent:
            children.setdefault(parent, []).append(child)
    out, queue, seen = [], list(children.get(pid, [])), {pid}
    while queue:
        child = queue.pop(0)
        if child in seen or child in skip:
            continue
        seen.add(child)
        out.append(child)
        queue.extend(children.get(child, []))
    return out


def tree(pid: int, table: dict | None = None) -> list:
    """``pid`` (when alive) and its descendants. This helper, and everything it
    started (pip, a daemon it launched), is never in it, even though the helper
    itself is a child of the old daemon."""
    me = os.getpid()
    if not pid or pid == me:
        return []
    table = process_table() if table is None else table
    return ([pid] if alive(pid) else []) + descendants(pid, table, skip={me})


def leftovers(pid: int, table: dict | None = None) -> list:
    """What is still running of an old daemon: itself, or children it left behind."""
    return [p for p in tree(pid, table) if alive(p)]


def _terminate(pid: int) -> None:
    """One process (no /T: that could reach this helper, a child of the old daemon)."""
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True,
                           timeout=30, creationflags=0x08000000)
        else:
            os.kill(pid, 9)
    except (OSError, subprocess.SubprocessError):
        pass


def kill(pid: int) -> list:
    """End ``pid`` and the processes it started, never this helper or its own children.
    The killed pids."""
    if not pid:
        return []
    victims = tree(pid)
    for victim in victims[:1] + victims[:0:-1]:     # the parent first, then deepest first
        _terminate(victim)
    return victims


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


def end_task() -> None:
    """Stop the autostart task's instance (one Task Scheduler still counts as running)."""
    _quiet(["schtasks", "/End", "/TN", TASK_NAME] if os.name == "nt"
           else ["systemctl", "stop", SYSTEMD_UNIT])


_started = None      # the Popen of a daemon this helper started itself (its exit code)
_state_file = None   # set by run() and roll_back(): where a new daemon writes started_pid
_launch = {}         # how the last launch went (shown in last_rollback)
_old = 0             # the daemon that ran before the launch (its leftovers block the task)


def _poll(test, seconds: float, sleep=time.sleep):
    """``test()`` every POLL_S for ``seconds`` (counted in polls); its first true answer."""
    polls = max(0, int(seconds / POLL_S)) + 1
    for n in range(polls):
        found = test()
        if found:
            return found
        if n < polls - 1:
            sleep(POLL_S)
    return None


def excluded(state: dict) -> set:
    """Pids that are not a new daemon: the old one and any that already failed."""
    pids = {int(state.get("old_pid") or 0), *(int(p) for p in state.get("failed_pids") or [])}
    return pids - {0}


def new_pid(exclude=(), is_alive=None) -> int:
    """A NEW daemon's started_pid (not excluded, not this helper, alive); 0 when none."""
    if _state_file is None:
        return 0
    pid = int(read(_state_file).get("started_pid") or 0)
    if not pid or pid in exclude or pid == os.getpid():
        return 0
    return pid if (is_alive or alive)(pid) else 0


def _came_up(exclude=()) -> bool:
    """Only a new daemon's pid counts: a Running task may be the old one's leftovers."""
    return bool(new_pid(exclude))


def clear_leftovers(old_pid: int, extra=()) -> list:
    """End the autostart task's instance and what the old daemon left running."""
    end_task()
    killed = []
    for pid in (old_pid, *extra):
        killed += (kill(pid) or []) if pid else []
    return killed


def start_process(state: dict) -> str:
    global _started
    _launch["launch_via"] = "process"
    flags = DETACHED if os.name == "nt" else 0
    _started = subprocess.Popen(state["argv"], cwd=state["program_dir"], creationflags=flags,
                     start_new_session=os.name != "nt", stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, close_fds=True)
    return "process"


def launch(state: dict, sleep=time.sleep) -> str:
    """Start the daemon again: through its autostart task when there is one.

    schtasks /Run answers 0 even when the task ignores it (MultipleInstances
    IgnoreNew while Task Scheduler still counts the old daemon, or children it
    left behind, as running), so a NEW started_pid must appear within VERIFY_S.
    A task Running only because of the old daemon's leftovers is ended, the
    leftovers killed, and /Run tried again; then the process is started directly.
    A task Running with no leftovers is a new daemon slow to start: "task", and
    the caller waits for its pid."""
    global _started, _old
    _started = None
    _launch.clear()
    exclude = excluded(state)
    _old = int(state.get("old_pid") or 0)
    if task_exists():
        argv = (["schtasks", "/Run", "/TN", TASK_NAME] if os.name == "nt"
                else ["systemctl", "start", SYSTEMD_UNIT])
        for attempt in range(1, RUN_TRIES + 1):
            _launch.update(launch_via="task", run_tries=attempt)
            if _quiet(argv) == 0:
                if _poll(lambda: _came_up(exclude), VERIFY_S, sleep):
                    _launch["task_state"] = task_state()
                    return "task"
                if task_running():
                    left = [p for pid in exclude for p in leftovers(pid)]
                    if not left:
                        _launch["task_state"] = task_state()
                        return "task"
                    _launch["leftovers_ended"] = _launch.get("leftovers_ended", 0) + len(left)
                    clear_leftovers(0, extra=sorted(exclude))
            else:
                sleep(POLL_S)
        _launch["task_state"] = task_state()
        if task_running():          # still held by something of the old daemon
            clear_leftovers(0, extra=sorted(exclude))
    return start_process(state)


BACKUP_LIST = "backed-up.txt"         # in the backup folder: the files fully backed up
PART_SUFFIX = ".part"


def start_backup(backup: Path) -> None:
    """A new, empty backup folder whose list says nothing is backed up yet."""
    if backup.exists():
        shutil.rmtree(backup)
    backup.mkdir(parents=True)
    (backup / BACKUP_LIST).write_text("", encoding="utf-8")


def backup_file(source: Path, backup: Path, rel: str) -> None:
    """Copy ``source`` to backup/rel through a temporary file and os.replace, then
    add rel to the list. A copy cut short (disk full) leaves nothing behind and
    is not listed, so restore never puts a partial file back."""
    target = backup / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{os.getpid()}{PART_SUFFIX}")
    try:
        shutil.copy2(source, tmp)
        os.replace(tmp, target)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    with open(backup / BACKUP_LIST, "a", encoding="utf-8") as handle:
        handle.write(Path(rel).as_posix() + "\n")
        handle.flush()
        os.fsync(handle.fileno())


def backed_up(backup: Path) -> list | None:
    """The files fully backed up (a last line cut short is not one); None for a
    backup without a list (an older version made it: every file in it counts)."""
    try:
        text = (backup / BACKUP_LIST).read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError:
        return []
    lines = text.split("\n")[:-1]          # complete lines only
    return list(dict.fromkeys(line for line in lines if line.strip()))


def restore(state: dict) -> list[str]:
    """Put the fully backed-up files back and remove the ones the update added."""
    program, backup = Path(state["program_dir"]), Path(state["backup_dir"])
    problems = []
    for rel in state.get("created", []):
        try:
            (program / rel).unlink(missing_ok=True)
        except OSError as exc:
            problems.append(f"{rel}: {exc}")
    listed = backed_up(backup)
    if listed is None:
        listed = [p.relative_to(backup).as_posix() for p in sorted(backup.rglob("*"))
                  if p.is_file() and p.name not in (FREEZE_FILE, BACKUP_LIST)
                  and not p.name.endswith(PART_SUFFIX)]
    for rel in listed:
        source = backup / rel
        if not source.is_file():
            problems.append(f"{rel}: its backup is missing")
            continue
        try:
            replace_file(source, program / rel)
        except OSError as exc:
            problems.append(f"{rel}: {exc}")
    return problems


INTERRUPTED = "the update was interrupted while replacing files"


def _now() -> str:
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def recover_applying(state_file: Path, is_alive=None) -> dict | None:
    """An update cut off while it replaced files (its process is gone): put the
    backup back and mark it rolled back. The new state, or None when there was
    nothing to undo. Standard library only: the daemon calls it before it
    imports anything else of the program."""
    state = read(state_file)
    if state.get("state") != "applying":
        return None
    pid = int(state.get("pid") or 0)
    if pid != os.getpid() and (is_alive or alive)(pid):
        return None             # still being applied
    problems = restore(state)
    details = {"kind": "interrupted", "at": _now(), "reason": INTERRUPTED,
               "from": state.get("from"), "to": state.get("to")}
    state.update(state="rolled_back", reported=False, reason=INTERRUPTED, rollback=details,
                 started_pid=None)
    if problems:
        state["restore_problems"] = problems[:20]
        details["restore_problems"] = problems[:20]
    write(state_file, state)
    return state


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


PIP_LOCK = "pip.lock"                 # in the state dir: who runs pip now
PIP_LOCK_STALE_S = 2700               # 45 min: a lock this old is left over
PIP_LOCK_WAIT_S = 600                 # the helper waits this long for another pip


def _lock_file(lock_dir) -> Path:
    return Path(lock_dir) / PIP_LOCK


def pip_lock_holder(lock_dir, now=time.time, is_alive=None) -> dict:
    """The live holder of pip.lock ({"pid", "pip", "at", "by"}); {} when free or stale."""
    path = _lock_file(lock_dir)
    try:
        data = json.loads(path.read_text(encoding="utf-8") or "{}")
        mtime = path.stat().st_mtime
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        data, mtime = {}, now()
    try:
        at = float(data.get("at") or mtime)
    except (TypeError, ValueError):
        at = mtime
    is_alive = is_alive or alive
    if now() - at > PIP_LOCK_STALE_S:
        return {}
    if not any(is_alive(int(data.get(k) or 0)) for k in ("pid", "pip")):
        return {}
    return data


def pip_lock_take(lock_dir, by: str, now=time.time, is_alive=None) -> bool:
    """Take pip.lock for this process (an O_EXCL file; a stale one is taken over)."""
    path = _lock_file(lock_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    for _ in range(3):
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            if pip_lock_holder(lock_dir, now, is_alive):
                return False
            try:
                path.unlink()
            except FileNotFoundError:
                pass
            except OSError:
                return False
            continue
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            json.dump({"pid": os.getpid(), "at": now(), "by": by}, out)
        return True
    return False


def pip_lock_note(lock_dir, pip_pid: int) -> None:
    """Record the pip process itself: it outlives a daemon restarted meanwhile."""
    path = _lock_file(lock_dir)
    data = read(path)
    if int(data.get("pid") or 0) == os.getpid():
        data["pip"] = pip_pid
        write(path, data)


def pip_lock_release(lock_dir) -> None:
    path = _lock_file(lock_dir)
    if int(read(path).get("pid") or 0) == os.getpid():
        try:
            path.unlink()
        except OSError:
            pass


def pip_lock_wait(lock_dir, by: str, seconds: float, sleep=time.sleep) -> bool:
    return bool(_poll(lambda: pip_lock_take(lock_dir, by), seconds, sleep))


def _with_pip_lock(lock_dir, by: str, action, sleep=time.sleep):
    """``action()`` holding pip.lock. Another pip (the daemon's optional OCR
    install, retried at a later start) gets PIP_LOCK_WAIT_S, then that pip
    process is ended and the lock taken over."""
    if lock_dir is None:
        return action()
    if not pip_lock_wait(lock_dir, by, PIP_LOCK_WAIT_S, sleep):
        pid = int(pip_lock_holder(lock_dir).get("pip") or 0)
        if pid and pid != os.getpid():
            kill(pid)          # the pip only: never the daemon that started it
        try:
            _lock_file(lock_dir).unlink()
        except OSError:
            pass
        pip_lock_take(lock_dir, by)
    try:
        return action()
    finally:
        pip_lock_release(lock_dir)


def install_deps(state: dict, pip=_pip, lock_dir=None, sleep=time.sleep) -> str:
    """The new requirements, installed now that the old daemon is gone; "" or the error."""
    deps = state.get("deps") or {}
    if not deps:
        return ""
    return _with_pip_lock(lock_dir, "update", lambda: _install_deps(state, deps, pip), sleep)


def _install_deps(state: dict, deps: dict, pip) -> str:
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


def restore_deps(state: dict, pip=_pip, lock_dir=None, sleep=time.sleep) -> list[str]:
    """Back to the versions pip had before the update (best effort)."""
    deps = state.get("deps") or {}
    frozen = Path(state.get("backup_dir") or ".") / FREEZE_FILE
    if not deps or not frozen.is_file():
        return []
    done = _with_pip_lock(lock_dir, "update", lambda: pip(
        deps["python"], ["install", "--no-warn-script-location", "-r", str(frozen)]), sleep)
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


def roll_back(state_file: Path, reason: str, kind: str = "", sleep=time.sleep) -> str:
    global _state_file
    _state_file = state_file
    state = read(state_file)
    if state.get("state") == "confirmed":
        return "confirmed"
    details = failure(state, kind or "failed", reason)      # before the old version logs again
    failed = int(state.get("started_pid") or 0)
    stop_daemon(failed)
    problems = restore(state) + restore_deps(state, lock_dir=state_file.parent, sleep=sleep)
    state.update(state="rolled_back", reported=False, started_pid=None, reason=reason,
                 rollback=details,
                 failed_pids=sorted({*(int(p) for p in state.get("failed_pids") or []), failed} - {0}))
    if problems:
        state["restore_problems"] = problems[:20]
        details["restore_problems"] = problems[:20]
    write(state_file, state)
    relaunch(state_file, state, sleep)
    return "rolled_back"


def relaunch(state_file: Path, state: dict, sleep=time.sleep) -> bool:
    """Start the restored version and check, like the update's own launch, that a
    NEW daemon wrote its pid: the task showing Running is not enough. Recorded
    as ``relaunch`` in the state; True when it came up."""
    exclude = excluded(state)
    via = launch(state)
    pid = _poll(lambda: new_pid(exclude), START_WAIT_S, sleep)
    if not pid and via == "task":
        if still_starting():
            pid = _poll(lambda: new_pid(exclude), max(0, START_WAIT_RUNNING_S - START_WAIT_S), sleep)
        if not pid:     # the task never brought it up: clear what holds it, start it directly
            clear_leftovers(0, extra=sorted(exclude))
            via = start_process(state)
            pid = _poll(lambda: new_pid(exclude), START_WAIT_S, sleep)
    outcome = {"via": via, "came_up": bool(pid), "at": _now()}
    if pid:
        outcome["pid"] = pid
    current = read(state_file) or state
    current["relaunch"] = outcome
    write(state_file, current)
    return bool(pid)


LAUNCH_FILE = "update-launch.json"     # beside the state: how the update's new daemon was started


def record_launch(state_file: Path, state: dict, started: dict) -> None:
    """How the new version came up (task or direct, /Run tries, leftovers ended, its pid),
    in a file of its own: the new daemon writes the state file from here on."""
    record = {**_launch, "came_up": True, "to": state.get("to"), "at": _now()}
    pid = int((started or {}).get("started_pid") or 0)
    if pid:
        record["pid"] = pid
    try:
        write(state_file.with_name(LAUNCH_FILE), record)
    except OSError:
        pass


def still_starting() -> bool:
    """A NEW daemon process is there: the one started directly lives, or the task
    runs while nothing of the old daemon does (its leftovers keep a task Running)."""
    if _started is not None and _started.poll() is None:
        return True
    if not task_running():
        return False
    return not leftovers(_old)


def run(state_file: Path, sleep=time.sleep) -> str:
    state = read(state_file)
    if not state:
        return "no state"
    global _state_file
    _state_file = state_file
    if not wait_gone(int(state.get("old_pid") or 0), EXIT_WAIT_S, sleep):
        kill(int(state["old_pid"]))
    if state.get("state") == "applying":      # files were being replaced when it stopped
        return roll_back(state_file, INTERRUPTED, "interrupted", sleep=sleep)
    problem = install_deps(state, lock_dir=state_file.parent, sleep=sleep)
    if problem:
        return roll_back(state_file, problem, "dependencies", sleep=sleep)
    launch(state)       # the new daemon writes to the state file from here on
    exclude = excluded(state)

    def up(s):
        pid = int(s.get("started_pid") or 0)
        return (pid and pid not in exclude) or s.get("state") == "confirmed"
    started = wait_for(state_file, up, START_WAIT_S, sleep)
    if started is None and still_starting():
        # A process is there but slow to get going (a slow disk, antivirus): more time.
        started = wait_for(state_file, up, max(0, START_WAIT_RUNNING_S - START_WAIT_S), sleep)
    if started is None:
        waited = START_WAIT_RUNNING_S if still_starting() else START_WAIT_S
        return roll_back(state_file, f"the new version did not start within {waited} s",
                         "not_started", sleep=sleep)
    record_launch(state_file, state, started)
    outcome, reason = watch(state_file, float(state.get("confirm_s") or CONFIRM_S), sleep)
    if outcome == "confirmed":
        return "confirmed"
    return roll_back(state_file, reason, "exited" if "exited" in reason else "timeout", sleep=sleep)


if __name__ == "__main__":
    sys.exit(0 if run(Path(sys.argv[1])) == "confirmed" else 1)
