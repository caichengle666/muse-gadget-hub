"""The graphical session a root daemon drives, X11 or Wayland, and its user.

The daemon runs as root from systemd: no WAYLAND_DISPLAY, no session bus,
no XDG_RUNTIME_DIR. It finds the person's session the way an admin would:

1. logind: the active session on seat0 (``loginctl``, else the state files
   in /run/systemd/sessions), its user and its type. A session started from
   a text console (sway typed at a tty) says ``tty``: its user's processes
   decide whether a Wayland compositor runs in it.
2. That user's processes (/proc/<pid>/environ): the WAYLAND_DISPLAY,
   DISPLAY (Xwayland), XAUTHORITY, DBUS_SESSION_BUS_ADDRESS,
   XDG_CURRENT_DESKTOP, SWAYSOCK and HYPRLAND_INSTANCE_SIGNATURE most of
   them carry, and which compositor runs (gnome-shell, kwin_wayland, sway,
   Hyprland...). The sockets in /run/user/<uid> fill what is missing.
3. Without logind (containers, a daemon started by hand in a session): the
   daemon's own environment, else any compositor process found.

MUSEGADGET_SESSION=x11|wayland forces the kind; MUSEGADGET_WAYLAND_DISPLAY
and MUSEGADGET_DESKTOP_UID name the socket and the user.

Helpers (grim, wl-copy, spectacle...) then run as that user with that
environment (``run``/``popen``), never as root: a Wayland compositor only
accepts its own user's clients.
"""

from __future__ import annotations

import collections
import logging
import os
import re
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, field

log = logging.getLogger(__name__)

SESSIONS_DIR = "/run/systemd/sessions"
RUN_USER = "/run/user"
CACHE_S = 3.0

# Process names (/proc/<pid>/comm, 15 chars at most) -> desktop family.
COMPOSITORS = {
    "gnome-shell": "gnome",
    "kwin_wayland": "kde",
    "sway": "sway",
    "Hyprland": "hyprland",
    "river": "wlroots",
    "wayfire": "wlroots",
    "labwc": "wlroots",
    "dwl": "wlroots",
    "hikari": "wlroots",
    "cage": "wlroots",
    "niri": "wlroots",          # not wlroots, but it speaks wlr-screencopy (grim works)
    "cosmic-comp": "cosmic",
    "weston": "weston",
    "mutter": "gnome",
}
WLROOTS_LIKE = ("sway", "hyprland", "wlroots")

_ENV_KEYS = ("WAYLAND_DISPLAY", "DISPLAY", "XAUTHORITY", "DBUS_SESSION_BUS_ADDRESS",
             "XDG_CURRENT_DESKTOP", "XDG_SESSION_DESKTOP", "DESKTOP_SESSION", "XDG_SESSION_TYPE",
             "SWAYSOCK", "HYPRLAND_INSTANCE_SIGNATURE", "XDG_RUNTIME_DIR", "AT_SPI_BUS_ADDRESS",
             "LANG", "XMODIFIERS", "GTK_IM_MODULE", "QT_IM_MODULE")


class SessionError(Exception):
    """The session could not be found or a helper could not run in it."""


@dataclass
class Session:
    kind: str = ""                  # "wayland", "x11" or "" (no graphical session found)
    uid: int | None = None
    gid: int | None = None
    user: str = ""
    home: str = ""
    runtime_dir: str = ""
    wayland_display: str = ""
    display: str = ""               # Xwayland (or the X server of an X11 session)
    xauthority: str = ""
    bus: str = ""
    desktop: str = ""               # gnome / kde / sway / hyprland / wlroots / cosmic / weston / other
    desktop_name: str = ""          # XDG_CURRENT_DESKTOP as the session says it
    compositor: str = ""            # the process name
    session_id: str = ""
    source: str = ""                # logind / env / scan / override
    env: dict = field(default_factory=dict)     # extra variables helpers need

    @property
    def wayland(self) -> bool:
        return self.kind == "wayland"

    @property
    def wlroots(self) -> bool:
        return self.desktop in WLROOTS_LIKE

    def brief(self) -> dict:
        out = {"session": self.kind or "none"}
        if self.kind == "wayland":
            out.update(desktop=self.desktop_name or self.desktop or "unknown",
                       compositor=self.compositor or "unknown",
                       wayland_display=self.wayland_display, user=self.user)
            if self.display:
                out["xwayland"] = self.display
        return out


