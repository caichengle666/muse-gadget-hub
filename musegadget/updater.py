"""``device.update``: update this program from its GitHub releases.

Only published releases count (not every commit). An update downloads
the release zip, checks its size (and sha256 when GitHub gives one),
unpacks it aside, loads it once in a separate Python to catch a broken
release, backs up the files it replaces, copies the new ones in and
restarts. Changed dependencies are installed by the helper once this
process has exited (see update_helper.py: on Windows the loaded .pyd
files would break a pip run from here).

Safety: one update at a time (a thread lock plus an O_EXCL lock file in
the state dir; a lock whose process is gone or that is too old is stale).
Before the first file is replaced the state says ``applying`` with the
backup folder, and each file goes in through a temporary file and
os.replace, so an update cut off half way (crash, power loss) is undone
the next time the daemon or the helper starts. A file that is unchanged
is not touched; a locked one (a running exe) is renamed aside to .old;
one that still cannot be replaced is skipped and reported when it is not
part of the program itself (.py, musegadget/, requirements.txt). The whole
command stays within UPDATE_DEADLINE_S, under its timeout. The owner's files (proxy.txt next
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
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

from musegadget import __version__, config, network, update_helper

log = logging.getLogger(__name__)

REPO = os.environ.get("MUSE_GADGET_UPDATE_REPO", "caichengle666/muse-gadget-hub")
# Each platform's package (tools/make_release.py); hub is the name 0.2.3 releases
# used for the one shared package. Since 0.2.5 the Windows zip also carries the
# control center and Zadig and the Linux zip leaves every Windows-only file out,
# so Windows never takes the Linux zip. Linux may fall back to the Windows or hub
# zip of an older release (a superset of what it needs).
ALL_ASSETS = ("muse-gadget-linux.zip", "muse-gadget-windows.zip", "muse-gadget-hub.zip")


def platform_assets(windows: bool = os.name == "nt") -> tuple:
    linux, win, hub = ALL_ASSETS
    return (win, hub) if windows else (linux, win, hub)


ASSETS = platform_assets()
ASSET = ASSETS[0]
API = "https://api.github.com/repos/{repo}/releases/{which}"
STATE_FILE = "update.json"
WORK_DIR = "update"
MANAGED_DIRS = ("musegadget", "tests")     # stale files here are removed
# Folders older full packages shipped and the platform zips no longer carry (sources of
# other artifacts, docs): removed on update (backed up like any stale file). Never in a
# git checkout, where they are the user's working tree.
RETIRED_DIRS = ("android", "ios", "docs", "windows", "tools", ".github")
KEEP = {"proxy.txt", "relay.txt"}           # never written, even if a zip had it
MAX_DOWNLOAD = 200 * 1024 * 1024
CONFIRM_S = update_helper.CONFIRM_S         # the new version, while it runs, has this long
RESTART_DELAY_S = 2.0
UPDATE_DEADLINE_S = 540                     # the whole command, under its 600 s timeout
SMOKE_TIMEOUT_S = 120
APPLY_RESERVE_S = 30                        # kept for backing up and copying the files
LOCK_FILE = "update.lock"
LOCK_STALE_S = 3600
NOTES_CHARS = 1500
HTTP_TIMEOUT_S = 30

SPECS = {
    "device.update": {
        "description": (
            "Update this program to its newest GitHub release and restart (the link drops "
            "for about half a minute). check_only=true only reports current, latest and the "
            "release notes. If the new version exits, or does not connect within 10 minutes, "
            "the old one is put back and started; either way a chat message reports the outcome."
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


_PRE_RANK = {"dev": 0, "a": 1, "alpha": 1, "b": 2, "beta": 2, "pre": 3, "rc": 3, "c": 3}
_RELEASE = 4


def version_tuple(text: str) -> tuple[int, ...]:
    """Comparable: four release numbers (missing ones 0), then a pre-release rank and
    number, so 0.2.5rc1 < 0.2.5 < 0.2.5.1 and v0.2 == 0.2.0.

    dev < a < b < rc < the release; any other "-suffix" counts as an rc."""
    raw = str(text or "").strip().lstrip("vV")
    parts = re.split(r"(?i)(?:a|b|c|rc|dev|pre|-)\d*", raw, maxsplit=1)
    numbers = re.findall(r"\d+", parts[0])
    if not numbers:
        raise UpdateError(f"not a version: {text!r}")
    release = [int(n) for n in numbers[:4]] + [0] * (4 - min(len(numbers), 4))
    suffix = raw[len(parts[0]):].lstrip(".-_").lower() if len(parts) > 1 else ""
    if not suffix:
        return (*release, _RELEASE, 0)
    kind = re.match(r"[a-z]*", suffix).group(0)
    number = re.search(r"\d+", suffix)
    return (*release, _PRE_RANK.get(kind, _PRE_RANK["rc"]), int(number.group(0)) if number else 0)


def is_prerelease(tag: str) -> bool:
    """A tag with a pre-release suffix (rc1, b2, -dev, RC1 in any case). Such a release is
    installed only when asked for by version=, even if GitHub lists it as the latest."""
    return version_tuple(tag)[4] != _RELEASE


TOKEN_FILE = "github_token"     # optional, in the state dir: raises the API limit to 5000/h
RATE_RETRY_MAX_S = 30           # a rate limit that lifts this soon is waited out once


def github_token() -> str:
    """A GitHub token for API calls, when the owner gave one: $MUSEGADGET_GITHUB_TOKEN,
    $GITHUB_TOKEN, or the github_token file in the state dir. Never needed: without it
    the API allows 60 calls an hour from one address, and downloads are not counted."""
    for name in ("MUSEGADGET_GITHUB_TOKEN", "GITHUB_TOKEN"):
        if os.environ.get(name, "").strip():
            return os.environ[name].strip()
    try:
        return (config.state_dir() / TOKEN_FILE).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _get(url: str, accept: str = "application/vnd.github+json", method: str | None = None):
    headers = {"Accept": accept, "User-Agent": f"muse-gadget-hub/{__version__}"}
    token = github_token()
    if token and urllib.parse.urlsplit(url).hostname == "api.github.com":
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, headers=headers, method=method)
    return network.opener().open(request, timeout=HTTP_TIMEOUT_S)


def rate_limit(exc: urllib.error.HTTPError, now: float | None = None) -> float | None:
    """Seconds until GitHub lifts a rate limit this 403/429 reports; None when it is
    not a rate limit (no permission, blocked)."""
    if exc.code not in (403, 429):
        return None
    headers = exc.headers or {}
    now = time.time() if now is None else now
    retry = headers.get("Retry-After")
    if retry and str(retry).strip().isdigit():
        return float(retry)
    if headers.get("X-RateLimit-Remaining") == "0":
        reset = headers.get("X-RateLimit-Reset")
        return max(0.0, float(reset) - now) if reset and str(reset).isdigit() else 3600.0
    return 60.0 if exc.code == 429 else None


def _without_api(version: str | None, get, assets: tuple) -> dict:
    """The release found through github.com itself, which the API rate limit does not
    cover: the latest tag from the /releases/latest redirect, the asset by its
    download URL. No size or sha256 then; unpack still checks the zip."""
    tag = tag_name(version) if version else ""
    if not tag:
        with get(f"https://github.com/{REPO}/releases/latest", accept="text/html") as response:
            final = response.geturl()
        found = re.search(r"/releases/tag/([^/?#]+)", final or "")
        if not found:
            raise UpdateError("could not tell the latest release from github.com")
        tag = urllib.parse.unquote(found.group(1))
    missing = []
    for name in assets:
        url = f"https://github.com/{REPO}/releases/download/{tag}/{name}"
        try:
            with get(url, accept="application/octet-stream", method="HEAD"):
                pass
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                missing.append(name)
                continue
            raise
        return {"tag": tag, "name": tag, "asset": name, "notes": "", "published": None,
                "url": url, "size": 0, "digest": "", "via": "github.com (API rate-limited)"}
    raise UpdateError(f"GitHub API rate limit reached for this address, and the github.com "
                      f"fallback found no {', '.join(missing)} for {tag} (HTTP 404); check the "
                      f"release has that file, or retry after the limit lifts or with a "
                      f"{TOKEN_FILE} in the state dir")


def tag_name(version: str) -> str:
    """The release tag for a version written either way: 0.2.9rc4 and v0.2.9rc4 -> v0.2.9rc4."""
    version = str(version).strip()
    return version if version[:1] in ("v", "V") else f"v{version}"


def plain_version(tag: str) -> str:
    """A tag as the version it holds, the way __version__ is written: v0.2.9rc4 -> 0.2.9rc4."""
    tag = str(tag).strip()
    return tag[1:] if tag[:1] in ("v", "V") else tag


def fetch_release(version: str | None = None, get=_get, assets: tuple = ASSETS,
                  sleep=time.sleep) -> dict:
    which = f"tags/{tag_name(version)}" if version else "latest"
    release = None
    for attempt in (1, 2):
        try:
            with get(API.format(repo=REPO, which=which)) as response:
                release = json.loads(response.read().decode("utf-8"))
            break
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                raise UpdateError(f"no release {version or '(none published)'} in {REPO}") from None
            wait = rate_limit(exc)
            if wait is None:
                detail = ""
                try:
                    detail = json.loads(exc.read().decode("utf-8")).get("message", "")
                except Exception:
                    pass
                raise UpdateError(f"GitHub refused ({exc.code}{': ' + detail if detail else ''}); "
                                  "not a rate limit: check the repository is public and any "
                                  "github_token is valid") from None
            if attempt == 1 and wait <= RATE_RETRY_MAX_S:
                log.info("GitHub API rate-limited; retrying in %.0f s", wait)
                sleep(wait + 1)
                continue
            try:
                return _without_api(version, get, assets)
            except UpdateError:
                raise
            except (OSError, ValueError) as fallback:
                minutes = max(1, round(wait / 60))
                raise UpdateError(
                    f"GitHub API rate limit reached for this address (60 calls an hour without a "
                    f"token); it lifts in about {minutes} min. Put a GitHub token in "
                    f"{TOKEN_FILE} in the state dir to raise it. (github.com fallback: {fallback})"
                ) from None
        except (OSError, ValueError) as exc:
            raise UpdateError(f"could not reach GitHub: {exc}") from None
    by_name = {a.get("name"): a for a in release.get("assets") or []}
    asset = next((by_name[n] for n in assets if n in by_name), None)
    if asset is None:
        raise UpdateError(f"release {release.get('tag_name')} has none of {', '.join(assets)}")
    return {"tag": release.get("tag_name") or "", "name": release.get("name") or "",
            "asset": asset.get("name") or assets[0],
            "notes": (release.get("body") or "")[:NOTES_CHARS],
            "published": release.get("published_at"), "url": asset["browser_download_url"],
            "size": int(asset.get("size") or 0), "digest": asset.get("digest") or ""}


def download(release: dict, target: Path, get=_get, deadline: float | None = None,
             clock=time.monotonic) -> Path:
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
                if deadline is not None and clock() > deadline:
                    raise UpdateError("the download is too slow to finish in time; "
                                      "nothing was changed, try again later")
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
                          encoding="utf-8", errors="replace", env=update_helper.child_env(),
                          creationflags=0x08000000 if os.name == "nt" else 0)


def deps_changed(staging: Path, current: Path) -> bool:
    """The release's requirements.txt differs: the helper installs it after the restart."""
    new, old = staging / "requirements.txt", current / "requirements.txt"
    return new.exists() and not (old.exists() and new.read_bytes() == old.read_bytes())


