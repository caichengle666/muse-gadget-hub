"""Linux desktop commands on a Wayland session (GNOME, KDE Plasma, wlroots).

The X11 modules (xinput, xscreen, xwindows, xapps...) stay the commands;
when the person's session is Wayland they hand their work to this package:

- session: which session, whose, and running helpers as that user
- uinput / seat / keymap: kernel virtual keyboard and pointer, typing rules
- capture: screenshots through the desktop's own route
- compositor: windows and monitors through the desktop's own door
- clip: the session's clipboard

``features()`` says what this session can do; ``advertised()`` drops the
commands it cannot, so Muse is never offered one that only fails.
"""

from __future__ import annotations

import importlib.util
import logging
import shutil
import threading

from musegadget.platforms.linux.wayland import capture, clip, compositor, uinput
from musegadget.platforms.linux.wayland import session as wsession
from musegadget.platforms.linux.wayland.session import Session

log = logging.getLogger(__name__)

COMPOSITOR_BINARIES = ("gnome-shell", "kwin_wayland", "sway", "Hyprland", "river", "wayfire",
                       "labwc", "niri", "cosmic-comp", "weston")

# Commands that need a feature, by feature.
NEEDS = {
    "screen": ("screen.capture", "screen.ocr", "screen.find_image"),
    "input": ("input.mouse", "input.keyboard", "input.sequence", "routine.run"),
    "windows": ("ui.windows", "ui.window"),
    "clipboard": ("clipboard.get", "clipboard.set"),
    "accessibility": ("ui.tree", "ui.find", "ui.act", "ui.wait", "ui.element_at"),
}
NEVER = ("input.post",)            # sending input to a back window: Wayland has no such route


def current() -> Session | None:
    """The Wayland session desktop commands act on, or None (X11 or none)."""
    try:
        s = wsession.current()
    except Exception as exc:        # never let discovery break a command
        log.debug("session discovery failed: %s", exc)
        return None
    return s if s.wayland else None


def active() -> bool:
    return current() is not None


def installed() -> bool:
    """A Wayland desktop exists on this computer (decides if desktop commands register)."""
    if active():
        return True
    return any(shutil.which(b) or shutil.which(b, path="/usr/bin:/usr/local/bin")
               for b in COMPOSITOR_BINARIES)


def _x_error():
    from musegadget.platforms.linux.xsession import XError
    return XError


def require() -> Session:
    s = current()
    if s is None:
        raise _x_error()("no Wayland session is active")
    return s


# --- input ----------------------------------------------------------------------

def input_seat():
    """The process's uinput seat (not named ``seat``: that is the submodule's name)."""
    from musegadget.platforms.linux.wayland import seat as wseat
    return wseat.get(front_window=front)


def run_input(fn):
    """fn(seat) for xinput/xsteps/xatspi; trouble becomes XError."""
    from musegadget.platforms.linux.wayland import seat as wseat
    XError = _x_error()
    require()
    s = input_seat()
    try:
        with s.lock:
            return fn(s)
    except (wseat.SeatError, uinput.UinputError, clip.ClipError, wsession.SessionError) as exc:
        raise XError(str(exc)) from None


# --- windows --------------------------------------------------------------------

def backend():
    return compositor.cached_backend(require())


def windows() -> list[dict]:
    XError = _x_error()
    b = backend()
    if not b.available():
        raise XError(b.unavailable())
    try:
        return b.windows()
    except compositor.CompositorError as exc:
        raise XError(str(exc)) from None


def can_list_windows() -> bool:
    try:
        return backend().available()
    except Exception:
        return False


def act(item: dict, action: str, params: dict) -> None:
    XError = _x_error()
    b = backend()
    if not b.available():
        raise XError(b.unavailable())
    try:
        b.act(item, action, params)
    except compositor.CompositorError as exc:
        raise XError(str(exc)) from None


