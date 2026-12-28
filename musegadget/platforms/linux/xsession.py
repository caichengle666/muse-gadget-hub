"""The X11 desktop a Linux daemon drives: which display, which cookie.

(A Wayland session is found by platforms/linux/wayland/session.py; the
functions here that start programs, name the desktop user or hand out input
ask it first, so their callers work on both.)

The daemon runs as root from systemd, so it has no DISPLAY of its own. It
finds the desktop the way an admin would: the X sockets in /tmp/.X11-unix,
the DISPLAY and XAUTHORITY of processes already on them, and the -auth
file an X server (Xorg, Xvnc, Xvfb, xrdp's Xorg) was started with. The
display with the most client processes wins (the one a person uses).
MUSEGADGET_DISPLAY / MUSEGADGET_XAUTHORITY override the search.

Once found, DISPLAY and XAUTHORITY are set for the daemon, so programs
system.run starts open on that desktop too. A lost connection (the
person logged out, xrdp started a new session) is found again on the
next command.
"""

from __future__ import annotations

import importlib.util
import logging
import os
import re
import threading

log = logging.getLogger(__name__)

SOCKET_DIR = "/tmp/.X11-unix"
_X_SERVERS = ("Xorg", "Xvnc", "Xtigervnc", "Xvfb", "Xephyr", "Xwayland", "X")


class XError(Exception):
    """A desktop command could not be carried out."""


def _read(path: str) -> bytes:
    try:
        with open(path, "rb") as f:
            return f.read()
    except OSError:
        return b""


def _norm(display: str) -> str:
    """':1.0', 'unix:1' -> ':1'; anything else (tcp displays) unchanged."""
    m = re.fullmatch(r"(?:unix)?:(\d+)(?:\.\d+)?", display.strip())
    return f":{m.group(1)}" if m else display.strip()


def candidates(proc: str = "/proc", sockets: str = SOCKET_DIR) -> list[dict]:
    """Local displays, busiest first: {display, xauthority, clients}."""
    found: dict[str, dict] = {}
    try:
        for name in os.listdir(sockets):
            if re.fullmatch(r"X\d+", name):
                found[f":{name[1:]}"] = _entry(f":{name[1:]}")
    except OSError:
        pass
    try:
        pids = [p for p in os.listdir(proc) if p.isdigit()]
    except OSError:
        pids = []
    for pid in pids:
        argv = _read(os.path.join(proc, pid, "cmdline")).split(b"\0")
        exe = os.path.basename(argv[0].decode("utf-8", "replace")) if argv and argv[0] else ""
        if exe in _X_SERVERS and exe != "Xwayland":
            args = [a.decode("utf-8", "replace") for a in argv[1:]]
            disp = next((a for a in args if re.fullmatch(r":\d+", a)), None)
            auth = args[args.index("-auth") + 1] if "-auth" in args[:-1] else None
            if auth and not os.path.isabs(auth):
                # xrdp starts Xorg with "-auth .Xauthority", relative to its cwd.
                try:
                    auth = os.path.join(os.readlink(os.path.join(proc, pid, "cwd")), auth)
                except OSError:
                    auth = None
            if disp:
                entry = found.setdefault(disp, _entry(disp))
                entry["server_auth"] = auth or entry["server_auth"]
            continue
        env = dict(item.split(b"=", 1) for item in
                   _read(os.path.join(proc, pid, "environ")).split(b"\0") if b"=" in item)
        disp = env.get(b"DISPLAY")
        if not disp:
            continue
        disp = _norm(disp.decode("utf-8", "replace"))
        if disp not in found:
            continue                # a remote or stale DISPLAY: no local socket
        entry = found[disp]
        entry["clients"] += 1
        auth = env.get(b"XAUTHORITY")
        if auth and os.path.isfile(auth.decode("utf-8", "replace")):
            entry["client_auth"] = auth.decode("utf-8", "replace")
    # The server's own -auth file always holds the right cookie; a client's
    # XAUTHORITY is the fallback (Xorg started by a display manager).
    return sorted(({"display": e["display"], "clients": e["clients"],
                    "xauthority": e["server_auth"] or e["client_auth"]} for e in found.values()),
                  key=lambda e: -e["clients"])


