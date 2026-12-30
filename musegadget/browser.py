"""``browser.*``: drive Chrome or Edge through the DevTools protocol (CDP).

A web page seen through UI Automation is thousands of controls and slow
to walk; CDP reads the page itself. ``browser.start`` picks the browser:
one with a debugging port on this PC (its own profile under the state
dir, since Chrome 136 ignores the port on the default profile), or with
``attach=true`` the user's own Chrome/Edge, once its remote debugging is
on at chrome://inspect/#remote-debugging (Chrome 144+). That mode has no
/json HTTP side: the browser writes its port and socket path to
DevToolsActivePort in its user data dir, and asks the user to allow
every new connection.

So the daemon keeps ONE browser-level WebSocket (``Connection``) and every
command reuses it: tabs come from ``Target.*``, and a page is a flattened
session (``Target.attachToTarget flatten=true``) whose messages carry its
``sessionId``. A reader thread routes answers by id and events by session.
The connection is dialed again only after it closed (browser quit, user
revoked), under a lock, so concurrent commands never stack prompts.

Input goes through ``Input.dispatch*``: trusted events, delivered even when
the window is behind others or minimized. A JavaScript dialog blocks the
page; any command that meets one reports it, and ``browser.dialog``
answers it.
"""

from __future__ import annotations

import base64
import io
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from musegadget import config, outcome

LINUX = os.name != "nt"        # any POSIX desktop (a Mac too, with MAC's paths)
MAC = sys.platform == "darwin"

DEFAULT_PORT = 9222
HOST = "127.0.0.1"
START_WAIT_S = 20
ATTACH_WAIT_S = 60          # the user has to click Allow in the browser
PROBE_S = 1.0               # finding the tab the user is looking at
DEFAULT_TIMEOUT_MS = 15_000
MAX_TIMEOUT_MS = 120_000
ELEMENT_WAIT_MS = 5_000
MAX_RESULT_CHARS = 100_000
MAX_TEXT_CHARS = 20_000
PROFILES_DIR = "browser-profiles"
USER_DATA = {"chrome": ("Google", "Chrome", "User Data"), "edge": ("Microsoft", "Edge", "User Data")}
# Linux: under the desktop user's home (the daemon is often root).
LINUX_USER_DATA = {"chrome": (".config", "google-chrome"), "chromium": (".config", "chromium"),
                   "edge": (".config", "microsoft-edge"),
                   "brave": (".config", "BraveSoftware", "Brave-Browser")}
LINUX_BROWSERS = {      # name: (programs on PATH, common install paths)
    "chrome": (("google-chrome", "google-chrome-stable"),
               ("/opt/google/chrome/chrome", "/usr/bin/google-chrome", "/usr/bin/google-chrome-stable")),
    "chromium": (("chromium", "chromium-browser"),
                 ("/usr/bin/chromium", "/usr/bin/chromium-browser", "/usr/lib/chromium/chromium",
                  "/usr/lib/chromium-browser/chromium-browser", "/snap/bin/chromium")),
    "edge": (("microsoft-edge", "microsoft-edge-stable"),
             ("/opt/microsoft/msedge/msedge", "/usr/bin/microsoft-edge", "/usr/bin/microsoft-edge-stable")),
    "brave": (("brave-browser", "brave"),
              ("/opt/brave.com/brave/brave", "/usr/bin/brave-browser", "/snap/bin/brave")),
}
# Mac: user data under ~/Library/Application Support, programs inside their .app.
MAC_USER_DATA = {"chrome": ("Google", "Chrome"), "chromium": ("Chromium",), "edge": ("Microsoft Edge",),
                 "brave": ("BraveSoftware", "Brave-Browser")}
MAC_BROWSERS = {
    "chrome": "Google Chrome.app/Contents/MacOS/Google Chrome",
    "chromium": "Chromium.app/Contents/MacOS/Chromium",
    "edge": "Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    "brave": "Brave Browser.app/Contents/MacOS/Brave Browser",
}
# Without it Chromium on Linux keeps its page tree off AT-SPI (ui.* sees nothing).
LINUX_FLAGS = ("--force-renderer-accessibility",)
_RECONNECT_MS = (ATTACH_WAIT_S + 10) * 1000     # any command may have to reconnect

_TAB = {"type": "string", "description": "Tab: id, index from browser.tabs, or title/url substring. Default: the active tab."}
_TIMEOUT = {"type": "integer", "description": f"Default {DEFAULT_TIMEOUT_MS}, max {MAX_TIMEOUT_MS}."}
_TARGET = {
    "selector": {"type": "string", "description": "CSS selector; //... or xpath:... for XPath; text=... for the smallest visible element containing that text."},
    "x": {"type": "number", "description": "Viewport x in CSS pixels (instead of selector)."},
    "y": {"type": "number", "description": "Viewport y in CSS pixels."},
}

SPECS = {
    "browser.start": {
        "description": (
            "Connect to Chrome or Edge: start one with a debugging port (its own profile) "
            "or use the one already listening on that port; or, with attach, the user's "
            "running browser (remote debugging on at chrome://inspect/#remote-debugging, "
            "Chrome 144+; the user must click Allow in the browser, which then shows it is "
            "controlled by automated software). Other browser.* commands use the browser "
            "it connected to."
        ),
        "required": {},
        "optional": {
            "attach": {"type": "boolean", "description": "Take over the user's running browser and its profile: through DevToolsActivePort (inspect switch, asks Allow), else a debugging port it was started with (its command line, the last browser.start port, 9222-9229). A failed attach keeps the previous browser."},
            "browser": {"type": "string", "description": "chrome or edge (Linux also chromium, brave). Default: chrome if installed (attach: if its remote debugging is on), else edge (Linux: then chromium, brave)."},
            "port": {"type": "integer", "description": f"Debugging port (not with attach). Default {DEFAULT_PORT}."},
            "profile": {"type": "string", "description": "Profile name (kept between runs; not with attach). Default muse."},
            "url": {"type": "string", "description": "Open this page in a new tab."},
        },
        "timeout_ms": _RECONNECT_MS + START_WAIT_S * 1000,
    },
    "browser.tabs": {
        "description": "List tabs (id, index, title, url; the active tab first), or open (url), close or activate one.",
        "required": {},
        "optional": {
            "action": {"type": "string", "description": "list (default), open, close, activate."},
            "tab": _TAB,
            "url": {"type": "string", "description": "open: the page to load."},
        },
        "timeout_ms": _RECONNECT_MS,
    },
    "browser.eval": {
        "description": "Run JavaScript in a tab and return its value (JSON); promises are awaited.",
        "required": {"expression": {"type": "string", "description": "JavaScript expression or IIFE."}},
        "optional": {"tab": _TAB, "timeout_ms": _TIMEOUT},
        "timeout_ms": MAX_TIMEOUT_MS + _RECONNECT_MS,
    },
    "browser.navigate": {
        "description": "Load a url, or go back, forward or reload, and wait for the page.",
        "required": {},
        "optional": {
            "url": {"type": "string", "description": "Page to load."},
            "history": {"type": "string", "description": "back, forward or reload (instead of url)."},
            "wait": {"type": "string", "description": "load (default), dom or none."},
            "tab": _TAB, "timeout_ms": _TIMEOUT,
        },
        "timeout_ms": MAX_TIMEOUT_MS + _RECONNECT_MS,
    },
    "browser.input": {
        "description": (
            "Trusted mouse/keyboard input in a tab, delivered even in the background: "
            "click, double, right, hover, type (text), keys (combo), scroll. A selector "
            "target is waited for, scrolled into view and checked not covered."
        ),
        "required": {"action": {"type": "string", "description": "click, double, right, hover, type, keys, scroll."}},
        "optional": {
            **_TARGET,
            "text": {"type": "string", "description": "type: text to insert (into the target if given, else the focused element)."},
            "keys": {"type": "string", "description": "keys: combo such as enter, ctrl+a, shift+tab."},
            "dx": {"type": "number", "description": "scroll: CSS pixels right."},
            "dy": {"type": "number", "description": "scroll: CSS pixels down."},
            "force": {"type": "boolean", "description": "Act even if another element covers the target, or while a person is using the device."},
            "tab": _TAB, "timeout_ms": _TIMEOUT,
        },
        "timeout_ms": MAX_TIMEOUT_MS + _RECONNECT_MS,
    },
    "browser.screenshot": {
        "description": "Screenshot of a tab (works in the background) as base64 JPEG; scale = image px per CSS px.",
        "required": {},
        "optional": {
            "selector": {"type": "string", "description": "Only this element."},
            "full_page": {"type": "boolean", "description": "The whole page, not just the viewport."},
            "max_width": {"type": "integer", "description": "Default 1280."},
            "quality": {"type": "integer", "description": "JPEG quality 10-95. Default 70."},
            "save_path": {"type": "string", "description": "Save on the device (absolute .jpg path) instead of returning it."},
            "tab": _TAB, "timeout_ms": _TIMEOUT,
        },
        "timeout_ms": MAX_TIMEOUT_MS + _RECONNECT_MS,
    },
    "browser.dialog": {
        "description": "Answer the alert/confirm/prompt/beforeunload dialog open in a tab.",
        "required": {},
        "optional": {
            "accept": {"type": "boolean", "description": "OK (default true) or Cancel."},
            "text": {"type": "string", "description": "prompt: the text to enter."},
            "tab": _TAB,
        },
        "timeout_ms": _RECONNECT_MS,
    },
}


