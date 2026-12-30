"""app.start on macOS: ``open -a`` for programs (by name, as Finder knows them:
Safari, TextEdit, "Google Chrome", or a .app path), ``open`` for a file or web
page, a command-line program run directly. Waits for the window that comes to the
front and returns it; that window becomes the typing target."""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import time

from musegadget import apps, outcome
from musegadget.platforms.macos import mwindows
from musegadget.platforms.macos.macsession import MacError

DEFAULT_WAIT_MS = apps.DEFAULT_WAIT_MS
MAX_WAIT_MS = apps.MAX_WAIT_MS
POLL_S = 0.15
SETTLE_S = 0.4
# Names people use for a program that is not its macOS name.
ALIASES = {
    "记事本": "TextEdit", "notepad": "TextEdit", "文本编辑": "TextEdit", "textedit": "TextEdit",
    "浏览器": "Safari", "browser": "Safari", "终端": "Terminal", "cmd": "Terminal",
    "powershell": "Terminal", "计算器": "Calculator", "calc": "Calculator", "访达": "Finder",
    "explorer": "Finder", "资源管理器": "Finder", "设置": "System Settings",
    "系统设置": "System Settings", "chrome": "Google Chrome", "edge": "Microsoft Edge",
    "vscode": "Visual Studio Code", "code": "Visual Studio Code", "微信": "WeChat",
    "画图": "Preview", "mspaint": "Preview", "预览": "Preview",
}

SPECS = {
    "app.start": {
        **apps.SPECS["app.start"],
        "description": (
            "Start a program on the Mac (Safari, TextEdit, \"Google Chrome\", 计算器, a .app path, or "
            "a command-line program) with optional args, or open a file or web page with its "
            "default program (open). Waits for its window and returns the window now in front "
            "(title, exe, hwnd = window id, new_window), which becomes the typing target. Check "
            "foreground.title before typing: a program may reopen earlier documents or bring an "
            "existing window forward."),
        "required": {
            "name": {"type": "string", "description": "Program (Safari, TextEdit, /Applications/X.app, ffmpeg), or a file/URL to open."},
        },
        "optional": {
            "args": {"type": "string", "description": "Arguments, shell-quoted, e.g. a file to open: \"/Users/me/todo.txt\"."},
            "wait_ms": apps.SPECS["app.start"]["optional"]["wait_ms"],
        },
    },
}


APP_DIRS = ("/Applications", "/Applications/Utilities", "/System/Applications",
            "/System/Applications/Utilities", "/System/Library/CoreServices",
            "~/Applications", "/System/Cryptexes/App/System/Applications")


def find_app(name: str, isdir=os.path.isdir) -> str | None:
    """The .app bundle called ``name`` in the usual folders (Mail, Shortcuts, Safari)."""
    bundle = name if name.lower().endswith(".app") else f"{name}.app"
    for folder in APP_DIRS:
        path = os.path.join(os.path.expanduser(folder), bundle)
        if isdir(path):
            return path
    return None


def exact_which(name: str, which=shutil.which, listdir=os.listdir) -> str | None:
    """``which(name)`` only when the file is spelled exactly so.

    A Mac's disk ignores letter case, so which("Mail") finds /usr/bin/mail and
    which("Shortcuts") finds /usr/bin/shortcuts; those are not what was asked for."""
    found = which(name)
    if not found:
        return None
    folder, base = os.path.split(found)
    try:
        if name not in listdir(folder or "."):
            return None
    except OSError:
        return found if base == name else None
    return found


def _is_url(text: str) -> bool:
    return "://" in text or text.startswith(("mailto:", "tel:"))


def resolve(name: str, args: str = "", which=shutil.which, exists=os.path.exists, app=None,
            listdir=os.listdir) -> list[str]:
    """The argv that starts ``name`` with ``args``."""
    name = str(name or "").strip()
    if not name:
        raise MacError("name is required")
    try:
        extra = shlex.split(args or "")
    except ValueError as exc:
        raise MacError(f"args: {exc}") from None
    expanded = os.path.expanduser(name)
    if _is_url(name):
        return ["open", name]
    if expanded.rstrip("/").endswith(".app"):
        return ["open", "-a", expanded, *_open_args(extra, exists)]
    if exists(expanded):
        if os.path.isdir(expanded) or not os.access(expanded, os.X_OK):
            return ["open", expanded]                   # a file or folder: its default program
        return [expanded, *extra]                       # an executable by path
    program = ALIASES.get(name.casefold(), ALIASES.get(name, name))
    if program == name and "/" not in name:
        bundle = (app or find_app)(name)
        command = exact_which(name, which, listdir)
        if command and not bundle:
            return [command, *extra]                    # ffmpeg, python3: run directly
    return ["open", "-a", program, *_open_args(extra, exists)]


def _open_args(extra: list[str], exists) -> list[str]:
    """Files and pages go to the program to open; anything else after --args."""
    if not extra:
        return []
    if all(_is_url(a) or exists(os.path.expanduser(a)) for a in extra):
        return [os.path.expanduser(a) for a in extra]
    return ["--args", *extra]


def _launch(argv: list[str]) -> None:
    outcome.sending()
    if argv[0] == "open":
        done = subprocess.run(argv, capture_output=True, timeout=30)
        if done.returncode != 0:
            why = done.stderr.decode("utf-8", "replace").strip()
            raise MacError(why[:300] or f"open failed (exit {done.returncode})")
        return
    try:
        subprocess.Popen(argv, cwd=os.path.expanduser("~"), stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError as exc:
        raise MacError(f"cannot start {argv[0]}: {exc}") from None


def _front() -> dict | None:
    try:
        return next((i for i in mwindows._list() if i["foreground"]), None)
    except MacError:
        return None


def _brief(w: dict | None) -> dict | None:
    if not w:
        return None
    return {"title": w["title"], "exe": w.get("exe", ""), "hwnd": w["id"], "pid": w.get("pid")}


def app_start(params: dict, launch=None, front=None, sleep=time.sleep, clock=time.monotonic) -> dict:
    argv = resolve(params.get("name"), params.get("args") or "")
    try:
        wait_ms = max(0, min(int(params.get("wait_ms") or DEFAULT_WAIT_MS), MAX_WAIT_MS))
    except (TypeError, ValueError):
        raise MacError("wait_ms must be a number") from None
    front = front or _front
    before = front()
    known = {before["id"]} if before else set()
    (launch or _launch)(argv)
    deadline = clock() + wait_ms / 1000
    now = before
    while clock() < deadline:
        sleep(POLL_S)
        now = front()
        if now and (not before or now["id"] != before["id"]):
            sleep(SETTLE_S)                 # let the title show the document's name
            now = front() or now
            break
    result = {"started": argv, "foreground": _brief(now)}
    if now:
        result["new_window"] = now["id"] not in known
        mwindows.TARGET.remember(now)
    else:
        result["new_window"] = False
        result["note"] = "no window came to the front (a command-line program, or still starting)"
    if now and before and now["id"] == before["id"]:
        result["note"] = "the window in front did not change; the program may have opened in the background"
    return result


OPERATIONS = {"app.start": app_start}
