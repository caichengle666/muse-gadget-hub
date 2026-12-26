"""Screenshots of a Wayland session, by the quietest route its desktop allows.

Wayland lets no ordinary program read the screen, so each desktop has its own:

- wlroots (sway, Hyprland, river, wayfire, labwc...): ``grim`` (wlr-screencopy)
- GNOME: org.gnome.Shell.Screenshot, called under the name org.gnome.Screenshot
  that GNOME 41+ allows (what gnome-screenshot does; needs python3-gi), then
  ``gnome-screenshot``
- KDE Plasma: ``spectacle -b -n -f`` (KWin authorises spectacle itself)
- anywhere: xdg-desktop-portal Screenshot (interactive=false); GNOME and some
  others may show a permission dialog on the screen the first time

The first route that works is remembered; a failing one hands over to the
next. Pictures are scaled to the desktop's logical pixels (what windows and
the virtual pointer use), so scale/origin from screen.capture feed
input.mouse as on X11.
"""

from __future__ import annotations

import io
import logging
import os
import shutil
import threading
import time
from urllib.parse import unquote, urlparse

from musegadget.platforms.linux.wayland import compositor
from musegadget.platforms.linux.wayland import session as wsession
from musegadget.platforms.linux.wayland.compositor import CompositorError
from musegadget.platforms.linux.wayland.session import Session, SessionError

log = logging.getLogger(__name__)

HINTS = {
    "grim": "sudo apt install grim",
    "gnome-shell": "sudo apt install python3-gi",
    "gnome-screenshot": "sudo apt install gnome-screenshot",
    "spectacle": "sudo apt install kde-spectacle",
    "portal": "sudo apt install xdg-desktop-portal (and the desktop's portal backend)",
}
PORTAL_BINARIES = ("/usr/libexec/xdg-desktop-portal", "/usr/lib/xdg-desktop-portal",
                   "/usr/lib/x86_64-linux-gnu/xdg-desktop-portal")


class CaptureError(Exception):
    """No screenshot route worked."""


def order(s: Session) -> list[str]:
    forced = (os.environ.get("MUSEGADGET_SCREENSHOT") or "").strip().lower()
    if forced:
        return [forced]
    if s.desktop == "gnome":
        return ["gnome-shell", "gnome-screenshot", "portal"]
    if s.desktop == "kde":
        return ["spectacle", "portal"]
    if s.wlroots:
        return ["grim", "portal"]
    return ["grim", "gnome-screenshot", "spectacle", "portal"]


def installed(name: str, which=shutil.which) -> bool:
    if name == "grim":
        return bool(which("grim"))
    if name == "gnome-shell":
        return bool(compositor.system_python())
    if name == "gnome-screenshot":
        return bool(which("gnome-screenshot"))
    if name == "spectacle":
        return bool(which("spectacle"))
    if name == "portal":
        return bool(compositor.system_python()) and any(os.path.exists(p) for p in PORTAL_BINARIES)
    return False


def availability(s: Session, which=shutil.which) -> dict:
    """{available, route?, reason?} from what is installed (takes no picture)."""
    routes = [r for r in order(s) if installed(r, which)]
    quiet = [r for r in routes if r != "portal"]
    if quiet:
        return {"available": True, "route": quiet[0]}
    if routes:
        return {"available": True, "route": "portal",
                "note": "xdg-desktop-portal may ask on the screen before the first screenshot"}
    first = order(s)[0]
    return {"available": False,
            "reason": f"no screenshot tool for this desktop: {HINTS.get(first, 'sudo apt install grim')}"}


def _open_image(data: bytes):
    from PIL import Image
    image = Image.open(io.BytesIO(data))
    image.load()
    return image.convert("RGB")


def _read_file(path: str, wait_s: float = 0.0) -> bytes:
    deadline = time.monotonic() + wait_s
    while True:
        try:
            if os.path.getsize(path) > 0:
                with open(path, "rb") as f:
                    return f.read()
        except OSError:
            pass
        if time.monotonic() >= deadline:
            raise CaptureError(f"no picture was written to {path}")
        time.sleep(0.05)


def _grim(s: Session):
    done = wsession.run(s, ["grim", "-t", "ppm", "-"], timeout=10)
    if done.returncode != 0 or not done.stdout:
        raise CaptureError("grim: " + (done.stderr.decode("utf-8", "replace").strip()[:300]
                                       or f"exit {done.returncode}"))
    return _open_image(done.stdout)


def _in_tempdir(s: Session, fn):
    tmp = wsession.user_tempdir(s)
    try:
        return fn(os.path.join(tmp, "shot.png"))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _gnome_shell(s: Session):
    def go(path):
        answer = compositor.helper(s, "gnome-shot", path)
        return _open_image(_read_file(answer.get("file") or path, 2.0))
    return _in_tempdir(s, go)