class BrowserError(Exception):
    """A browser.* command could not be carried out. ``reason`` is a short code
    (browser.start puts it first in the message: "not_installed: ...")."""

    def __init__(self, message: str = "", reason: str = "") -> None:
        super().__init__(f"{reason}: {message}" if reason else message)
        self.reason = reason


class DialogOpen(BrowserError):
    def __init__(self, dialog: dict) -> None:
        self.dialog = dialog
        super().__init__(f"a {dialog.get('type', 'dialog')} dialog is open in the tab "
                         f"({dialog.get('message', '')!r}); answer it with browser.dialog")


class ConnectionGone(BrowserError):
    """The browser connection closed; the next command dials again."""


class SessionGone(BrowserError):
    """The page session no longer exists; attach again."""


# ---------------------------------------------------------------------------
# Parameters
# ---------------------------------------------------------------------------

def port_param(value) -> int:
    if value in (None, ""):
        return DEFAULT_PORT
    try:
        port = int(value)
    except (TypeError, ValueError):
        raise BrowserError("port must be a number") from None
    if not 1024 <= port <= 65535:
        raise BrowserError("port must be 1024-65535")
    return port


def timeout_param(value, default: int = DEFAULT_TIMEOUT_MS) -> float:
    if value in (None, ""):
        return default / 1000
    try:
        ms = int(value)
    except (TypeError, ValueError):
        raise BrowserError("timeout_ms must be a number") from None
    return max(100, min(ms, MAX_TIMEOUT_MS)) / 1000


def check_url(url) -> str:
    if not isinstance(url, str) or not url.strip():
        raise BrowserError("url is required")
    url = url.strip()
    if "://" not in url and not url.startswith(("about:", "data:", "file:", "chrome:", "edge:")):
        url = "https://" + url
    return url


# ---------------------------------------------------------------------------
# Finding the browser's WebSocket
# ---------------------------------------------------------------------------

# Never through a proxy: a system proxy (or HTTP_PROXY) would swallow 127.0.0.1.
_DIRECT = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def version(port: int) -> dict:
    """/json/version of a browser started with --remote-debugging-port."""
    try:
        with _DIRECT.open(f"http://{HOST}:{port}/json/version", timeout=2.0) as response:
            info = json.loads(response.read().decode("utf-8", "replace"))
    except (urllib.error.URLError, OSError, ValueError):
        raise BrowserError(f"no browser listening on port {port}; run browser.start "
                           "(attach=true for the user's own browser)") from None
    if not isinstance(info, dict) or not info.get("webSocketDebuggerUrl"):
        raise BrowserError(f"port {port} is not a browser debugging port")
    return info


def attach_hint(name: str) -> str:
    scheme = name if name in ("edge", "brave") else "chrome"
    return (f"open {scheme}://inspect/#remote-debugging in {name.capitalize()}, turn on remote "
            f"debugging, then run browser.start attach=true and click Allow when it asks")


def browser_names(linux: bool | None = None) -> tuple[str, ...]:
    """The browsers browser= takes, in the default order."""
    return ("chrome", "edge", "chromium", "brave") if (LINUX if linux is None else linux) else ("chrome", "edge")


def _check_which(which: str | None, linux: bool | None = None) -> list[str]:
    names = browser_names(linux)
    if which is not None and which not in names:
        raise BrowserError("browser must be " + ", ".join(names[:-1]) + " or " + names[-1])
    return [which] if which else list(names)


def desktop_user() -> tuple[int, int, Path] | None:
    """(uid, gid, home) of the desktop's user on Linux when this daemon is root
    and the desktop belongs to someone else (systemd); None to use our own."""
    if not LINUX or not hasattr(os, "geteuid") or os.geteuid() != 0:
        return None         # only root can start the browser as someone else
    try:
        from musegadget.platforms.linux import xsession
        uid = xsession.desktop_uid()
    except Exception:
        uid = None
    if uid is None or uid == os.geteuid():
        return None
    try:
        import pwd
        user = pwd.getpwuid(uid)
    except (KeyError, ImportError):
        return None
    return uid, user.pw_gid, Path(user.pw_dir)


def desktop_home() -> Path:
    user = desktop_user()
    return user[2] if user else Path.home()


def user_data_dir(which: str | None) -> tuple[str, Path]:
    """(name, user data dir) of the browser to attach to: the one asked for,
    else the first whose remote debugging is on, else Chrome."""
    names = _check_which(which)
    if MAC:
        support = Path.home() / "Library" / "Application Support"
        dirs = {name: support.joinpath(*MAC_USER_DATA[name]) for name in names}
    elif LINUX:
        home = desktop_home()
        dirs = {name: home.joinpath(*LINUX_USER_DATA[name]) for name in names}
    else:
        root = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
        dirs = {name: root.joinpath(*USER_DATA[name]) for name in names}
    for name in names:
        if (dirs[name] / "DevToolsActivePort").is_file():
            return name, dirs[name]
    # A browser browser.start launched runs on our own profile, not the default one.
    try:
        ours = [d for d in profile_dir("muse").parent.iterdir()
                if (d / "DevToolsActivePort").is_file()]
    except (OSError, BrowserError):
        ours = []
    if ours:
        newest = max(ours, key=lambda d: (d / "DevToolsActivePort").stat().st_mtime)
        return names[0], newest
    return names[0], dirs[names[0]]


def active_port(name: str, directory: Path) -> str:
    """ws:// url from DevToolsActivePort (line 1 port, line 2 path)."""
    try:
        lines = (directory / "DevToolsActivePort").read_text(encoding="utf-8").split()
        port, path = int(lines[0]), lines[1]
    except FileNotFoundError:
        raise BrowserError(f"{name.capitalize()} remote debugging is not on; {attach_hint(name)}") from None
    except (OSError, ValueError, IndexError):
        raise BrowserError(f"cannot read {directory / 'DevToolsActivePort'}; {attach_hint(name)}") from None
    return f"ws://{HOST}:{port}{path}"


# A browser started with a fixed --remote-debugging-port writes no
# DevToolsActivePort (Chromium writes it only for port 0 or the inspect
# switch), so attach also looks for a debugging port it can reach directly.
SCAN_PORTS = range(9222, 9230)
EXE_MARKS = {"chrome": ("chrome",), "chromium": ("chromium",), "edge": ("msedge", "microsoft-edge"),
             "brave": ("brave",)}
_started_port: int | None = None        # the last port browser.start used


def _exe_name(exe: str) -> str | None:
    base = os.path.basename(exe.replace("\\", "/")).lower()
    path = exe.lower()
    for name in ("brave", "edge", "chromium", "chrome"):    # chrome last: others contain it in paths
        if any(mark in base for mark in EXE_MARKS[name]) or (name == "brave" and "brave" in path):
            return name
    return None


def debug_ports_from_processes() -> list[tuple[str, int]]:
    """(browser, port) for each running browser started with --remote-debugging-port=N."""
    try:
        import psutil
    except ImportError:
        return []
    found = []
    try:
        processes = list(psutil.process_iter(["cmdline"]))
    except Exception:
        return []
    for process in processes:
        try:
            cmdline = process.info.get("cmdline") or []
        except Exception:
            continue
        if not cmdline or any(a.startswith("--type=") for a in cmdline):
            continue        # renderers and helpers
        for arg in cmdline[1:]:
            if arg.startswith("--remote-debugging-port="):
                try:
                    port = int(arg.split("=", 1)[1])
                except ValueError:
                    continue
                name = _exe_name(cmdline[0])
                if port > 0 and name and (name, port) not in found:
                    found.append((name, port))
    return found


