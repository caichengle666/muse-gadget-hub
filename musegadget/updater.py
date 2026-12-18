"""``device.update``: update this program from its GitHub releases.

Only published releases count (not every commit). An update downloads
the release zip, checks its size (and sha256 when GitHub gives one),
unpacks it aside, loads it once in a separate Python to catch a broken
release, installs changed dependencies, backs up the files it replaces,
copies the new ones in and restarts. The owner's files (proxy.txt next
to the program; commands, templates, routines, tokens in the state dir)
are never touched.

The restart is watched by ``update_helper.py``, copied out of the old
version first: it starts the daemon again (through the autostart task
when there is one) and, if the new version does not connect to Muse in
time, puts the backup back and starts the old one. Either way the
daemon tells Muse what happened once it is connected again.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

from musegadget import __version__, config, network

log = logging.getLogger(__name__)

REPO = os.environ.get("MUSE_GADGET_UPDATE_REPO", "caichengle666/muse-gadget-hub")
# One package for every platform, released under each platform's name; hub is the
# name 0.2.3 releases used. Any of them will do, this platform's first.
ASSETS = ("muse-gadget-linux.zip", "muse-gadget-windows.zip", "muse-gadget-hub.zip")
if os.name == "nt":
    ASSETS = ASSETS[1:2] + ASSETS[:1] + ASSETS[2:]
ASSET = ASSETS[0]
API = "https://api.github.com/repos/{repo}/releases/{which}"
STATE_FILE = "update.json"
WORK_DIR = "update"
MANAGED_DIRS = ("musegadget", "tests")     # stale files here are removed
KEEP = {"proxy.txt"}                        # never written, even if a zip had it
MAX_DOWNLOAD = 200 * 1024 * 1024
CONFIRM_S = 120
RESTART_DELAY_S = 2.0
NOTES_CHARS = 1500
HTTP_TIMEOUT_S = 30

SPECS = {
    "device.update": {
        "description": (
            "Update this program to its newest GitHub release and restart (the link drops "
            "for about half a minute). check_only=true only reports current, latest and the "
            "release notes. If the new version does not connect within 2 minutes, the old "
            "one is put back and started; either way a chat message reports the outcome."
        ),
        "required": {},
        "optional": {
            "check_only": {"type": "boolean", "description": "Only report; change nothing."},
            "version": {"type": "string", "description": "A release tag (e.g. v0.2.0) instead of the newest."},
            "force": {"type": "boolean", "description": "Install even if it is not newer."},
        },
        "timeout_ms": 600_000,
    },
}


class UpdateError(Exception):
    """device.update could not be carried out."""


def program_dir() -> Path:
    return Path(__file__).resolve().parent.parent


def work_dir() -> Path:
    return config.state_dir() / WORK_DIR


def state_path() -> Path:
    return config.state_dir() / STATE_FILE


def version_tuple(text: str) -> tuple[int, ...]:
    numbers = re.findall(r"\d+", str(text or ""))
    if not numbers:
        raise UpdateError(f"not a version: {text!r}")
    return tuple(int(n) for n in numbers[:4])


def _get(url: str, accept: str = "application/vnd.github+json"):
    request = urllib.request.Request(url, headers={
        "Accept": accept, "User-Agent": f"muse-gadget-hub/{__version__}"})
    return network.opener().open(request, timeout=HTTP_TIMEOUT_S)


def fetch_release(version: str | None = None, get=_get, assets: tuple = ASSETS) -> dict:
    which = f"tags/{version}" if version else "latest"
    try:
        with get(API.format(repo=REPO, which=which)) as response:
            release = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise UpdateError(f"no release {version or '(none published)'} in {REPO}") from None
        raise UpdateError(f"GitHub answered {exc.code} for {REPO}") from None
    except (OSError, ValueError) as exc:
        raise UpdateError(f"could not reach GitHub: {exc}") from None
    by_name = {a.get("name"): a for a in release.get("assets") or []}
    asset = next((by_name[n] for n in assets if n in by_name), None)
    if asset is None:
        raise UpdateError(f"release {release.get('tag_name')} has no {assets[0]}")
    return {"tag": release.get("tag_name") or "", "name": release.get("name") or "",
            "notes": (release.get("body") or "")[:NOTES_CHARS],
            "published": release.get("published_at"), "url": asset["browser_download_url"],
            "size": int(asset.get("size") or 0), "digest": asset.get("digest") or ""}


def download(release: dict, target: Path, get=_get) -> Path:
    if release["size"] > MAX_DOWNLOAD:
        raise UpdateError("release zip is too large")
    target.parent.mkdir(parents=True, exist_ok=True)
    digest, size = hashlib.sha256(), 0
    try:
        with get(release["url"], accept="application/octet-stream") as response, \
                open(target, "wb") as out:
            while True:
                chunk = response.read(1 << 16)
                if not chunk:
                    break
                size += len(chunk)
                if size > MAX_DOWNLOAD:
                    raise UpdateError("release zip is too large")
                digest.update(chunk)
                out.write(chunk)
    except OSError as exc:
        raise UpdateError(f"download failed: {exc}") from None
    if release["size"] and size != release["size"]:
        raise UpdateError(f"download incomplete ({size} of {release['size']} bytes)")
    want = release["digest"]
    if want.startswith("sha256:") and digest.hexdigest() != want[7:].lower():
        raise UpdateError("download does not match the sha256 GitHub lists")
    return target


def unpack(zip_path: Path, staging: Path) -> list[str]:
    """Extract safely; the relative file names."""
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True)
    try:
        with zipfile.ZipFile(zip_path) as archive:
            names = []
            for info in archive.infolist():
                name = info.filename.replace("\\", "/")
                if info.is_dir():
                    continue
                parts = Path(name).parts
                if name.startswith("/") or ".." in parts or (parts and ":" in parts[0]):
                    raise UpdateError(f"unsafe path in zip: {name}")
                if Path(name).name in KEEP:
                    continue
                archive.extract(info, staging)
                if os.name != "nt" and (info.external_attr >> 16) & 0o111:
                    os.chmod(staging / name, 0o755)     # keep scripts runnable
                names.append(Path(name).as_posix())
    except zipfile.BadZipFile:
        raise UpdateError("the downloaded file is not a zip") from None
    for needed in ("windaemon.py", "musegadget/__init__.py", "musegadget/update_helper.py"):
        if needed not in names:
            raise UpdateError(f"the release zip has no {needed}")
    return names


def staged_version(staging: Path) -> str:
    text = (staging / "musegadget" / "__init__.py").read_text(encoding="utf-8")
    found = re.search(r'__version__\s*=\s*["\']([^"\']+)', text)
    if not found:
        raise UpdateError("the release has no __version__")
    return found.group(1)


def console_python() -> str:
    """python.exe beside the running interpreter (pythonw has no output)."""
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe" and (exe.parent / "python.exe").exists():
        return str(exe.parent / "python.exe")
    return str(exe)


def windowless_python() -> str:
    exe = Path(sys.executable)
    if os.name == "nt" and exe.name.lower() == "python.exe" and (exe.parent / "pythonw.exe").exists():
        return str(exe.parent / "pythonw.exe")
    return str(exe)


def _run(args: list[str], cwd: Path, timeout: float) -> subprocess.CompletedProcess:
    return subprocess.run(args, cwd=str(cwd), capture_output=True, text=True, timeout=timeout,
                          encoding="utf-8", errors="replace",
                          creationflags=0x08000000 if os.name == "nt" else 0)


def install_deps(staging: Path, current: Path, run=_run) -> bool:
    """pip install the new requirements when they changed; True if it ran."""
    new, old = staging / "requirements.txt", current / "requirements.txt"
    if not new.exists() or (old.exists() and new.read_bytes() == old.read_bytes()):
        return False
    done = run([console_python(), "-m", "pip", "install", "--disable-pip-version-check",
                "--no-warn-script-location", "-r", str(new)], staging, 600)
    if done.returncode != 0:
        raise UpdateError("installing the new dependencies failed: "
                          + (done.stderr or done.stdout)[-800:])
    return True


def smoke_test(staging: Path, run=_run) -> None:
    """Load the new version's modules in a separate Python."""
    code = ("import sys; sys.path.insert(0, '.'); "
            "import musegadget.executor, musegadget.service, musegadget.updater, windaemon")
    done = run([console_python(), "-c", code], staging, 120)
    if done.returncode != 0:
        raise UpdateError("the new version does not load: " + (done.stderr or done.stdout)[-800:])


