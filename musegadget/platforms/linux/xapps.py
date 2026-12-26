"""``app.start`` on a Linux X11 desktop: start a program (or open a file or page)
and say which window came up in front, as on Windows (apps.py).

A name is found the way a desktop's launcher finds it: the .desktop files
(system, /usr/local, the desktop user's own, snap and flatpak exports) by
Name, Name[zh_CN], file name or the program in Exec, else a program on
PATH; a file or URL opens with xdg-open. The program starts detached on
the desktop as its user (xsession.spawn_desktop). Then its window is
picked among the windows now listed (its pid, a child of it, its program
or WM class, new since the start), brought to the front and made the
typing target input.keyboard checks.

On Wayland the program starts with the session's WAYLAND_DISPLAY (and
Xwayland DISPLAY) as its user, and its window is found through the
compositor (wayland/compositor.py) where the desktop allows.
"""

from __future__ import annotations

import os
import shlex
import shutil
import time
from pathlib import Path

from musegadget import apps
from musegadget.platforms.linux import xsession, xwindows
from musegadget.apps import AppError

SPECS = {
    "app.start": {
        **apps.SPECS["app.start"],
        "description": (
            "Start a program on the desktop (gedit, firefox, an app's menu name such as "
            "\"Text Editor\" or \"文本编辑器\", a full path) with optional args, or open a file "
            "or web page with its default program (xdg-open). Waits for its window and returns "
            "the window now in front (title, exe, hwnd = the X window id, new_window), which "
            "becomes the typing target. Check foreground.title before typing: a program may "
            "reopen earlier documents or reuse a window that shows another file."),
        "required": {
            "name": {"type": "string", "description": "Program (gedit, firefox, /opt/app/bin/app), its menu name, or a file/URL to open."},
        },
        "optional": {
            "args": {"type": "string", "description": "Command-line arguments, shell-quoted, e.g. a file to open: \"/home/me/todo.txt\"."},
            "wait_ms": apps.SPECS["app.start"]["optional"]["wait_ms"],
        },
    },
}

# Field codes of the Exec key: file/URL lists take the args, the rest are dropped.
_ARG_CODES = {"%f", "%F", "%u", "%U"}
_DROP_CODES = {"%i", "%c", "%k", "%d", "%D", "%n", "%N", "%v", "%m"}
# Exec words that only run the real program (their name says nothing about the window).
_WRAPPERS = {"env", "sh", "bash", "flatpak", "snap", "gtk-launch", "dbus-launch", "nice", "ionice"}


# ---------------------------------------------------------------------------
# .desktop files
# ---------------------------------------------------------------------------

def _desktop_home() -> str:
    """The desktop user's home (the daemon may run as root)."""
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        uid = xsession.desktop_uid()
        if uid:
            try:
                import pwd
                return pwd.getpwuid(uid).pw_dir
            except (KeyError, ImportError):
                pass
    return os.path.expanduser("~")


def desktop_dirs(home: str | None = None) -> list[Path]:
    """Where .desktop files live, most specific first (the user's own override the system's)."""
    home = home or _desktop_home()
    dirs = [Path(home) / ".local/share/applications",
            Path(home) / ".local/share/flatpak/exports/share/applications",
            Path("/var/lib/flatpak/exports/share/applications"),
            Path("/var/lib/snapd/desktop/applications"),
            Path("/usr/local/share/applications"),
            Path("/usr/share/applications")]
    for data in os.environ.get("XDG_DATA_DIRS", "").split(":"):
        if data.strip():
            dirs.append(Path(data) / "applications")
    out: list[Path] = []
    for d in dirs:
        if d not in out:
            out.append(d)
    return out