def find_debug_port(which: str | None, processes=None, probe=None) -> tuple[str, int, str] | None:
    """(browser, port, where) of a debugging port that answers /json/version:
    a running browser's --remote-debugging-port (the one asked for), the port
    browser.start last used, then 9222-9229. None when none answers."""
    processes = debug_ports_from_processes() if processes is None else processes
    probe = probe or version
    names = _check_which(which)
    candidates: list[tuple[str, int, str]] = []
    for name, port in processes:
        if name in names:
            candidates.append((name, port, "command line"))
    others = {port for name, port in processes if name not in names}
    if _started_port and _started_port not in others:
        candidates.append((which or names[0], _started_port, "browser.start"))
    for port in SCAN_PORTS:
        if port not in others:
            candidates.append((which or names[0], port, "scan"))
    tried = set()
    for name, port, where in candidates:
        if port in tried:
            continue
        tried.add(port)
        try:
            probe(port)
        except BrowserError:
            continue
        return name, port, where
    return None


# ---------------------------------------------------------------------------
# The browser-level connection
# ---------------------------------------------------------------------------

def _open_ws(url: str, timeout: float):
    from websockets.sync.client import connect
    # No keepalive pings: Chrome's DevTools server need not answer them, and a
    # missed pong would drop the connection (one more Allow prompt). A browser
    # that quits or revokes closes the socket, which the reader sees.
    opened = connect(url, open_timeout=timeout, max_size=64 * 1024 * 1024,
                     compression=None, proxy=None, ping_interval=None)
    return opened.__enter__()           # the form every websockets version takes


class Connection:
    """One WebSocket to the browser. ``call`` may be used from any thread;
    a reader thread hands answers to callers by id and keeps page state
    (open dialog, session) up to date from events."""

    def __init__(self, ws, label: str) -> None:
        self.ws, self.label = ws, label
        self.alive = True
        self.cond = threading.Condition()
        self.answers: dict[int, dict] = {}
        self.waiting: set[int] = set()
        self.next_id = 0
        self.pages: dict[str, Page] = {}        # targetId -> Page
        self.sessions: dict[str, Page] = {}     # sessionId -> Page
        self.attach_lock = threading.Lock()
        self.product = ""
        threading.Thread(target=self._read, name="browser-cdp", daemon=True).start()

    def close(self) -> None:
        try:
            self.ws.close()
        except Exception:
            pass

    def _read(self) -> None:
        try:
            for raw in self.ws:
                try:                    # one bad message must not end the reader
                    message = json.loads(raw)
                    with self.cond:
                        if message.get("id") in self.waiting:
                            self.answers[message["id"]] = message
                        elif "method" in message:
                            self._event(message)
                        self.cond.notify_all()
                except Exception:
                    continue
        except Exception:
            pass
        finally:
            with self.cond:
                self.alive = False
                self.cond.notify_all()
            self.close()            # a reader that ended leaves no half-open socket

    def _event(self, message: dict) -> None:
        method, params = message["method"], message.get("params", {})
        if method == "Target.detachedFromTarget":
            page = self.sessions.pop(params.get("sessionId"), None)
            if page:
                page.session, page.enabled = None, False
            return
        page = self.sessions.get(message.get("sessionId"))
        if page is None:
            return
        if method == "Page.javascriptDialogOpening":
            page.dialog = {"type": params.get("type"), "message": params.get("message", ""),
                           "default": params.get("defaultPrompt", "")}
        elif method == "Page.javascriptDialogClosed":
            page.dialog = None

    def send(self, method: str, params: dict | None = None, session: str | None = None) -> int:
        with self.cond:
            if not self.alive:
                raise ConnectionGone(f"the {self.label} connection closed; the next command reconnects")
            self.next_id += 1
            my_id = self.next_id
            self.waiting.add(my_id)
        message = {"id": my_id, "method": method, "params": params or {}}
        if session:
            message["sessionId"] = session
        if method.startswith(_CHANGES_PREFIX) or method in _CHANGES:
            outcome.sending()
        try:
            self.ws.send(json.dumps(message))
        except Exception as exc:
            self.close()
            raise ConnectionGone(f"the {self.label} connection closed: {exc}") from None
        return my_id

    def wait(self, my_id: int, method: str, timeout: float, page: Page | None = None,
             dialog_ok: bool = False) -> dict:
        deadline = time.monotonic() + timeout
        with self.cond:
            try:
                while my_id not in self.answers:
                    if not self.alive:
                        raise ConnectionGone(f"the {self.label} connection closed; the next command reconnects")
                    if page and page.dialog and not dialog_ok:
                        raise DialogOpen(page.dialog)
                    left = deadline - time.monotonic()
                    if left <= 0:
                        raise BrowserError(f"{method} got no answer within {timeout:g} s")
                    self.cond.wait(left)
                message = self.answers.pop(my_id)
            finally:
                self.waiting.discard(my_id)
        if "error" in message:
            error = message["error"]
            text = str(error.get("message", error))
            if error.get("code") == -32001 or "Session with given id not found" in text:
                raise SessionGone(text)
            raise BrowserError(f"{method}: {text}")
        return message.get("result", {})

    def call(self, method: str, params: dict | None = None, timeout: float = DEFAULT_TIMEOUT_MS / 1000,
             page: Page | None = None, dialog_ok: bool = False) -> dict:
        my_id = self.send(method, params, page.session if page else None)
        return self.wait(my_id, method, timeout, page, dialog_ok)

    def page(self, target_id: str) -> Page:
        with self.cond:
            return self.pages.setdefault(target_id, Page(self, target_id))

    def tab_list(self) -> list[dict]:
        infos = self.call("Target.getTargets", {}, 10).get("targetInfos", [])
        return [{"id": t.get("targetId", ""), "title": t.get("title", ""), "url": t.get("url", "")}
                for t in infos if t.get("type") == "page"]

    def targets(self) -> list[dict]:
        """Tabs, the one the user is looking at first."""
        tabs = self.tab_list()
        with self.cond:
            ids = {t["id"] for t in tabs}
            for gone in [p for i, p in self.pages.items() if i not in ids]:
                self.pages.pop(gone.target_id)
                self.sessions.pop(gone.session, None)
        rank = self._probe(tabs)
        return sorted(tabs, key=lambda t: -rank.get(t["id"], 0))

    def _probe(self, tabs: list[dict]) -> dict[str, int]:
        """2 for the focused tab, 1 for visible ones; all asked at once and a
        tab that does not answer in time (frozen, dialog) is just ranked 0."""
        deadline = time.monotonic() + PROBE_S
        pages = [self.page(t["id"]) for t in tabs]
        asked = [(p, self.send("Target.attachToTarget", {"targetId": p.target_id, "flatten": True}))
                 for p in pages if not p.session]
        for page, my_id in asked:
            try:
                page.adopt(self.wait(my_id, "attach", max(0.01, deadline - time.monotonic())))
            except BrowserError:
                pass
        asked = [(p, self.send("Runtime.evaluate", {"expression": "document.visibilityState + document.hasFocus()",
                                                    "returnByValue": True}, p.session))
                 for p in pages if p.session]
        rank = {}
        for page, my_id in asked:
            try:
                value = self.wait(my_id, "probe", max(0.01, deadline - time.monotonic()))["result"]["value"]
            except (BrowserError, KeyError, TypeError):
                continue
            rank[page.target_id] = 2 if value == "visibletrue" else int(str(value).startswith("visible"))
        return rank