def apply(staging: Path, names: list[str], program: Path, backup: Path) -> list[str]:
    """Copy the new files in, backing up what is replaced or removed; created files.

    Any failure puts everything back before raising."""
    if backup.exists():
        shutil.rmtree(backup)
    backup.mkdir(parents=True)
    new = set(names)
    stale = [p.relative_to(program).as_posix()
             for d in MANAGED_DIRS if (program / d).is_dir()
             for p in (program / d).rglob("*")
             if p.is_file() and "__pycache__" not in p.parts
             and p.relative_to(program).as_posix() not in new]
    created: list[str] = []
    try:
        for rel in names:
            target = program / rel
            if target.exists():
                _copy(target, backup / rel)
            else:
                created.append(rel)
            _copy(staging / rel, target)
        for rel in stale:
            _copy(program / rel, backup / rel)
            (program / rel).unlink()
    except OSError as exc:
        from musegadget import update_helper
        update_helper.restore({"program_dir": str(program), "backup_dir": str(backup),
                               "created": created})
        raise UpdateError(f"could not replace {exc.filename or 'a file'}: {exc.strerror or exc}"
                          " (nothing changed)") from None
    return created


def _copy(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)


def _now() -> str:
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def _write_state(data: dict) -> None:
    path = state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def read_state() -> dict:
    try:
        return json.loads(state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _restart_in_progress(state: dict) -> bool:
    """A pending update younger than the helper's whole wait (a stale one is ignored)."""
    if state.get("state") != "pending":
        return False
    try:
        at = datetime.datetime.fromisoformat(state["at"])
    except (KeyError, TypeError, ValueError):
        return False
    age = (datetime.datetime.now().astimezone() - at).total_seconds()
    return age < CONFIRM_S + 300


def restart_argv() -> list[str]:
    return [windowless_python(), str(program_dir() / "windaemon.py"), *sys.argv[1:]]


def update(params: dict, get=_get, run=_run, restart=None) -> dict:
    current = __version__
    release = fetch_release(params.get("version") or None, get)
    newer = version_tuple(release["tag"]) > version_tuple(current)
    out = {"current": current, "latest": release["tag"], "newer": newer,
           "published": release["published"], "notes": release["notes"]}
    if params.get("check_only"):
        return out
    if not newer and not params.get("force"):
        return {**out, "updated": False, "note": "already up to date"}
    if _restart_in_progress(read_state()):
        raise UpdateError("an update is already restarting")
    work = work_dir()
    staging = work / "staging"
    zip_path = download(release, work / ASSET, get)
    names = unpack(zip_path, staging)
    version = staged_version(staging)
    if version_tuple(version) != version_tuple(release["tag"]):
        raise UpdateError(f"release {release['tag']} contains version {version}")
    program = program_dir()
    deps = install_deps(staging, program, run)
    smoke_test(staging, run)
    helper = work / "update_helper.py"
    shutil.copy2(Path(__file__).with_name("update_helper.py"), helper)   # the working version
    backup = work / "backup"
    created = apply(staging, names, program, backup)
    state = {"state": "pending", "from": current, "to": version, "at": _now(),
             "old_pid": os.getpid(), "program_dir": str(program), "backup_dir": str(backup),
             "created": created, "argv": restart_argv(), "confirm_s": CONFIRM_S,
             "started_pid": None, "reported": False}
    _write_state(state)
    (restart or schedule_restart)(helper)
    log.info("update %s -> %s applied; restarting", current, version)
    return {**out, "updated": True, "to": version, "dependencies_installed": deps,
            "restarting_in_s": RESTART_DELAY_S}


def schedule_restart(helper: Path) -> None:
    """After the reply has gone out: start the helper, then end this process."""
    def go():
        args = [windowless_python(), str(helper), str(state_path())]
        flags = 0x00000008 | 0x00000200 | 0x08000000 if os.name == "nt" else 0
        # Break out of the autostart task's job so restarting the task cannot kill
        # the helper; a job that forbids it refuses, then start it inside.
        for extra in ((0x01000000, 0) if os.name == "nt" else (0,)):
            try:
                subprocess.Popen(args, cwd=str(helper.parent), creationflags=flags | extra,
                                 start_new_session=os.name != "nt", close_fds=True, stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                break
            except OSError:
                if not extra:
                    log.exception("could not start the update helper")
                    return      # keep running the new files only after a manual restart
        try:
            from musegadget import triggers
            triggers.stop_all()
        finally:
            logging.shutdown()
            os._exit(0)
    timer = threading.Timer(RESTART_DELAY_S, go)
    timer.daemon = True
    timer.start()


# ---------------------------------------------------------------------------
# Hooks the daemon calls
# ---------------------------------------------------------------------------

def on_start() -> None:
    """A pending update: record that the new version is running."""
    state = read_state()
    if state.get("state") == "pending" and state.get("to") == __version__:
        state["started_pid"] = os.getpid()
        _write_state(state)


_report_lock = threading.Lock()     # several accounts register at once


def on_registered(send=None) -> None:
    """Connected to Muse: confirm a pending update, report the outcome once."""
    with _report_lock:
        _report(send)


def _report(send) -> None:
    state = read_state()
    if not state or state.get("reported"):
        return
    if state.get("state") == "pending" and state.get("to") == __version__:
        state.update(state="confirmed", confirmed_at=_now())
        _write_state(state)     # first: the helper is waiting for this
        text = f"已更新到 {state['to']}（原来是 {state.get('from')}）。"
    elif state.get("state") == "rolled_back":
        text = (f"更新到 {state.get('to')} 失败，已退回 {__version__}："
                f"{state.get('reason', '')}")
    elif state.get("state") == "confirmed":
        text = None
    else:
        return
    if text is not None:
        from musegadget import notify
        if not (send or notify.send)(text):
            return          # try again on the next registration
    state["reported"] = True
    _write_state(state)


def health() -> dict:
    """The last update, for device.health."""
    state = read_state()
    if not state:
        return {}
    return {"last_update": {k: state.get(k) for k in ("state", "from", "to", "at", "reason")
                            if state.get(k) is not None}}


def run_update(params: dict) -> dict:
    return update(params)


OPERATIONS = {"device.update": run_update}
