"""The Linux X11 indicator: the same overlay as on Windows, drawn with python-xlib.

indicator.py's backend on an X11 desktop (Wayland keeps ``NullBackend``: a plain
client cannot put a window above everything there). Same look and logic as
platforms/windows/indicator_win (both draw with musegadget/indicator_draw):

- a rainbow glow flowing around the edges of the monitor (four thin edge windows)
  and a one-line pill at the bottom centre, "Muse 正在操作 · <what>";
- override-redirect windows (never managed, never focused, not in window lists),
  raised above everything on each show and every second while shown;
- clicks and keys go through: the input shape of every window is empty (XShape);
- with a compositor (a 32-bit ARGB visual) the glow and the plate are translucent;
  without one the windows are cut to their solid parts with the bounding shape;
- X has no way to keep a window out of screenshots, so ``capture_guard`` unmaps the
  overlay around each screen.capture and maps it again after (health:
  capture=hidden_while_capturing).

Everything runs on one thread with its own X connection (xsession.open_private),
so it never waits behind a command and a command never waits behind it. A failure
is logged and the indicator reports degraded; the daemon is never affected.
"""

from __future__ import annotations

import contextlib
import logging
import os
import queue
import shutil
import subprocess
import threading
import time

from musegadget import indicator_draw as look

log = logging.getLogger(__name__)

ANIM_S = 0.1                    # 10 frames a second (put_image over the X socket)
RAISE_S = 1.0                   # say "on top" again this often while shown
CAPTURE_SETTLE_S = 0.05         # after unmapping, before the screenshot
ACK_TIMEOUT_S = 0.5
CHUNK_BYTES = 200_000           # one PutImage request stays under the core request limit
WM_NAME = "MuseGadgetIndicator"

FONT_PATHS = (
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/noto-cjk/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/google-noto-cjk/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/wqy-microhei/wqy-microhei.ttc",
    "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
)


# --- pure helpers (tested anywhere) ------------------------------------------------------

def find_font(paths=FONT_PATHS) -> str | None:
    """The bundled Noto Sans SC Bold, else a known path with Chinese glyphs, else
    fontconfig's pick for zh."""
    bundled = look.bundled_font()
    if bundled:
        return bundled
    for path in paths:
        if os.path.exists(path):
            return path
    if shutil.which("fc-match"):
        with contextlib.suppress(Exception):
            out = subprocess.run(["fc-match", "-f", "%{file}", ":lang=zh"], capture_output=True,
                                 text=True, timeout=3).stdout.strip()
            if out and os.path.exists(out):
                return out
    return None


def row_spans(alpha, threshold: int = 128) -> list[tuple[int, int, int, int]]:
    """Rectangles (x, y, w, 1) covering the pixels with alpha >= threshold, one per row
    (first to last such pixel): the bounding shape when there is no compositor."""
    import numpy as np
    a = np.asarray(alpha)
    rects = []
    for y in range(a.shape[0]):
        xs = np.flatnonzero(a[y] >= threshold)
        if xs.size:
            rects.append((int(xs[0]), y, int(xs[-1] - xs[0] + 1), 1))
    return rects


def unpremultiply(bgra):
    """Premultiplied BGRA -> straight BGR0 for a 24-bit window (alpha dropped)."""
    import numpy as np
    px = np.asarray(bgra, dtype=np.float32)
    a = px[..., 3:4]
    rgb = np.where(a > 0, px[..., :3] * 255.0 / np.maximum(a, 1.0), 0.0)
    out = np.zeros(px.shape, dtype=np.uint8)
    out[..., :3] = np.clip(np.rint(rgb), 0, 255)
    return out