class Page:
    """A tab as a flattened session on the connection, attached on first use
    and again whenever the browser drops the session."""

    def __init__(self, conn: Connection, target_id: str) -> None:
        self.conn, self.target_id = conn, target_id
        self.session: str | None = None
        self.enabled = False
        self.dialog: dict | None = None

    def adopt(self, attached: dict) -> None:
        with self.conn.cond:
            self.session, self.enabled = attached["sessionId"], False
            self.dialog = None              # Page.enable reports one still open
            self.conn.sessions[self.session] = self

    def ensure(self) -> None:
        with self.conn.attach_lock:
            if self.session is None:
                self.adopt(self.conn.call("Target.attachToTarget",
                                          {"targetId": self.target_id, "flatten": True}, 10))
            if not self.enabled:
                self.conn.call("Page.enable", {}, 5, page=self, dialog_ok=True)
                self.enabled = True

    def call(self, method: str, params: dict | None = None, timeout: float = DEFAULT_TIMEOUT_MS / 1000,
             dialog_ok: bool = False) -> dict:
        for attempt in (0, 1):
            try:
                self.ensure()
                return self.conn.call(method, params, timeout, page=self, dialog_ok=dialog_ok)
            except SessionGone:
                self.session, self.enabled = None, False
                if attempt:
                    raise BrowserError("the tab closed or crashed") from None

    def evaluate(self, expression: str, timeout: float, await_promise: bool = True):
        result = self.call("Runtime.evaluate", {
            "expression": expression, "returnByValue": True, "awaitPromise": await_promise,
            "userGesture": True, "timeout": int(timeout * 1000)}, timeout + 2)
        if result.get("exceptionDetails"):
            details = result["exceptionDetails"]
            text = (details.get("exception") or {}).get("description") or details.get("text")
            raise BrowserError(f"JavaScript error: {str(text)[:2000]}")
        remote = result.get("result", {})
        if remote.get("type") == "undefined":
            return None
        if "value" in remote:
            return remote["value"]
        return remote.get("description") or remote.get("unserializableValue")


def _dial_port(port: int) -> Connection:
    url = version(port)["webSocketDebuggerUrl"]
    try:
        return Connection(_open_ws(url, 5), f"browser on port {port}")
    except Exception as exc:
        raise BrowserError(f"cannot connect to the browser on port {port}: {type(exc).__name__}: {exc}") from None


def _dial_attach(name: str, directory: Path) -> Connection:
    """The user's browser: it holds the handshake or the first answer until
    the user clicks Allow, and closes or refuses the socket on Deny."""
    url = active_port(name, directory)
    title, deadline = name.capitalize(), time.monotonic() + ATTACH_WAIT_S
    try:
        conn = Connection(_open_ws(url, ATTACH_WAIT_S), title)
    except TimeoutError:
        raise BrowserError(f"{title} was not allowed within {ATTACH_WAIT_S} s; {attach_hint(name)}") from None
    except OSError:
        raise BrowserError(f"{title} is not running or its remote debugging is off; {attach_hint(name)}") from None
    except Exception as exc:
        raise BrowserError(f"{title} refused the connection ({type(exc).__name__}: {exc}); "
                           f"{attach_hint(name)}") from None
    try:
        info = conn.call("Browser.getVersion", {}, max(1.0, deadline - time.monotonic()))
    except ConnectionGone:
        raise BrowserError(f"{title} declined the connection; {attach_hint(name)}") from None
    except BrowserError:
        conn.close()
        raise BrowserError(f"{title} was not allowed within {ATTACH_WAIT_S} s; {attach_hint(name)}") from None
    conn.product = info.get("product", "")
    return conn


_lock = threading.Lock()
_conn: Connection | None = None
_endpoint: tuple = ("port", DEFAULT_PORT)


def connection(endpoint: tuple | None = None) -> tuple[Connection, bool]:
    """(the live connection, whether it was already open). Switches to
    ``endpoint`` if given; dials only when there is no live connection, and
    one caller at a time, so a reconnect never stacks Allow prompts."""
    global _conn, _endpoint
    with _lock:
        if endpoint and endpoint != _endpoint:
            # Dial first: a failed switch keeps the browser we had (and its mode).
            new = _dial(endpoint)
            if _conn:
                _conn.close()
            _conn, _endpoint = new, endpoint
            return _conn, False
        if _conn is not None and _conn.alive:
            return _conn, True
        _conn = _dial(_endpoint)
        return _conn, False


def _dial(endpoint: tuple) -> Connection:
    return _dial_port(endpoint[1]) if endpoint[0] == "port" else _dial_attach(*endpoint[1:])


def describe_tabs(targets: list[dict]) -> list[dict]:
    return [{"index": i, **t} for i, t in enumerate(targets)]


def pick_tab(targets: list[dict], tab=None) -> dict:
    """The tab ``tab`` names: index, id (or its first 6+ chars), or title/url
    substring; default the first (the one the user is looking at)."""
    if not targets:
        raise BrowserError("the browser has no open tab; browser.tabs action=open")
    if tab in (None, ""):
        return targets[0]
    text = str(tab).strip()
    if text.isdigit() and int(text) < len(targets) and len(text) < 4:
        return targets[int(text)]
    for target in targets:
        if target.get("id") == text or (len(text) >= 6 and target.get("id", "").startswith(text)):
            return target
    wanted = text.casefold()
    for target in targets:
        if wanted in target.get("title", "").casefold() or wanted in target.get("url", "").casefold():
            return target
    names = "; ".join(f"{i}: {t.get('title', '')[:40]}" for i, t in enumerate(targets[:10]))
    raise BrowserError(f"no tab matching {text!r}; tabs: {names}")


def open_page(params: dict) -> tuple[Page, dict]:
    conn, _ = connection()
    target = pick_tab(conn.targets(), params.get("tab"))
    page = conn.page(target["id"])
    page.ensure()
    return page, target


# ---------------------------------------------------------------------------
# Starting or attaching
# ---------------------------------------------------------------------------