def _entry(display: str) -> dict:
    return {"display": display, "clients": 0, "server_auth": None, "client_auth": None}


def _has_xlib() -> bool:
    return importlib.util.find_spec("Xlib") is not None


_lock = threading.RLock()
_conn = None
_where: dict = {}


def _open(display: str, xauthority: str | None):
    from Xlib import display as xdisplay
    if xauthority:
        os.environ["XAUTHORITY"] = xauthority
    else:
        os.environ.pop("XAUTHORITY", None)
    os.environ["DISPLAY"] = display
    return xdisplay.Display(display)


def connect():
    """The open connection to the desktop, (re)opened as needed."""
    global _conn, _where
    with _lock:
        if _conn is not None:
            return _conn
        if not _has_xlib():
            raise XError("python-xlib is not installed (pip install python-xlib)")
        wanted = os.environ.get("MUSEGADGET_DISPLAY")
        tries = ([{"display": wanted, "xauthority": os.environ.get("MUSEGADGET_XAUTHORITY")}]
                 if wanted else candidates())
        errors = []
        for entry in tries:
            try:
                _conn = _open(entry["display"], entry.get("xauthority"))
            except Exception as exc:  # Xlib raises several unrelated types
                errors.append(f"{entry['display']}: {exc}")
                continue
            _where = {"display": entry["display"], "xauthority": entry.get("xauthority")}
            log.info("desktop: X display %s (cookie %s)", entry["display"],
                     entry.get("xauthority") or "none")
            return _conn
        if not tries:
            raise XError("no X desktop is running (nobody is logged in to a graphical "
                         "session, and no Xvnc/Xvfb/xrdp display exists)")
        raise XError("could not open the X desktop: " + "; ".join(errors)[:400])


def _wayland():
    """The Wayland session desktop commands act on, or None (X11 or none)."""
    from musegadget.platforms.linux import wayland
    return wayland.current()


def is_seat(d) -> bool:
    """``d`` is the Wayland input seat run_input hands out, not an X display."""
    return bool(getattr(d, "wayland", False))


def run_input(fn):
    """fn(display) for mouse/keyboard input: the X display (XTEST) on X11, the
    uinput seat on Wayland (same methods xinput's helpers use)."""
    if _wayland() is not None:
        from musegadget.platforms.linux import wayland
        return wayland.run_input(fn)
    return run(fn)


def open_private():
    """A connection of the caller's own, to the same desktop: a trigger
    checks every few ms, and must neither wait behind a command nor make
    one wait. The caller closes it."""
    if _wayland() is not None:
        raise XError("screen, window and clipboard triggers need an X11 desktop; this is a "
                     "Wayland session (use process/file triggers, or screen.capture/ui.wait)")
    with _lock:
        connect()
        display = _where["display"]
    try:
        from Xlib import display as xdisplay
        return xdisplay.Display(display)
    except Exception as exc:  # Xlib raises several unrelated types
        drop()
        raise XError(f"could not open the X desktop {display}: {exc}") from None


def drop() -> None:
    """Forget the connection after an error, so the next command finds it again."""
    global _conn
    with _lock:
        if _conn is not None:
            try:
                _conn.close()
            except Exception:
                pass
        _conn = None


def run(fn):
    """fn(display) on the desktop. A connection gone stale since the last
    command (logout, a new xrdp session) is reopened first; one that breaks
    while fn acts is not retried, so no click or text is sent twice."""
    from Xlib import error as xerror
    broken = (xerror.ConnectionClosedError, ConnectionError, OSError)
    with _lock:
        d = connect()
        try:
            d.get_input_focus()             # one round trip: is it still there?
        except broken:
            drop()
            d = connect()
        try:
            return fn(d)
        except broken:
            drop()
            raise XError("lost the X desktop connection while acting; check the screen "
                         "before repeating") from None
        except xerror.XError as exc:
            raise XError(f"X error: {exc}") from None