def _unescape(value: str) -> str:
    out, i = [], 0
    while i < len(value):
        ch = value[i]
        if ch == "\\" and i + 1 < len(value):
            nxt = value[i + 1]
            out.append({"s": " ", "n": "\n", "t": "\t", "r": "\r", "\\": "\\"}.get(nxt, "\\" + nxt))
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def parse_entry(text: str) -> dict:
    """The [Desktop Entry] group's keys (Name, Name[zh_CN], Exec, ...)."""
    out: dict = {}
    group = None
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            group = line[1:-1]
            continue
        if group != "Desktop Entry" or "=" not in line:
            continue
        key, value = line.split("=", 1)
        out.setdefault(key.strip(), _unescape(value.strip()))
    return out


def entries(dirs: list[Path] | None = None) -> list[dict]:
    """Every launchable application entry, one per desktop id (the first dir wins)."""
    seen: set = set()
    out = []
    for folder in dirs if dirs is not None else desktop_dirs():
        if not folder.is_dir():
            continue
        for path in sorted(folder.rglob("*.desktop")):
            ident = str(path.relative_to(folder)).replace("/", "-")
            if ident in seen:
                continue
            seen.add(ident)
            try:
                data = parse_entry(path.read_text(encoding="utf-8", errors="replace"))
            except OSError:
                continue
            if data.get("Type", "Application") != "Application" or not data.get("Exec"):
                continue
            if data.get("Hidden", "").lower() == "true":
                continue
            data["_path"], data["_id"] = str(path), ident[:-len(".desktop")]
            out.append(data)
    return out


def exec_program(exec_value: str) -> str:
    """The program an Exec line runs, past env/VAR=value wrappers: its base name."""
    try:
        words = shlex.split(exec_value)
    except ValueError:
        words = exec_value.split()
    for word in words:
        if "=" in word and not word.startswith(("/", "%")):
            continue                     # env FOO=bar prog
        base = os.path.basename(word)
        if base in ("env",):
            continue
        return base
    return ""


def _names(entry: dict) -> list[str]:
    return [entry[k] for k in ("Name", "Name[zh_CN]", "Name[zh]", "Name[zh_TW]", "GenericName",
                               "GenericName[zh_CN]") if entry.get(k)]


def find_entry(name: str, items: list[dict]) -> dict | None:
    """The entry named ``name``: by Name / Name[zh_CN], then file name, then Exec program."""
    want = name.strip().casefold()
    want_file = want[:-len(".desktop")] if want.endswith(".desktop") else want
    for test in (
        lambda e: any(n.casefold() == want for n in _names(e)[:4]),
        lambda e: e["_id"].casefold() == want_file or e["_id"].casefold().rsplit(".", 1)[-1] == want_file,
        lambda e: exec_program(e["Exec"]).casefold() == want,
        lambda e: any(n.casefold() == want for n in _names(e)),
    ):
        for entry in items:
            if test(entry):
                return entry
    return None


def expand_exec(exec_value: str, args: list[str], entry: dict | None = None) -> list[str]:
    """The Exec line as argv: %f %F %u %U become the args, %i %c %k (and the deprecated
    codes) are dropped, %% is %. Args with no file code to take them go on the end."""
    try:
        words = shlex.split(exec_value)
    except ValueError as exc:
        raise AppError(f"the Exec line {exec_value!r} cannot be read: {exc}") from None
    argv: list[str] = []
    used = False
    for word in words:
        if word in _ARG_CODES:
            argv.extend(args)
            used = True
            continue
        if word in _DROP_CODES:
            continue
        if "%" in word:
            for code in _ARG_CODES:
                if code in word:
                    word = word.replace(code, args[0] if args else "")
                    used = True
            for code in _DROP_CODES:
                word = word.replace(code, "")
            word = word.replace("%%", "%")
            if not word:
                continue
        argv.append(word)
    if args and not used:
        argv.extend(args)
    return argv


# ---------------------------------------------------------------------------
# What to run
# ---------------------------------------------------------------------------

def _is_url(text: str) -> bool:
    return "://" in text or text.startswith(("mailto:", "file:"))