# ---------------------------------------------------------------------------
# /proc and logind readers (each takes its root so tests can fake it)
# ---------------------------------------------------------------------------

def _read(path: str) -> bytes:
    try:
        with open(path, "rb") as f:
            return f.read()
    except OSError:
        return b""


def environ_of(proc: str, pid: str) -> dict:
    return {k.decode("utf-8", "replace"): v.decode("utf-8", "replace") for k, v in
            (item.split(b"=", 1) for item in _read(os.path.join(proc, pid, "environ")).split(b"\0")
             if b"=" in item)}


def _uid_of(proc: str, pid: str) -> int | None:
    for line in _read(os.path.join(proc, pid, "status")).decode("ascii", "replace").splitlines():
        if line.startswith("Uid:"):
            try:
                return int(line.split()[1])         # real uid
            except (IndexError, ValueError):
                return None
    return None


def parse_kv(text: str) -> dict:
    out = {}
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if sep and key.strip() and not key.startswith("#"):
            out[key.strip()] = value.strip()
    return out


def logind_sessions(run=subprocess.run, sessions_dir: str = SESSIONS_DIR) -> list[dict]:
    """Every logind session: {id, uid, user, type, class, active, seat, state, remote, leader}.

    loginctl first (the documented interface), the state files when it is
    missing or fails (no systemd tools in a minimal image, D-Bus down)."""
    out = []
    loginctl = shutil.which("loginctl")
    if loginctl:
        try:
            listed = run([loginctl, "list-sessions", "--no-legend", "--no-pager"],
                         capture_output=True, text=True, timeout=5)
            ids = [line.split()[0] for line in listed.stdout.splitlines() if line.split()]
            for sid in ids:
                shown = run([loginctl, "show-session", sid, "--no-pager", "-p", "Id", "-p", "Name",
                             "-p", "User", "-p", "Type", "-p", "Class", "-p", "Active", "-p", "Seat",
                             "-p", "State", "-p", "Remote", "-p", "Leader", "-p", "Display"],
                            capture_output=True, text=True, timeout=5)
                kv = parse_kv(shown.stdout)
                if kv:
                    out.append(_session_entry(kv.get("Id") or sid, kv.get("User"), kv.get("Name"),
                                              kv.get("Type"), kv.get("Class"), kv.get("Active"),
                                              kv.get("Seat"), kv.get("State"), kv.get("Remote"),
                                              kv.get("Leader"), kv.get("Display")))
            if out:
                return out
        except (OSError, subprocess.SubprocessError):
            pass
    try:
        names = sorted(os.listdir(sessions_dir))
    except OSError:
        return []
    for sid in names:
        if sid.endswith(".ref"):
            continue
        kv = parse_kv(_read(os.path.join(sessions_dir, sid)).decode("utf-8", "replace"))
        if not kv:
            continue
        out.append(_session_entry(sid, kv.get("UID"), kv.get("USER"), kv.get("TYPE"),
                                  kv.get("CLASS"), kv.get("ACTIVE"), kv.get("SEAT"),
                                  kv.get("STATE"), kv.get("REMOTE"), kv.get("LEADER"),
                                  kv.get("DISPLAY")))
    return out


def _yes(value) -> bool:
    return str(value or "").strip().lower() in ("yes", "1", "true")


def _session_entry(sid, uid, user, type_, class_, active, seat, state, remote, leader, display) -> dict:
    try:
        uid = int(uid) if uid not in (None, "") else None
    except ValueError:
        uid = None
    try:
        leader = int(leader) if leader not in (None, "", "0") else None
    except ValueError:
        leader = None
    return {"id": str(sid), "uid": uid, "user": user or "", "type": (type_ or "").lower(),
            "class": (class_ or "").lower(), "active": _yes(active), "seat": seat or "",
            "state": (state or "").lower(), "remote": _yes(remote), "leader": leader,
            "display": display or ""}