def front() -> dict | None:
    """The window in front, when the compositor can say; None otherwise."""
    try:
        if not can_list_windows():
            return None
        return next((w for w in windows() if w.get("foreground")), None)
    except Exception:
        return None


# --- screen ---------------------------------------------------------------------

def desktop_rect() -> dict:
    XError = _x_error()
    try:
        return capture.desktop_rect(require())
    except (capture.CaptureError, compositor.CompositorError, wsession.SessionError) as exc:
        raise XError(str(exc)) from None


def monitor_rects() -> list[dict]:
    return compositor.monitors(require())


def grab_desktop():
    """(picture, rect, route) of the whole desktop."""
    XError = _x_error()
    try:
        return capture.grab_desktop(require())
    except (capture.CaptureError, compositor.CompositorError, wsession.SessionError) as exc:
        raise XError(str(exc)) from None


def grab_rect(rect: dict):
    image, whole, route = grab_desktop()
    return capture.crop(image, whole, rect), route


# --- what this session can do ---------------------------------------------------

_features_lock = threading.Lock()


def features(s: Session | None = None) -> dict:
    """Per feature: {available, ...why/route}. Cheap: looks at what is installed."""
    s = s or current()
    if s is None:
        return {}
    out = {"screen": capture.availability(s), "input": uinput.availability()}
    b = compositor.cached_backend(s)
    out["windows"] = {"available": b.available(), "route": b.name} if b.available() else \
        {"available": False, "reason": b.unavailable()}
    tools = clip.tools(s)
    out["clipboard"] = {"available": True, "route": tools[0]} if tools else \
        {"available": False, "reason": clip.missing_hint()}
    if out["input"]["available"]:
        if s.wlroots and shutil.which("wtype"):
            route = "keys + wtype"
        elif tools:
            route = "keys + paste"
        else:
            route = "keys (US layout characters only: install wl-clipboard for Chinese)"
        out["typing"] = {"available": True, "route": route}
    else:
        out["typing"] = {"available": False, "reason": out["input"]["reason"]}
    if importlib.util.find_spec("pyatspi") is None:
        out["accessibility"] = {"available": False, "reason": "AT-SPI bindings missing "
                                "(sudo apt install python3-pyatspi at-spi2-core)"}
    else:
        out["accessibility"] = {"available": bool(s.bus),
                                **({} if s.bus else {"reason": "no session D-Bus found"})}
    out["background_input"] = {"available": False,
                               "reason": "input.post needs X11; Wayland has no route to a back window"}
    out["screen_triggers"] = {"available": False,
                              "reason": "screen/window/clipboard triggers need X11 for now"}
    return out


def unsupported(feats: dict | None = None) -> set:
    """Command names this Wayland session cannot run."""
    feats = feats if feats is not None else features()
    if not feats:
        return set()
    names = set(NEVER)
    for feature, commands in NEEDS.items():
        if not feats.get(feature, {}).get("available"):
            names.update(commands)
    return names


def _reword(spec: dict) -> dict:
    text = spec.get("description")
    if not isinstance(text, str):
        return spec
    for old, new in (("on the X desktop", "on the desktop"), ("on a Linux X11 desktop", "on the desktop"),
                     ("the X window id", "the window id"), ("Mouse on the X desktop", "Mouse on the desktop"),
                     ("Keyboard on the X desktop", "Keyboard on the desktop")):
        text = text.replace(old, new)
    return dict(spec, description=text)


def advertised(specs: dict) -> dict:
    """``specs`` without what this session cannot run (unchanged off Wayland)."""
    if not active():
        return specs
    drop = unsupported()
    return {name: _reword(spec) for name, spec in specs.items() if name not in drop}


def facts() -> dict:
    """For device.health / capabilities."""
    s = current()
    if s is None:
        return {}
    out = s.brief()
    try:
        out["features"] = {k: v for k, v in features(s).items()}
    except Exception as exc:
        out["features_error"] = str(exc)[:200]
    return out