# With changed requirements the new dependencies are not installed yet, so a
# missing third-party module is allowed; a missing module of the program is not.
_SMOKE = """import os, sys
sys.path.insert(0, '.')
try:
    import musegadget.executor, musegadget.service, musegadget.updater, windaemon
except ModuleNotFoundError as exc:
    own = {n[:-3] for n in os.listdir('.') if n.endswith('.py')} | {'musegadget'}
    if not {missing_ok} or (exc.name or '').split('.')[0] in own:
        raise
    print('not installed yet:', exc.name)
"""


def smoke_test(staging: Path, run=_run, missing_ok: bool = False,
               timeout: float = SMOKE_TIMEOUT_S) -> None:
    """Load the new version's modules in a separate Python."""
    code = _SMOKE.replace("{missing_ok}", str(bool(missing_ok)))
    try:
        done = run([console_python(), "-c", code], staging, timeout)
    except subprocess.TimeoutExpired:
        raise UpdateError("loading the new version took too long (nothing changed)") from None
    if done.returncode != 0:
        raise UpdateError("the new version does not load: " + (done.stderr or done.stdout)[-800:])


def essential(rel: str) -> bool:
    """A file the program cannot run without: its replacement may never be skipped."""
    return rel.endswith(".py") or rel.startswith("musegadget/") or rel == "requirements.txt"


