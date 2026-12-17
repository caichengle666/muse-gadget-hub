"""The X11 desktop a Linux daemon drives: which display, which cookie.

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


def open_private():
    """A connection of the caller's own, to the same desktop: a trigger
    checks every few ms, and must neither wait behind a command nor make
    one wait. The caller closes it."""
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


def facts() -> dict:
    """For device.health: the display in use, if any was opened."""
    with _lock:
        return {"display": dict(_where)} if _where else {}
