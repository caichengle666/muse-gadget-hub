"""clipboard.get / clipboard.set on Windows and the Linux desktop, with the same
params and result keys as the phone (droidcmds): get -> {"text"}, set -> {"set": chars}."""

from __future__ import annotations

import os
import sys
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

def _win_open(user32, tries: int = 10, owner=None) -> None:
    for attempt in range(tries):            # another program may hold it a moment
        if user32.OpenClipboard(owner):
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


HWND_MESSAGE = -3


def _owner_window(ctypes, wintypes, user32):
    """A hidden message-only window to own the clipboard while setting it:
    with a NULL owner, EmptyClipboard leaves it ownerless and SetClipboardData
    may fail. 0 when it cannot be made (the NULL owner is tried then)."""
    user32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR,
                                       wintypes.DWORD, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                       ctypes.c_int, wintypes.HWND, wintypes.HMENU,
                                       wintypes.HINSTANCE, wintypes.LPVOID]
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.DestroyWindow.argtypes = [wintypes.HWND]
    # the predefined "STATIC" class needs no registration
    return user32.CreateWindowExW(0, "STATIC", "musegadget clipboard", 0, 0, 0, 0, 0,
                                  wintypes.HWND(HWND_MESSAGE), None, None, None) or 0


def _win_set(text: str) -> dict:
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    return _set_with(ctypes, wintypes, user32, kernel32, text)


def _set_with(ctypes, wintypes, user32, kernel32, text: str) -> dict:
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
    owned = False                           # True once SetClipboardData took the handle
    owner = 0
    try:
        pointer = kernel32.GlobalLock(handle)
        if not pointer:
            raise ClipboardError(f"could not lock clipboard memory (error {ctypes.get_last_error()})")
        try:
            ctypes.memmove(pointer, data, len(data))
        finally:
            kernel32.GlobalUnlock(handle)
        owner = _owner_window(ctypes, wintypes, user32)
        _win_open(user32, owner=owner or None)
        try:
            if not user32.EmptyClipboard():
                raise ClipboardError(f"could not empty the clipboard (error {ctypes.get_last_error()})")
            if not user32.SetClipboardData(13, handle):     # the clipboard owns it now
                raise ClipboardError(f"could not set the clipboard (error {ctypes.get_last_error()})")
            owned = True
        finally:
            user32.CloseClipboard()
    finally:
        if not owned:
            kernel32.GlobalFree(handle)
        if owner:
            user32.DestroyWindow(owner)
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


def _desktop() -> str:
    """Find the desktop first (xsession sets DISPLAY/XAUTHORITY): the daemon runs
    from systemd with none. '' when found, else why not (for the tool's error)."""
    from musegadget.platforms.linux import xsession
    try:
        xsession.connect()
        return ""
    except Exception as exc:                # no Xlib, no X: the tool may still work (Wayland)
        return f" (desktop: {exc})"[:200]


_EMPTY = ("no selection", "nothing is copied", "no suitable", "not available")


def _wayland_session():
    """The Wayland session (wl-clipboard / Xwayland as its user), or None."""
    from musegadget.platforms.linux import wayland
    return wayland.current()


def _wl_get(session) -> dict:
    from musegadget.platforms.linux.wayland import clip
    try:
        text = clip.get_text(session)
    except clip.ClipError as exc:
        raise ClipboardError(str(exc)) from None
    out = {"text": text[:MAX_TEXT]}
    if len(text) > MAX_TEXT:
        out["text_length"] = len(text)
    return out


def _wl_set(session, text: str) -> dict:
    from musegadget.platforms.linux.wayland import clip
    try:
        clip.set_text(session, text)
    except clip.ClipError as exc:
        raise ClipboardError(str(exc)) from None
    return {"set": len(text)}


def _x_get() -> dict:
    session = _wayland_session()
    if session is not None:
        return _wl_get(session)
    argv = _tool("get")
    where = _desktop()
    try:
        run = subprocess.run(argv, capture_output=True, timeout=5)
    except subprocess.TimeoutExpired:
        raise ClipboardError(f"{argv[0]} did not answer within 5 s (the program that "
                             "copied may be hung)") from None
    if run.returncode != 0:
        stderr = run.stderr.decode("utf-8", "replace")
        # e.g. xclip "target STRING not available": only a picture or files are copied
        if not stderr.strip() or any(phrase in stderr.lower() for phrase in _EMPTY):
            return {"text": ""}
        raise ClipboardError(f"{argv[0]}: {stderr.strip()[:200]}{where}")
    text = run.stdout.decode("utf-8", "replace")
    out = {"text": text[:MAX_TEXT]}
    if len(text) > MAX_TEXT:
        out["text_length"] = len(text)
    return out


def _x_set(text: str) -> dict:
    session = _wayland_session()
    if session is not None:
        return _wl_set(session, text)
    argv = _tool("set")
    where = _desktop()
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
        raise ClipboardError(f"{argv[0]} failed (exit {code}){where}")
    return {"set": len(text)}


# --- commands -------------------------------------------------------------------

def _mac_env() -> dict:
    return {**os.environ, "LANG": os.environ.get("LANG") or "en_US.UTF-8", "LC_CTYPE": "UTF-8"}


def _mac_get() -> dict:
    try:
        run = subprocess.run(["pbpaste"], capture_output=True, timeout=5, env=_mac_env())
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ClipboardError(f"pbpaste failed: {exc}") from None
    text = run.stdout.decode("utf-8", "replace")
    out = {"text": text[:MAX_TEXT]}
    if len(text) > MAX_TEXT:
        out["text_length"] = len(text)
    return out


def _mac_set(text: str) -> dict:
    try:
        run = subprocess.run(["pbcopy"], input=text.encode("utf-8"), capture_output=True,
                             timeout=5, env=_mac_env())
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ClipboardError(f"pbcopy failed: {exc}") from None
    if run.returncode:
        raise ClipboardError(f"pbcopy failed (exit {run.returncode})")
    return {"set": len(text)}


def clipboard_get(_params: dict) -> dict:
    if sys.platform == "darwin":
        return _mac_get()
    return _win_get() if os.name == "nt" else _x_get()


def clipboard_set(params: dict) -> dict:
    text = params.get("text")
    if not isinstance(text, str):
        raise ClipboardError("text must be a string")
    from musegadget import outcome
    outcome.sending()
    if sys.platform == "darwin":
        return _mac_set(text)
    return _win_set(text) if os.name == "nt" else _x_set(text)


OPERATIONS = {"clipboard.get": clipboard_get, "clipboard.set": clipboard_set}
