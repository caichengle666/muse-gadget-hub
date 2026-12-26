"""``app.start`` on Windows: start a program (or open a file or page) and say
which window came up in front.

Typing goes to whatever window is in front, and a program does not always
open what the caller pictures: Windows 11 Notepad reopens the tabs it had,
a single-instance program brings its existing window forward with another
document in it. So the reply names the window that is now in front (title,
exe, hwnd), whether it is a new window, and a note when its title does not
show the file that was asked for. That window becomes the typing target
input.keyboard checks.
"""

from __future__ import annotations

import os
import time
from pathlib import PureWindowsPath

from musegadget import outcome
from musegadget.platforms.windows import winmgr

DEFAULT_WAIT_MS = 8_000
MAX_WAIT_MS = 30_000
SETTLE_S = 0.4          # let the window put its document's name in the title
POLL_S = 0.15
# Words a window title uses for a new, empty document (Windows in English and Chinese).
UNTITLED = ("untitled", "无标题", "未命名", "新建", "new tab", "新标签页")

SPECS = {
    "app.start": {
        "description": (
            "Start a program on Windows (notepad, chrome, a full exe path) with optional args, or "
            "open a file or web page with its default program. Waits for its window and returns "
            "the window now in front (title, exe, hwnd, new_window), which becomes the typing "
            "target. Check foreground.title before typing: a program may reopen earlier documents "
            "(Windows 11 Notepad restores its tabs) or reuse a window that shows another file."),
        "required": {
            "name": {"type": "string", "description": "Program (notepad, mspaint, chrome, C:\\\\path\\\\app.exe), or a file/URL to open."},
        },
        "optional": {
            "args": {"type": "string", "description": "Command-line arguments, e.g. a file to open: \"C:\\\\notes\\\\todo.txt\"."},
            "wait_ms": {"type": "integer", "description": f"How long to wait for the window. Default {DEFAULT_WAIT_MS}, max {MAX_WAIT_MS}."},
        },
        "timeout_ms": MAX_WAIT_MS + 10_000,
    },
}


class AppError(Exception):
    """app.start could not be carried out."""


# ---------------------------------------------------------------------------
# Pure helpers (unit-tested off Windows)
# ---------------------------------------------------------------------------

def exe_stem(name: str) -> str:
    """notepad / notepad.exe / C:\\Windows\\notepad.exe -> notepad; a document or URL -> ""."""
    text = name.strip().strip('"')
    if "://" in text:
        return ""
    path = PureWindowsPath(text)
    suffix = path.suffix.lower()
    if suffix and suffix not in (".exe", ".com", ".bat", ".cmd"):
        return ""
    return path.stem.lower()


def opened_file(name: str, args: str) -> str:
    """The file the call asked to open (its base name), for checking the title."""
    for candidate in ([args] if args else []) + [name]:
        text = candidate.strip()
        if text.startswith('"'):
            text = text[1:].split('"', 1)[0]
        path = PureWindowsPath(text)
        if path.suffix and path.suffix.lower() not in (".exe", ".com", ".bat", ".cmd") \
                and "://" not in text:
            return path.name
    return ""


def pick_window(before: set, windows: list[dict], stem: str, pid: int,
                front: int, front_before: int, key: str = "hwnd",
                ours=None) -> tuple[dict | None, bool]:
    """(the program's window, whether it is new) among the windows now listed.
    ``key`` names a window's id (hwnd on Windows, id on X11); ``ours(w)`` says a
    window is the program's (default: same exe stem or the started pid)."""
    if ours is None:
        def ours(w: dict) -> bool:
            return (bool(stem) and winmgr._exe_stem(w.get("exe", "")) == stem) or (bool(pid) and w.get("pid") == pid)
    new = [w for w in windows if w[key] not in before]
    for w in new:                       # a new window of the program, the front one first
        if w[key] == front and (ours(w) or not stem):
            return w, True
    for w in new:
        if ours(w):
            return w, True
    if front and front != front_before:  # an existing window came forward
        for w in windows:
            if w[key] == front and (ours(w) or not stem):
                return w, False
    return None, False


def title_note(title: str, wanted_file: str, new_window: bool) -> str:
    """Why the caller should look at the title before typing; "" when it shows what was asked."""
    lowered = title.casefold()
    if wanted_file:
        if wanted_file.casefold() in lowered or PureWindowsPath(wanted_file).stem.casefold() in lowered:
            return ""
        return f"the window in front shows {title!r}, not {wanted_file!r}; check before typing"
    if any(word in lowered for word in UNTITLED):
        return ""
    if not new_window:
        return (f"an existing window came to the front and shows {title!r}; it may hold another "
                f"document - check before typing")
    return (f"it opened with {title!r} already loaded (the program may reopen earlier documents); "
            f"check this is the one you want before typing")


def no_window_note(name: str, wait: float) -> str:
    return (f"no window of {name!r} appeared within {int(wait * 1000)} ms; it may "
            "still be starting or run without a window (check ui.windows)")


def behind_note(shown_title: str, front_title: str) -> str:
    return (f"{shown_title!r} opened but {front_title!r} stayed in front; "
            "ui.window action=focus it before typing")


def wait_param(value) -> float:
    if value in (None, ""):
        return DEFAULT_WAIT_MS / 1000
    try:
        ms = int(value)
    except (TypeError, ValueError):
        raise AppError("wait_ms must be a number") from None
    return max(0, min(ms, MAX_WAIT_MS)) / 1000


# ---------------------------------------------------------------------------
# Windows
# ---------------------------------------------------------------------------

COINIT_APARTMENTTHREADED, COINIT_DISABLE_OLE1DDE = 0x2, 0x4