_SERVER_PATHS = ("/usr/bin/Xorg", "/usr/lib/xorg/Xorg", "/usr/bin/Xvnc", "/usr/bin/Xtigervnc",
                 "/usr/sbin/xrdp", "/usr/bin/Xvfb")


def available() -> bool:
    """Whether this computer has a desktop (decides if desktop commands register).

    True when a display is up or an X server is installed: xrdp and VNC
    start their display only when someone connects, after the daemon."""
    try:
        from musegadget.platforms.linux import wayland
        if wayland.installed():
            return True             # GNOME / KDE / wlroots Wayland (served by platforms/linux/wayland)
    except Exception as exc:
        log.debug("wayland check failed: %s", exc)
    if not _has_xlib():
        return False
    if os.environ.get("MUSEGADGET_DISPLAY") or candidates():
        return True
    return any(os.path.exists(p) for p in _SERVER_PATHS)


_desktop: list = []


def desktop() -> bool:
    """available(), decided once per process (registration and guide agree)."""
    if not _desktop:
        _desktop.append(available())
    return _desktop[0]


# ---------------------------------------------------------------------------
# The desktop user's D-Bus session (AT-SPI lives on it)
# ---------------------------------------------------------------------------

RUN_USER = "/run/user"


def _environ(proc: str, pid: str) -> dict:
    return {k.decode("utf-8", "replace"): v.decode("utf-8", "replace") for k, v in
            (item.split(b"=", 1) for item in
             _read(os.path.join(proc, pid, "environ")).split(b"\0") if b"=" in item)}


def _uid(path: str) -> int:
    return os.stat(path).st_uid


def find_session_bus(display: str | None = None, proc: str = "/proc",
                     run_user: str = RUN_USER, uid_of=_uid) -> dict:
    """The session bus of whoever uses ``display``: {address, runtime_dir, uid, at_spi}, or {}.

    A process on that display that carries DBUS_SESSION_BUS_ADDRESS wins (the
    one most of them name); else /run/user/<uid>/bus of the user owning those
    processes; else the only non-root /run/user/<uid>/bus there is."""
    display = _norm(display) if display else None
    addresses: dict[str, int] = {}
    runtime: dict[str, str] = {}
    at_spi = ""
    owners: dict[int, int] = {}
    try:
        pids = [p for p in os.listdir(proc) if p.isdigit()]
    except OSError:
        pids = []
    for pid in pids:
        env = _environ(proc, pid)
        if not env.get("DISPLAY") or (display and _norm(env["DISPLAY"]) != display):
            continue
        try:
            uid = uid_of(os.path.join(proc, pid))
        except OSError:
            continue
        if uid == 0:
            continue                    # root's own processes (this daemon) say nothing
        owners[uid] = owners.get(uid, 0) + 1
        address = env.get("DBUS_SESSION_BUS_ADDRESS")
        if address:
            addresses[address] = addresses.get(address, 0) + 1
            if env.get("XDG_RUNTIME_DIR"):
                runtime[address] = env["XDG_RUNTIME_DIR"]
        at_spi = at_spi or env.get("AT_SPI_BUS_ADDRESS", "")
    if addresses:
        address = max(addresses, key=addresses.get)
        uid = max(owners, key=owners.get) if owners else None
        return {"address": address, "runtime_dir": runtime.get(address), "uid": uid,
                "at_spi": at_spi}
    uids = sorted(owners, key=lambda u: -owners[u])
    if not uids:
        try:
            uids = [int(u) for u in os.listdir(run_user) if u.isdigit() and u != "0"]
        except OSError:
            uids = []
        if len(uids) != 1:
            return {}
    for uid in uids:
        bus = os.path.join(run_user, str(uid), "bus")
        if os.path.exists(bus):
            return {"address": f"unix:path={bus}", "runtime_dir": os.path.dirname(bus), "uid": uid}
    return {}