def _candidates(which: str) -> list[str]:
    roots = [os.environ.get(k) for k in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")]
    tails = {"chrome": [r"Google\Chrome\Application\chrome.exe"],
             "edge": [r"Microsoft\Edge\Application\msedge.exe"]}[which]
    return [os.path.join(root, tail) for root in roots if root for tail in tails]


def _linux_executable(path: str) -> bool:
    return os.path.isfile(path) and os.access(path, os.X_OK)


def find_browser_linux(which: str | None, exists=_linux_executable, which_fn=None) -> tuple[str, str]:
    """(name, program path) of the browser to start on Linux: PATH first, then
    the usual install paths."""
    which_fn = which_fn or shutil.which
    looked = []
    for name in _check_which(which, linux=True):
        programs, paths = LINUX_BROWSERS[name]
        for program in programs:
            found = which_fn(program)
            if found:
                return name, found
        for path in paths:
            looked.append(path)
            if exists(path):
                return name, path
    other = " or give another browser= (chrome, edge, chromium, brave)" if which else ""
    raise BrowserError(f"{which or 'Chrome, Edge, Chromium or Brave'} is not installed (looked on "
                       f"PATH and in {'; '.join(looked)}); install it{other}", "not_installed")


def find_browser_mac(which: str | None, exists=os.path.isfile) -> tuple[str, str]:
    """(name, program inside its .app) of the browser to start on a Mac."""
    looked = []
    for name in _check_which(which, linux=True):
        for folder in ("/Applications", str(Path.home() / "Applications")):
            path = os.path.join(folder, MAC_BROWSERS[name])
            looked.append(path)
            if exists(path):
                return name, path
    other = " or give another browser= (chrome, edge, chromium, brave)" if which else ""
    raise BrowserError(f"{which or 'Chrome, Edge, Chromium or Brave'} is not installed (looked in "
                       f"{'; '.join(looked)}); install it{other}", "not_installed")


def find_browser(which: str | None, exists=None) -> tuple[str, str]:
    """(name, exe path) of the browser to start."""
    if MAC:
        return find_browser_mac(which, **({"exists": exists} if exists else {}))
    if LINUX:
        return find_browser_linux(which, **({"exists": exists} if exists else {}))
    exists = exists or os.path.isfile
    order = [which] if which else ["chrome", "edge"]
    looked = []
    for name in order:
        if name not in ("chrome", "edge"):
            raise BrowserError("browser must be chrome or edge")
        for path in _candidates(name):
            looked.append(path)
            if exists(path):
                return name, path
        found = shutil.which("chrome" if name == "chrome" else "msedge")
        if found:
            return name, found
    other = " or give browser=edge" if which == "chrome" else (" or give browser=chrome" if which == "edge" else "")
    raise BrowserError(f"{which or 'Chrome or Edge'} is not installed (looked in "
                       f"{'; '.join(looked) or 'PATH'}); install it{other}", "not_installed")


LINUX_PROFILES = (".local", "share", "muse-gadget", PROFILES_DIR)


def profile_dir(name) -> Path:
    name = str(name or "muse").strip()
    if not name or any(c in name for c in '\\/:*?"<>|') or name.startswith("."):
        raise BrowserError("profile must be a plain name")
    user = desktop_user()
    if user:            # the browser runs as the desktop user, who cannot write root's state dir
        return user[2].joinpath(*LINUX_PROFILES, name)
    return config.state_dir() / PROFILES_DIR / name


def make_profile(profile: Path, user=None, chown=None) -> None:
    """Create the profile folder, owned by the desktop user when the browser
    runs as someone else than this daemon."""
    user = desktop_user() if user is None else user
    if not user:
        profile.mkdir(parents=True, exist_ok=True)
        return
    uid, gid, home = user
    chown = chown or os.chown
    missing, folder = [], profile
    while not folder.exists() and folder != home and folder.parent != folder:
        missing.append(folder)
        folder = folder.parent
    profile.mkdir(parents=True, exist_ok=True)
    for folder in reversed(missing):
        try:
            chown(folder, uid, gid)
        except OSError:
            pass


def runs_as_root(user=None) -> bool:
    """The browser we start would run as root (Chromium refuses its sandbox there)."""
    if not LINUX or not hasattr(os, "geteuid") or os.geteuid() != 0:
        return False
    return not (desktop_user() if user is None else user)


def launch_args(exe: str, port: int, profile: Path, url: str | None,
                linux: bool | None = None, as_root: bool = False) -> list[str]:
    args = [exe, f"--remote-debugging-port={port}", f"--user-data-dir={profile}",
            "--no-first-run", "--no-default-browser-check"]
    if LINUX if linux is None else linux:
        args += LINUX_FLAGS
        if as_root:
            args.append("--no-sandbox")     # Chromium will not start sandboxed as root
    # No --remote-allow-origins: web pages must not reach the port; this
    # client sends no Origin header, which Chrome accepts.
    return args + ([url] if url else [])


def port_owner(port: int) -> str:
    """The program listening on this TCP port, best effort: "chrome.exe (pid 1234)".
    psutil reads the system's tables (any system language); netstat is the fallback."""
    try:
        import psutil
    except ImportError:
        psutil = None
    if psutil is not None:
        try:
            for conn in psutil.net_connections(kind="tcp"):
                if conn.status == psutil.CONN_LISTEN and conn.laddr and conn.laddr.port == port and conn.pid:
                    try:
                        name = psutil.Process(conn.pid).name()
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        name = "pid"
                    return f"{name} (pid {conn.pid})"
        except (psutil.AccessDenied, OSError):
            pass
    try:
        if os.name == "nt":
            out = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True, text=True,
                                 timeout=5, errors="replace", creationflags=0x08000000).stdout
            for line in out.splitlines():
                parts = line.split()
                if len(parts) >= 5 and parts[3].upper() == "LISTENING" and parts[1].endswith(f":{port}"):
                    pid = int(parts[4])
                    task = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                                          capture_output=True, text=True, timeout=5, errors="replace",
                                          creationflags=0x08000000).stdout.strip()
                    name = task.split(",")[0].strip('"') if task.startswith('"') else ""
                    return f"{name or 'pid'} (pid {pid})"
        else:
            owner = proc_port_owner(port)
            if owner:
                return owner
            out = subprocess.run(["ss", "-ltnpH", f"sport = :{port}"], capture_output=True,
                                 text=True, timeout=5).stdout
            if 'users:(("' in out:
                name = out.split('users:(("', 1)[1].split('"', 1)[0]
                pid = out.split("pid=", 1)[1].split(",", 1)[0] if "pid=" in out else "?"
                return f"{name} (pid {pid})"
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        pass
    return ""


def _listening_inodes(port: int, proc: str) -> set[str]:
    """Socket inodes listening on ``port`` from /proc/net/tcp and tcp6."""
    inodes = set()
    for table in ("tcp", "tcp6"):
        try:
            with open(os.path.join(proc, "net", table), encoding="ascii", errors="replace") as f:
                lines = f.read().splitlines()[1:]
        except OSError:
            continue
        for line in lines:
            parts = line.split()
            # sl local_address rem_address st tx:rx tr:when retrnsmt uid timeout inode
            if len(parts) < 10 or parts[3] != "0A":         # 0A = LISTEN
                continue
            try:
                if int(parts[1].rsplit(":", 1)[1], 16) == port and parts[9] != "0":
                    inodes.add(parts[9])
            except (IndexError, ValueError):
                continue
    return inodes


def proc_port_owner(port: int, proc: str = "/proc") -> str:
    """Linux: "chrome (pid 1234)" for the process holding the listening socket,
    found through /proc/net/tcp(6) inode -> /proc/<pid>/fd; best effort (another
    user's fds need root)."""
    inodes = _listening_inodes(port, proc)
    if not inodes:
        return ""
    wanted = {f"socket:[{inode}]" for inode in inodes}
    try:
        pids = [d for d in os.listdir(proc) if d.isdigit()]
    except OSError:
        return ""
    for pid in sorted(pids, key=int):
        fd_dir = os.path.join(proc, pid, "fd")
        try:
            fds = os.listdir(fd_dir)
        except OSError:
            continue
        for fd in fds:
            try:
                if os.readlink(os.path.join(fd_dir, fd)) in wanted:
                    break
            except OSError:
                continue
        else:
            continue
        try:
            with open(os.path.join(proc, pid, "comm"), encoding="utf-8", errors="replace") as f:
                name = f.read().strip()
        except OSError:
            name = ""
        return f"{name or 'pid'} (pid {pid})"
    return ""


def port_state(port: int) -> str:
    """free (nothing listens), browser (a debugging port) or other (another program)."""
    try:
        version(port)
        return "browser"
    except BrowserError:
        pass
    import socket
    try:
        socket.create_connection((HOST, port), timeout=1.0).close()
    except OSError:
        return "free"
    return "other"


def profile_in_use(profile: Path) -> bool:
    """A browser already runs on this profile (it would take our launch over and
    ignore the debugging port)."""
    if os.name == "nt":
        lock = profile / "lockfile"
        if not lock.exists():
            return False
        try:
            with open(lock, "a"):
                return False
        except PermissionError:
            return True
        except OSError:
            return False
    lock = profile / "SingletonLock"
    try:
        target = os.readlink(lock)
    except OSError:
        return False
    try:
        pid = int(target.rsplit("-", 1)[1])
        os.kill(pid, 0)
        return True
    except (IndexError, ValueError, ProcessLookupError):
        return False
    except PermissionError:
        return True


def _launch(params: dict, port: int, url: str | None, spawn, sleep) -> None:
    which = str(params.get("browser") or "").lower() or None
    name, exe = find_browser(which)
    profile = profile_dir(params.get("profile"))
    profile_name = profile.name
    state = port_state(port)
    if state == "other":
        owner = port_owner(port)
        raise BrowserError(f"port {port} is taken by {owner or 'another program'}, not a browser; "
                           f"give another port (port={port + 1}) or close that program", "port_in_use")
    if profile_in_use(profile):
        raise BrowserError(f"{name} is already running on profile {profile_name!r} without debugging "
                           f"port {port} (opened outside browser.start, or with another port); close that "
                           f"{name.capitalize()} window (ui.window action=close) and run browser.start again, "
                           f"or give another profile", "profile_in_use")
    try:
        make_profile(profile)
    except OSError as exc:
        raise BrowserError(f"cannot create profile folder {profile}: {exc}", "launch_failed") from None
    try:
        process = (spawn or _spawn)(launch_args(exe, port, profile, url, as_root=runs_as_root()))
    except OSError as exc:
        raise BrowserError(f"could not start {exe}: {exc}", "launch_failed") from None
    deadline = time.monotonic() + START_WAIT_S
    while True:
        sleep(0.25)
        try:
            version(port)
            return
        except BrowserError:
            code = process.poll() if hasattr(process, "poll") else None
            # Chrome hands a launch to a running instance and exits 0 at once.
            if code not in (None, 0):
                raise BrowserError(f"{name} exited with code {code} right after starting "
                                   f"({exe}); start it by hand once to see what it says",
                                   "launch_failed") from None
            if time.monotonic() > deadline:
                if profile_in_use(profile):
                    raise BrowserError(
                        f"{name} is running on profile {profile_name!r} but debugging port {port} "
                        f"never answered: it was already open without the port; close that window "
                        f"and run browser.start again", "profile_in_use") from None
                raise BrowserError(f"{name} started but debugging port {port} did not answer within "
                                   f"{START_WAIT_S} s; check that no policy disables remote debugging "
                                   f"(chrome://policy), or try browser=edge / another port",
                                   "port_timeout") from None