def rank(sessions: list[dict]) -> list[dict]:
    """User sessions worth driving, best first: active, on seat0, graphical, local."""
    def score(s):
        graphical = s["type"] in ("wayland", "x11", "mir")
        return (not s["active"], s["seat"] != "seat0", not graphical, s["remote"],
                s["state"] not in ("active", "online"), s["id"])
    users = [s for s in sessions if s["class"] in ("user", "") and s["uid"] not in (None, 0)
             and s["state"] != "closing"]
    return sorted(users, key=score)


def scan_user(uid: int | None, proc: str = "/proc", session_id: str = "") -> dict:
    """What ``uid``'s processes say: {env: most common value per key, compositor, pids}.

    With ``session_id``, processes whose audit session matches it count first
    (two sessions of one user); all of the user's processes when none does."""
    counts: dict[str, collections.Counter] = {k: collections.Counter() for k in _ENV_KEYS}
    compositors: collections.Counter = collections.Counter()
    in_session: dict[str, collections.Counter] = {k: collections.Counter() for k in _ENV_KEYS}
    comp_in_session: collections.Counter = collections.Counter()
    try:
        pids = [p for p in os.listdir(proc) if p.isdigit()]
    except OSError:
        pids = []
    for pid in pids:
        owner = _uid_of(proc, pid)
        if owner is None or (uid is not None and owner != uid) or (uid is None and owner == 0):
            continue
        comm = _read(os.path.join(proc, pid, "comm")).decode("utf-8", "replace").strip()
        same = bool(session_id) and _read(os.path.join(proc, pid, "sessionid")).strip() == \
            session_id.encode()
        if comm in COMPOSITORS:
            compositors[comm] += 1
            if same:
                comp_in_session[comm] += 1
        env = environ_of(proc, pid)
        for key in _ENV_KEYS:
            if env.get(key):
                counts[key][env[key]] += 1
                if same:
                    in_session[key][env[key]] += 1
    use = in_session if any(in_session[k] for k in ("WAYLAND_DISPLAY", "DISPLAY")) else counts
    comp = comp_in_session or compositors
    return {"env": {k: c.most_common(1)[0][0] for k, c in use.items() if c},
            "compositor": comp.most_common(1)[0][0] if comp else ""}


def desktop_family(desktop_name: str, compositor: str) -> str:
    if compositor in COMPOSITORS:
        return COMPOSITORS[compositor]
    names = desktop_name.lower().split(":")
    for name, family in (("gnome", "gnome"), ("kde", "kde"), ("sway", "sway"),
                         ("hyprland", "hyprland"), ("cosmic", "cosmic"), ("wlroots", "wlroots"),
                         ("river", "wlroots"), ("wayfire", "wlroots"), ("labwc", "wlroots"),
                         ("niri", "wlroots")):
        if any(name in n for n in names):
            return family
    return "other" if desktop_name or compositor else ""


def _runtime_sockets(runtime_dir: str) -> list[str]:
    try:
        names = os.listdir(runtime_dir)
    except OSError:
        return []
    found = sorted(n for n in names if re.fullmatch(r"wayland-\d+", n))
    return found


def _sway_socket(runtime_dir: str, uid) -> str:
    try:
        names = [n for n in os.listdir(runtime_dir) if re.fullmatch(r"sway-ipc\..*\.sock", n)]
    except OSError:
        return ""
    if not names:
        return ""
    paths = [os.path.join(runtime_dir, n) for n in names]
    return max(paths, key=lambda p: os.stat(p).st_mtime if os.path.exists(p) else 0)


def _hypr_signature(runtime_dir: str) -> str:
    for base in (os.path.join(runtime_dir, "hypr"), "/tmp/hypr"):
        try:
            dirs = [d for d in os.listdir(base)
                    if os.path.exists(os.path.join(base, d, ".socket.sock"))]
        except OSError:
            continue
        if dirs:
            return max(dirs, key=lambda d: os.stat(os.path.join(base, d)).st_mtime)
    return ""