def resolve(name: str, args: str, dirs: list[Path] | None = None, which=shutil.which) -> dict:
    """{argv, stems (program names its windows may carry), cwd, opener}."""
    text = name.strip().strip('"').strip("'")
    try:
        extra = shlex.split(args) if args else []
    except ValueError as exc:
        raise AppError(f"args cannot be split: {exc}") from None
    opener = which("xdg-open") or which("gio")

    def open_with_default() -> dict:
        if not opener:
            raise AppError(f"could not start {name!r}: xdg-open is not installed to open it")
        argv = [opener, "open", text] if opener.endswith("gio") else [opener, text]
        return {"argv": argv, "stems": set(), "cwd": None, "opener": True}

    if _is_url(text):
        return open_with_default()
    path = Path(os.path.expanduser(text))
    if "/" in text:
        if path.suffix == ".desktop" and path.is_file():
            entry = parse_entry(path.read_text(encoding="utf-8", errors="replace"))
            entry.update(_path=str(path), _id=path.stem)
            return _from_entry(entry, extra, which)
        if path.is_file() and os.access(path, os.X_OK):
            return {"argv": [str(path)] + extra, "stems": {path.name.casefold()}, "cwd": None,
                    "opener": False}
        if path.exists():
            return open_with_default()
        raise AppError(f"could not start {name!r}: path not found")
    entry = find_entry(text, entries(dirs))
    if entry is not None:
        return _from_entry(entry, extra, which)
    found = which(text)
    if found:
        return {"argv": [found] + extra, "stems": {os.path.basename(found).casefold()},
                "cwd": None, "opener": False}
    raise AppError(f"could not start {name!r}: not found (no program on PATH or app in the "
                   "desktop's menus by that name; ui.windows lists what is open)")


def _from_entry(entry: dict, extra: list[str], which) -> dict:
    argv = expand_exec(entry["Exec"], extra, entry)
    if not argv:
        raise AppError(f"{entry.get('_path', 'the app')} has an empty Exec line")
    if entry.get("Terminal", "").lower() == "true":
        term = which("x-terminal-emulator") or which("gnome-terminal") or which("xterm")
        if term:
            argv = [term, "-e"] + argv
    stems = set()
    program = exec_program(entry["Exec"]).casefold()
    if program and program not in _WRAPPERS:
        stems.add(program)
    if entry.get("StartupWMClass"):
        stems.add(entry["StartupWMClass"].casefold())
    ident = entry.get("_id", "")
    if ident:
        stems.add(ident.casefold())
        stems.add(ident.casefold().rsplit(".", 1)[-1])
    return {"argv": argv, "stems": stems, "cwd": entry.get("Path") or None, "opener": False,
            "entry": entry.get("_path")}


# ---------------------------------------------------------------------------
# Windows on the desktop
# ---------------------------------------------------------------------------

def _parent(pid: int, proc: str = "/proc") -> int:
    try:
        with open(f"{proc}/{pid}/stat", encoding="ascii", errors="replace") as f:
            return int(f.read().rsplit(")", 1)[1].split()[1])
    except (OSError, ValueError, IndexError):
        return 0


def descends(pid, ancestor: int, parent=_parent) -> bool:
    """``pid`` is ``ancestor`` or one of its children (a launcher script's program)."""
    seen = 0
    while pid and seen < 32:
        if pid == ancestor:
            return True
        pid, seen = parent(pid), seen + 1
    return False


def matcher(stems: set, pid: int, parent=None):
    parent = parent or _parent

    def ours(w: dict) -> bool:
        exe = xwindows._exe_stem(w.get("exe", ""))
        cls = str(w.get("class_name") or "").casefold()
        if stems and (exe in stems or cls in stems):
            return True
        return bool(pid) and bool(w.get("pid")) and descends(w["pid"], pid, parent)
    return ours


def _wayland():
    from musegadget.platforms.linux import wayland
    return wayland if wayland.active() else None