def start(params: dict, spawn=None, sleep=time.sleep) -> dict:
    url = check_url(params["url"]) if params.get("url") else None
    launched = False
    if params.get("attach"):
        if params.get("port") or params.get("profile"):
            raise BrowserError("attach uses the browser's own port and profile; drop port/profile")
        which = str(params.get("browser") or "").lower() or None
        name, directory = user_data_dir(which)
        endpoint = ("attach", name, directory)
        via = None
        if not (directory / "DevToolsActivePort").is_file():
            found = find_debug_port(which)
            if found is None:
                raise BrowserError(
                    f"{name.capitalize()} remote debugging is not on: no DevToolsActivePort in "
                    f"{directory} and no debugging port answered (looked at running browsers' "
                    f"--remote-debugging-port, the last browser.start port and "
                    f"{SCAN_PORTS.start}-{SCAN_PORTS.stop - 1}); {attach_hint(name)}, or start it "
                    f"with --remote-debugging-port=9222")
            name, port, via = found
            endpoint = ("port", port)
    else:
        port = port_param(params.get("port"))
        endpoint, via = ("port", port), None
        if not (_conn and _conn.alive and _endpoint == endpoint):
            try:
                version(port)
            except BrowserError:
                _launch(params, port, url, spawn, sleep)
                launched = True
    conn, reused = connection(endpoint)
    global _started_port
    if not params.get("attach"):
        _started_port = endpoint[1]
    if url and not launched:
        conn.call("Target.createTarget", {"url": url}, 10)
    if not conn.product:
        conn.product = conn.call("Browser.getVersion", {}, 5).get("product", "")
    # reused: port mode, a browser was already listening; attach, no new Allow prompt
    result = {"mode": "attach" if params.get("attach") else "port",
              "reused": reused if params.get("attach") else not launched,
              "browser": conn.product,
              "tabs": describe_tabs(conn.targets())}
    if endpoint[0] == "port":
        result["port"] = endpoint[1]
    if via:
        result["found_by"] = via        # attach through the debugging port: command line|browser.start|scan
    return result


# DevTools methods that act on the page or the browser (outcome: sent from here on).
_CHANGES_PREFIX = "Input."
_CHANGES = frozenset({"Page.navigate", "Page.reload", "Page.navigateToHistoryEntry",
                      "Page.handleJavaScriptDialog", "Target.createTarget", "Target.closeTarget",
                      "Target.activateTarget", "Page.bringToFront"})