def ensure_session_bus(**where) -> bool:
    """Set DBUS_SESSION_BUS_ADDRESS (and XDG_RUNTIME_DIR) to the desktop user's
    session when this daemon (root, systemd) has none, before AT-SPI connects.
    MUSEGADGET_DBUS_ADDRESS overrides the search. True when an address is set."""
    if os.environ.get("DBUS_SESSION_BUS_ADDRESS") or os.environ.get("AT_SPI_BUS_ADDRESS"):
        return True
    wl = None if os.environ.get("MUSEGADGET_DBUS_ADDRESS") else _wayland()
    if wl is not None and wl.bus:
        # Wayland: the session logind/its processes name (no DISPLAY to search by).
        os.environ["DBUS_SESSION_BUS_ADDRESS"] = wl.bus
        if wl.runtime_dir and not os.environ.get("XDG_RUNTIME_DIR"):
            os.environ["XDG_RUNTIME_DIR"] = wl.runtime_dir
        if wl.env.get("AT_SPI_BUS_ADDRESS"):
            os.environ["AT_SPI_BUS_ADDRESS"] = wl.env["AT_SPI_BUS_ADDRESS"]
        log.info("accessibility: Wayland session bus %s (uid %s)", wl.bus, wl.uid)
        return True
    wanted = os.environ.get("MUSEGADGET_DBUS_ADDRESS")
    found = {"address": wanted} if wanted else find_session_bus(
        where.pop("display", None) or _where.get("display") or os.environ.get("DISPLAY"), **where)
    if not found.get("address"):
        return False
    os.environ["DBUS_SESSION_BUS_ADDRESS"] = found["address"]
    if found.get("runtime_dir") and not os.environ.get("XDG_RUNTIME_DIR"):
        os.environ["XDG_RUNTIME_DIR"] = found["runtime_dir"]
    if found.get("at_spi"):
        os.environ["AT_SPI_BUS_ADDRESS"] = found["at_spi"]     # skips asking the session bus
    log.info("accessibility: session bus %s (uid %s)", found["address"], found.get("uid"))
    return True


def facts() -> dict:
    """For device.health: the Wayland session and what it can do, else the X
    display in use, if any was opened."""
    try:
        from musegadget.platforms.linux import wayland
        desktop = wayland.facts()
    except Exception as exc:
        desktop = {"error": str(exc)[:200]}
    if desktop:
        return {"desktop": desktop}
    with _lock:
        return {"display": dict(_where)} if _where else {}


# --- AT-SPI as the desktop user -------------------------------------------
# A root daemon cannot read most applications over AT-SPI: GTK3 (Thunar),
# Chromium/Brave and Firefox serve their tree on a private peer-to-peer D-Bus
# socket that accepts only their own user, and the user's session bus turns
# root away too. So the connections are opened with the desktop user's
# real and effective uid, switched on the calling thread only (raw setresuid; glibc's
# wrappers would switch every thread of the daemon). A connection keeps the
# uid it was opened with, so the rest of the work runs as root again.

_SYSCALLS = {   # machine: (setresuid, setresgid)
    "x86_64": (117, 119), "amd64": (117, 119),
    "aarch64": (147, 149), "arm64": (147, 149),
    "armv7l": (208, 210), "armv6l": (208, 210), "armhf": (208, 210),
    "i686": (208, 210), "i386": (208, 210),
    "riscv64": (147, 149), "ppc64le": (164, 169), "s390x": (208, 210),
}


def desktop_uid(proc: str = "/proc") -> int | None:
    """The uid of the desktop's user: MUSEGADGET_DESKTOP_UID, else the owner of
    the session bus socket, else the user owning the display's processes."""
    wanted = os.environ.get("MUSEGADGET_DESKTOP_UID", "").strip()
    if wanted.isdigit():
        return int(wanted)
    wl = _wayland()
    if wl is not None and wl.uid is not None:
        return wl.uid
    address = os.environ.get("DBUS_SESSION_BUS_ADDRESS", "")
    for part in address.split(";"):
        m = re.search(r"(?:^|[:,])path=([^,;]+)", part)
        if m:
            try:
                return _uid(m.group(1))
            except OSError:
                pass
    found = find_session_bus(_where.get("display") or os.environ.get("DISPLAY"), proc=proc)
    return found.get("uid")