def apply(staging: Path, names: list[str], program: Path, backup: Path,
          info: dict | None = None) -> tuple[list[str], list[str]]:
    """Copy the new files in, backing up what is replaced or removed; (created, skipped).

    The state says ``applying`` before the first file changes. Each backup goes
    in through a temporary file and is listed once complete (a full disk leaves
    no partial backup to restore). Any failure on a file the program needs puts
    everything back before raising; what could not be put back is reported, and
    the state's ``restore_problems`` make the next start try the restore again."""
    try:
        update_helper.start_backup(backup)
    except OSError as exc:
        raise UpdateError(f"could not prepare the backup folder: "
                          f"{getattr(exc, 'strerror', None) or exc} (nothing changed)") from None
    for rel in names:           # left by an earlier update that renamed a locked file aside
        try:
            (program / rel).with_name(Path(rel).name + ".old").unlink(missing_ok=True)
        except OSError:
            pass
    new = set(names)
    managed = MANAGED_DIRS if (program / ".git").exists() else MANAGED_DIRS + RETIRED_DIRS
    stale = [p.relative_to(program).as_posix()
             for d in managed if (program / d).is_dir()
             for p in (program / d).rglob("*")
             if p.is_file() and "__pycache__" not in p.parts
             and p.relative_to(program).as_posix() not in new]
    created = [rel for rel in names if not (program / rel).exists()]
    record = {**(info or {}), "state": "applying", "at": _now(), "pid": os.getpid(),
              "program_dir": str(program), "backup_dir": str(backup), "created": created,
              "reported": True}
    _write_state(record)
    skipped: list[str] = []
    step, current = "replace", ""
    try:
        for rel in names:
            source, target = staging / rel, program / rel
            current = rel
            if target.exists():
                if update_helper.same_file(source, target):
                    continue
                step = "back up"
                update_helper.backup_file(target, backup, rel)
            step = "replace"
            try:
                update_helper.replace_file(source, target)
            except OSError as exc:
                if essential(rel):
                    raise
                log.warning("update: %s is in use and was not replaced: %s", rel, exc)
                skipped.append(rel)
        for rel in stale:
            current, step = rel, "back up"
            update_helper.backup_file(program / rel, backup, rel)
            step = "remove"
            (program / rel).unlink()
        _prune_empty_dirs(program, managed)
    except Exception as exc:
        problems = update_helper.restore(record)
        what = current or getattr(exc, "filename", None) or "a file"
        reason = f"could not {step} {what}: {getattr(exc, 'strerror', None) or exc}"
        reason += f" ({restore_outcome(problems)})"
        failed = {**record, "state": "failed", "reason": reason}
        if problems:
            # Partly installed: the next start (update_helper.recover_applying) restores again.
            failed["restore_problems"] = problems[:20]
        _write_state(failed)
        raise UpdateError(reason) from None
    return created, skipped


