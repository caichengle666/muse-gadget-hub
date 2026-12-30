"""What triggers watch on a Linux X11 desktop: pixels and areas, windows,
the clipboard, windows coming to the front or appearing.

Each watcher has an X connection of its own (xsession.open_private), so
checks every few ms never queue behind a command. A connection that
breaks is closed and opened again on the next check; the trigger counts
the failed check, as on Windows.

Windows come back in the shape the Windows code uses (hwnd, rect with
right/bottom), so the trigger conditions stay one implementation.
"""

from __future__ import annotations

import logging
import os
import select

from musegadget.platforms.linux import xsession, xwindows
from musegadget.platforms.linux.xsession import XError

log = logging.getLogger(__name__)

MAX_CLIP_TEXT = 2000
MAX_FILES = 50
CLIP_WAIT_S = 1.0       # an owner that does not answer a conversion in time is skipped


class XLink:
    """A watcher's own connection: opened on first use, reopened after a
    break; ``setup(d)`` runs on each new connection (event masks...)."""

    def __init__(self, opener=None, setup=None) -> None:
        self.opener = opener or xsession.open_private
        self.setup = setup
        self.d = None

    def run(self, fn):
        if self.d is None:
            self.d = self.opener()
            if self.setup is not None:
                try:
                    self.setup(self.d)
                except Exception:
                    self.close()
                    raise
        try:
            return fn(self.d)
        except XError:
            raise
        except Exception as exc:    # a broken or confused connection: start afresh
            self.close()
            raise XError(f"X desktop: {type(exc).__name__}: {exc}") from None

    def close(self) -> None:
        if self.d is not None:
            try:
                self.d.close()
            except Exception:
                pass
        self.d = None


# ---------------------------------------------------------------------------
# Pixels
# ---------------------------------------------------------------------------

class AreaReader:
    """Top-down BGRA bytes of one screen area, as pixels.AreaReader gives.

    Read many times a second by trigger polls, so it takes no capture guard:
    unmapping the overlay on every poll would make it flicker. The overlay only
    shows while an action runs, so a poll can see it then."""

    def __init__(self, left: int, top: int, width: int, height: int, link=None) -> None:
        self.left, self.top, self.width, self.height = left, top, width, height
        self.link = link or XLink()
        self.sct = None
        self.backend, self.note = None, None

    def _mss(self):
        try:
            import mss
            return mss.mss(display=os.environ.get("DISPLAY"))
        except Exception as exc:     # no mss, no libX11, no XShm
            self.note = f"mss unavailable ({type(exc).__name__}); using GetImage"
            return False

    def read(self) -> bytes:
        if self.sct is None:
            self.link.run(lambda d: d)      # find the desktop and set DISPLAY first
            self.sct = self._mss()
        if self.sct:
            try:
                shot = self.sct.grab({"left": self.left, "top": self.top,
                                      "width": self.width, "height": self.height})
                self.backend = "mss"
                return bytes(shot.bgra)
            except Exception as exc:
                self.note = f"mss failed ({type(exc).__name__}: {exc}); using GetImage"
                self._close_mss()
                self.sct = False
        self.backend = "xgetimage"
        return self.link.run(self._getimage)

    def _getimage(self, d) -> bytes:
        from Xlib import X
        if d.screen().root_depth not in (24, 32):
            raise XError(f"unsupported screen depth {d.screen().root_depth}")
        raw = d.screen().root.get_image(self.left, self.top, self.width, self.height,
                                        X.ZPixmap, 0xFFFFFFFF)
        return bytes(raw.data)

    def _close_mss(self) -> None:
        if self.sct:
            try:
                self.sct.close()
            except Exception:
                pass

    def close(self) -> None:
        self._close_mss()
        self.sct = None
        self.link.close()


def grab_picture(rect: dict):
    """A Pillow picture of {x, y, width, height} (image templates cut now)."""
    from musegadget.platforms.linux import xscreen
    area = {"left": rect["x"], "top": rect["y"], "width": rect["width"], "height": rect["height"]}
    wl = _wayland()
    if wl is not None:
        return wl.grab_rect(area)[0]

    def grab(d):
        return xscreen._grab_mss(area) or xscreen._grab_xlib(d, area)
    from musegadget import indicator
    with indicator.capture_guard():     # a template cut once: the overlay hidden around it
        return xsession.run(grab)


