"""The Mac this daemon runs on: pyobjc, permissions, displays, osascript.

Coordinates everywhere on macOS are global *points* with the origin at the top
left of the main display (what CGEvent and CGWindowList use), so a Retina
screen's 2x pixels never reach Muse: screen.capture scales its picture to points
and input.mouse takes points back.
"""

from __future__ import annotations

import os
import subprocess
import sys

PYOBJC_HINT = ("pip install pyobjc-framework-Quartz pyobjc-framework-ApplicationServices "
               "(./muse-gadget-mac.sh installs them)")
ACCESSIBILITY_HINT = ("allow it in System Settings → Privacy & Security → Accessibility "
                      "(add the Terminal or the python running the daemon), then start the daemon again")
SCREEN_HINT = ("allow it in System Settings → Privacy & Security → Screen Recording "
               "(add the Terminal or the python running the daemon), then start the daemon again")
OSASCRIPT_TIMEOUT_S = 10


def mac_major() -> int:
    """macOS major version (15 for Sequoia), 0 when unknown or not a Mac."""
    import platform
    try:
        return int((platform.mac_ver()[0] or "0").split(".")[0])
    except ValueError:
        return 0


def autorelease():
    """An autorelease pool for Cocoa calls made off the main thread.

    The daemon's worker threads have none, so every autoreleased object (NSData,
    Vision results, NSWorkspace arrays) of a call would live until the thread ends:
    ui.wait reading the screen every second grew without bound."""
    try:
        import objc
        return objc.autorelease_pool()
    except Exception:
        import contextlib
        return contextlib.nullcontext()


def pooled(fn):
    import functools

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        with autorelease():
            return fn(*args, **kwargs)
    return wrapper


class MacError(Exception):
    """A macOS desktop command could not be carried out (told to Muse as is)."""


def is_mac() -> bool:
    return sys.platform == "darwin"


def quartz():
    """The Quartz module (pyobjc), or MacError saying how to get it."""
    try:
        import Quartz
        return Quartz
    except ImportError:
        raise MacError(f"the macOS desktop needs pyobjc: {PYOBJC_HINT}") from None


def appkit():
    try:
        import AppKit
        return AppKit
    except ImportError:
        raise MacError(f"the macOS desktop needs pyobjc: {PYOBJC_HINT}") from None


def desktop() -> bool:
    """True on a Mac with pyobjc and a signed-in GUI session this process can use."""
    if not is_mac():
        return False
    try:
        q = quartz()
        session = q.CGSessionCopyCurrentDictionary()
    except Exception:
        return False
    return session is not None


def accessibility() -> bool | None:
    """Whether this process may post input and drive other programs' windows
    (None when it cannot be told)."""
    if not is_mac():
        return None
    try:
        from ApplicationServices import AXIsProcessTrusted
        return bool(AXIsProcessTrusted())
    except Exception:
        try:
            from HIServices import AXIsProcessTrusted
            return bool(AXIsProcessTrusted())
        except Exception:
            return None


def prompt_accessibility() -> None:
    """Ask macOS to show its Accessibility prompt for this process (once)."""
    try:
        from ApplicationServices import AXIsProcessTrustedWithOptions, kAXTrustedCheckOptionPrompt
        AXIsProcessTrustedWithOptions({kAXTrustedCheckOptionPrompt: True})
    except Exception:
        pass


def need_accessibility(what: str) -> None:
    """MacError (nothing sent) when input/window actions would be dropped silently."""
    if accessibility() is False:
        prompt_accessibility()
        raise MacError(f"{what} needs the Accessibility permission: {ACCESSIBILITY_HINT}")


def screen_recording() -> bool | None:
    """Whether screen pictures show other programs' windows (and CG lists titles)."""
    if not is_mac():
        return None
    try:
        return bool(quartz().CGPreflightScreenCaptureAccess())
    except Exception:
        return None