def _prune_empty_dirs(program: Path, dirs) -> None:
    """Folders left empty by the stale-file removal (a retired folder goes whole)."""
    for d in dirs:
        root = program / d
        if d == "musegadget" or not root.is_dir():     # the running package keeps its folders
            continue
        for sub in sorted((p for p in root.rglob("*") if p.is_dir()), key=lambda p: len(p.parts),
                          reverse=True) + [root]:
            if sub.name == "__pycache__":
                shutil.rmtree(sub, ignore_errors=True)
                continue
            try:
                sub.rmdir()         # only when empty
            except OSError:
                pass


def restore_outcome(problems: list[str]) -> str:
    """How putting the old files back went, for the reason a failed update gives."""
    if not problems:
        return "nothing changed"
    shown = "; ".join(problems[:3]) + ("; ..." if len(problems) > 3 else "")
    return f"partly restored: {len(problems)} files could not be restored ({shown})"


def _now() -> str:
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def _write_state(data: dict) -> None:
    """Atomic, retried while the helper has the file open (Windows)."""
    path = state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    update_helper.write(path, data)


def read_state() -> dict:
    return update_helper.read(state_path())


def _restart_in_progress(state: dict) -> bool:
    """A pending update younger than the helper's whole wait (a stale one is ignored)."""
    if state.get("state") != "pending":
        return False
    try:
        at = datetime.datetime.fromisoformat(state["at"])
    except (KeyError, TypeError, ValueError):
        return False
    age = (datetime.datetime.now().astimezone() - at).total_seconds()
    helper = update_helper
    return age < (helper.EXIT_WAIT_S + helper.PIP_TIMEOUT_S + helper.START_WAIT_S
                  + CONFIRM_S + helper.NETWORK_GRACE_S + 300)