def _user(uid: int | None) -> tuple[str, str, int | None]:
    if uid is None:
        return "", "", None
    try:
        import pwd
        entry = pwd.getpwuid(uid)
        return entry.pw_name, entry.pw_dir, entry.pw_gid
    except (KeyError, ImportError):
        return "", "", uid


def build(kind: str, uid: int | None, scanned: dict, runtime_dir: str = "", session_id: str = "",
          source: str = "", logind_type: str = "") -> Session:
    env = scanned.get("env", {})
    user, home, gid = _user(uid)
    runtime_dir = runtime_dir or env.get("XDG_RUNTIME_DIR") or (
        os.path.join(RUN_USER, str(uid)) if uid is not None else "")
    wl = os.environ.get("MUSEGADGET_WAYLAND_DISPLAY") or env.get("WAYLAND_DISPLAY", "")
    if not wl and kind == "wayland":
        sockets = _runtime_sockets(runtime_dir)
        wl = "wayland-0" if "wayland-0" in sockets else (sockets[0] if sockets else "")
    bus = env.get("DBUS_SESSION_BUS_ADDRESS", "")
    if not bus and runtime_dir and os.path.exists(os.path.join(runtime_dir, "bus")):
        bus = f"unix:path={os.path.join(runtime_dir, 'bus')}"
    name = env.get("XDG_CURRENT_DESKTOP") or env.get("XDG_SESSION_DESKTOP") or env.get("DESKTOP_SESSION", "")
    compositor = scanned.get("compositor", "")
    extra = {}
    family = desktop_family(name, compositor)
    if kind == "wayland":
        sway = env.get("SWAYSOCK") or (_sway_socket(runtime_dir, uid) if family == "sway" else "")
        if sway:
            extra["SWAYSOCK"] = sway
        hypr = env.get("HYPRLAND_INSTANCE_SIGNATURE") or (
            _hypr_signature(runtime_dir) if family == "hyprland" else "")
        if hypr:
            extra["HYPRLAND_INSTANCE_SIGNATURE"] = hypr
    for key in ("XMODIFIERS", "GTK_IM_MODULE", "QT_IM_MODULE", "LANG", "AT_SPI_BUS_ADDRESS"):
        if env.get(key):
            extra[key] = env[key]
    return Session(kind=kind, uid=uid, gid=gid, user=user, home=home, runtime_dir=runtime_dir,
                   wayland_display=wl, display=env.get("DISPLAY", ""),
                   xauthority=env.get("XAUTHORITY", ""), bus=bus, desktop=family,
                   desktop_name=name, compositor=compositor, session_id=session_id,
                   source=source, env=extra)


def _kind_from(scanned: dict, logind_type: str, runtime_dir: str) -> str:
    if logind_type == "wayland":
        return "wayland"
    if logind_type == "x11":
        return "x11"
    env = scanned.get("env", {})
    if env.get("XDG_SESSION_TYPE") == "x11":
        return "x11"
    # gnome-shell and mutter also run as X11 window managers: alone they prove nothing.
    wayland_only = scanned.get("compositor") not in ("", None, "gnome-shell", "mutter")
    if wayland_only or env.get("WAYLAND_DISPLAY") or (
            env.get("XDG_SESSION_TYPE") == "wayland") or _runtime_sockets(runtime_dir):
        return "wayland"
    if env.get("DISPLAY"):
        return "x11"
    return ""


