"""The Mac indicator, as on Windows: a rainbow glow flowing around the edges of the
screen and "Muse 正在操作 · <what>" in a pill at the bottom centre while Muse acts,
drawn by its own child process. The glow is indicator_draw's (the same picture as
Windows), four click-through windows repainted at 20 fps.

Daemon side, ``MacIndicator`` (indicator.py's backend): starts
``<python or the app> -m musegadget.platforms.macos.mindicator --parent <pid>``
on the first show and writes one JSON object per line to its stdin::

    {"cmd": "show", "title": "...", "text": "..."}   appear / change the text
                                                       ("quiet": true while hidden for a capture:
                                                       text only, shown by the next restore)
    {"cmd": "hide"}                                    disappear
    {"cmd": "hide_now", "seq": n}                      hide, answer {"event": "ack", "seq": n}
    {"cmd": "restore"}                                 show again after a screenshot
    {"cmd": "quit"}

Child side, ``main()``: an accessory NSApplication (no Dock icon) with one
borderless window at the status-bar level: click-through, on every Space, never
focused, and kept out of screenshots (NSWindowSharingNone; the daemon also hides
nothing to hide around a capture: mss reads through CGWindowListCreateImage).
Its window layer is above 0, so ui.windows never lists it.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import subprocess
import sys
import threading
import time

log = logging.getLogger(__name__)

MAX_RESTARTS = 3
RESTART_WINDOW_S = 600.0
ACK_WAIT_S = 0.5
PILL_HEIGHT = 34
BOTTOM_GAP = 90
ANIM_S = 0.05               # the rainbow frame repaints at 20 fps while shown


def sharing_none_reliable(major: int | None = None) -> bool:
    """Whether NSWindowSharingNone keeps the windows out of every capture.

    From macOS 15 the window server no longer promises it (ScreenCaptureKit and the
    legacy CGWindowList capture may both show such windows). MUSEGADGET_MAC_INDICATOR_HIDE
    = always / never overrides the guess."""
    forced = (os.environ.get("MUSEGADGET_MAC_INDICATOR_HIDE") or "").strip().lower()
    if forced == "always":
        return False
    if forced == "never":
        return True
    if major is None:
        from musegadget.platforms.macos import macsession
        major = macsession.mac_major()
    return 0 < major < 15


def child_argv(parent: int, static: bool | None = None) -> list[str]:
    """How to start the child: the app runs ``-m`` itself (launcher), python too.

    ``--static``: draw the glow once instead of animating it, so that where the overlay
    might be captured, a screen with nothing else moving still reads as settled
    (observe, ui.wait) and every capture of it is the same picture."""
    argv = [sys.executable, "-m", "musegadget.platforms.macos.mindicator", "--parent", str(parent)]
    if static if static is not None else not sharing_none_reliable():
        argv.append("--static")
    return argv


class MacIndicator:
    supported = True

    def __init__(self, spawn=None) -> None:
        self.spawn = spawn or (lambda argv: subprocess.Popen(
            argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, bufsize=1))
        self.proc = None
        self.lock = threading.Lock()
        self.starts: list[float] = []
        self.failed = ""
        self.visible = False
        self.seq = 0
        self.acks: dict[int, threading.Event] = {}
        self.guard_lock = threading.Lock()
        self.guards = 0                 # captures hiding the overlay now (they nest/overlap)
        self.hidden_ack: threading.Event | None = None

    # -- the child -----------------------------------------------------------------
    def _ensure(self):
        if self.proc is not None and self.proc.poll() is None:
            return self.proc
        now = time.monotonic()
        self.starts = [t for t in self.starts if now - t < RESTART_WINDOW_S]
        if len(self.starts) >= MAX_RESTARTS:
            self.failed = "the indicator process keeps ending; it stays off"
            raise RuntimeError(self.failed)
        self.starts.append(now)
        self.proc = self.spawn(child_argv(os.getpid()))
        threading.Thread(target=self._read, args=(self.proc,), daemon=True).start()
        return self.proc

    def _read(self, proc) -> None:
        for line in proc.stdout or ():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if event.get("event") == "ack":
                ev = self.acks.pop(int(event.get("seq") or 0), None)
                if ev:
                    ev.set()

    def _send(self, message: dict) -> None:
        with self.lock:
            proc = self._ensure()
            try:
                proc.stdin.write(json.dumps(message, ensure_ascii=False) + "\n")
                proc.stdin.flush()
            except (OSError, ValueError) as exc:
                self.proc = None
                raise RuntimeError(f"indicator process: {exc}") from None

    # -- indicator.py's backend ----------------------------------------------------
    def show(self, text: str, title: str = "Muse 正在操作") -> None:
        with self.guard_lock:
            # During a capture only the text changes; the last capture out shows it.
            quiet = self.guards > 0
            self._send({"cmd": "show", "title": title, "text": text, **({"quiet": True} if quiet else {})})
        self.visible = True

    def hide(self) -> None:
        if self.proc is not None:
            self._send({"cmd": "hide"})
        self.visible = False

    def set_enabled(self, on: bool) -> None:
        if not on:
            self.close()

    def state(self) -> str:
        return "degraded" if self.failed else "on"

    def details(self) -> dict:
        return {"backend": "macos-nswindow"}

    def capture_guard(self):
        """Up to macOS 14 the overlay is NSWindowSharingNone, so mss never sees it: no
        hiding (triggers read the screen many times a second). From macOS 15 that is not
        guaranteed: screen.capture, OCR and image search hide it for the moment of the
        capture (the glow is drawn still there, so frequent readers see a settled screen)."""
        if sharing_none_reliable():
            return contextlib.nullcontext()
        return self.hidden()

    @contextlib.contextmanager
    def hidden(self):
        """Hidden for a moment, then shown again (for capture paths that ignore sharingType).

        Captures nest and overlap (a trigger polling while screen.capture runs): the first
        one in hides, the last one out shows again, so no capture sees the overlay."""
        with self.guard_lock:
            if not self.guards and (not self.visible or self.proc is None):
                skip = True
            else:
                skip = False
                self.guards += 1
                if self.guards == 1:
                    self.seq += 1
                    seq, ev = self.seq, threading.Event()
                    self.acks[seq] = ev
                    self.hidden_ack = ev
                    try:
                        self._send({"cmd": "hide_now", "seq": seq})
                    except RuntimeError:
                        ev.set()
                ev = self.hidden_ack
        if skip:
            yield
            return
        try:
            if ev is not None:
                ev.wait(ACK_WAIT_S)
            yield
        finally:
            with self.guard_lock:
                self.guards -= 1
                if not self.guards:
                    self.hidden_ack = None
                    with contextlib.suppress(RuntimeError):
                        if self.visible:
                            self._send({"cmd": "restore"})

    def close(self) -> None:
        proc, self.proc = self.proc, None
        if proc is not None and proc.poll() is None:
            with contextlib.suppress(Exception):
                proc.stdin.write('{"cmd": "quit"}\n')
                proc.stdin.flush()
                proc.wait(2)
            with contextlib.suppress(Exception):
                proc.kill()
        self.visible = False


def edge_frames(screen_frame) -> list[tuple[dict, tuple[float, float, float, float]]]:
    """indicator_draw's four edge strips (the same rainbow glow as on Windows) of a screen
    in points, each with its window frame in AppKit coordinates (origin bottom left)."""
    from musegadget import indicator_draw
    (sx, sy), (sw, sh) = screen_frame
    out = []
    for strip in indicator_draw.edge_strips(int(sw), int(sh), 1.0):
        out.append((strip, (sx + strip["x"], sy + sh - strip["y"] - strip["h"], strip["w"], strip["h"])))
    return out


def strip_image(strip: dict, phase: float, quartz):
    """One strip's premultiplied BGRA pixels as a CGImage."""
    from musegadget import indicator_draw
    pixels = indicator_draw.rainbow_strip(strip, phase)
    h, w = pixels.shape[:2]
    data = pixels.tobytes()
    # CGDataProviderCreateWithData would keep a pointer into ``data``, a Python bytes freed
    # when this function returns while the image is still drawn: garbage or a crash.
    # CFData copies the bytes and the provider owns the copy.
    provider = quartz.CGDataProviderCreateWithCFData(quartz.CFDataCreate(None, data, len(data)))
    info = quartz.kCGImageAlphaPremultipliedFirst | quartz.kCGBitmapByteOrder32Little
    return quartz.CGImageCreate(w, h, 8, 32, w * 4, quartz.CGColorSpaceCreateDeviceRGB(), info,
                                provider, None, False, quartz.kCGRenderingIntentDefault)