def _spawn(args: list[str]):
    outcome.sending()       # a browser process starts
    if MAC:
        return subprocess.Popen(args, close_fds=True, start_new_session=True, stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if LINUX:
        # on the desktop, as its user, with DISPLAY/XAUTHORITY/session bus
        from musegadget.platforms.linux import xsession
        try:
            return xsession.spawn_desktop(args)
        except xsession.XError as exc:
            raise OSError(str(exc)) from None
    flags = 0x00000008 | 0x00000200 if os.name == "nt" else 0   # DETACHED_PROCESS | NEW_PROCESS_GROUP
    return subprocess.Popen(args, creationflags=flags, close_fds=True,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------

def tabs(params: dict) -> dict:
    action = str(params.get("action") or "list").lower()
    if action not in ("list", "open", "close", "activate"):
        raise BrowserError("action must be list, open, close or activate")
    conn, _ = connection()
    if action == "open":
        url = check_url(params.get("url") or "about:blank")
        made = conn.call("Target.createTarget", {"url": url}, 10)
        return {"opened": {"id": made.get("targetId"), "url": url}, "tabs": describe_tabs(conn.targets())}
    if action == "list":
        return {"tabs": describe_tabs(conn.targets())}
    target = pick_tab(conn.targets(), params.get("tab"))
    conn.call(f"Target.{action}Target", {"targetId": target["id"]}, 10)
    if action == "close":
        for _ in range(20):
            if all(t["id"] != target["id"] for t in conn.tab_list()):
                break
            time.sleep(0.05)
    return {action + "d": {"id": target["id"], "title": target.get("title", "")},
            "tabs": describe_tabs(conn.targets())}


def clip(value):
    """A JSON value, cut to MAX_RESULT_CHARS when serialized."""
    text = json.dumps(value, ensure_ascii=False, default=str)
    if len(text) <= MAX_RESULT_CHARS:
        return value, False
    return text[:MAX_RESULT_CHARS], True


def eval_js(params: dict) -> dict:
    expression = params.get("expression")
    if not isinstance(expression, str) or not expression.strip():
        raise BrowserError("expression is required")
    timeout = timeout_param(params.get("timeout_ms"))
    page, target = open_page(params)
    outcome.sending()       # the page's script may change anything
    value = page.evaluate(expression, timeout)
    value, cut = clip(value)
    result = {"value": value, "tab": target.get("id")}
    if cut:
        result["truncated"] = True
    return result


_STATE = "({url: location.href, title: document.title, ready: document.readyState})"


def wait_ready(page: Page, wait: str, deadline: float, previous_doc=None) -> dict:
    """Poll the page until it is loaded (``load``) or parsed (``dom``)."""
    state = {}
    while True:
        try:
            state = page.evaluate(_STATE, 2.0) or {}
            doc = page.evaluate("window.__museDoc || (window.__museDoc = Math.random())", 2.0)
        except (DialogOpen, ConnectionGone):
            raise
        except BrowserError:
            state, doc = {}, None       # mid-navigation: the context is gone, try again
        fresh = previous_doc is None or (doc is not None and doc != previous_doc)
        ready = state.get("ready")
        if fresh and (ready == "complete" or (wait == "dom" and ready == "interactive")):
            return state
        if time.monotonic() > deadline:
            state = dict(state)
            state["timed_out"] = True
            return state
        time.sleep(0.1)


def navigate(params: dict) -> dict:
    wait = str(params.get("wait") or "load").lower()
    if wait not in ("load", "dom", "none"):
        raise BrowserError("wait must be load, dom or none")
    history = str(params.get("history") or "").lower()
    if bool(params.get("url")) == bool(history):
        raise BrowserError("give url or history (back, forward, reload)")
    timeout = timeout_param(params.get("timeout_ms"), 30_000)
    deadline = time.monotonic() + timeout
    page, _target = open_page(params)
    before = page.evaluate("window.__museDoc || (window.__museDoc = Math.random())", 5)
    if params.get("url"):
        answer = page.call("Page.navigate", {"url": check_url(params["url"])}, timeout)
        if answer.get("errorText"):
            raise BrowserError(f"could not load the page: {answer['errorText']}")
        if not answer.get("loaderId"):
            before = None           # same-document jump (#anchor): nothing to reload
    elif history == "reload":
        page.call("Page.reload", {}, timeout)
    elif history in ("back", "forward"):
        nav = page.call("Page.getNavigationHistory", {}, 5)
        index = nav["currentIndex"] + (-1 if history == "back" else 1)
        if not 0 <= index < len(nav["entries"]):
            raise BrowserError(f"no page to go {history} to")
        page.call("Page.navigateToHistoryEntry", {"entryId": nav["entries"][index]["id"]}, 5)
    else:
        raise BrowserError("history must be back, forward or reload")
    if wait == "none":
        state = page.evaluate(_STATE, 5) or {}
    else:
        state = wait_ready(page, wait, deadline, before)
    return state


# The page-side half of browser.input: find the target, wait for it to be
# visible and still, scroll it to the middle, and say what is on top of it.
_LOCATE = r"""
(async (sel, waitMs) => {
  const visible = e => { const r = e.getBoundingClientRect(); const s = getComputedStyle(e);
    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none'; };
  const find = () => {
    if (sel.startsWith('text=')) {
      const want = sel.slice(5).replace(/\s+/g, ' ').trim().toLowerCase(); let best = null;
      for (const e of document.querySelectorAll('body *')) {
        const t = (e.innerText || e.value || '').replace(/\s+/g, ' ').trim().toLowerCase();
        if (t.includes(want) && visible(e) && (!best || best.contains(e))) best = e; }
      return best; }
    if (sel.startsWith('//') || sel.startsWith('xpath:')) {
      return document.evaluate(sel.replace(/^xpath:/, ''), document, null,
        XPathResult.FIRST_ORDERED_NODE_TYPE, null).singleNodeValue; }
    return document.querySelector(sel); };
  const until = Date.now() + waitMs; let e = null, last = null;
  while (true) {
    e = find();
    if (e && visible(e)) {
      e.scrollIntoView({block: 'center', inline: 'center', behavior: 'instant'});
      const r = e.getBoundingClientRect(); const key = [r.x, r.y, r.width, r.height].join();
      if (key === last) break; last = key;
    } else last = null;
    if (Date.now() > until) return {found: !!e, visible: false};
    await new Promise(ok => setTimeout(ok, 50));
  }
  const r = e.getBoundingClientRect(); const x = r.x + r.width / 2, y = r.y + r.height / 2;
  const top = document.elementFromPoint(x, y);
  const name = n => n ? n.tagName.toLowerCase() + (n.id ? '#' + n.id : '') +
    (typeof n.className === 'string' && n.className ? '.' + n.className.trim().split(/\s+/).slice(0, 2).join('.') : '') : null;
  return {found: true, visible: true, x, y, rect: {x: r.x, y: r.y, width: r.width, height: r.height},
    tag: name(e), text: (e.innerText || e.value || e.getAttribute('aria-label') || '').trim().slice(0, 80),
    covered_by: top && top !== e && !e.contains(top) ? name(top) : null};
})
"""

_MODIFIERS = {"alt": 1, "ctrl": 2, "control": 2, "meta": 4, "win": 4, "cmd": 4, "shift": 8}
_KEYS = {
    "enter": ("Enter", "Enter", 13, "\r"), "return": ("Enter", "Enter", 13, "\r"),
    "tab": ("Tab", "Tab", 9, ""), "esc": ("Escape", "Escape", 27, ""),
    "escape": ("Escape", "Escape", 27, ""), "backspace": ("Backspace", "Backspace", 8, ""),
    "delete": ("Delete", "Delete", 46, ""), "del": ("Delete", "Delete", 46, ""),
    "space": (" ", "Space", 32, " "), "home": ("Home", "Home", 36, ""), "end": ("End", "End", 35, ""),
    "pageup": ("PageUp", "PageUp", 33, ""), "pagedown": ("PageDown", "PageDown", 34, ""),
    "left": ("ArrowLeft", "ArrowLeft", 37, ""), "up": ("ArrowUp", "ArrowUp", 38, ""),
    "right": ("ArrowRight", "ArrowRight", 39, ""), "down": ("ArrowDown", "ArrowDown", 40, ""),
    "insert": ("Insert", "Insert", 45, ""),
}
_KEYS.update({f"f{i}": (f"F{i}", f"F{i}", 111 + i, "") for i in range(1, 13)})


def key_events(combo: str) -> list[dict]:
    """'ctrl+shift+a' -> Input.dispatchKeyEvent params, presses then releases."""
    if not isinstance(combo, str) or not combo.strip():
        raise BrowserError("keys is required, e.g. enter or ctrl+a")
    parts = [p.strip().lower() for p in combo.split("+") if p.strip()]
    mods, held, names = 0, [], parts[:-1]
    for name in names:
        if name not in _MODIFIERS:
            raise BrowserError(f"unknown modifier {name!r} (ctrl, alt, shift, meta)")
    last = parts[-1]
    if last in _KEYS:
        key, code, vk, text = _KEYS[last]
    elif len(last) == 1:
        key, vk = last, ord(last.upper())
        code = f"Key{last.upper()}" if last.isalpha() else (f"Digit{last}" if last.isdigit() else "")
        text = last
    elif last in _MODIFIERS:
        key = code = last.capitalize()
        vk, text = {"alt": 18, "ctrl": 17, "control": 17, "shift": 16}.get(last, 91), ""
    else:
        raise BrowserError(f"unknown key name: {last!r}")
    events = []
    modifier_keys = {"alt": ("Alt", "AltLeft", 18), "ctrl": ("Control", "ControlLeft", 17),
                     "control": ("Control", "ControlLeft", 17), "shift": ("Shift", "ShiftLeft", 16),
                     "meta": ("Meta", "MetaLeft", 91), "win": ("Meta", "MetaLeft", 91),
                     "cmd": ("Meta", "MetaLeft", 91)}
    for name in names:
        mods |= _MODIFIERS[name]
        k, c, v = modifier_keys[name]
        held.append((k, c, v))
        events.append({"type": "rawKeyDown", "key": k, "code": c, "windowsVirtualKeyCode": v,
                       "modifiers": mods})
    typed = text if mods & ~8 == 0 else ""      # with ctrl/alt/meta no character is typed
    if typed and mods & 8 and len(typed) == 1:
        typed = typed.upper()
    down = {"type": "keyDown" if typed else "rawKeyDown", "key": key, "code": code,
            "windowsVirtualKeyCode": vk, "modifiers": mods}
    if typed:
        down["text"] = down["unmodifiedText"] = typed
    events += [down, {"type": "keyUp", "key": key, "code": code, "windowsVirtualKeyCode": vk,
                      "modifiers": mods}]
    for k, c, v in reversed(held):
        mods &= ~_MODIFIERS[k.lower() if k != "Control" else "ctrl"]
        events.append({"type": "keyUp", "key": k, "code": c, "windowsVirtualKeyCode": v,
                       "modifiers": mods})
    return events


def _coordinate(params: dict, key: str) -> float:
    try:
        return float(params[key])
    except (KeyError, TypeError, ValueError):
        raise BrowserError(f"{key} must be a number") from None


def locate(page: Page, params: dict, timeout: float) -> dict | None:
    """Where to act: the selector's element (checked) or x/y; None for neither."""
    selector = params.get("selector")
    has_point = params.get("x") is not None or params.get("y") is not None
    if selector and has_point:
        raise BrowserError("give selector or x/y, not both")
    if has_point:
        return {"x": _coordinate(params, "x"), "y": _coordinate(params, "y")}
    if not selector:
        return None
    wait_ms = int(min(timeout, ELEMENT_WAIT_MS / 1000) * 1000)
    found = page.evaluate(f"{_LOCATE}({json.dumps(str(selector))}, {wait_ms})", timeout)
    if not found or not found.get("found"):
        raise BrowserError(f"no element matches {selector!r}")
    if not found.get("visible"):
        raise BrowserError(f"{selector!r} is on the page but not visible")
    if found.get("covered_by") and not params.get("force"):
        raise BrowserError(f"{selector!r} is covered by {found['covered_by']} "
                           "(close it, or force=true to click anyway)")
    return found


def _mouse(page: Page, kind: str, x: float, y: float, timeout: float, **extra) -> None:
    page.call("Input.dispatchMouseEvent", {"type": kind, "x": x, "y": y, **extra}, timeout)


def _quietly(page: Page, method: str, params: dict, timeout: float) -> None:
    """Send a release while another error is on its way out (a dialog the
    press opened): dialogs do not stop it, and its own failure is not news."""
    try:
        page.call(method, params, timeout, dialog_ok=True)
    except Exception:
        pass


def _press(page: Page, x: float, y: float, timeout: float, button: str, count: int) -> None:
    """Press and release; the release goes out even when the press opened a
    dialog or failed half way, so the page never keeps the button down."""
    try:
        _mouse(page, "mousePressed", x, y, timeout, button=button, clickCount=count)
        time.sleep(0.03)
    except BaseException:
        _quietly(page, "Input.dispatchMouseEvent", {"type": "mouseReleased", "x": x, "y": y,
                                                    "button": button, "clickCount": count}, timeout)
        raise
    _mouse(page, "mouseReleased", x, y, timeout, button=button, clickCount=count)


def _keys(page: Page, events: list[dict], timeout: float) -> None:
    """Key events in order; when one fails (or opens a dialog), the key-ups
    still owed are sent, so no key or modifier stays down in the page."""
    for index, event in enumerate(events):
        try:
            page.call("Input.dispatchKeyEvent", event, timeout)
        except BaseException:
            for later in events[index + 1:]:
                if later["type"] == "keyUp":
                    _quietly(page, "Input.dispatchKeyEvent", later, timeout)
            raise


def _settle(page: Page, result: dict, before) -> None:
    """After the action: a dialog it opened, or the page it navigated to.
    The action itself already happened, so nothing here fails the command."""
    time.sleep(0.05)
    for _ in range(10):
        try:
            after = page.evaluate("location.href", 2)
        except DialogOpen as exc:
            result["dialog"] = exc.dialog
            return
        except ConnectionGone:
            return
        except BrowserError:
            time.sleep(0.1)             # the old document is going away
            continue
        if after != before:
            result["navigated_to"] = after
        return
    result["navigating"] = True


def _quiet(page: Page, result: dict, expression: str):
    """Read something after the action; a dialog or navigation in the way is reported."""
    try:
        return page.evaluate(expression, 5)
    except DialogOpen as exc:
        result["dialog"] = exc.dialog
    except BrowserError:
        pass
    return None


def _act(page: Page, action: str, target: dict | None, params: dict, timeout: float, result: dict) -> None:
    text = params.get("text")
    if action in ("click", "double", "right", "hover"):
        x, y = target["x"], target["y"]
        _mouse(page, "mouseMoved", x, y, timeout)
        if action != "hover":
            button = "right" if action == "right" else "left"
            for count in ((1, 2) if action == "double" else (1,)):
                _press(page, x, y, timeout, button, count)
    elif action == "type":
        if target is not None:
            _mouse(page, "mouseMoved", target["x"], target["y"], timeout)
            _press(page, target["x"], target["y"], timeout, "left", 1)
        page.call("Input.insertText", {"text": text}, timeout)
        result["typed"] = len(text)
        value = _quiet(page, result,
                       "(() => { const e = document.activeElement; if (!e) return null;"
                       " return 'value' in e ? String(e.value) : (e.isContentEditable ? e.innerText : null); })()")
        if isinstance(value, str):
            result["value"] = value[-500:]
            result["verified"] = text.replace("\r\n", "\n")[-200:] in value.replace("\r\n", "\n")
    elif action == "keys":
        _keys(page, key_events(params["keys"]), timeout)
        result["pressed"] = params.get("keys")
    elif action == "scroll":
        point = target or page.evaluate("({x: innerWidth / 2, y: innerHeight / 2})", 5)
        dx = float(params.get("dx") or 0)
        dy = float(params.get("dy") or 0)
        if not dx and not dy:
            raise BrowserError("scroll needs dx and/or dy")
        _mouse(page, "mouseWheel", point["x"], point["y"], timeout, deltaX=dx, deltaY=dy)
        time.sleep(0.1)
        result["scroll"] = _quiet(page, result, "({x: scrollX, y: scrollY})")


def page_input(params: dict) -> dict:
    action = str(params.get("action") or "").lower()
    if action not in ("click", "double", "right", "hover", "type", "keys", "scroll"):
        raise BrowserError("action must be click, double, right, hover, type, keys or scroll")
    timeout = timeout_param(params.get("timeout_ms"))
    text = params.get("text")
    if action == "type":
        if not isinstance(text, str) or not text:
            raise BrowserError("type needs text")
        if len(text) > MAX_TEXT_CHARS:
            raise BrowserError(f"text too long (max {MAX_TEXT_CHARS} chars)")
    if action == "keys":
        key_events(params.get("keys"))         # check it before touching the page
    page, _target = open_page(params)
    before = page.evaluate("location.href", 5)
    target = locate(page, params, timeout)
    if target is None and action in ("click", "double", "right", "hover"):
        raise BrowserError(f"{action} needs selector or x/y")
    result: dict = {}
    if target is not None:
        result["target"] = {k: target[k] for k in ("tag", "text", "rect") if k in target} or \
            {"x": target["x"], "y": target["y"]}
        if target.get("covered_by"):
            result["covered_by"] = target["covered_by"]
    try:
        _act(page, action, target, params, timeout, result)
    except DialogOpen as exc:             # the action opened it (the browser may hold the answer)
        result["dialog"] = exc.dialog
    if "dialog" not in result:
        _settle(page, result, before)
    return result


SHOT_QUALITY = 90                # JPEG from the browser, re-encoded at the asked quality
SHOT_MAX_PIXELS = 40_000_000     # a decoded screenshot bigger than this is refused


def _pixel_ratio(page: Page) -> float:
    try:
        return max(0.1, float(page.evaluate("devicePixelRatio", 5) or 1))
    except Exception:
        return 1.0


def shot_scale(css: dict, max_width: int, ratio: float = 1.0) -> float:
    """clip.scale so the image comes out about max_width wide (never enlarged)
    and within SHOT_MAX_PIXELS (the browser multiplies by devicePixelRatio)."""
    width, height = max(1.0, float(css["width"])), max(1.0, float(css["height"]))
    scale = min(1.0, max_width / (width * ratio))
    most = (SHOT_MAX_PIXELS * 0.9 / (width * height)) ** 0.5 / ratio
    return max(0.01, min(scale, most))


def screenshot(params: dict) -> dict:
    from PIL import Image

    from musegadget import screen
    timeout = timeout_param(params.get("timeout_ms"))
    max_width = max(64, min(int(params.get("max_width") or screen.DEFAULT_MAX_WIDTH), screen.MAX_MAX_WIDTH))
    quality = max(10, min(int(params.get("quality") or screen.DEFAULT_QUALITY), 95))
    page, target = open_page(params)
    request = {"format": "png", "captureBeyondViewport": bool(params.get("full_page"))}
    if params.get("selector") or params.get("full_page"):
        # A long page (or a big element) as PNG at full size can be hundreds of
        # megapixels: take it as JPEG, already scaled down to about max_width.
        request.update(format="jpeg", quality=SHOT_QUALITY)
    css = None
    if params.get("selector"):
        found = locate(page, {"selector": params["selector"], "force": True}, timeout)
        css = found["rect"]
        request["clip"] = {**css, "scale": 1}
    elif params.get("full_page"):
        metrics = page.call("Page.getLayoutMetrics", {}, timeout)
        size = metrics.get("cssContentSize") or metrics.get("contentSize")
        css = {"x": 0, "y": 0, "width": size["width"], "height": min(size["height"], 16384)}
        request["clip"] = {**css, "scale": 1}
    if "clip" in request:
        request["clip"]["scale"] = shot_scale(css, max_width, _pixel_ratio(page))
    else:
        css = page.evaluate("({x: 0, y: 0, width: innerWidth, height: innerHeight})", 5)
    shot = page.call("Page.captureScreenshot", request, max(timeout, 30))
    try:
        image = Image.open(io.BytesIO(base64.b64decode(shot["data"])))
        if image.size[0] * image.size[1] > SHOT_MAX_PIXELS:
            raise Image.DecompressionBombError("too many pixels")
        image = image.convert("RGB")
    except Image.DecompressionBombError:
        raise BrowserError("the screenshot is too large to decode; take a selector, or the "
                           "viewport (no full_page), instead") from None
    jpeg, width, height, _scale, used = screen.encode_jpeg_capped(
        image, max_width, quality, screen.DEFAULT_MAX_BYTES)
    result = {"format": "jpeg", "bytes": len(jpeg), "width": width, "height": height,
              "scale": round(width / max(1.0, float(css["width"])), 6), "quality": used,
              "css_origin": {"x": css["x"], "y": css["y"]}, "tab": target.get("id")}
    if params.get("save_path"):
        try:
            result["saved"] = screen.save_jpeg(params["save_path"], jpeg)
        except screen.ScreenError as exc:
            raise BrowserError(str(exc)) from None
    else:
        result["data_b64"] = base64.b64encode(jpeg).decode("ascii")
    return result


def dialog(params: dict) -> dict:
    page, _target = open_page(params)
    shown = page.dialog
    accept = params.get("accept")
    answer = {"accept": True if accept is None else bool(accept)}
    if params.get("text") is not None:
        answer["promptText"] = str(params["text"])
    try:
        page.call("Page.handleJavaScriptDialog", answer, 5, dialog_ok=True)
    except BrowserError as exc:
        if "No dialog" not in str(exc):
            raise
        page.dialog = None              # it closed without telling us
        raise BrowserError("no dialog is open in that tab") from None
    page.dialog = None
    return {"answered": shown or True, "accepted": answer["accept"]}


OPERATIONS = {
    "browser.start": start,
    "browser.tabs": tabs,
    "browser.eval": eval_js,
    "browser.navigate": navigate,
    "browser.input": page_input,
    "browser.screenshot": screenshot,
    "browser.dialog": dialog,
}
