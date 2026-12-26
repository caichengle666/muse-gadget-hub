"""The clipboard of a Wayland session, as its user.

wl-clipboard (wl-copy / wl-paste) is the native route. On GNOME, whose
compositor offers no clipboard protocol to background programs, wl-copy
has to map a tiny window to get focus, which can steal the focus from the
window being typed into; there the Xwayland clipboard (xclip / xsel on the
session's DISPLAY), which Mutter keeps in sync with Wayland's, comes
first. ``save``/``restore`` keep what the person had copied around a paste.
"""

from __future__ import annotations

import shutil
import subprocess
import time

from musegadget.platforms.linux.wayland import session as wsession
from musegadget.platforms.linux.wayland.session import Session, SessionError

MAX_SAVE_BYTES = 32 * 1024 * 1024
TEXT_TYPES = ("text/plain;charset=utf-8", "text/plain", "UTF8_STRING", "STRING", "TEXT")
VERIFY_S = 1.5
_EMPTY = ("nothing is copied", "no selection", "not available", "no suitable type",
          "clipboard is empty")


class ClipError(Exception):
    """The clipboard could not be read or written."""


def tools(s: Session, which=shutil.which) -> list[str]:
    """Clipboard routes usable in this session, preferred first: 'wl', 'xclip', 'xsel'."""
    found = []
    wl = bool(which("wl-copy") and which("wl-paste") and s.wayland_display)
    x = [t for t in ("xclip", "xsel") if which(t)] if s.display else []
    if s.desktop == "gnome":
        found = x + (["wl"] if wl else [])
    else:
        found = (["wl"] if wl else []) + x
    return found


def missing_hint() -> str:
    return "the clipboard on Wayland needs wl-clipboard: sudo apt install wl-clipboard"


def _tool(s: Session) -> str:
    found = tools(s)
    if not found:
        raise ClipError(missing_hint())
    return found[0]


def _argv(tool: str, kind: str, mime: str | None = None) -> list[str]:
    if tool == "wl":
        if kind == "get":
            return ["wl-paste", "--no-newline"] + (["--type", mime] if mime else [])
        if kind == "types":
            return ["wl-paste", "--list-types"]
        if kind == "clear":
            return ["wl-copy", "--clear"]
        return ["wl-copy"] + (["--type", mime] if mime else [])
    if tool == "xclip":
        if kind == "get":
            return ["xclip", "-selection", "clipboard", "-o"] + (["-t", mime] if mime else [])
        if kind == "types":
            return ["xclip", "-selection", "clipboard", "-o", "-t", "TARGETS"]
        if kind == "clear":
            return ["xsel", "--clipboard", "--clear"] if shutil.which("xsel") else \
                ["xclip", "-selection", "clipboard", "-i", "/dev/null"]
        return ["xclip", "-selection", "clipboard", "-i"] + (["-t", mime] if mime else [])
    # xsel: text only
    return {"get": ["xsel", "--clipboard", "--output"], "types": ["xsel", "--clipboard", "--output"],
            "clear": ["xsel", "--clipboard", "--clear"], "set": ["xsel", "--clipboard", "--input"]}[kind]


def get_bytes(s: Session, mime: str | None = None, tool: str | None = None) -> bytes:
    tool = tool or _tool(s)
    try:
        done = wsession.run(s, _argv(tool, "get", mime), timeout=5)
    except SessionError as exc:
        raise ClipError(f"clipboard: {exc}") from None
    if done.returncode != 0:
        err = done.stderr.decode("utf-8", "replace").strip()
        if not err or any(p in err.lower() for p in _EMPTY):
            return b""
        raise ClipError(f"clipboard ({_argv(tool, 'get')[0]}): {err[:200]}")
    return done.stdout


def get_text(s: Session) -> str:
    return get_bytes(s).decode("utf-8", "replace")


def set_bytes(s: Session, data: bytes, mime: str | None = None, tool: str | None = None) -> None:
    """Own the clipboard with ``data``; the tool keeps serving it in the background."""
    tool = tool or _tool(s)
    argv = _argv(tool, "set", mime if tool != "xsel" else None)
    try:
        proc = wsession.popen(s, argv, stdin=subprocess.PIPE)
    except OSError as exc:
        raise ClipError(f"clipboard: could not run {argv[0]}: {exc}") from None
    try:
        proc.stdin.write(data)
        proc.stdin.close()
    except OSError as exc:
        raise ClipError(f"clipboard: {argv[0]} did not take the data: {exc}") from None
    try:
        code = proc.wait(timeout=3)
    except Exception:
        code = 0                    # still serving in the foreground: that is success
    if code:
        raise ClipError(f"clipboard: {argv[0]} failed (exit {code})")


def set_text(s: Session, text: str, verify: bool = True, sleep=time.sleep,
             clock=time.monotonic) -> None:
    """Set text and (verify) wait until the session reads it back: a paste
    pressed before the compositor switched owners would paste the old content."""
    tool = _tool(s)
    set_bytes(s, text.encode("utf-8"), "text/plain;charset=utf-8" if tool == "wl" else
              ("UTF8_STRING" if tool == "xclip" else None), tool)
    if not verify:
        return
    deadline = clock() + VERIFY_S
    while True:
        try:
            if get_bytes(s, tool=tool).decode("utf-8", "replace") == text:
                return
        except ClipError:
            pass
        if clock() >= deadline:
            raise ClipError("the clipboard did not take the text (nothing was pasted)")
        sleep(0.05)


def save(s: Session) -> dict | None:
    """What is copied now, to put back after a paste: {tool, mime, data} or None (empty).

    Text is kept as text; a picture or another single type as its bytes (up
    to 32 MB). Best effort: a clipboard that cannot be read is not restored."""
    tool = _tool(s)
    try:
        listed = wsession.run(s, _argv(tool, "types"), timeout=3)
    except SessionError:
        return None
    if listed.returncode != 0:
        return {"tool": tool, "mime": None, "data": None}       # empty: clear afterwards
    if tool == "xsel":
        return {"tool": tool, "mime": None, "data": listed.stdout}
    types = [t.strip() for t in listed.stdout.decode("utf-8", "replace").splitlines() if t.strip()]
    if not types:
        return {"tool": tool, "mime": None, "data": None}
    mime = next((t for t in TEXT_TYPES if t in types), None)
    if mime is None:
        mime = next((t for t in types if t.startswith("image/")), None) or next(
            (t for t in types if "/" in t and t not in ("TARGETS", "MULTIPLE", "TIMESTAMP",
                                                         "SAVE_TARGETS")), None)
    if mime is None:
        return None
    try:
        data = get_bytes(s, mime, tool)
    except ClipError:
        return None
    if len(data) > MAX_SAVE_BYTES:
        return None
    return {"tool": tool, "mime": mime, "data": data}


def restore(s: Session, saved: dict | None) -> bool:
    """Put back what ``save`` kept; True when something was restored."""
    if saved is None:
        return False
    tool = saved["tool"]
    try:
        if saved["data"] is None:
            wsession.run(s, _argv(tool, "clear"), timeout=3)
            return True
        set_bytes(s, saved["data"], saved["mime"], tool)
        return True
    except (ClipError, SessionError):
        return False