# --- one update at a time ------------------------------------------------------

_update_lock = threading.Lock()       # this process


def lock_path() -> Path:
    return config.state_dir() / LOCK_FILE


def _lock_stale(path: Path) -> bool:
    """The lock's process is gone (or is this one, which holds the thread lock), or it is old."""
    try:
        age = time.time() - path.stat().st_mtime
    except FileNotFoundError:
        return True
    except OSError:
        return False
    try:
        data = json.loads(path.read_text(encoding="utf-8") or "{}")
    except FileNotFoundError:
        return True
    except (OSError, ValueError):
        return age > 60             # empty or garbled: being written now, unless it is old
    pid = int(data.get("pid") or 0)
    return age > LOCK_STALE_S or pid == os.getpid() or not update_helper.alive(pid)


def _take_lock_file() -> bool:
    """A stale lock is taken over atomically (two takers never both win)."""
    return update_helper.take_lock(lock_path(), {"pid": os.getpid(), "at": _now()}, _lock_stale)


def _drop_lock_file() -> None:
    try:
        lock_path().unlink()
    except OSError:
        pass


def _probe_target() -> list:
    """Where the helper checks the network: the proxy in use, else the Noise host."""
    url = network.current()
    if url and url != network.DIRECT:
        parts = urllib.parse.urlsplit(url)
        return [parts.hostname, parts.port or network.DEFAULT_PORTS.get(parts.scheme, 443)]
    return list(network.target())


def restart_argv() -> list[str]:
    return [windowless_python(), str(program_dir() / "windaemon.py"), *sys.argv[1:]]


IN_PROGRESS = "an update is already in progress"


def update(params: dict, get=_get, run=_run, restart=None, clock=time.monotonic,
           auto: bool = False, wait_idle=None) -> dict:
    """device.update; ``auto`` when the auto-update loop calls it (recorded in the state).

    Auto: once the release is downloaded and checked, ``wait_idle`` (default
    wait_until_idle) waits for no command in flight and the input free before a
    file is replaced; a device still busy raises Busy, with nothing changed. The
    helper is then started at once (a failure restores the files and raises)."""
    deadline = clock() + UPDATE_DEADLINE_S
    current = __version__
    release = fetch_release(params.get("version") or None, get)
    # /releases/latest never returns a release GitHub marks pre-release; a pre-release tag
    # published without that mark is still skipped unless asked for by version= (the opt-in).
    skipped = not params.get("version") and is_prerelease(release["tag"])
    newer = not skipped and version_tuple(release["tag"]) > version_tuple(current)
    out = {"current": current, "latest": plain_version(release["tag"]), "newer": newer,
           "published": release["published"], "notes": release["notes"]}
    if skipped:
        out["note"] = (f"{plain_version(release['tag'])} is a pre-release; not installed unless "
                       f"asked for with version={plain_version(release['tag'])}")
    if params.get("check_only"):
        return out
    if skipped:
        return {**out, "updated": False}
    if not newer and not params.get("force"):
        return {**out, "updated": False, "note": "already up to date"}
    busy = {**out, "updated": False, "in_progress": True, "note": IN_PROGRESS}
    if not _update_lock.acquire(blocking=False):
        return busy
    try:
        if not _take_lock_file():
            return busy
        try:
            return _update(out, release, current, get, run, restart, deadline, clock, auto,
                           wait_idle)
        finally:
            _drop_lock_file()
    finally:
        _update_lock.release()


