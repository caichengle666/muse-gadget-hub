"""The Mac indicator: "Muse 正在操作 · <what>" in a pill at the bottom centre of
the screen while Muse acts, in its own child process (as on Windows).

Daemon side, ``MacIndicator`` (indicator.py's backend): starts
``<python or the app> -m musegadget.platforms.macos.mindicator --parent <pid>``
on the first show and writes one JSON object per line to its stdin::

    {"cmd": "show", "title": "...", "text": "..."}   appear / change the text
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


def child_argv(parent: int) -> list[str]:
    """How to start the child: the app runs ``-m`` itself (launcher), python too."""
    return [sys.executable, "-m", "musegadget.platforms.macos.mindicator", "--parent", str(parent)]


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
        self._send({"cmd": "show", "title": title, "text": text})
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
        """The pill is NSWindowSharingNone, so mss (CGWindowListCreateImage) never sees
        it: no hiding (triggers read the screen many times a second)."""
        return contextlib.nullcontext()

    @contextlib.contextmanager
    def hidden(self):
        """Hidden for a moment, then shown again (for capture paths that ignore sharingType)."""
        if not self.visible or self.proc is None:
            yield
            return
        self.seq += 1
        seq, ev = self.seq, threading.Event()
        self.acks[seq] = ev
        try:
            self._send({"cmd": "hide_now", "seq": seq})
            ev.wait(ACK_WAIT_S)
        except RuntimeError:
            pass
        try:
            yield
        finally:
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


def pill_frame(screen_frame, text_width: float) -> tuple[float, float, float, float]:
    """(x, y, width, height) in AppKit coordinates (origin bottom left) of the pill."""
    (sx, sy), (sw, _sh) = screen_frame
    width = min(max(text_width + 44, 180), sw - 40)
    return sx + (sw - width) / 2, sy + BOTTOM_GAP, width, PILL_HEIGHT


# --- the child process ---------------------------------------------------------------

def main(argv: list[str]) -> int:
    parent = int(argv[argv.index("--parent") + 1]) if "--parent" in argv else 0
    import AppKit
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
                                  | AppKit.NSWindowCollectionBehaviorIgnoresCycle)
    plate = AppKit.NSView.alloc().initWithFrame_(((0, 0), (300, PILL_HEIGHT)))
    plate.setWantsLayer_(True)
    plate.layer().setBackgroundColor_(AppKit.NSColor.colorWithCalibratedWhite_alpha_(0.08, 0.86).CGColor())
    plate.layer().setCornerRadius_(PILL_HEIGHT / 2)
    label = AppKit.NSTextField.labelWithString_("")
    label.setTextColor_(AppKit.NSColor.whiteColor())
    label.setFont_(AppKit.NSFont.systemFontOfSize_weight_(14, AppKit.NSFontWeightMedium))
    plate.addSubview_(label)
    window.setContentView_(plate)
    state = {"text": "", "shown": False}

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
            window.orderFrontRegardless()
            state["shown"] = True
        elif cmd == "hide":
            window.orderOut_(None)
            state["shown"] = False
        elif cmd == "hide_now":
            window.orderOut_(None)
            print(json.dumps({"event": "ack", "seq": message.get("seq")}), flush=True)
        elif cmd == "restore":
            if state["shown"]:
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
    print(json.dumps({"event": "ready", "capture_excluded": True}), flush=True)
    AppHelper.runEventLoop(installInterrupt=False)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