def _gnome_screenshot(s: Session):
    def go(path):
        done = wsession.run(s, ["gnome-screenshot", "-f", path], timeout=15)
        if done.returncode != 0:
            raise CaptureError("gnome-screenshot: " + done.stderr.decode("utf-8", "replace").strip()[:300])
        return _open_image(_read_file(path, 2.0))
    return _in_tempdir(s, go)


def _spectacle(s: Session):
    def go(path):
        done = wsession.run(s, ["spectacle", "-b", "-n", "-f", "-o", path], timeout=20)
        if done.returncode != 0:
            raise CaptureError("spectacle: " + (done.stderr.decode("utf-8", "replace").strip()[:300]
                                                or f"exit {done.returncode}"))
        return _open_image(_read_file(path, 5.0))
    return _in_tempdir(s, go)


def _portal(s: Session):
    answer = compositor.helper(s, "portal-shot", timeout=40)
    path = unquote(urlparse(answer.get("uri", "")).path)
    if not path:
        raise CaptureError("xdg-desktop-portal returned no picture")
    try:
        return _open_image(_read_file(path, 2.0))
    finally:
        # The portal saved it for us (often in ~/Pictures): do not leave it behind.
        if s.home and (path.startswith(s.home + "/") or path.startswith("/tmp/")):
            try:
                os.unlink(path)
            except OSError:
                pass


ROUTES = {"grim": _grim, "gnome-shell": _gnome_shell, "gnome-screenshot": _gnome_screenshot,
          "spectacle": _spectacle, "portal": _portal}

_lock = threading.Lock()
_working: dict = {}         # session key -> route that last worked
_last_size: dict = {}       # session key -> logical desktop rect from the last picture


def _key(s: Session) -> tuple:
    return (s.uid, s.wayland_display, s.desktop)


def grab_raw(s: Session, routes=None, installed_=installed):
    """(picture of the whole desktop as the tool gives it, route)."""
    names = order(s)
    with _lock:
        known = _working.get(_key(s))
    if known in names:
        names = [known] + [n for n in names if n != known]
    errors = []
    for name in names:
        if not installed_(name):
            errors.append(f"{name}: not installed ({HINTS.get(name, '')})")
            continue
        try:
            image = (routes or ROUTES)[name](s)
        except (CaptureError, CompositorError, SessionError, OSError) as exc:
            errors.append(f"{name}: {exc}")
            log.info("screenshot route %s failed: %s", name, exc)
            continue
        except Exception as exc:        # a picture PIL cannot read...
            errors.append(f"{name}: {type(exc).__name__}: {exc}")
            continue
        with _lock:
            _working[_key(s)] = name
        return image, name
    raise CaptureError("could not take a screenshot on this Wayland desktop; " + "; ".join(errors)[:900])


def logical(image, layout: dict | None):
    """The picture scaled to the logical desktop (HiDPI tools give device pixels)."""
    if not layout:
        return image, {"left": 0, "top": 0, "width": image.width, "height": image.height}
    w, h = layout["width"], layout["height"]
    if (image.width, image.height) != (w, h) and w > 0 and h > 0:
        ratio_w, ratio_h = image.width / w, image.height / h
        if abs(ratio_w - ratio_h) <= 0.02 * max(ratio_w, ratio_h):
            from PIL import Image
            image = image.resize((w, h), Image.LANCZOS if ratio_w > 1 else Image.BILINEAR)
        else:
            log.info("screenshot is %dx%d but the layout is %dx%d; using the picture's size",
                     image.width, image.height, w, h)
            return image, {"left": layout["left"], "top": layout["top"],
                           "width": image.width, "height": image.height}
    return image, dict(layout)


def grab_desktop(s: Session):
    """(picture of the whole desktop in logical pixels, its rect, route)."""
    image, route = grab_raw(s)
    image, rect = logical(image, compositor.bounds(compositor.monitors(s)))
    with _lock:
        _last_size[_key(s)] = rect
    return image, rect, route


def desktop_rect(s: Session) -> dict:
    """The whole desktop in logical pixels: the compositor's layout, else the last
    picture's size, else (once) a picture taken to learn it."""
    layout = compositor.bounds(compositor.monitors(s))
    if layout:
        return layout
    with _lock:
        known = _last_size.get(_key(s))
    if known:
        return dict(known)
    return grab_desktop(s)[1]


def crop(image, whole: dict, rect: dict):
    """The part of a whole-desktop picture that ``rect`` (desktop coordinates) covers."""
    left, top = rect["left"] - whole["left"], rect["top"] - whole["top"]
    if (left, top, rect["width"], rect["height"]) == (0, 0, image.width, image.height):
        return image
    return image.crop((left, top, left + rect["width"], top + rect["height"]))


def grab_rect(s: Session, rect: dict):
    """A picture of ``rect`` (desktop coordinates) and the route used."""
    image, whole, route = grab_desktop(s)
    return crop(image, whole, rect), route