def _time_left(deadline: float, clock, want: float) -> float:
    left = deadline - clock() - APPLY_RESERVE_S
    if left < 5:
        raise UpdateError("the update would not finish within the command's time; "
                          "nothing was changed, try again later")
    return min(want, left)


def _update(out: dict, release: dict, current: str, get, run, restart,
            deadline: float, clock, auto: bool = False, wait_idle=None) -> dict:
    earlier_state = read_state()
    if _restart_in_progress(earlier_state):
        raise UpdateError("an update is already restarting")
    if update_helper.needs_restore(earlier_state):
        # An earlier update left files half replaced: undo it before backing up anew
        # (a new backup would replace the one it needs).
        undone = update_helper.recover_applying(state_path())
        if undone is None or undone.get("restore_problems"):
            raise UpdateError("an earlier update is only partly undone ("
                              + restore_outcome((undone or {}).get("restore_problems")
                                                or ["still in progress"]) + "); restart the program first")
    work = work_dir()
    staging = work / "staging"
    zip_path = download(release, work / release.get("asset", ASSET), get,
                        deadline=deadline - APPLY_RESERVE_S, clock=clock)
    names = unpack(zip_path, staging)
    version = staged_version(staging)
    if version_tuple(version) != version_tuple(release["tag"]):
        raise UpdateError(f"release {release['tag']} contains version {version}")
    program = program_dir()
    deps = deps_changed(staging, program)
    smoke_test(staging, run, missing_ok=deps,
               timeout=_time_left(deadline, clock, SMOKE_TIMEOUT_S))
    if auto:
        # A command may have started during the download: the restart would cut it off.
        # No command timeout to keep to here, so no deadline check after the wait.
        (wait_idle or wait_until_idle)()
    else:
        _time_left(deadline, clock, 0)
    helper = work / "update_helper.py"
    shutil.copy2(Path(__file__).with_name("update_helper.py"), helper)   # the working version
    backup = work / "backup"
    info = {"from": current, "to": version, "old_pid": os.getpid(), "argv": restart_argv(),
            "confirm_s": CONFIRM_S, "probe": _probe_target(), "started_pid": None,
            # installed by the helper once this process is gone (see update_helper.py)
            "deps": ({"python": console_python(),
                      "requirements": str(program / "requirements.txt")} if deps else None)}
    if auto:
        info["auto"] = True        # started by the auto-update loop, not a command
    created, skipped = apply(staging, names, program, backup, info)
    state = {**info, "state": "pending", "at": _now(), "program_dir": str(program),
             "backup_dir": str(backup), "created": created, "skipped": skipped,
             "reported": False, "log_file": str(config.state_dir() / LOG_FILE)}
    earlier = last_rollback(read_state())
    if earlier:
        state["previous_rollback"] = earlier      # a retry that works still shows why the last one failed
    _write_state(state)
    (restart or (restart_now if auto else schedule_restart))(helper)
    log.info("update %s -> %s applied; restarting", current, version)
    result = {**out, "updated": True, "to": version, "dependencies_changed": deps,
              "restarting_in_s": RESTART_DELAY_S}
    if deps:
        result["note"] = "the changed dependencies are installed during the restart"
    if skipped:
        result["not_replaced_in_use"] = skipped
    return result


