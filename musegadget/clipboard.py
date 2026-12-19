"""clipboard.get / clipboard.set on Windows and the Linux desktop, with the same
params and result keys as the phone (droidcmds): get -> {"text"}, set -> {"set": chars}."""

from __future__ import annotations

import os
import shutil
import subprocess
import time

MAX_TEXT = 100_000          # characters returned by get; text_length says when cut

SPECS = {
    "clipboard.get": {
        "description": ("Read the clipboard text. On Windows and Linux also files (copied "
                        "file paths) and image=true when a picture is on it."),
        "required": {},
        "optional": {},
    },
    "clipboard.set": {
        "description": "Put text on the clipboard.",
        "required": {"text": {"type": "string", "description": "Text."}},
        "optional": {},
    },
}


class ClipboardError(Exception):
    pass


# --- Windows ------------------------------------------------------------------

def _win_open(user32, tries: int = 10) -> None:
    for attempt in range(tries):            # another program may hold it a moment
        if user32.OpenClipboard(None):
            return
        time.sleep(0.02 * (attempt + 1))
    raise ClipboardError("the clipboard is held by another program")


def _win_get() -> dict:
    from musegadget import events
    ctypes, user32, kernel32, _shell32 = events._clipboard_api()
    out = events.read_clipboard()           # files and image, text cut short
    if "error" in out:
        raise ClipboardError(out["error"])
    out.pop("text_length", None)
    out["text"] = ""
    _win_open(user32)
    try:
        if user32.IsClipboardFormatAvailable(13):           # CF_UNICODETEXT, whole
            handle = user32.GetClipboardData(13)
            pointer = kernel32.GlobalLock(handle) if handle else None
            if pointer:
                try:
                    text = ctypes.wstring_at(pointer)
                finally:
                    kernel32.GlobalUnlock(handle)
                out["text"] = text[:MAX_TEXT]
                if len(text) > MAX_TEXT:
                    out["text_length"] = len(text)
    finally:
        user32.CloseClipboard()
    return out


def _win_set(text: str) -> dict:
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    user32.SetClipboardData.restype = wintypes.HANDLE
    data = text.encode("utf-16-le") + b"\0\0"
    handle = kernel32.GlobalAlloc(0x0002, len(data))        # GMEM_MOVEABLE
    if not handle:
        raise ClipboardError("could not allocate memory for the clipboard")
    pointer = kernel32.GlobalLock(handle)
    ctypes.memmove(pointer, data, len(data))
    kernel32.GlobalUnlock(handle)
    _win_open(user32)
    try:
        user32.EmptyClipboard()
        if not user32.SetClipboardData(13, handle):         # the clipboard owns it now
            kernel32.GlobalFree(handle)
            raise ClipboardError(f"could not set the clipboard (error {ctypes.get_last_error()})")
    finally:
        user32.CloseClipboard()
    return {"set": len(text)}


# --- Linux desktop ------------------------------------------------------------

def _tool(kind: str) -> list[str]:
    wayland = bool(os.environ.get("WAYLAND_DISPLAY"))
    choices = {
        "get": ([["wl-paste", "--no-newline"]] if wayland else [])
        + [["xclip", "-selection", "clipboard", "-o"], ["xsel", "--clipboard", "--output"]],
        "set": ([["wl-copy"]] if wayland else [])
        + [["xclip", "-selection", "clipboard", "-i"], ["xsel", "--clipboard", "--input"]],
    }[kind]
    for argv in choices:
        if shutil.which(argv[0]):
            return argv
    raise ClipboardError("clipboard needs xclip, xsel or wl-clipboard: "
                         "sudo apt install xclip")


def _x_get() -> dict:
    argv = _tool("get")
    run = subprocess.run(argv, capture_output=True, timeout=5)
    if run.returncode != 0 and run.stderr.strip():
        stderr = run.stderr.decode("utf-8", "replace").lower()
        if "no selection" in stderr or "nothing is copied" in stderr or "no suitable" in stderr:
            return {"text": ""}
        raise ClipboardError(f"{argv[0]}: {run.stderr.decode('utf-8', 'replace').strip()[:200]}")
    text = run.stdout.decode("utf-8", "replace")
    out = {"text": text[:MAX_TEXT]}
    if len(text) > MAX_TEXT:
        out["text_length"] = len(text)
    return out


def _x_set(text: str) -> dict:
    argv = _tool("set")
    # xclip/xsel/wl-copy keep serving the selection in the background after we return.
    proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, start_new_session=True)
    proc.stdin.write(text.encode("utf-8"))
    proc.stdin.close()
    try:
        code = proc.wait(timeout=2)
    except subprocess.TimeoutExpired:
        code = 0                            # still serving: that is success
    if code:
        raise ClipboardError(f"{argv[0]} failed (exit {code})")
    return {"set": len(text)}


# --- commands -------------------------------------------------------------------

def clipboard_get(_params: dict) -> dict:
    return _win_get() if os.name == "nt" else _x_get()


def clipboard_set(params: dict) -> dict:
    text = params.get("text")
    if not isinstance(text, str):
        raise ClipboardError("text must be a string")
    return _win_set(text) if os.name == "nt" else _x_set(text)


OPERATIONS = {"clipboard.get": clipboard_get, "clipboard.set": clipboard_set}