def discover(proc: str = "/proc", run=subprocess.run, sessions_dir: str = SESSIONS_DIR,
             environ=None) -> Session:
    """The session desktop commands act on now (kind "" when there is none)."""
    environ = os.environ if environ is None else environ
    forced = (environ.get("MUSEGADGET_SESSION") or "").strip().lower()
    wanted_uid = (environ.get("MUSEGADGET_DESKTOP_UID") or "").strip()
    if forced == "x11":
        return Session(kind="x11", source="override")
    for entry in rank(logind_sessions(run, sessions_dir)):
        if wanted_uid.isdigit() and entry["uid"] != int(wanted_uid):
            continue
        runtime = os.path.join(RUN_USER, str(entry["uid"]))
        scanned = scan_user(entry["uid"], proc, entry["id"])
        kind = _kind_from(scanned, entry["type"], runtime)
        if forced == "wayland":
            kind = "wayland"
        if kind:
            return build(kind, entry["uid"], scanned, session_id=entry["id"], source="logind",
                         logind_type=entry["type"])
        if entry["active"] and entry["seat"] == "seat0":
            break               # the person at the screen has no graphical session (a tty login)
    # No logind (or nothing graphical in it): the daemon's own session, when it runs in one.
    if environ.get("WAYLAND_DISPLAY") and environ.get("XDG_RUNTIME_DIR"):
        uid = os.getuid() if hasattr(os, "getuid") else None
        env = {k: environ[k] for k in _ENV_KEYS if environ.get(k)}
        comp = scan_user(uid, proc).get("compositor", "")
        return build("wayland", uid, {"env": env, "compositor": comp},
                     runtime_dir=environ["XDG_RUNTIME_DIR"], source="env")
    if wanted_uid.isdigit() or forced == "wayland":
        uid = int(wanted_uid) if wanted_uid.isdigit() else None
        scanned = scan_user(uid, proc)
        if uid is None:
            uid = _owner_of_compositor(proc)
            scanned = scan_user(uid, proc) if uid is not None else scanned
        kind = "wayland" if forced == "wayland" else _kind_from(
            scanned, "", os.path.join(RUN_USER, str(uid)))
        if kind:
            return build(kind, uid, scanned, source="override" if forced else "scan")
    uid = _owner_of_compositor(proc)
    if uid is not None:
        scanned = scan_user(uid, proc)
        kind = _kind_from(scanned, "", os.path.join(RUN_USER, str(uid)))
        if kind == "wayland":
            return build("wayland", uid, scanned, source="scan")
    return Session()


def _owner_of_compositor(proc: str) -> int | None:
    """A non-system user running a Wayland compositor (no logind to ask)."""
    try:
        pids = [p for p in os.listdir(proc) if p.isdigit()]
    except OSError:
        return None
    owners = collections.Counter()
    for pid in pids:
        comm = _read(os.path.join(proc, pid, "comm")).decode("utf-8", "replace").strip()
        if comm in COMPOSITORS:
            uid = _uid_of(proc, pid)
            if uid is not None and (uid >= 1000 or uid == 0) and uid != 65534:
                owners[uid] += 1
    return owners.most_common(1)[0][0] if owners else None


# ---------------------------------------------------------------------------
# The cached current session
# ---------------------------------------------------------------------------

_lock = threading.Lock()
_cached: list = []          # [(when, Session)]


def current(refresh: bool = False) -> Session:
    """discover(), cached for a few seconds (every desktop command asks)."""
    with _lock:
        if _cached and not refresh and time.monotonic() - _cached[0][0] < CACHE_S:
            return _cached[0][1]
    found = discover()
    with _lock:
        previous = _cached[0][1] if _cached else None
        _cached[:] = [(time.monotonic(), found)]
    if previous is None or (previous.kind, previous.uid, previous.wayland_display) != \
            (found.kind, found.uid, found.wayland_display):
        log.info("desktop session: %s", found.brief())
    return found


def forget() -> None:
    with _lock:
        _cached.clear()


def set_for_tests(session: Session | None) -> None:
    with _lock:
        _cached[:] = [(float("inf"), session)] if session is not None else []


# ---------------------------------------------------------------------------
# Running programs as the session's user
# ---------------------------------------------------------------------------