def pill_pixels(title: str, text: str, scale: float, font_path: str | None):
    """Premultiplied BGRA (h, w, 4) of the pill, drawn with PIL (no X needed)."""
    import numpy as np
    from PIL import Image, ImageDraw, ImageFont
    line = look.label(title, text)
    px = max(8, round(look.TEXT_PX * max(scale, 0.5) * 1.1))
    try:
        font = ImageFont.truetype(font_path, px) if font_path else ImageFont.load_default(px)
    except Exception:
        font = ImageFont.load_default()
    left, top, right, bottom = font.getbbox(line)
    ascent, descent = font.getmetrics()
    box = look.layout((int(font.getlength(line)) + 2, ascent + descent), scale)
    width, height = box["width"], box["height"]
    cov = Image.new("L", (width, height), 0)
    draw = ImageDraw.Draw(cov)
    avail = width - box["text_x"] - box["pad"]
    while line and font.getlength(line) > avail:
        line = line[:-2] + "…" if len(line) > 2 else ""
    draw.text((box["text_x"] - left, box["text_y"]), line, fill=255, font=font)
    coverage = np.asarray(cov, dtype=np.float32) / 255.0
    return look.compose(coverage, box["radius"], box["dot"])


def place_rect(size, area) -> tuple[int, int]:
    """Bottom centre of ``area`` (left, top, right, bottom), as on Windows."""
    return look.place(size, area, 1.0)


# --- daemon side ---------------------------------------------------------------------------

class X11Indicator:
    """indicator.py's backend on an X11 desktop: a thread with its own connection."""

    def __init__(self) -> None:
        self._q: queue.Queue = queue.Queue()
        self._thread = None
        self._lock = threading.Lock()
        self._visible = False
        self._failed = ""
        self._argb = None
        self._closed = False
        self._guards = 0                # capture guards open now (they nest)
        self._hidden = threading.Event()

    # backend interface
    def show(self, text: str, title: str | None = None) -> None:
        from musegadget import indicator
        self._visible = True
        self._post(("show", title or indicator.TITLE, text))

    def hide(self) -> None:
        self._visible = False
        self._post(("hide",))

    def set_enabled(self, on: bool) -> None:
        if not on:
            self.close()

    def close(self) -> None:
        self._visible = False
        self._closed = True
        if self._thread is not None:
            self._q.put(("quit",))

    def state(self) -> str:
        from musegadget import indicator
        if self._failed:
            return indicator.DEGRADED
        return indicator.ON

    def details(self) -> dict:
        out: dict = {"capture": "hidden_while_capturing", "backend": "x11"}
        if self._argb is not None:
            out["translucent"] = bool(self._argb)
        if self._failed:
            out["note"] = self._failed
        return out

    @contextlib.contextmanager
    def capture_guard(self):
        """X cannot keep a window out of a screenshot: unmap around the shot.

        Guards nest and overlap (two commands capturing at once): the first one in
        unmaps, the last one out maps again, so no shot ever sees the overlay."""
        with self._lock:
            alive = self._thread is not None and self._thread.is_alive()
            if not self._guards and (not self._visible or not alive):
                skip = True
            else:
                skip = False
                self._guards += 1
                if self._guards == 1:
                    self._hidden = threading.Event()
                    self._q.put(("unmap", self._hidden))
                hidden = self._hidden
        if skip:
            yield
            return
        try:
            hidden.wait(ACK_TIMEOUT_S)
            time.sleep(CAPTURE_SETTLE_S)
            yield
        finally:
            with self._lock:
                self._guards -= 1
                if not self._guards:
                    self._q.put(("restore",))

    # thread
    def _post(self, message) -> None:
        if self._failed:
            raise RuntimeError(self._failed)
        with self._lock:
            if self._thread is None or not self._thread.is_alive():
                self._closed = False
                self._thread = threading.Thread(target=self._main, name="x11-indicator",
                                                daemon=True)
                self._thread.start()
        self._q.put(message)

    def _main(self) -> None:
        try:
            _Overlay(self).loop()
        except Exception as exc:  # noqa: BLE001 - logged, never reaches a command
            self._failed = f"{type(exc).__name__}: {exc}"[:200]
            log.warning("indicator (x11): %s", self._failed)