def _wayland():
    from musegadget.platforms.linux import wayland
    return wayland if wayland.active() else None


def screen_rect() -> dict:
    wl = _wayland()
    if wl is not None:
        return wl.desktop_rect()
    from musegadget.platforms.linux import xscreen
    return xsession.run(xscreen._whole)


# ---------------------------------------------------------------------------
# Windows
# ---------------------------------------------------------------------------

def shaped(item: dict) -> dict:
    """An xwindows description in the Windows shape (hwnd; rect right/bottom)."""
    out = dict(item, hwnd=item["id"])
    box = item.get("rect")
    if box is not None:
        out["rect"] = {"left": box["left"], "top": box["top"],
                       "right": box["left"] + box["width"], "bottom": box["top"] + box["height"]}
    return out


def list_windows(link: XLink | None = None) -> list[dict]:
    items = link.run(xwindows._list) if link else xsession.run(xwindows._list)
    return [shaped(i) for i in items]


def find_window(params: dict) -> dict:
    """For a trigger's window area: the window (front-most title match)."""
    wl = _wayland()
    if wl is not None:
        return shaped(xwindows.pick(wl.windows(), {"title": str(params.get("title") or
                                                             params.get("window") or "")}))
    return shaped(xsession.run(lambda d: xwindows.pick(
        xwindows._list(d), {"title": str(params.get("title") or params.get("window") or "")})))


def check_in_front(title: str) -> None:
    """XError unless the window named by title/id is the one in front."""
    wl = _wayland()

    def go(d):
        items = wl.windows() if wl is not None else xwindows._list(d)
        wanted = xwindows.pick(items, {"title": str(title)})
        if not wanted["foreground"]:
            front = next((i for i in items if i["foreground"]), None)
            shown = f" (in front: {front['title']!r})" if front else ""
            raise XError(f"window {wanted['title']!r} is not in front{shown}")
    if wl is not None:
        go(None)
        return
    xsession.run(go)


class WindowFinder:
    """Window condition: matching windows, through the trigger's own connection."""

    def __init__(self) -> None:
        self.link = XLink()

    def __call__(self, title: str) -> list[dict]:
        from musegadget import winalias
        return [w for w in winalias.match_windows(list_windows(self.link), title)]

    def close(self) -> None:
        self.link.close()


def _wait_readable(d, seconds: float) -> None:
    if seconds > 0 and not d.pending_events():
        try:
            select.select([d.fileno()], [], [], seconds)
        except (OSError, ValueError):
            pass


class WindowEvents:
    """foreground / shown: windows that came to the front or appeared.

    Root PropertyNotify on _NET_ACTIVE_WINDOW / _NET_CLIENT_LIST wakes a
    check at once; each wake reads the state then, so changes between two
    checks are kept. Also polled on every check (no window manager, no
    events). Same interface as a subscribed events.WindowHub queue."""

    def __init__(self, link: XLink | None = None) -> None:
        self.link = link or XLink()
        self.link.setup = self._setup
        self.link.run(lambda d: None)       # fail now, not on every check

    def _setup(self, d) -> None:
        from Xlib import X
        d.screen().root.change_attributes(event_mask=X.PropertyChangeMask)
        d.flush()
        self.active, self.clients = xwindows._active(d), self._client_ids(d)

    @staticmethod
    def _client_ids(d) -> set:
        return {int(w.id) for w in xwindows._client_windows(d)}

    def _look(self, d, found: list, when: float) -> None:
        active = xwindows._active(d)
        if active and active != self.active:
            found.append(("foreground", active, when))
        self.active = active
        clients = self._client_ids(d)
        found.extend(("shown", wid, when) for wid in sorted(clients - self.clients))
        self.clients = clients

    def drain(self, wait: float = 0.0) -> list:
        import time

        def go(d):
            _wait_readable(d, wait)
            found = []
            while d.pending_events():
                d.next_event()          # each change: look now, so none is skipped
                self._look(d, found, time.monotonic())
            self._look(d, found, time.monotonic())
            return found
        return self.link.run(go)

    def describe(self, wid: int) -> dict | None:
        def go(d):
            from Xlib.error import XError as BadRequest
            try:
                window = d.create_resource_object("window", wid)
                return shaped(xwindows.describe(d, window, xwindows._active(d)))
            except BadRequest:
                return None     # closed already (BadWindow...): the link is fine
        try:
            return self.link.run(go)
        except XError:
            return None         # closed already

    # The WindowHub interface WindowEvent uses.
    def subscribe(self):
        return self

    def unsubscribe(self, _queue) -> None:
        self.link.close()