class _ThreadIds:
    """Switch this thread's real and effective uid/gid and back (saved ids stay root)."""

    def __init__(self, uid: int, gid: int, calls: tuple[int, int]):
        import ctypes
        self.libc = ctypes.CDLL(None, use_errno=True)
        self.uid, self.gid, (self.nr_uid, self.nr_gid) = uid, gid, calls

    def _call(self, nr: int, value: int) -> None:
        import ctypes
        # real and effective (libdbus authenticates with the real uid); the saved
        # uid stays root so the thread can switch back
        if self.libc.syscall(ctypes.c_long(nr), ctypes.c_long(value), ctypes.c_long(value),
                             ctypes.c_long(-1)) != 0:
            err = ctypes.get_errno()
            raise OSError(err, os.strerror(err))

    def __enter__(self):
        self._call(self.nr_gid, self.gid)
        try:
            self._call(self.nr_uid, self.uid)
        except OSError:
            self._call(self.nr_gid, 0)
            raise
        return self

    def __exit__(self, *exc):
        self._call(self.nr_uid, 0)
        self._call(self.nr_gid, 0)
        return False


class _Nothing:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def as_desktop_user():
    """A context in which this thread acts as the desktop user, when the daemon
    is root and the desktop belongs to someone else; otherwise it does nothing."""
    if not hasattr(os, "geteuid") or os.geteuid() != 0:
        return _Nothing()
    uid = desktop_uid()
    if not uid:
        return _Nothing()
    calls = _SYSCALLS.get(os.uname().machine)
    if calls is None:
        log.warning("accessibility: cannot switch to uid %s on %s; reading as root",
                    uid, os.uname().machine)
        return _Nothing()
    try:
        import pwd
        gid = pwd.getpwuid(uid).pw_gid
    except (KeyError, ImportError):
        gid = uid
    return _ThreadIds(uid, gid, calls)


def desktop_env(uid: int | None = None) -> dict:
    """The environment a program started for the desktop user needs: the display,
    its cookie, the session bus, the runtime dir and the user's own HOME/USER."""
    wl = _wayland()
    if wl is not None:
        from musegadget.platforms.linux.wayland import session as wsession
        return wsession.user_env(wl)
    env = dict(os.environ)
    if _where.get("display"):
        env["DISPLAY"] = _where["display"]
    if _where.get("xauthority"):
        env["XAUTHORITY"] = _where["xauthority"]
    ensure_session_bus()
    for key in ("DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR"):
        if os.environ.get(key):
            env[key] = os.environ[key]
    env.pop("AT_SPI_BUS_ADDRESS", None)     # programs find the bus themselves
    if uid is not None:
        try:
            import pwd
            user = pwd.getpwuid(uid)
            env.update(HOME=user.pw_dir, USER=user.pw_name, LOGNAME=user.pw_name)
            env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{uid}")
        except (KeyError, ImportError):
            pass
    return env


def spawn_desktop(argv: list[str], env_extra: dict | None = None, cwd: str | None = None):
    """Start a program on the desktop, detached, as the desktop's user when this
    daemon is root and the desktop belongs to someone else (a browser started as
    root would use root's profile and refuse to run sandboxed). Returns the Popen."""
    import subprocess
    wl = _wayland()
    if wl is not None:
        from musegadget.platforms.linux.wayland import session as wsession
        return wsession.popen(wl, argv, cwd=cwd, extra_env=env_extra)
    uid = None
    kwargs: dict = {}
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        uid = desktop_uid()
        if uid:
            try:
                import pwd
                user = pwd.getpwuid(uid)
                kwargs.update(user=uid, group=user.pw_gid, extra_groups=os.getgrouplist(
                    user.pw_name, user.pw_gid))
                cwd = cwd or user.pw_dir
            except (KeyError, ImportError):
                # No passwd entry: drop root's groups too, or the program would
                # run as the user but keep gid 0 and root's supplementary groups.
                kwargs.update(user=uid, group=uid, extra_groups=[])
        else:
            uid = None
    env = desktop_env(uid)
    env.update(env_extra or {})
    return subprocess.Popen(argv, env=env, cwd=cwd, stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            start_new_session=True, close_fds=True, **kwargs)