class _Overlay:
    """The windows themselves; lives on the indicator thread only."""

    def __init__(self, owner: X11Indicator) -> None:
        from Xlib import X
        from Xlib.ext import shape
        from musegadget.platforms.linux import xsession
        self.owner = owner
        self.X, self.shape = X, shape
        self.d = xsession.open_private()
        if not self.d.has_extension("SHAPE"):
            raise RuntimeError("the X server has no SHAPE extension (clicks could not pass through)")
        self.screen = self.d.screen()
        self.root = self.screen.root
        self.colormap = X.CopyFromParent
        self.depth, self.visual, self.colormap = self._visual()
        owner._argb = self.depth == 32
        self.font = find_font()
        self.title = self.text = ""
        self.shown = False
        self.pill = None            # window
        self.edges: list = []
        self.strips: list = []
        self.key = None
        self.anim_start = time.monotonic()
        self.last_raise = 0.0

    def _compositing(self) -> bool:
        """A compositing manager is running (it owns _NET_WM_CM_S<screen>)."""
        with contextlib.suppress(Exception):
            atom = self.d.intern_atom(f"_NET_WM_CM_S{self.d.get_default_screen()}")
            owner = self.d.get_selection_owner(atom)
            return bool(owner) and int(getattr(owner, "id", owner)) != 0
        return False

    def _visual(self):
        """A 32-bit ARGB visual when a compositor blends it; else the default one
        (an ARGB window without a compositor shows its glow as black)."""
        X = self.X
        if not self._compositing():
            return self.screen.root_depth, X.CopyFromParent, X.CopyFromParent
        for d in self.screen.allowed_depths:
            if d.depth != 32:
                continue
            for v in d.visuals:
                if v.visual_class == X.TrueColor:
                    cmap = self.root.create_colormap(v.visual_id, X.AllocNone)
                    return 32, v.visual_id, cmap
        return self.screen.root_depth, X.CopyFromParent, X.CopyFromParent

    # geometry
    def _monitor(self):
        """(left, top, right, bottom) of the primary monitor, and its work area."""
        s = self.screen
        mon = (0, 0, s.width_in_pixels, s.height_in_pixels)
        with contextlib.suppress(Exception):
            ms = self.root.xrandr_get_monitors(is_active=True).monitors
            pick = next((m for m in ms if m.primary), ms[0] if ms else None)
            if pick is not None:
                mon = (pick.x, pick.y, pick.x + pick.width_in_pixels, pick.y + pick.height_in_pixels)
        work = mon
        with contextlib.suppress(Exception):
            prop = self.root.get_full_property(self.d.intern_atom("_NET_WORKAREA"), self.X.AnyPropertyType)
            if prop is not None and len(prop.value) >= 4:
                x, y, w, h = (int(v) for v in prop.value[:4])
                work = (max(mon[0], x), max(mon[1], y), min(mon[2], x + w), min(mon[3], y + h))
        scale = 1.0
        with contextlib.suppress(Exception):
            mm = s.width_in_mms
            if mm:
                dpi = s.width_in_pixels * 25.4 / mm
                scale = min(3.0, max(1.0, round(dpi / 96.0 * 4) / 4))
        return mon, work, scale

    # windows
    def _window(self, x, y, w, h):
        X = self.X
        win = self.root.create_window(
            x, y, max(1, w), max(1, h), 0, self.depth, X.InputOutput, self.visual,
            override_redirect=True, background_pixel=0, border_pixel=0,
            colormap=self.colormap, event_mask=0)
        win.set_wm_name(WM_NAME)
        win.set_wm_class(WM_NAME, WM_NAME)
        with contextlib.suppress(Exception):
            win.change_property(self.d.intern_atom("_NET_WM_WINDOW_TYPE"), self.d.intern_atom("ATOM"),
                                32, [self.d.intern_atom("_NET_WM_WINDOW_TYPE_NOTIFICATION")])
        # clicks and keys go through
        win.shape_rectangles(self.shape.SO.Set, self.shape.SK.Input, self.X.Unsorted, 0, 0, [])
        return win

    def _put(self, win, gc, bgra) -> None:
        import numpy as np
        h, w = bgra.shape[:2]
        data = bgra if self.depth == 32 else unpremultiply(bgra)
        rows = max(1, CHUNK_BYTES // max(1, w * 4))
        for y in range(0, h, rows):
            part = np.ascontiguousarray(data[y:y + rows])
            win.put_image(gc, 0, y, w, part.shape[0], self.X.ZPixmap, self.depth, 0, part.tobytes())

    def _cut(self, win, alpha) -> None:
        """No compositor: show only the solid part (alpha >= 50%)."""
        if self.depth == 32:
            return
        win.shape_rectangles(self.shape.SO.Set, self.shape.SK.Bounding, self.X.Unsorted, 0, 0,
                             row_spans(alpha))

    def _build(self) -> None:
        mon, work, scale = self._monitor()
        key = (mon, work, scale, self.title, self.text)
        if key == self.key and self.pill is not None:
            return
        self._destroy()
        self.key = key
        pixels = pill_pixels(self.title, self.text, scale, self.font)
        h, w = pixels.shape[:2]
        x, y = place_rect((w, h), work)
        self.pill = self._window(x, y, w, h)
        self.pill_gc = self.pill.create_gc()
        self.pill_pixels = pixels
        self._cut(self.pill, pixels[..., 3])
        mw, mh = mon[2] - mon[0], mon[3] - mon[1]
        for strip in look.edge_strips(mw, mh, scale):
            win = self._window(mon[0] + strip["x"], mon[1] + strip["y"], strip["w"], strip["h"])
            self._cut(win, (strip["alpha"] * 255).astype("uint8"))
            self.edges.append((win, win.create_gc(), strip))

    def _destroy(self) -> None:
        for win in ([self.pill] if self.pill is not None else []) + [e[0] for e in self.edges]:
            with contextlib.suppress(Exception):
                win.destroy()
        self.pill, self.edges, self.key = None, [], None
        self.d.flush()

    def _map(self) -> None:
        for win, _gc, _s in self.edges:
            win.map()
        if self.pill is not None:
            self.pill.map()
        self._raise()
        self._paint(True)

    def _unmap(self) -> None:
        for win in ([self.pill] if self.pill is not None else []) + [e[0] for e in self.edges]:
            win.unmap()
        self.d.sync()

    def _raise(self) -> None:
        for win, _gc, _s in self.edges:
            win.configure(stack_mode=self.X.Above)
        if self.pill is not None:
            self.pill.configure(stack_mode=self.X.Above)   # the pill above the frame
        self.last_raise = time.monotonic()

    def _paint(self, pill: bool) -> None:
        phase = ((time.monotonic() - self.anim_start) / look.RAINBOW_PERIOD_S) % 1.0
        for win, gc, strip in self.edges:
            self._put(win, gc, look.rainbow_strip(strip, -phase))
        if pill and self.pill is not None:
            self._put(self.pill, self.pill_gc, self.pill_pixels)
        self.d.flush()

    def loop(self) -> None:
        q = self.owner._q
        hidden_for_capture = False
        try:
            while True:
                try:
                    msg = q.get(timeout=ANIM_S if self.shown and not hidden_for_capture else None)
                except queue.Empty:
                    msg = None
                if msg is not None:
                    cmd = msg[0]
                    if cmd == "quit":
                        return
                    if cmd == "show":
                        self.title, self.text = msg[1], msg[2]
                        self._build()
                        self.shown = True
                        if not hidden_for_capture:      # mid-shot: new text, mapped after
                            self._map()
                    elif cmd == "hide":
                        self.shown = False
                        self._unmap()
                    elif cmd == "unmap":
                        if self.shown:
                            self._unmap()
                        hidden_for_capture = True
                        msg[1].set()
                    elif cmd == "restore":
                        hidden_for_capture = False
                        if self.shown:
                            self._map()
                    continue
                if self.shown and not hidden_for_capture:
                    again = time.monotonic() - self.last_raise >= RAISE_S
                    if again:
                        self._raise()
                    self._paint(again)          # the pill again with each raise (lost on expose)
                    while self.d.pending_events():
                        self.d.next_event()
        finally:
            with contextlib.suppress(Exception):
                self._destroy()
                self.d.close()