def _listed() -> tuple[list[dict], int]:
    wl = _wayland()
    if wl is not None:
        items = wl.windows() if wl.can_list_windows() else []
    else:
        items = xsession.run(xwindows._list)
    front = next((w["id"] for w in items if w.get("foreground")), 0)
    return items, front


def _focus(window: dict) -> None:
    wl = _wayland()
    if wl is not None:
        wl.act(window, "focus", {})
        return
    xsession.run(lambda d: xwindows.act(d, window, "focus", {}))


def _spawn(argv: list[str], cwd: str | None) -> int:
    try:
        return int(xsession.spawn_desktop(argv, cwd=cwd).pid)
    except FileNotFoundError:
        raise AppError(f"could not start {argv[0]!r}: not found") from None
    except PermissionError:
        raise AppError(f"could not start {argv[0]!r}: access denied") from None
    except OSError as exc:
        raise AppError(f"could not start {argv[0]!r}: {exc.strerror or exc}") from None


def _no_window_list() -> bool:
    wl = _wayland()
    return wl is not None and not wl.can_list_windows()


def _brief(w: dict) -> dict:
    return {"title": w.get("title", ""), "exe": w.get("exe", ""), "hwnd": w["id"]}


def app_start(params: dict, launch=None, listed=None, focus=None, dirs=None,
              which=shutil.which, clock=time.monotonic, sleep=time.sleep) -> dict:
    name = params.get("name")
    if not isinstance(name, str) or not name.strip():
        raise AppError('name is required, e.g. "gedit" or "/home/me/todo.txt"')
    args = params.get("args") or ""
    if not isinstance(args, str):
        raise AppError("args must be a string")
    wait = apps.wait_param(params.get("wait_ms"))
    plan = resolve(name, args, dirs, which)
    listed = listed or _listed
    focus = focus or _focus
    blind = listed is _listed and _no_window_list()
    windows, front_before = listed()
    before = {w["id"] for w in windows}
    from musegadget import outcome
    outcome.sending()
    pid = (launch or _spawn)(plan["argv"], plan["cwd"])
    if blind:
        # GNOME on Wayland without a window list: nothing to wait for or focus.
        sleep(min(wait, apps.SETTLE_S * 4))
        return {"started": name, "pid": (pid or None) if not plan["opener"] else None,
                "note": ("started; this desktop does not list windows (GNOME on Wayland), so "
                         "the window it opened is not known: check with screen.capture")}
    if plan["opener"]:
        pid = 0                         # xdg-open hands off and exits
    stems = plan["stems"]
    ours = matcher(stems, pid)
    stem = next(iter(sorted(stems)), "") if stems else ""
    deadline = clock() + wait
    while True:
        windows, front = listed()
        window, new_window = apps.pick_window(before, windows, stem, pid, front, front_before,
                                              key="id", ours=ours)
        if window is not None or clock() >= deadline:
            break
        sleep(apps.POLL_S)
    result: dict = {"started": name, "pid": pid or None}
    if window is None:
        now = next((w for w in windows if w["id"] == front), None)
        if now:
            result["foreground"] = _brief(now)
        result["note"] = apps.no_window_note(name, wait)
        return result
    if window["id"] != front:
        focus(window)
    sleep(apps.SETTLE_S)
    windows, front = listed()
    shown = next((w for w in windows if w["id"] == window["id"]), window)
    xwindows.TARGET.remember(shown)
    now = next((w for w in windows if w["id"] == front), shown)
    result["window"] = {"hwnd": shown["id"], "title": shown.get("title", ""),
                        "exe": shown.get("exe", ""), "new_window": new_window}
    result["foreground"] = _brief(now)
    if now["id"] != shown["id"]:
        result["note"] = apps.behind_note(shown.get("title", ""), now.get("title", ""))
    else:
        note = apps.title_note(shown.get("title", ""), apps.opened_file(name, args), new_window)
        if note:
            result["note"] = note
    return result


OPERATIONS = {"app.start": app_start}