def user_env(s: Session, extra: dict | None = None, base: dict | None = None) -> dict:
    """The environment a helper or a program started in the session needs."""
    env = {k: v for k, v in (os.environ if base is None else base).items()
           if k not in ("DISPLAY", "XAUTHORITY", "WAYLAND_DISPLAY", "DBUS_SESSION_BUS_ADDRESS",
                        "XDG_RUNTIME_DIR", "SWAYSOCK", "HYPRLAND_INSTANCE_SIGNATURE",
                        "AT_SPI_BUS_ADDRESS", "XDG_SESSION_TYPE", "XDG_CURRENT_DESKTOP",
                        "NOTIFY_SOCKET", "INVOCATION_ID", "JOURNAL_STREAM", "LISTEN_FDS",
                        "LISTEN_PID", "SUDO_USER", "SUDO_UID", "SUDO_GID", "SUDO_COMMAND")}
    env.setdefault("PATH", "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin")
    if s.user:
        env.update(HOME=s.home or env.get("HOME", "/"), USER=s.user, LOGNAME=s.user)
    if s.runtime_dir:
        env["XDG_RUNTIME_DIR"] = s.runtime_dir
    if s.wayland_display:
        env["WAYLAND_DISPLAY"] = s.wayland_display
    if s.display:
        env["DISPLAY"] = s.display
    if s.xauthority:
        env["XAUTHORITY"] = s.xauthority
    if s.bus:
        env["DBUS_SESSION_BUS_ADDRESS"] = s.bus
    if s.kind:
        env["XDG_SESSION_TYPE"] = s.kind
    if s.desktop_name:
        env["XDG_CURRENT_DESKTOP"] = s.desktop_name
    env.update({k: v for k, v in s.env.items() if k != "AT_SPI_BUS_ADDRESS"})
    env.update(extra or {})
    return env


def _identity(s: Session) -> dict:
    """subprocess kwargs that run the child as the session's user (root daemon only)."""
    if not hasattr(os, "geteuid") or os.geteuid() != 0 or not s.uid:
        return {}
    kwargs: dict = {"user": s.uid}
    if s.gid is not None:
        kwargs["group"] = s.gid
        try:
            kwargs["extra_groups"] = os.getgrouplist(s.user, s.gid) if s.user else []
        except (OSError, KeyError):
            pass
    return kwargs


def run(s: Session, argv: list[str], *, input: bytes | None = None, timeout: float = 10,
        extra_env: dict | None = None) -> subprocess.CompletedProcess:
    """Run a helper as the session's user; SessionError when it cannot start or hangs."""
    try:
        return subprocess.run(argv, input=input, capture_output=True, timeout=timeout,
                              env=user_env(s, extra_env), cwd=s.home or "/",
                              **_identity(s))
    except FileNotFoundError:
        raise SessionError(f"{argv[0]} is not installed") from None
    except subprocess.TimeoutExpired:
        raise SessionError(f"{os.path.basename(argv[0])} did not finish within {timeout:g} s") from None
    except OSError as exc:
        raise SessionError(f"could not run {argv[0]}: {exc}") from None


def popen(s: Session, argv: list[str], *, cwd: str | None = None, extra_env: dict | None = None,
          base_env: dict | None = None, **kwargs) -> subprocess.Popen:
    """Start a program in the session as its user, detached (apps, browsers, wl-copy)."""
    kwargs.setdefault("stdin", subprocess.DEVNULL)
    kwargs.setdefault("stdout", subprocess.DEVNULL)
    kwargs.setdefault("stderr", subprocess.DEVNULL)
    kwargs.setdefault("start_new_session", True)
    kwargs.setdefault("close_fds", True)
    return subprocess.Popen(argv, env=user_env(s, extra_env, base_env), cwd=cwd or s.home or "/",
                            **_identity(s), **kwargs)


def user_tempdir(s: Session) -> str:
    """A fresh directory the session's user can write (a screenshot tool's output)."""
    import tempfile
    base = s.runtime_dir if s.runtime_dir and os.path.isdir(s.runtime_dir) else None
    path = tempfile.mkdtemp(prefix="musegadget-", dir=base)
    ident = _identity(s)
    if ident:
        os.chown(path, s.uid, s.gid if s.gid is not None else -1)
    os.chmod(path, 0o700)
    return path