def pill_frame(screen_frame, text_width: float) -> tuple[float, float, float, float]:
    """(x, y, width, height) in AppKit coordinates (origin bottom left) of the pill."""
    (sx, sy), (sw, _sh) = screen_frame
    width = min(max(text_width + 44, 180), sw - 40)
    return sx + (sw - width) / 2, sy + BOTTOM_GAP, width, PILL_HEIGHT


# --- the child process ---------------------------------------------------------------

def main(argv: list[str]) -> int:
    parent = int(argv[argv.index("--parent") + 1]) if "--parent" in argv else 0
    animate = "--static" not in argv
    import AppKit
    import Quartz
    from PyObjCTools import AppHelper

    app = AppKit.NSApplication.sharedApplication()
    app.setActivationPolicy_(AppKit.NSApplicationActivationPolicyAccessory)
    style = AppKit.NSWindowStyleMaskBorderless
    window = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
        ((0, 0), (300, PILL_HEIGHT)), style, AppKit.NSBackingStoreBuffered, False)
    window.setTitle_("MuseGadgetIndicator")
    window.setOpaque_(False)
    window.setBackgroundColor_(AppKit.NSColor.clearColor())
    window.setLevel_(AppKit.NSStatusWindowLevel)
    window.setIgnoresMouseEvents_(True)
    window.setHasShadow_(True)
    window.setSharingType_(AppKit.NSWindowSharingNone)
    window.setCollectionBehavior_(AppKit.NSWindowCollectionBehaviorCanJoinAllSpaces
                                  | AppKit.NSWindowCollectionBehaviorStationary
                                  | AppKit.NSWindowCollectionBehaviorIgnoresCycle
                                  | AppKit.NSWindowCollectionBehaviorFullScreenAuxiliary)
    plate = AppKit.NSView.alloc().initWithFrame_(((0, 0), (300, PILL_HEIGHT)))
    plate.setWantsLayer_(True)
    plate.layer().setBackgroundColor_(AppKit.NSColor.colorWithCalibratedWhite_alpha_(0.08, 0.86).CGColor())
    plate.layer().setCornerRadius_(PILL_HEIGHT / 2)
    label = AppKit.NSTextField.labelWithString_("")
    label.setTextColor_(AppKit.NSColor.whiteColor())
    label.setFont_(AppKit.NSFont.systemFontOfSize_weight_(14, AppKit.NSFontWeightMedium))
    plate.addSubview_(label)
    window.setContentView_(plate)
    state = {"text": "", "shown": False, "edges": [], "began": time.monotonic()}

    def edge_window(frame):
        (x, y, w, h) = frame
        win = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            ((x, y), (w, h)), style, AppKit.NSBackingStoreBuffered, False)
        win.setOpaque_(False)
        win.setBackgroundColor_(AppKit.NSColor.clearColor())
        win.setLevel_(AppKit.NSStatusWindowLevel)
        win.setIgnoresMouseEvents_(True)
        win.setHasShadow_(False)
        win.setSharingType_(AppKit.NSWindowSharingNone)
        win.setCollectionBehavior_(window.collectionBehavior())
        view = AppKit.NSView.alloc().initWithFrame_(((0, 0), (w, h)))
        view.setWantsLayer_(True)
        win.setContentView_(view)
        return win, view.layer()

    def build_edges() -> None:
        for win, _layer, _strip in state["edges"]:
            win.orderOut_(None)
        screen = AppKit.NSScreen.mainScreen() or AppKit.NSScreen.screens()[0]
        f = screen.frame()
        state["edges"] = []
        for strip, frame in edge_frames(((f.origin.x, f.origin.y), (f.size.width, f.size.height))):
            win, layer = edge_window(frame)
            state["edges"].append((win, layer, strip))
        state["screen"] = (f.origin.x, f.origin.y, f.size.width, f.size.height)

    def paint() -> None:
        from musegadget import indicator_draw
        phase = -((time.monotonic() - state["began"]) / indicator_draw.RAINBOW_PERIOD_S) % 1.0
        Quartz.CATransaction.begin()
        Quartz.CATransaction.setDisableActions_(True)
        for _win, layer, strip in state["edges"]:
            layer.setContents_(strip_image(strip, phase, Quartz))
        Quartz.CATransaction.commit()

    def tick() -> None:
        if not state["shown"]:
            return
        try:
            paint()
        except Exception:
            log.debug("rainbow frame failed", exc_info=True)
            return
        AppHelper.callLater(ANIM_S, tick)

    def show_edges() -> None:
        screen = AppKit.NSScreen.mainScreen() or AppKit.NSScreen.screens()[0]
        f = screen.frame()
        if not state["edges"] or state.get("screen") != (f.origin.x, f.origin.y, f.size.width, f.size.height):
            build_edges()
        paint()
        for win, _layer, _strip in state["edges"]:
            win.orderFrontRegardless()

    def hide_edges() -> None:
        for win, _layer, _strip in state["edges"]:
            win.orderOut_(None)

    def place() -> None:
        screen = AppKit.NSScreen.mainScreen() or AppKit.NSScreen.screens()[0]
        frame = screen.visibleFrame()
        label.sizeToFit()
        tw = label.frame().size.width
        x, y, w, h = pill_frame(((frame.origin.x, frame.origin.y), (frame.size.width, frame.size.height)), tw)
        window.setFrame_display_(((x, y), (w, h)), True)
        plate.setFrame_(((0, 0), (w, h)))
        label.setFrameOrigin_(((w - tw) / 2, (h - label.frame().size.height) / 2))

    def handle(message: dict) -> None:
        cmd = message.get("cmd")
        if cmd == "show":
            state["text"] = f"● {message.get('title') or 'Muse 正在操作'} · {message.get('text') or ''}"
            label.setStringValue_(state["text"])
            place()
            if not message.get("quiet"):        # quiet: a capture is on; "restore" shows it
                show_edges()
                window.orderFrontRegardless()   # the pill above the frame
            if not state["shown"]:
                state["shown"] = True
                if animate:
                    AppHelper.callLater(ANIM_S, tick)
        elif cmd == "hide":
            window.orderOut_(None)
            hide_edges()
            state["shown"] = False
        elif cmd == "hide_now":
            window.orderOut_(None)
            hide_edges()
            print(json.dumps({"event": "ack", "seq": message.get("seq")}), flush=True)
        elif cmd == "restore":
            if state["shown"]:
                show_edges()
                window.orderFrontRegardless()
        elif cmd == "quit":
            AppHelper.stopEventLoop()

    def reader() -> None:
        for line in sys.stdin:
            try:
                message = json.loads(line)
            except ValueError:
                continue
            AppHelper.callAfter(handle, message)
        AppHelper.callAfter(AppHelper.stopEventLoop)        # the daemon went away

    def watch_parent() -> None:
        while parent:
            time.sleep(2)
            try:
                os.kill(parent, 0)
            except OSError:
                AppHelper.callAfter(AppHelper.stopEventLoop)
                return

    threading.Thread(target=reader, daemon=True).start()
    threading.Thread(target=watch_parent, daemon=True).start()
    print(json.dumps({"event": "ready", "capture_excluded": sharing_none_reliable(),
                      "animated": animate}), flush=True)
    AppHelper.runEventLoop(installInterrupt=False)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