def prompt_screen_recording() -> None:
    try:
        quartz().CGRequestScreenCaptureAccess()
    except Exception:
        pass


def displays() -> list[dict]:
    """Every active display as a rect in global points, the main display first."""
    q = quartz()
    err, ids, count = q.CGGetActiveDisplayList(16, None, None)
    if err:
        raise MacError(f"cannot list displays (CoreGraphics error {err})")
    main = q.CGMainDisplayID()
    out = []
    for display in sorted(list(ids)[:count], key=lambda d: d != main):
        b = q.CGDisplayBounds(display)
        out.append({"left": int(b.origin.x), "top": int(b.origin.y),
                    "width": int(b.size.width), "height": int(b.size.height), "id": int(display)})
    return out


def union(rects: list[dict]) -> dict:
    if not rects:
        raise MacError("no display found")
    left = min(r["left"] for r in rects)
    top = min(r["top"] for r in rects)
    right = max(r["left"] + r["width"] for r in rects)
    bottom = max(r["top"] + r["height"] for r in rects)
    return {"left": left, "top": top, "width": right - left, "height": bottom - top}


def whole() -> dict:
    return union(displays())


def osascript(script: str, args: list[str] | tuple = (), timeout: float = OSASCRIPT_TIMEOUT_S,
              run=subprocess.run) -> str:
    """Run an AppleScript (``on run argv``) and return its output; MacError on failure,
    with the Accessibility hint when System Events refused."""
    try:
        done = run(["osascript", "-", *[str(a) for a in args]], input=script.encode("utf-8"),
                   capture_output=True, timeout=timeout)
    except FileNotFoundError:
        raise MacError("osascript not found (this is not macOS?)") from None
    except subprocess.TimeoutExpired:
        raise MacError(f"System Events did not answer within {timeout:g} s") from None
    if done.returncode != 0:
        why = done.stderr.decode("utf-8", "replace").strip()
        low = why.lower()
        if "-1743" in why or "not authorized to send apple events" in low:
            raise MacError(f"System Events refused: {AUTOMATION_HINT}")
        if "-25211" in why or "assistive access" in low or "not allowed assistive" in low:
            raise MacError(f"System Events refused: {ACCESSIBILITY_HINT}")
        if "-1719" in why or "-1728" in why:
            # "Invalid index" / "Can't get": the window or program is not there (any more)
            raise MacError(f"no such window: it closed or is not on this Space ({why[:160]})")
        raise MacError(why[:300] or f"osascript failed (exit {done.returncode})")
    return done.stdout.decode("utf-8", "replace").strip()


AUTOMATION_HINT = ("the Automation permission is missing; allow controlling System Events: System Settings > Privacy & Security > Automation > "
                   "Muse Gadget (or the Terminal / python running the daemon) > System Events, "
                   "then try again")


def facts() -> dict:
    """What device.health / device.guide tell about this Mac's desktop."""
    if not is_mac():
        return {}
    out = {"desktop": desktop()}
    for key, probe in (("accessibility", accessibility), ("screen_recording", screen_recording)):
        value = probe()
        if value is not None:
            out[key] = value
    out["process"] = permission_owner()
    if out.get("screen_recording") is False or out.get("accessibility") is False:
        out["fix"] = PERMISSION_HINT
    return out


PERMISSION_HINT = ("System Settings > Privacy & Security > Screen Recording (and Accessibility): "
                   "remove Muse Gadget with -, add it again with +, then quit and reopen it. "
                   "These rights belong to the app's signature, so a build signed differently "
                   "needs them again even if the list shows it switched on.")


def permission_owner() -> str:
    """The program macOS checks permissions for: the app bundle when frozen, else python."""
    import sys
    exe = os.environ.get("MUSEGADGET_APP") or sys.executable
    marker = ".app/Contents/MacOS/"
    return exe.split(marker)[0] + ".app" if marker in exe else exe
