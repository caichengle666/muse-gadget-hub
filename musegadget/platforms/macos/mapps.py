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

POLL_S = apps.POLL_S
SETTLE_S = apps.SETTLE_S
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
            "default program (open). Waits for its window and returns it (window: hwnd = window id, "
            "title, exe, new_window; brought to the front, now the typing target), pid and the "
            "window in front (foreground). Check "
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


def _not_started(text: str) -> MacError:
    error = MacError(text)
    error.outcome_state = outcome.NOT_SENT      # nothing was started
    return error


def _launch(argv: list[str]) -> int:
    """Start argv; the program's pid when it is run directly, 0 for ``open`` (it hands off)."""
    outcome.sending()
    if argv[0] == "open":
        try:
            done = subprocess.run(argv, capture_output=True, timeout=30)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise MacError(f"open failed: {exc}") from None
        if done.returncode != 0:
            why = done.stderr.decode("utf-8", "replace").strip()
            raise _not_started(why[:300] or f"open failed (exit {done.returncode})")
        return 0
    try:
        return int(subprocess.Popen(argv, cwd=os.path.expanduser("~"), stdin=subprocess.DEVNULL,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                    start_new_session=True).pid)
    except OSError as exc:
        raise _not_started(f"cannot start {argv[0]}: {exc}") from None


def _listed() -> tuple[list[dict], int]:
    """(the windows on screen, the id of the one in front or 0)."""
    try:
        items = mwindows._list()
    except MacError:
        return [], 0
    return items, next((w["id"] for w in items if w.get("foreground")), 0)


def _focus(window: dict) -> None:
    try:
        mwindows.act(window, "focus", {})
    except MacError:
        pass


def _brief(w: dict) -> dict:
    return {"title": w.get("title", ""), "exe": w.get("exe", ""), "hwnd": w["id"]}


def _stem_of(argv: list[str]) -> str:
    """The program whose window to wait for, as the window list names it ("" for a file or
    page handed to its default program: any window that comes up is it)."""
    if argv[0] == "open":
        return mwindows._stem(argv[2]) if len(argv) > 2 and argv[1] == "-a" else ""
    return mwindows._stem(argv[0])


def app_start(params: dict, launch=None, listed=None, focus=None,
              clock=time.monotonic, sleep=time.sleep) -> dict:
    """The same result as Windows and Linux: started (the name asked for), pid, the
    program's window {hwnd, title, exe, new_window} (now the typing target), the window
    in front, and outcome done/confirmed once its window was seen."""
    name = params.get("name")
    if not isinstance(name, str) or not name.strip():
        raise MacError('name is required, e.g. "TextEdit" or "/Users/me/todo.txt"')
    args = params.get("args") or ""
    if not isinstance(args, str):
        raise MacError("args must be a string")
    try:
        wait = apps.wait_param(params.get("wait_ms"))
    except apps.AppError as exc:
        raise MacError(str(exc)) from None
    argv = resolve(name, args)
    listed, focus = listed or _listed, focus or _focus
    windows, front_before = listed()
    before = {w["id"] for w in windows}
    pid = (launch or _launch)(argv)
    opener = argv[0] == "open"
    stem = _stem_of(argv)

    def ours(w: dict) -> bool:
        return (bool(stem) and mwindows._stem(w.get("exe", "")) == stem) or (bool(pid) and w.get("pid") == pid)

    def anyone(w: dict) -> bool:
        return False
    deadline = clock() + wait
    while True:
        windows, front = listed()
        window, new_window = apps.pick_window(before, windows, stem, pid, front, front_before,
                                              key="id", ours=ours)
        if window is None and opener:
            # open -a hands off: a program's window list name can differ from its bundle
            # (Visual Studio Code is "Code"); the window open brought to the front is it
            window, new_window = apps.pick_window(before, windows, "", 0, front, front_before,
                                                  key="id", ours=anyone)
        if window is not None or clock() >= deadline:
            break
        sleep(POLL_S)
    if window is not None and opener:
        pid = window.get("pid") or 0
    result: dict = {"started": name, "pid": pid or None}
    if window is None:
        now = next((w for w in windows if w["id"] == front), None)
        if now:
            result["foreground"] = _brief(now)
        result["note"] = apps.no_window_note(name, wait)
        return result
    if window["id"] != front:
        focus(window)
    sleep(SETTLE_S)                         # let the title show the document's name
    windows, front = listed()
    shown = next((w for w in windows if w["id"] == window["id"]), window)
    mwindows.TARGET.remember(shown)
    now = next((w for w in windows if w["id"] == front), shown)
    result["window"] = {"hwnd": shown["id"], "title": shown.get("title", ""),
                        "exe": shown.get("exe", ""), "new_window": new_window}
    result["foreground"] = _brief(now)
    # Its window was seen (the wait app.start always does): confirmed.
    result.update(outcome.make(outcome.DONE, outcome.CONFIRMED))
    if now["id"] != shown["id"]:
        result["note"] = apps.behind_note(shown.get("title", ""), now.get("title", ""))
    else:
        note = apps.title_note(shown.get("title", ""), apps.opened_file(name, args), new_window)
        if note:
            result["note"] = note
    return result


OPERATIONS = {"app.start": app_start}