class Busy(UpdateError):
    """The device did not become idle in time; nothing was changed."""


RESTART_QUIET_S = 30.0          # auto: no command for this long before files are replaced
RESTART_WAIT_S = 600.0          # auto: how long to wait for that
IDLE_POLL_S = 5.0


def wait_until_idle(busy=None, clock=time.monotonic, sleep=time.sleep,
                    seconds: float = RESTART_WAIT_S) -> None:
    """Auto-update: wait until no command is in flight, none ran in the last
    RESTART_QUIET_S and the input is free; Busy after ``seconds``. The update
    itself is not a command (the loop calls update() directly), so it never
    counts as busy for itself."""
    if busy is None:
        from musegadget import activity
        busy = lambda: activity.busy(RESTART_QUIET_S)    # noqa: E731
    end = clock() + seconds
    while True:
        why = busy()
        if not why:
            return
        if clock() >= end:
            raise Busy(f"still busy after {seconds / 60:.0f} min ({why}); nothing was changed")
        sleep(IDLE_POLL_S)


def start_helper(helper: Path) -> None:
    """Start the update helper on its own; OSError when it cannot be started."""
    args = [windowless_python(), str(helper), str(state_path())]
    flags = 0x00000008 | 0x00000200 | 0x08000000 if os.name == "nt" else 0
    # Break out of the autostart task's job so restarting the task cannot kill
    # the helper; a job that forbids it refuses, then start it inside.
    for extra in ((0x01000000, 0) if os.name == "nt" else (0,)):
        try:
            subprocess.Popen(args, cwd=str(helper.parent), creationflags=flags | extra,
                             start_new_session=os.name != "nt", close_fds=True, stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return
        except OSError:
            if not extra:
                raise


def helper_failed(exc: Exception) -> str:
    """The helper could not be started: put the old files back (this process keeps
    running them) and record the update as failed instead of leaving it pending."""
    state = read_state()
    problems = update_helper.restore(state) if state.get("state") == "pending" else []
    reason = (f"could not start the update helper: {getattr(exc, 'strerror', None) or exc} "
              f"({restore_outcome(problems)})")
    failed = {**state, "state": "failed", "reason": reason, "reported": True}
    if problems:
        failed["restore_problems"] = problems[:20]
    try:
        _write_state(failed)
    except OSError:
        log.exception("could not record the failed update")
    return reason


def _exit_process() -> None:
    try:
        from musegadget import triggers, waitauth
        waitauth.cancel()
        triggers.stop_all()
        from musegadget import executor
        executor.kill_children()        # no system.run left behind as an orphan
    finally:
        logging.shutdown()
        os._exit(0)


def _exit_soon() -> None:
    timer = threading.Timer(RESTART_DELAY_S, _exit_process)
    timer.daemon = True
    timer.start()


def schedule_restart(helper: Path) -> None:
    """After the reply has gone out: start the helper, then end this process."""
    def go():
        try:
            start_helper(helper)
        except OSError as exc:
            log.exception("could not start the update helper")
            helper_failed(exc)          # the old files are back; keep running
            return
        _exit_process()
    timer = threading.Timer(RESTART_DELAY_S, go)
    timer.daemon = True
    timer.start()


def restart_now(helper: Path) -> None:
    """Auto-update (no reply to wait for): start the helper now, so a failure is
    seen by the caller (UpdateError, files restored); then end this process."""
    try:
        start_helper(helper)
    except OSError as exc:
        log.exception("could not start the update helper")
        raise UpdateError(helper_failed(exc)) from None
    _exit_soon()


# ---------------------------------------------------------------------------
# Hooks the daemon calls
# ---------------------------------------------------------------------------

def mark_started() -> None:
    """First thing the daemon does: tell the update helper the new version is up,
    before logging, proxy timing and account checks can use its start window."""
    try:
        state = read_state()
        mine = ((state.get("state") == "pending" and state.get("to") == __version__)
                # the restored version after a rollback: the helper checks it came up
                or (state.get("state") == "rolled_back" and state.get("from") == __version__))
        if mine and not state.get("started_pid"):
            state["started_pid"] = os.getpid()
            _write_state(state)
    except Exception:
        pass


def on_start() -> bool:
    """A pending update: record that the new version is running. An update cut off
    while it replaced files is undone; True then (the caller starts again, since
    what it loaded may be a mix of both versions)."""
    try:
        undone = update_helper.recover_applying(state_path())
        if undone is not None:
            log.warning("an interrupted update was undone (%s)",
                        "; ".join(undone.get("restore_problems") or []) or "ok")
            return True
        state = read_state()
        if state.get("state") == "pending" and state.get("to") == __version__:
            state["started_pid"] = os.getpid()
            _write_state(state)
    except Exception:
        log.exception("could not record the update state")
    return False


_report_lock = threading.Lock()     # several accounts register at once


def on_registered(send=None) -> None:
    """Connected to Muse: confirm a pending update, report the outcome once."""
    with _report_lock:
        _report(send)


def _report(send) -> None:
    state = read_state()
    if not state or state.get("reported"):
        return
    if state.get("state") in ("pending", "confirmed") and state.get("to") == __version__:
        # A confirmed one not yet reported: its message did not go out last time.
        if state.get("state") == "pending":
            state.update(state="confirmed", confirmed_at=_now())
            _write_state(state)     # first: the helper is waiting for this
            clean_work()
        text = f"已更新到 {state['to']}（原来是 {state.get('from')}）。"
        if state.get("auto"):
            text = "自动更新：" + text
        if state.get("skipped"):
            text += "以下文件正在使用、未替换：" + "、".join(state["skipped"][:5])
    elif state.get("state") == "rolled_back":
        text = (f"更新到 {state.get('to')} 失败，已退回 {__version__}："
                f"{state.get('reason', '')}")
        if state.get("auto"):
            text = "自动更新：" + text
        code = (state.get("rollback") or {}).get("exit_code")
        if code is not None:
            text += f"（退出码 {code}）"
        problems = state.get("restore_problems") or []
        if problems:
            text += (f"。只部分恢复（partly restored）：{len(problems)} 个文件未能恢复："
                     + "；".join(problems[:3]) + ("……" if len(problems) > 3 else ""))
        text += "。详情见 device.health 的 last_rollback。"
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


def clean_work() -> None:
    """After a confirmed update: the downloaded zips and the unpacked release go;
    the backup of this update stays (the next update replaces it)."""
    work = work_dir()
    try:
        shutil.rmtree(work / "staging", ignore_errors=True)
        for name in ALL_ASSETS:
            (work / name).unlink(missing_ok=True)
    except OSError:
        pass


LOG_FILE = "windaemon.log"      # the daemon's log in the state dir (Windows and Linux)


def last_rollback(state: dict) -> dict:
    """The newest rollback this state knows of: its own, else the one carried
    from the update before it."""
    if state.get("state") == "rolled_back":
        out = dict(state.get("rollback") or {"kind": "failed", "reason": state.get("reason", ""),
                                             "from": state.get("from"), "to": state.get("to"),
                                             "at": state.get("at")})
        if state.get("restore_problems") and not out.get("restore_problems"):
            out["restore_problems"] = state["restore_problems"]
        if state.get("relaunch"):
            out.setdefault("relaunch", state["relaunch"])
        return out
    return state.get("previous_rollback") or {}


def health() -> dict:
    """The last update and the last rollback (with why), for device.health."""
    state = read_state()
    if not state:
        return {"last_update": {}, "last_rollback": {}}
    last = {k: state.get(k) for k in ("state", "from", "to", "at", "confirmed_at", "reason",
                                      "restore_problems", "auto")
            if state.get(k) is not None}
    launch = update_helper.read(state_path().with_name(update_helper.LAUNCH_FILE))
    if launch and launch.get("to") == state.get("to"):
        last["relaunch"] = launch       # how this update's new version was started
    return {"last_update": last, "last_rollback": last_rollback(state)}


def run_update(params: dict) -> dict:
    return update(params)


OPERATIONS = {"device.update": run_update}