class com_apartment:
    """COM on this thread as ShellExecuteEx wants it (single-threaded, no OLE1
    DDE), undone after; a thread already in another apartment is left as is."""

    def __init__(self, ole32=None) -> None:
        self.ole32, self.joined = ole32, False

    def __enter__(self):
        try:
            if self.ole32 is None:
                import ctypes
                self.ole32 = ctypes.windll.ole32
            result = self.ole32.CoInitializeEx(None, COINIT_APARTMENTTHREADED | COINIT_DISABLE_OLE1DDE)
            self.joined = result in (0, 1)      # S_OK, S_FALSE: each needs a CoUninitialize
        except Exception:
            self.joined = False                 # RPC_E_CHANGED_MODE raises as OSError
        return self

    def __exit__(self, *exc):
        if self.joined:
            self.ole32.CoUninitialize()
        return False


def shell_execute(name: str, args: str) -> int:
    """ShellExecuteEx (finds notepad, chrome through App Paths, opens files and
    URLs): the pid it started, 0 when it handed off to a running program."""
    import ctypes
    from ctypes import wintypes

    class SHELLEXECUTEINFOW(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("fMask", ctypes.c_ulong), ("hwnd", wintypes.HWND),
                    ("lpVerb", wintypes.LPCWSTR), ("lpFile", wintypes.LPCWSTR),
                    ("lpParameters", wintypes.LPCWSTR), ("lpDirectory", wintypes.LPCWSTR),
                    ("nShow", ctypes.c_int), ("hInstApp", wintypes.HINSTANCE),
                    ("lpIDList", ctypes.c_void_p), ("lpClass", wintypes.LPCWSTR),
                    ("hkeyClass", wintypes.HKEY), ("dwHotKey", wintypes.DWORD),
                    ("hIconOrMonitor", wintypes.HANDLE), ("hProcess", wintypes.HANDLE)]

    info = SHELLEXECUTEINFOW()
    info.cbSize = ctypes.sizeof(info)
    info.fMask = 0x00000040 | 0x00000400        # SEE_MASK_NOCLOSEPROCESS | SEE_MASK_FLAG_NO_UI
    info.lpVerb = "open"
    info.lpFile = name.strip().strip('"')
    info.lpParameters = args or None
    info.nShow = 1                              # SW_SHOWNORMAL
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    kernel32 = ctypes.windll.kernel32
    shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(SHELLEXECUTEINFOW)]
    with com_apartment():       # ShellExecuteEx may use COM (shell extensions, DDE)
        ok = shell32.ShellExecuteExW(ctypes.byref(info))
        code = 0 if ok else ctypes.get_last_error()
    if not ok:
        why = {2: "not found", 3: "path not found", 5: "access denied",
               1155: "no program is set to open this kind of file"}.get(code, f"Windows error {code}")
        error = AppError(f"could not start {name!r}: {why}")
        error.outcome_state = outcome.NOT_SENT      # ShellExecuteEx started nothing
        raise error
    pid = 0
    if info.hProcess:
        kernel32.GetProcessId.argtypes = [wintypes.HANDLE]
        pid = int(kernel32.GetProcessId(info.hProcess) or 0)
        kernel32.CloseHandle(info.hProcess)
    return pid


def _front() -> int:
    info = winmgr.foreground_info()
    return int(info["hwnd"]) if info else 0


def app_start(params: dict, launch=None, clock=time.monotonic, sleep=time.sleep) -> dict:
    if os.name != "nt" and launch is None:
        raise AppError("app.start needs Windows here; on Linux use system.run")
    name = params.get("name")
    if not isinstance(name, str) or not name.strip():
        raise AppError('name is required, e.g. "notepad" or "C:\\\\notes\\\\todo.txt"')
    args = params.get("args") or ""
    if not isinstance(args, str):
        raise AppError("args must be a string")
    wait = wait_param(params.get("wait_ms"))
    stem = exe_stem(name)
    before = {w["hwnd"] for w in winmgr.list_windows()}
    front_before = _front()
    outcome.sending()
    pid = (launch or shell_execute)(name, args)
    deadline = clock() + wait
    window, new_window = None, False
    while True:
        window, new_window = pick_window(before, winmgr.list_windows(), stem, pid, _front(), front_before)
        if window is not None or clock() >= deadline:
            break
        sleep(POLL_S)
    result: dict = {"started": name, "pid": pid or None}
    if window is None:
        front = winmgr.foreground_info()
        if front:
            result["foreground"] = {"title": front["title"], "exe": front.get("exe", ""), "hwnd": front["hwnd"]}
        result["note"] = no_window_note(name, wait)
        return result
    if window["hwnd"] != _front():
        window = winmgr.focus(window)
    sleep(SETTLE_S)
    shown = winmgr.describe(window["hwnd"]) or window
    winmgr.remember_target(shown["hwnd"])
    front = winmgr.foreground_info() or shown
    result["window"] = {"hwnd": shown["hwnd"], "title": shown["title"], "exe": shown.get("exe", ""),
                        "new_window": new_window}
    result["foreground"] = {"title": front["title"], "exe": front.get("exe", ""), "hwnd": front["hwnd"]}
    # Its window was seen (the wait app.start always does): confirmed.
    result.update(outcome.make(outcome.DONE, outcome.CONFIRMED))
    if front["hwnd"] != shown["hwnd"]:
        result["note"] = behind_note(shown["title"], front["title"])
    else:
        note = title_note(shown["title"], opened_file(name, args), new_window)
        if note:
            result["note"] = note
    return result


OPERATIONS = {"app.start": app_start}