# ---------------------------------------------------------------------------
# Clipboard
# ---------------------------------------------------------------------------

def clip_content(targets: list[str], read) -> dict:
    """What is on the clipboard, as on Windows: text (cut), files, image.
    ``read(target)`` returns the bytes the owner gives for that target."""
    out: dict = {}
    if "text/uri-list" in targets:
        from urllib.parse import unquote, urlparse
        raw = read("text/uri-list") or b""
        files = [unquote(urlparse(line).path) for line in raw.decode("utf-8", "replace").splitlines()
                 if line.startswith("file://")]
        if files:
            out["files"] = files[:MAX_FILES]
    for target in ("UTF8_STRING", "text/plain;charset=utf-8", "STRING"):
        if target in targets:
            raw = read(target)
            if raw is not None:
                text = raw.decode("utf-8" if target != "STRING" else "latin-1", "replace")
                out["text"] = text[:MAX_CLIP_TEXT]
                if len(text) > MAX_CLIP_TEXT:
                    out["text_length"] = len(text)
            break
    if any(t.startswith("image/") for t in targets):
        out["image"] = True
    return out


class ClipboardWatch:
    """The CLIPBOARD selection's owner changes (XFixes): read what is on it."""

    def __init__(self, link: XLink | None = None) -> None:
        self.link = link or XLink()
        self.link.setup = self._setup
        self.again = False
        self.link.run(lambda d: None)       # fail now, not on every check

    def _setup(self, d) -> None:
        from Xlib import X
        from Xlib.ext import xfixes
        if not d.has_extension("XFIXES"):
            raise XError("clipboard events need the XFIXES extension, which this X server lacks")
        d.xfixes_query_version()
        window = d.screen().root.create_window(-10, -10, 1, 1, 0, X.CopyFromParent)
        self.clipboard = d.intern_atom("CLIPBOARD")
        self.prop = d.intern_atom("MUSEGADGET_CLIP")
        d.xfixes_select_selection_input(window, self.clipboard,
                                        xfixes.XFixesSetSelectionOwnerNotifyMask)
        d.flush()
        self.window = window

    def _convert(self, d, target: str) -> bytes | None:
        """The owner's answer for target, or None (refused, too big, too slow)."""
        import time
        from Xlib import X
        self.window.convert_selection(self.clipboard, d.intern_atom(target), self.prop, X.CurrentTime)
        d.flush()
        deadline = time.monotonic() + CLIP_WAIT_S
        while True:
            while d.pending_events():
                event = d.next_event()
                if event.type == X.SelectionNotify:
                    if event.property == X.NONE:
                        return None
                    prop = self.window.get_full_property(self.prop, X.AnyPropertyType)
                    self.window.delete_property(self.prop)
                    if prop is None or d.get_atom_name(prop.property_type) == "INCR":
                        return None     # sent in pieces: only for very large content
                    value = prop.value
                    return value if isinstance(value, bytes) else bytes(value)
                if hasattr(event, "owner"):
                    self.again = True       # changed again while we read: next check
            left = deadline - time.monotonic()
            if left <= 0:
                return None
            _wait_readable(d, left)

    def _targets(self, d) -> list[str]:
        raw = self._convert(d, "TARGETS")
        if not raw:
            return ["UTF8_STRING"]
        import array
        atoms = array.array("I", raw[:len(raw) - len(raw) % 4])
        names = []
        for atom in atoms:
            try:
                names.append(d.get_atom_name(atom))
            except Exception:
                continue
        return names

    def drain(self) -> dict | None:
        def go(d):
            changed, self.again = self.again, False
            while d.pending_events():
                if hasattr(d.next_event(), "owner"):
                    changed = True
            if not changed:
                return None
            return clip_content(self._targets(d), lambda target: self._convert(d, target))
        return self.link.run(go)

    def close(self) -> None:
        self.link.close()
