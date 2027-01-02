"""Muse Gadget's control window on the Mac: the native copy of the Windows dashboard
(windows/Muse-Gadget-Gui.cpp) with the same pages, texts and files.

    设备总览   daemon status, start / stop / restart / refresh, proxy, PID + uptime,
               last heartbeat, accounts with roles and live connection, recent command
               per account, 权限 (Screen Recording / Accessibility / Bluetooth / Camera and
               Microphone with 「允许 Muse 使用」), 对话 preview
    对话       messages between this Mac's accounts (ai-chat.json): threads, 全部 with
               a per-account filter, unread counts, clear, back
    账号管理   pair the main account / add one (Mac's own Bluetooth), import / paste /
               export a pairing, delete, note, primary account, device name
    iPad/iPhone 配对  the pairing file the iOS app needs on iOS/iPadOS 17–26, made over USB
               (usbmuxd + the mg-ipair helper, musegadget/ipair.py): device list with trust and
               Developer Mode, 信任 prompt / unlock / timeout, Remote pairing (recommended) or
               lockdown file, then 拷贝到剪贴板 / 隔空投送 / 在访达中显示 / 另存为 and the next steps
    设置       appearance (dark / light / system, 8 accent colours), startup (launchd
               user agent), network proxy and relay, logs, state and commands folders,
               options (indicator, smooth mouse, feedback chat), advanced

It runs inside the menu bar app (menubar.py, which owns pairing and the daemon) on the
main thread. State is read on a background thread every 2 s and drawn on the main
thread; slow actions (pairing, daemon start / stop) stream into the output panel at the
bottom. Everything that is not drawing lives in dashboard_state.py (tested on Linux);
AppKit is imported only when the window is first built.
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from pathlib import Path

from macos.app import dashboard_state as ds
from musegadget import ipair as ip

HEADER_H, SIDEBAR_W, STATUS_H, OUTPUT_H = 60, 208, 32, 210
WINDOW_MIN = (940, 680)
PAD = 28
NAV = (("home", "设备总览"), ("chat", "对话"), ("accounts", "账号管理"), ("ios", "iPad/iPhone 配对"),
       ("settings", "设置"))
IPAIR_REFRESH_S = 4.0       # device list on the iPad/iPhone page (each list opens lockdown on the device)
TICK_S = 0.5
REFRESH_S = 2.0
FAST_REFRESH_S = 0.7

_K: dict = {}           # AppKit classes, made once (dashboard needs a real AppKit)


def _classes() -> dict:
    """Define the window's Objective-C classes (once per process) and return the toolkit."""
    if _K:
        return _K
    import objc
    import AppKit
    import Foundation
    from PyObjCTools import AppHelper

    class MGView(AppKit.NSView):
        """A flipped view drawn by a Python function (``paint``) that can be clicked (``click``)."""

        def isFlipped(self):
            return True

        def drawRect_(self, rect):
            paint = getattr(self, "paint", None)
            if paint is not None:
                try:
                    paint(self, self.bounds())
                except Exception as exc:        # a drawing bug must not kill the app
                    sys.stderr.write(f"dashboard paint: {exc!r}\n")

        def acceptsFirstMouse_(self, event):
            return True

        def mouseDown_(self, event):
            if getattr(self, "click", None) is not None and getattr(self, "enabled", True):
                self.pressed = True
                self.setNeedsDisplay_(True)
            else:
                objc.super(MGView, self).mouseDown_(event)

        def mouseUp_(self, event):
            click = getattr(self, "click", None)
            if click is None:
                return
            was = getattr(self, "pressed", False)
            self.pressed = False
            self.setNeedsDisplay_(True)
            point = self.convertPoint_fromView_(event.locationInWindow(), None)
            if was and getattr(self, "enabled", True) and AppKit.NSPointInRect(point, self.bounds()):
                AppHelper.callAfter(click)       # after the event: the page may be rebuilt

        # Keyboard: Tab moves between buttons (with "Keyboard navigation" on in System
        # Settings, as in every Mac app), Space or Return presses the focused one.
        def acceptsFirstResponder(self):
            return getattr(self, "click", None) is not None and getattr(self, "enabled", True)

        def canBecomeKeyView(self):
            return self.acceptsFirstResponder()

        def keyDown_(self, event):
            chars = str(event.charactersIgnoringModifiers() or "")
            if self.acceptsFirstResponder() and chars in (" ", "\r", "\x03"):
                AppHelper.callAfter(self.click)
                return
            objc.super(MGView, self).keyDown_(event)

        def drawFocusRingMask(self):
            AppKit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(self.bounds(), 8, 8).fill()

        def focusRingMaskBounds(self):
            return self.bounds()

        def accessibilityPerformPress(self):
            click = getattr(self, "click", None)
            if click is not None and getattr(self, "enabled", True):
                AppHelper.callAfter(click)
                return True
            return False

    class MGTarget(Foundation.NSObject):
        """Target of a control or timer: calls ``fn``."""

        def fire_(self, sender):
            fn = getattr(self, "fn", None)
            if fn is not None:
                try:
                    fn()
                except Exception as exc:
                    sys.stderr.write(f"dashboard action: {exc!r}\n")

    class MGWindowDelegate(Foundation.NSObject):
        def windowWillClose_(self, notification):
            owner = getattr(self, "owner", None)
            if owner is not None:
                owner.closed()

        def windowDidResize_(self, notification):
            owner = getattr(self, "owner", None)
            if owner is not None:
                owner.resized()

    _K.update(objc=objc, AppKit=AppKit, Foundation=Foundation, AppHelper=AppHelper,
              MGView=MGView, MGTarget=MGTarget, MGWindowDelegate=MGWindowDelegate)
    return _K


# --- drawing helpers (AppKit only inside) ---------------------------------------------------------

def _color(rgb, alpha: float = 1.0):
    ak = _K["AppKit"]
    r, g, b = rgb
    return ak.NSColor.colorWithSRGBRed_green_blue_alpha_(r / 255.0, g / 255.0, b / 255.0, alpha)


def _font(size: float, bold: bool = False):
    ak = _K["AppKit"]
    if bold:
        try:
            return ak.NSFont.systemFontOfSize_weight_(size, ak.NSFontWeightSemibold)
        except Exception:
            return ak.NSFont.boldSystemFontOfSize_(size)
    return ak.NSFont.systemFontOfSize_(size)


def _align(name: str) -> int:
    ak = _K["AppKit"]
    return {"left": getattr(ak, "NSTextAlignmentLeft", 0), "center": getattr(ak, "NSTextAlignmentCenter", 2),
            "right": getattr(ak, "NSTextAlignmentRight", 1)}[name]


def _attributed(text: str, color, size: float, bold: bool = False, align: str = "left", wrap: bool = False):
    ak = _K["AppKit"]
    para = ak.NSMutableParagraphStyle.alloc().init()
    para.setAlignment_(_align(align))
    para.setLineBreakMode_(0 if wrap else 4)        # word wrapping / truncating tail
    attrs = {ak.NSFontAttributeName: _font(size, bold), ak.NSForegroundColorAttributeName: _color(color),
             ak.NSParagraphStyleAttributeName: para}
    return ak.NSAttributedString.alloc().initWithString_attributes_(text, attrs)


def _draw_text(text: str, rect, color, size: float, bold: bool = False, align: str = "left"):
    """One line, vertically centred in rect ((x, y), (w, h)) of a flipped view."""
    ak = _K["AppKit"]
    s = _attributed(text, color, size, bold, align)
    (x, y), (w, h) = rect
    th = s.size().height
    s.drawInRect_(ak.NSMakeRect(x, y + max(0.0, (h - th) / 2.0), w, th + 1))


def _text_width(text: str, size: float, bold: bool = False) -> float:
    return _attributed(text, (0, 0, 0), size, bold).size().width


def _round_rect(rect, radius: float, fill=None, stroke=None, width: float = 1.0, alpha: float = 1.0):
    ak = _K["AppKit"]
    (x, y), (w, h) = rect
    inset = width / 2.0 if stroke is not None else 0.0
    path = ak.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
        ak.NSMakeRect(x + inset, y + inset, w - 2 * inset, h - 2 * inset), radius, radius)
    if fill is not None:
        _color(fill, alpha).setFill()
        path.fill()
    if stroke is not None:
        _color(stroke).setStroke()
        path.setLineWidth_(width)
        path.stroke()
    return path


def _oval(cx: float, cy: float, d: float, fill, alpha: float = 1.0):
    ak = _K["AppKit"]
    _color(fill, alpha).setFill()
    ak.NSBezierPath.bezierPathWithOvalInRect_(ak.NSMakeRect(cx - d / 2, cy - d / 2, d, d)).fill()


def _gradient(path, a, b, angle: float = 0.0):
    ak = _K["AppKit"]
    ak.NSGradient.alloc().initWithStartingColor_endingColor_(_color(a), _color(b)).drawInBezierPath_angle_(path, angle)


# AVMediaTypeVideo / AVMediaTypeAudio (NSString constants "vide" / "soun").
AV_MEDIA_TYPES = {"camera": "vide", "microphone": "soun"}
_AV: dict = {}
_AV_LOCK = threading.Lock()


def _av_capture_device():
    """AVCaptureDevice through the Objective-C runtime. Not pyobjc-framework-AVFoundation: it
    imports pyobjc's CoreMedia, whose wheel does not load on every macOS (libswiftCoreMedia)."""
    with _AV_LOCK:
        if "device" not in _AV:
            import objc
            objc.loadBundle("AVFoundation", {}, bundle_path="/System/Library/Frameworks/AVFoundation.framework")
            # + requestAccessForMediaType:completionHandler: takes a block (BOOL granted)
            objc.registerMetaDataForSelector(
                b"AVCaptureDevice", b"requestAccessForMediaType:completionHandler:",
                {"arguments": {3: {"callable": {"retval": {"type": b"v"},
                                                "arguments": {0: {"type": b"^v"}, 1: {"type": b"Z"}}}}}})
            _AV["device"] = objc.lookUpClass("AVCaptureDevice")
        return _AV["device"]


# --- the window ------------------------------------------------------------------------------------


class Dashboard:
    """The control window. ``host`` is the menu bar app (menubar.App): program, state_dir(),
    pairing, begin_pairing(), cancel_pairing(), launch_daemon(), stop_daemon(),
    restart_daemon(), install_login(), remove_login(), login_installed()."""

    def __init__(self, host) -> None:
        self.host = host
        self.program = Path(host.program)
        self.state = Path(host.state_dir())
        self.settings = ds.UiSettings(self.state)
        self.page = "home"
        self.snap: ds.Snapshot | None = None
        self.pending: list = []
        self.notice = ("", "info", 0.0)
        self.chat_open = ""
        self.chat_filter = ""
        self.seen_at_open: dict = {}
        self.facts: dict = {}
        self.bluetooth: int | None = None
        self.media: dict = {}                     # AVAuthorizationStatus of "camera" / "microphone"
        self.window = None
        self.visible = False
        self.reading = False
        self.last_read = 0.0
        self.last_digest = None
        self.output_open = False
        self.output_title = ""
        self.output_status = ""
        self.output_kind = ""          # "pair" or "task"
        self.output_lines: list = []
        self.out_lock = threading.Lock()
        self.out_queue: list = []
        self.pair_seen_phase = ""
        self.pair_active = False
        self.targets: list = []        # keep control targets alive (AppKit holds them weakly)
        self.page_targets: list = []
        self.bt_probe = None
        self.p = ds.palette(True, ds.DEFAULT_ACCENT)
        self.ipair = ip.PairSession(self.state)
        self.ipair_last = 0.0
        self.ipair_copied = ""         # the file last put on the clipboard (changes the next steps)
        self.ipair_clip = ""           # what was put there (memory only), cleared when the file is deleted
        self.ipair_udid, self.ipair_kind = "", "rp"

    # -- life cycle -----------------------------------------------------------------------------
    def show(self) -> None:
        k = _classes()
        ak = k["AppKit"]
        app = ak.NSApplication.sharedApplication()
        if self.window is None:
            self._build_window()
        app.setActivationPolicy_(ak.NSApplicationActivationPolicyRegular)    # in the Dock while open
        self._install_main_menu()
        self.visible = True
        self.window.makeKeyAndOrderFront_(None)
        app.activateIgnoringOtherApps_(True)
        self.refresh_now()

    def closed(self) -> None:
        """The window was closed: back to a menu bar app only (no Dock icon)."""
        ak = _K["AppKit"]
        self.visible = False
        ak.NSApplication.sharedApplication().setActivationPolicy_(ak.NSApplicationActivationPolicyAccessory)

    def resized(self) -> None:
        self._layout_frame()
        width = self.scroll.contentSize().width
        if width != getattr(self, "built_width", None):
            self.rebuild(keep_scroll=True)

    def _build_window(self) -> None:
        k = _K
        ak = k["AppKit"]
        style = (ak.NSWindowStyleMaskTitled | ak.NSWindowStyleMaskClosable
                 | ak.NSWindowStyleMaskMiniaturizable | ak.NSWindowStyleMaskResizable)
        w = ak.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            ak.NSMakeRect(0, 0, 1080, 760), style, ak.NSBackingStoreBuffered, False)
        w.setTitle_("Muse Gadget")
        w.setReleasedWhenClosed_(False)
        w.setContentMinSize_(ak.NSMakeSize(*WINDOW_MIN))
        w.center()
        w.setFrameAutosaveName_("MuseGadgetDashboard")      # the last size and place, when saved
        w.setAutorecalculatesKeyViewLoop_(True)             # Tab walks the buttons in place order
        self.delegate = k["MGWindowDelegate"].alloc().init()
        self.delegate.owner = self
        w.setDelegate_(self.delegate)
        root = k["MGView"].alloc().initWithFrame_(ak.NSMakeRect(0, 0, 1080, 760))
        root.paint = self._paint_root
        w.setContentView_(root)
        self.root = root
        scroll = ak.NSScrollView.alloc().initWithFrame_(ak.NSMakeRect(0, 0, 100, 100))
        scroll.setHasVerticalScroller_(True)
        scroll.setAutohidesScrollers_(True)
        scroll.setDrawsBackground_(False)
        scroll.setBorderType_(ak.NSNoBorder)
        doc = k["MGView"].alloc().initWithFrame_(ak.NSMakeRect(0, 0, 100, 100))
        scroll.setDocumentView_(doc)
        root.addSubview_(scroll)
        self.scroll, self.doc = scroll, doc
        # Output panel (pairing / daemon actions), hidden until a task runs.
        panel = k["MGView"].alloc().initWithFrame_(ak.NSMakeRect(0, 0, 100, OUTPUT_H))
        panel.paint = self._paint_output
        panel.setHidden_(True)
        root.addSubview_(panel)
        self.out_panel = panel
        out_scroll = ak.NSScrollView.alloc().initWithFrame_(ak.NSMakeRect(0, 0, 100, 100))
        out_scroll.setHasVerticalScroller_(True)
        out_scroll.setBorderType_(ak.NSNoBorder)
        out_scroll.setDrawsBackground_(False)
        tv = ak.NSTextView.alloc().initWithFrame_(ak.NSMakeRect(0, 0, 100, 100))
        tv.setEditable_(False)
        tv.setRichText_(False)
        tv.setDrawsBackground_(False)
        tv.setVerticallyResizable_(True)
        tv.setHorizontallyResizable_(False)
        tv.setAutoresizingMask_(ak.NSViewWidthSizable)
        tv.textContainer().setWidthTracksTextView_(True)
        tv.setMaxSize_(ak.NSMakeSize(1e7, 1e7))
        out_scroll.setDocumentView_(tv)
        panel.addSubview_(out_scroll)
        self.out_scroll, self.out_text = out_scroll, tv
        self.out_buttons: list = []
        self.nav_views: list = []
        self.window = w
        timer_target = k["MGTarget"].alloc().init()
        timer_target.fn = self._tick
        self.targets.append(timer_target)
        timer = ak.NSTimer.timerWithTimeInterval_target_selector_userInfo_repeats_(
            TICK_S, timer_target, "fire:", None, True)
        ak.NSRunLoop.currentRunLoop().addTimer_forMode_(timer, ak.NSRunLoopCommonModes)
        self.timer = timer
        self.apply_theme()
        self._layout_frame()

    def _install_main_menu(self) -> None:
        """App and Edit menus while the window is up (⌘C / ⌘V in the fields need them)."""
        ak = _K["AppKit"]
        app = ak.NSApplication.sharedApplication()
        if getattr(self, "menu_installed", False):
            return
        self.menu_installed = True
        bar = ak.NSMenu.alloc().init()

        def submenu(title, items):
            top = ak.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(title, None, "")
            menu = ak.NSMenu.alloc().initWithTitle_(title)
            for item in items:
                if item is None:
                    menu.addItem_(ak.NSMenuItem.separatorItem())
                    continue
                text, action, key = item
                menu.addItem_(ak.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(text, action, key))
            top.setSubmenu_(menu)
            bar.addItem_(top)
        submenu("Muse Gadget", [("关闭窗口", "performClose:", "w"), None,
                                ("退出 Muse Gadget（守护进程照常运行）", "terminate:", "q")])
        submenu("编辑", [("撤销", "undo:", "z"), ("重做", "redo:", "Z"), None, ("剪切", "cut:", "x"),
                         ("拷贝", "copy:", "c"), ("粘贴", "paste:", "v"), ("全选", "selectAll:", "a")])
        app.setMainMenu_(bar)

    # -- theme --------------------------------------------------------------------------------------
    def system_dark(self) -> bool:
        try:
            value = _K["Foundation"].NSUserDefaults.standardUserDefaults().stringForKey_("AppleInterfaceStyle")
        except Exception:
            return False
        return str(value or "").lower() == "dark"

    def apply_theme(self) -> None:
        ak = _K["AppKit"]
        mode = self.settings.mode
        self.p = ds.palette(ds.is_dark(mode, self.system_dark()), self.settings.accent)
        name = ak.NSAppearanceNameDarkAqua if self.p["dark"] else ak.NSAppearanceNameAqua
        try:
            appearance = None if mode == ds.MODE_SYSTEM else ak.NSAppearance.appearanceNamed_(name)
            ak.NSApplication.sharedApplication().setAppearance_(appearance)
            self.window.setAppearance_(ak.NSAppearance.appearanceNamed_(name))
        except Exception:
            pass
        self.window.setBackgroundColor_(_color(self.p["bg"]))
        self.out_text.setTextColor_(_color(self.p["sub"]))
        self.out_text.setFont_(ak.NSFont.userFixedPitchFontOfSize_(11))
        self.root.setNeedsDisplay_(True)
        self.out_panel.setNeedsDisplay_(True)

    # -- state ----------------------------------------------------------------------------------------
    def _tick(self) -> None:
        self._flush_output()
        self._follow_pairing()
        if not self.visible:
            return
        if self.notice[0] and time.monotonic() > self.notice[2]:
            self.notice = ("", "info", 0.0)
            self.root.setNeedsDisplay_(True)
        every = FAST_REFRESH_S if (self.pending or self.pair_active or self.ipair.busy) else REFRESH_S
        if time.monotonic() - self.last_read >= every:
            self.refresh_now()

    def refresh_now(self) -> None:
        if self.reading:
            return
        self.reading = True
        self.last_read = time.monotonic()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        """Background thread: every file and probe, then hand the result to the main thread."""
        try:
            from macos.app import menubar
            snap = ds.read_snapshot(self.state, self.program, daemon_pids=menubar.daemon_pids,
                                    launch_agent=self.host.login_installed())
            facts, bluetooth, media = self._probe_permissions()
            if self.page == "ios" and self.visible and time.monotonic() - self.ipair_last >= IPAIR_REFRESH_S:
                self.ipair_last = time.monotonic()
                # Its own thread: the helper's list may take up to 40 s (a device that does not
                # answer), and this read would hold every status update of the window that long.
                threading.Thread(target=self._ipair_refresh_bg, daemon=True).start()
        except Exception as exc:
            sys.stderr.write(f"dashboard read: {exc!r}\n")
            snap, facts, bluetooth, media = None, self.facts, self.bluetooth, self.media
        _K["AppHelper"].callAfter(self._apply, snap, facts, bluetooth, media)

    @staticmethod
    def _probe_permissions() -> tuple:
        try:
            from musegadget.platforms.macos import macsession
            facts = macsession.facts()
        except Exception:
            facts = {}
        bluetooth = None
        try:
            import CoreBluetooth
            bluetooth = int(CoreBluetooth.CBManager.authorization())
        except Exception:
            pass
        media = {}
        try:
            device = _av_capture_device()
            for key, kind in AV_MEDIA_TYPES.items():
                media[key] = int(device.authorizationStatusForMediaType_(kind))
        except Exception:
            pass
        return facts, bluetooth, media

    def _apply(self, snap, facts, bluetooth, media=None) -> None:
        self.reading = False
        if snap is None:
            return
        self.snap, self.facts, self.bluetooth, self.media = snap, facts, bluetooth, dict(media or {})
        if self.settings.mode == ds.MODE_SYSTEM and self.system_dark() != self.p["dark"]:
            self.apply_theme()                  # macOS switched between light and dark
            self.last_digest = None
        self.pending, notices = ds.resolve_pending(self.pending, snap)
        for text, kind in notices:
            self.set_notice(text, kind)
        if self.pair_start_pending and not self.pending:
            self.pair_start_pending = False
            self.restart_daemon(start_if_stopped=True)
        digest = (snap.digest(clock=False), tuple(sorted(facts.items())) if facts else (), bluetooth,
                  tuple(sorted(self.media.items())),
                  tuple((p.action, p.start_target) for p in self.pending), self.settings.seen_map().get(ds.CHAT_ALL),
                  self.ipair.digest() if self.page == "ios" else "")
        # A page is rebuilt only when what it shows changed; the overview's uptime and
        # heartbeat tick in place (rebuilding every 2 s lost clicks, keyboard focus and
        # text selections). Never while the user is pressing a button or selecting text:
        # a rebuild swaps every view. The next refresh catches up.
        if digest != self.last_digest and not self._interacting():
            follow = self.page == "chat" and self.chat_open and self._at_bottom()
            self.last_digest = digest
            self.rebuild(keep_scroll=not follow, to_bottom=follow)
        elif self.page == "home":
            self._tick_home()
        self.root.setNeedsDisplay_(True)

    pair_start_pending = False
    hero_values: list = []

    def _tick_home(self) -> None:
        """The overview's clock-driven texts (uptime, last heartbeat), changed in place."""
        if self.snap is None or not self.hero_values:
            return
        for tf, (_label, value) in zip(self.hero_values, ds.hero_cells(self.snap)):
            try:
                if str(tf.stringValue()) != value and tf.currentEditor() is None:
                    tf.setStringValue_(value)
            except Exception:
                pass

    def _interacting(self) -> bool:
        ak = _K["AppKit"]
        try:
            if int(ak.NSEvent.pressedMouseButtons()):
                return True
            responder = self.window.firstResponder() if self.window is not None else None
            if responder is not None and responder.isKindOfClass_(ak.NSTextView):
                rng = responder.selectedRange()
                if rng.length > 0 and responder.isDescendantOf_(self.doc):
                    return True
        except Exception:
            return False
        return False

    def set_notice(self, text: str, kind: str = "info", seconds: float = 10.0) -> None:
        self.notice = (text, kind, time.monotonic() + seconds)
        if kind != "info":
            ds.log_action(self.state, f"[{kind}] {text}")
        if self.window is not None:
            self.root.setNeedsDisplay_(True)

    # -- frame and root drawing ---------------------------------------------------------------------
    def _layout_frame(self) -> None:
        ak = _K["AppKit"]
        bounds = self.root.bounds()
        w, h = bounds.size.width, bounds.size.height
        out_h = OUTPUT_H if self.output_open else 0
        self.scroll.setFrame_(ak.NSMakeRect(SIDEBAR_W, HEADER_H, w - SIDEBAR_W, h - HEADER_H - STATUS_H - out_h))
        self.out_panel.setHidden_(not self.output_open)
        self.out_panel.setFrame_(ak.NSMakeRect(SIDEBAR_W, h - STATUS_H - out_h, w - SIDEBAR_W, out_h))
        self.out_scroll.setFrame_(ak.NSMakeRect(20, 64, max(100, w - SIDEBAR_W - 40), max(40, out_h - 76)))
        self._layout_nav()
        self._layout_output_buttons()
        self.root.setNeedsDisplay_(True)

    def _paint_root(self, view, bounds) -> None:
        p = self.p
        w, h = bounds.size.width, bounds.size.height
        _round_rect(((0, 0), (w, h)), 0, fill=p["bg"])
        _round_rect(((0, 0), (w, HEADER_H)), 0, fill=p["card"])
        _round_rect(((0, HEADER_H - 1), (w, 1)), 0, fill=p["line"])
        logo = _round_rect(((22, 14), (32, 32)), 9)
        _gradient(logo, p["a"], p["b"], 45)
        _draw_text("◎", ((22, 14), (32, 32)), ds.WHITE, 18, True, "center")
        _draw_text("Muse Gadget", ((66, 0), (300, HEADER_H)), p["text"], 18, True)
        snap = self.snap
        machine = (snap.hostname if snap and snap.hostname else ds.machine_name())
        version = f"  ·  v{snap.version}" if snap and snap.version else ""
        _draw_text(machine + version, ((400, 0), (w - 424, HEADER_H)), p["sub"], 13, False, "right")
        _round_rect(((SIDEBAR_W - 1, HEADER_H), (1, h - HEADER_H)), 0, fill=p["line"])
        title, color = ds.status(snap, self.pending)
        card = ((14, h - 14 - 84), (SIDEBAR_W - 28, 84))
        _round_rect(card, 12, fill=p["card"], stroke=p["line"])
        (cx, cy) = card[0]
        _oval(cx + 22, cy + 27, 10, p[color])
        _draw_text(title, ((cx + 34, cy + 14), (SIDEBAR_W - 28 - 46, 26)), p["text"], 13, True)
        _draw_text(ds.status_time_text(snap), ((cx + 16, cy + 46), (SIDEBAR_W - 28 - 28, 24)), p["sub"], 12)
        # status bar
        _round_rect(((SIDEBAR_W, h - STATUS_H), (w - SIDEBAR_W, STATUS_H)), 0, fill=p["card"])
        _round_rect(((SIDEBAR_W, h - STATUS_H), (w - SIDEBAR_W, 1)), 0, fill=p["line"])
        text, kind, _ = self.notice
        # The state folder sits on the right; a notice gets the room left of it (the folder
        # gives way to a long notice instead of the two being drawn over each other).
        path = str(self.state)
        path_w = min(_text_width(path, 11) + 4, 400.0)
        if text:
            tint = {"success": p["green"], "warning": p["amber"], "error": p["red"]}.get(kind, p["accent"])
            _oval(SIDEBAR_W + 18, h - STATUS_H / 2, 8, tint)
            room = w - SIDEBAR_W - 32 - 20
            if _text_width(text, 12) > room - path_w - 24:
                path_w = 0.0
            _draw_text(text, ((SIDEBAR_W + 32, h - STATUS_H), (room - (path_w + 24 if path_w else 0), STATUS_H)),
                       p["text"], 12)
        if path_w:
            _draw_text(path, ((w - 20 - path_w, h - STATUS_H), (path_w, STATUS_H)), p["hint"], 11, False, "right")

    def _layout_nav(self) -> None:
        for v in self.nav_views:
            v.removeFromSuperview()
        self.nav_views = []
        unread = self._unread()
        for i, (page, label) in enumerate(NAV):
            badge = unread if page == "chat" else 0
            v = self._make_button(self.root, label, 12, HEADER_H + 16 + i * 52, SIDEBAR_W - 24, 46, "nav",
                                  lambda page=page: self.nav(page), selected=self.page == page, badge=badge)
            self.nav_views.append(v)

    def nav(self, page: str) -> None:
        if page == "chat" and self.page == "chat" and self.chat_open:
            self.chat_open, self.chat_filter = "", ""
        if page != self.page:
            self.page = page
            if page == "ios":
                self.ipair_last = 0.0          # list the devices on the next read
            self.chat_open, self.chat_filter = ("", "") if page != "chat" else (self.chat_open, self.chat_filter)
        self._layout_nav()
        self.rebuild(keep_scroll=False)

    # -- controls -------------------------------------------------------------------------------------
    def _target(self, fn, page: bool = True):
        t = _K["MGTarget"].alloc().init()
        t.fn = fn
        (self.page_targets if page else self.targets).append(t)
        return t

    def _make_button(self, parent, label: str, x, y, w, h, style: str, fn, enabled: bool = True,
                     selected: bool = False, badge: int = 0, surface=None, accessible: str = ""):
        k = _K
        ak = k["AppKit"]
        v = k["MGView"].alloc().initWithFrame_(ak.NSMakeRect(x, y, w, h))
        v.click, v.enabled, v.pressed = fn, enabled, False
        v.title_text = accessible or label        # what the button says (tests, debugging)
        p = self.p

        def paint(view, bounds, label=label, style=style, enabled=enabled, selected=selected, badge=badge):
            pressed = getattr(view, "pressed", False)
            rect = ((0, 0), (bounds.size.width, bounds.size.height))
            bw, bh = rect[1]
            bold, size, align, radius = False, 13, "center", 10
            fill, border, text = p["card"], p["line"], p["text"]
            if style == "nav":
                if selected:
                    _round_rect(rect, 10, fill=ds.blend(p["accent"], p["bg"], 44))
                    _round_rect(((0, 10), (4, bh - 20)), 2, fill=p["accent"])
                elif pressed:
                    _round_rect(rect, 10, fill=ds.blend(p["text"], p["bg"], 14))
                _draw_text(label, ((20, 0), (bw - 70, bh)), p["text"] if selected else p["sub"], 14, selected)
                if badge:
                    n = "99+" if badge > 99 else str(badge)
                    nw = max(22.0, _text_width(n, 11, True) + 12)
                    _round_rect(((bw - 14 - nw, bh / 2 - 10), (nw, 20)), 10, fill=p["red"])
                    _draw_text(n, ((bw - 14 - nw, bh / 2 - 10), (nw, 20)), ds.WHITE, 11, True, "center")
                return
            if style == "swatch":
                a, b = ds.ACCENTS[int(label)][1], ds.ACCENTS[int(label)][2]
                if selected:
                    _round_rect(((0, 0), (bw, bh)), bw / 2, stroke=p["text"], width=2)
                path = _round_rect(((4, 4), (bw - 8, bh - 8)), (bw - 8) / 2)
                _gradient(path, a, b, 45)
                return
            if style == "check":
                box = 18
                y0 = (bh - box) / 2
                if selected:
                    _round_rect(((0, y0), (box, box)), 5, fill=p["primary"])
                    _draw_text("✓", ((0, y0), (box, box)), ds.WHITE, 12, True, "center")
                else:
                    _round_rect(((0, y0), (box, box)), 5, fill=p["card"], stroke=p["hint"], width=1.5)
                _draw_text(label, ((box + 12, 0), (bw - box - 12, bh)), p["text"], 13)
                return
            if style == "add_tile":
                _round_rect(rect, 12, fill=ds.blend(p["accent"], p["bg"], 18) if pressed else p["bg"])
                ak2 = k["AppKit"]
                path = ak2.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
                    ak2.NSMakeRect(1, 1, bw - 2, bh - 2), 12, 12)
                path.setLineDash_count_phase_([6.0, 4.0], 2, 0.0)
                path.setLineWidth_(1.5)
                _color(p["hint"]).setStroke()
                path.stroke()
                cx, cy = bw / 2, bh / 2 - 16
                _oval(cx, cy, 36, p["sub"])
                _oval(cx, cy, 32, p["bg"])
                _draw_text("+", ((cx - 18, cy - 18), (36, 36)), p["sub"], 20, True, "center")
                _draw_text(label, ((0, cy + 22), (bw, 26)), p["text"], 14, True, "center")
                _draw_text("用另一个 Muse 账号控制这台电脑", ((0, cy + 46), (bw, 20)), p["hint"], 12, False, "center")
                return
            if style == "primary":
                fill = ds.blend(p["primary"], p["card"], 90) if not enabled else (
                    ds.blend(p["primary"], ds.BLACK, 210) if pressed else p["primary"])
                border, text, bold = None, ds.WHITE if enabled else ds.blend(ds.WHITE, p["card"], 170), True
            elif style == "danger":
                fill, border, text = ds.blend(p["red"], p["card"], 46 if pressed else 26), ds.blend(p["red"], p["card"], 120), p["red"]
            elif style in ("hero", "hero_danger"):
                head = p["head_a"]
                fill = ds.blend(ds.WHITE, head, 60) if not enabled else (ds.blend(ds.WHITE, head, 200) if pressed else ds.blend(ds.WHITE, head, 236))
                border, bold = None, True
                text = ds.blend(ds.WHITE, head, 170) if not enabled else ((185, 28, 28) if style == "hero_danger" else head)
            elif style == "segment":
                radius = 8
                if selected:
                    fill, border = ds.blend(p["accent"], p["card"], 44 if p["dark"] else 30), p["accent"]
                    text, bold = p["text"] if p["dark"] else p["accent"], True
                else:
                    fill, text = ds.blend(p["text"], p["card"], 12) if pressed else p["card"], p["sub"]
            else:
                fill = p["card_alt"] if not enabled else (ds.blend(p["accent"], p["card"], 40) if pressed else p["card"])
                text = p["hint"] if not enabled else p["text"]
            _round_rect(rect, radius, fill=fill, stroke=border)
            _draw_text(label, ((10, 0), (bw - 20, bh)), text, size, bold, align)

        v.paint = paint
        try:
            v.setAccessibilityElement_(True)
            v.setAccessibilityRole_(ak.NSAccessibilityButtonRole)
            v.setAccessibilityLabel_(accessible or (ds.ACCENTS[int(label)][0] if style == "swatch" else label))
            v.setAccessibilityEnabled_(enabled)
        except Exception:
            pass
        parent.addSubview_(v)
        return v

    def _view(self, x, y, w, h, paint, parent=None):
        k = _K
        v = k["MGView"].alloc().initWithFrame_(k["AppKit"].NSMakeRect(x, y, w, h))
        v.paint = paint
        (parent or self.doc).addSubview_(v)
        return v

    def _card(self, x, y, w, h):
        p = self.p
        return self._view(x, y, w, h, lambda v, b: _round_rect(((0, 0), (b.size.width, b.size.height)), 12,
                                                                  fill=p["card"], stroke=p["line"]))

    def _label(self, text: str, x, y, w, h, color, size: float = 13, bold: bool = False, wrap: bool = False,
               align: str = "left", selectable: bool = False, parent=None):
        ak = _K["AppKit"]
        tf = ak.NSTextField.labelWithString_(text or "")
        tf.setFrame_(ak.NSMakeRect(x, y, w, h))
        tf.setTextColor_(_color(color))
        tf.setFont_(_font(size, bold))
        tf.setAlignment_(_align(align))
        tf.setSelectable_(selectable)
        if wrap:
            tf.setLineBreakMode_(0)
            tf.cell().setWraps_(True)
            tf.setMaximumNumberOfLines_(0)
            tf.setPreferredMaxLayoutWidth_(w)
        else:
            tf.setLineBreakMode_(4)
            tf.setMaximumNumberOfLines_(1)
            tf.cell().setTruncatesLastVisibleLine_(True)
        (parent or self.doc).addSubview_(tf)
        return tf

    @staticmethod
    def _wrapped_height(text: str, w: float, size: float = 13, bold: bool = False) -> float:
        ak = _K["AppKit"]
        tf = ak.NSTextField.labelWithString_(text or " ")
        tf.setFont_(_font(size, bold))
        tf.setLineBreakMode_(0)
        tf.cell().setWraps_(True)
        return float(tf.cell().cellSizeForBounds_(ak.NSMakeRect(0, 0, w, 1e5)).height)

    def _badge(self, text: str, x, y, w, h, color):
        p = self.p
        bg = p["card"]

        def paint(v, b):
            _round_rect(((0, 0), (b.size.width, b.size.height)), h / 2, fill=ds.blend(color, bg, 40))
            _draw_text(text, ((0, 0), (b.size.width, b.size.height)), color, 12, True, "center")
        return self._view(x, y, w, h, paint)

    def _dot(self, cx, cy, d, color, halo: bool = False):
        def paint(v, b):
            if halo:
                _oval(b.size.width / 2, b.size.height / 2, b.size.width, color, 0.25)
            _oval(b.size.width / 2, b.size.height / 2, d, color)
        size = d * 1.8 if halo else d
        return self._view(cx - size / 2, cy - size / 2, size, size, paint)

    def _hline(self, x, y, w, color=None):
        c = color or self.p["line"]
        return self._view(x, y, w, 1, lambda v, b: _round_rect(((0, 0), (b.size.width, 1)), 0, fill=c))

    def _flow(self, items: list, x, y, max_w, h: float = 36) -> float:
        """Buttons left to right, wrapping (FlowButtons); items: (label, style, fn, enabled)."""
        cx, cy = x, y
        for label, style, fn, enabled in items:
            w = max(96.0, _text_width(label, 13, True) + 36)
            if cx > x and cx + w > x + max_w:
                cx, cy = x, cy + h + 10
            self._make_button(self.doc, label, cx, cy, w, h, style, fn, enabled)
            cx += w + 10
        return (cy - y + h) if items else 0

    def _heading(self, width, title: str, subtitle: str) -> float:
        self._label(title, PAD, 22, width - PAD * 2, 34, self.p["text"], 24, True)
        self._label(subtitle, PAD, 58, width - PAD * 2, 20, self.p["sub"], 13)
        return 96

    # -- page building ------------------------------------------------------------------------------
    def _at_bottom(self) -> bool:
        clip = self.scroll.contentView().bounds()
        return clip.origin.y + clip.size.height >= self.doc.frame().size.height - 60

    def rebuild(self, keep_scroll: bool = True, to_bottom: bool = False) -> None:
        if self.window is None:
            return
        ak = _K["AppKit"]
        y_before = self.scroll.contentView().bounds().origin.y
        for v in list(self.doc.subviews()):
            v.removeFromSuperview()
        self.page_targets = []
        self.hero_values = []
        width = max(560.0, self.scroll.contentSize().width)
        p = self.p
        self.doc.paint = lambda v, b: _round_rect(((0, 0), (b.size.width, b.size.height)), 0, fill=p["bg"])
        self.doc.setFrame_(ak.NSMakeRect(0, 0, width, 2000))
        try:
            if self.snap is None:
                self._label("正在读取状态…", PAD, 30, width - 2 * PAD, 24, p["sub"], 14)
                height = 100
            else:
                height = {"home": self.build_home, "chat": self.build_chat, "accounts": self.build_accounts,
                          "ios": self.build_ios, "settings": self.build_settings}[self.page](width)
        except Exception as exc:
            sys.stderr.write(f"dashboard page {self.page}: {exc!r}\n")
            self._label(f"这一页没能画出来：{type(exc).__name__}: {exc}", PAD, 30, width - 2 * PAD, 60,
                        p["red"], 13, wrap=True, selectable=True)
            height = 120
        visible = self.scroll.contentSize().height
        self.doc.setFrame_(ak.NSMakeRect(0, 0, width, max(height, visible)))
        top = max(0.0, max(height, visible) - visible)
        y = top if to_bottom else (min(y_before, top) if keep_scroll else 0.0)
        self.scroll.contentView().scrollToPoint_(ak.NSMakePoint(0, y))
        self.scroll.reflectScrolledClipView_(self.scroll.contentView())
        self.doc.setNeedsDisplay_(True)
        self.built_width = self.scroll.contentSize().width
        self._layout_nav()

    # 设备总览
    def build_home(self, width) -> float:
        p, snap = self.p, self.snap
        y = self._heading(width, "设备总览", "守护进程、Muse 连接与最近命令")
        w, x = width - PAD * 2, PAD
        hero_h = 168

        def hero(v, b):
            bw, bh = b.size.width, b.size.height
            path = _round_rect(((0, 0), (bw, bh)), 16)
            _gradient(path, p["head_a"], p["head_b"], 0)
            ak = _K["AppKit"]
            for d, alpha in ((150, 0.10), (230, 0.06)):
                _color(ds.WHITE, alpha).setStroke()
                ring = ak.NSBezierPath.bezierPathWithOvalInRect_(ak.NSMakeRect(bw - 120 - d / 2, 60 - d / 2, d, d))
                ring.setLineWidth_(1)
                ring.stroke()
            _round_rect(((24, 100), (bw - 48, 1)), 0, fill=ds.blend(ds.WHITE, p["head_a"], 50))
        self._view(x, y, w, hero_h, hero)
        toggling = ds.find_pending(self.pending, "toggle")
        restarting = ds.find_pending(self.pending, "restart")
        busy = bool(toggling or restarting)
        has_accounts = bool(snap.accounts)
        if toggling:
            toggle_label = "启动中…" if toggling.start_target else "停止中…"
        else:
            toggle_label = "停止守护进程" if snap.running else "启动守护进程"
        show_restart = snap.running or bool(restarting)
        toggle_w, restart_w, refresh_w = 136, 84, 84
        buttons_w = toggle_w + 10 + refresh_w + (restart_w + 10 if show_restart else 0)
        bx = x + w - 24 - buttons_w
        buttons_x = bx
        self._make_button(self.doc, toggle_label, bx, y + 24, toggle_w, 40,
                          "hero_danger" if snap.running and not toggling else "hero", self.toggle_daemon,
                          enabled=not busy and (snap.running or has_accounts))
        bx += toggle_w + 10
        if show_restart:
            self._make_button(self.doc, "重启中…" if restarting else "重启", bx, y + 24, restart_w, 40, "hero",
                              lambda: self.restart_daemon(start_if_stopped=False), enabled=not busy,
                              accessible="重启守护进程")
            bx += restart_w + 10
        self._make_button(self.doc, "刷新", bx, y + 24, refresh_w, 40, "hero", self.manual_refresh,
                          accessible="刷新状态")
        title, color = ds.status(snap, self.pending)
        dot = {"green": (74, 222, 128), "amber": (251, 191, 36)}.get(color, (203, 213, 225))
        self._dot(x + 30, y + 44, 10, dot, halo=True)
        self._label(title, x + 50, y + 26, buttons_x - x - 62, 30, ds.WHITE, 20, True)
        self._label(ds.hero_detail(snap), x + 50, y + 62, buttons_x - x - 62, 20,
                    ds.blend(ds.WHITE, p["head_a"], 215), 13)
        col_w = (w - 48) / 3
        self.hero_values = []
        for i, (label, value) in enumerate(ds.hero_cells(snap)):
            cx = x + 24 + i * col_w
            self._label(label, cx, y + 114, col_w - 16, 18, ds.blend(ds.WHITE, p["head_a"], 170), 12)
            self.hero_values.append(
                self._label(value, cx, y + 134, col_w - 16, 22, ds.WHITE, 14, True, selectable=True))
        y += hero_h + 16

        gap = 16
        left_w = (w - gap) * 55 // 100
        right_w = w - gap - left_w
        row_h = 52
        rows = max(1, len(snap.accounts))
        card_h = max(220, 76 + rows * row_h + 16)
        self._card(x, y, left_w, card_h)
        self._card(x + left_w + gap, y, right_w, card_h)
        self._label("账号", x + 20, y + 18, left_w - 40, 24, p["text"], 16, True)
        self._label("配对角色与实时连接", x + 20, y + 44, left_w - 40, 18, p["sub"], 12)
        rx = x + left_w + gap
        self._label("最近命令", rx + 20, y + 18, right_w - 40, 24, p["text"], 16, True)
        self._label("每个账号最近一次执行结果", rx + 20, y + 44, right_w - 40, 18, p["sub"], 12)
        row_y = y + 80
        if not has_accounts:
            self._label("配对后，这里会显示每个账号的在线状态。", x + 20, row_y, left_w - 40, 22, p["sub"], 13)
            self._make_button(self.doc, "去配对账号", x + 20, row_y + 34, 128, 38, "primary",
                              lambda: self.nav("accounts"))
        for i, a in enumerate(snap.accounts):
            ry = row_y + i * row_h
            state, ckey = ds.connection(snap, a)
            if i:
                self._hline(x + 20, ry - 8, left_w - 40)
            self._dot(x + 26, ry + 18, 10, p[ckey])
            self._label(a.label, x + 42, ry, left_w - 150, 22, p["text"], 14, True)
            self._label(ds.home_role(snap, a), x + 42, ry + 22, left_w - 150, 18, p["sub"], 12)
            self._badge(state, x + left_w - 20 - 72, ry + 6, 72, 26, p[ckey])
        cy = row_y
        commands = ds.recent_commands(snap)
        for i, (command, line, ok) in enumerate(commands):
            if i:
                self._hline(rx + 20, cy - 8, right_w - 40)
            self._dot(rx + 26, cy + 11, 8, p["green"] if ok else p["red"])
            self._label(command, rx + 40, cy, right_w - 60, 22, p["text"], 14, True)
            self._label(line, rx + 40, cy + 22, right_w - 60, 18, p["sub"], 12)
            cy += row_h
            if cy > y + card_h - 40:
                break
        if not commands:
            self._label("暂无命令记录", rx + 20, row_y, right_w - 40, 22, p["sub"], 13)
        y += card_h + 16
        y = self.build_permissions(x, y, w) + 16
        return self.build_chat_preview(x, y, w) + 12

    def build_permissions(self, x, y, w) -> float:
        """权限: this app's Screen Recording / Accessibility / Bluetooth / Camera / Microphone, live.

        The 摄像头 / 麦克风 rows also carry 「允许 Muse 使用」 (options camera.enabled / microphone.enabled)."""
        p = self.p
        rows = ds.permission_rows(self.facts, self.bluetooth, self.media)
        options = {key: ds.read_option(self.state, key) for key in ds.MEDIA_OPTION_KEYS}
        owner = self.facts.get("process") or ""
        row_h, media_h = 56, 88
        note_h = self._wrapped_height(ds.PERMISSION_NOTE, w - 44, 12)
        media_note_h = self._wrapped_height(ds.MEDIA_NOTE, w - 44, 12)
        heights = [media_h if r[0] in ds.MEDIA_OPTION_FOR else row_h for r in rows]
        h = 50 + sum(heights) + 12 + 20 + note_h + 4 + media_note_h + 18
        self._card(x, y, w, h)
        self._label("权限", x + 22, y + 18, w - 44, 24, p["text"], 16, True)
        missing = ds.permissions_missing(rows, options)
        self._label("全部已允许" if not missing else f"{missing} 项需要处理", x + 80, y + 21, w - 300, 20,
                    p["green"] if not missing else p["amber"], 13, True)
        ry = y + 50
        for (key, title, what, state, ckey, url), rh in zip(rows, heights):
            option = ds.MEDIA_OPTION_FOR.get(key)
            can_request = ds.media_can_request(self.media, key) if option else ckey != "green"
            self._hline(x + 22, ry, w - 44)
            self._dot(x + 30, ry + 28, 10, p[ckey])
            self._label(title, x + 44, ry + 10, 220, 20, p["text"], 14, True)
            self._label(what, x + 44, ry + 31, w - 420, 18, p["sub"], 12)
            self._badge(state, x + w - 22 - 96 - 10 - 96 - 10 - 72, ry + 15, 72, 26, p[ckey])
            self._make_button(self.doc, "请求", x + w - 22 - 96 - 10 - 96, ry + 12, 96, 32, "normal",
                              lambda key=key: self.request_permission(key), enabled=can_request,
                              accessible=f"请求{title}权限")
            self._make_button(self.doc, "打开设置", x + w - 22 - 96, ry + 12, 96, 32, "normal",
                              lambda url=url: self.open_url(url), accessible=f"打开系统设置：{title}")
            if option:
                on = options[option]
                self._make_button(self.doc, ds.MEDIA_SWITCH_LABEL, x + 44, ry + 54, 220, 26, "check",
                                  lambda key=key: self.toggle_media(key), selected=on,
                                  accessible=f"允许 Muse 使用{title}" + ("（已开启）" if on else "（已关闭）"))
            ry += rh
        ny = ry + 12
        self._label(f"程序：{owner or '未知'}", x + 22, ny, w - 44, 18, p["sub"], 12, selectable=True)
        self._label(ds.PERMISSION_NOTE, x + 22, ny + 22, w - 44, note_h, p["hint"], 12, wrap=True)
        self._label(ds.MEDIA_NOTE, x + 22, ny + 26 + note_h, w - 44, media_note_h, p["hint"], 12, wrap=True)
        return y + h

    def build_chat_preview(self, x, y, w) -> float:
        row = ds.chat_preview(self.snap.chat, self.settings.seen)
        self._chat_row(x, y, w, True, "", "", "", "", row["title"], row["preview"], row["time"], row["unread"],
                       row["bad"], self.open_chat_list)
        return y + 68

    def _chat_row(self, x, y, w, is_all, a, b, a_name, b_name, title, preview, when, unread, bad, fn):
        p = self.p
        k = _K
        v = k["MGView"].alloc().initWithFrame_(k["AppKit"].NSMakeRect(x, y, w, 68))
        v.click, v.enabled, v.title_text = fn, True, title

        def paint(view, bounds):
            bw, bh = bounds.size.width, bounds.size.height
            pressed = getattr(view, "pressed", False)
            surface = ds.blend(p["accent"], p["card"], 18) if pressed else p["card"]
            _round_rect(((0, 0), (bw, bh)), 12, fill=surface, stroke=p["line"])
            cy, ax = bh / 2, 16
            if is_all:
                path = _round_rect(((ax, cy - 22), (44, 44)), 22)
                _gradient(path, p["a"], p["b"], 45)
                _draw_text("对", ((ax, cy - 22), (44, 44)), ds.WHITE, 17, True, "center")
            else:
                _oval(ax + 14, cy - 7, 28, ds.chat_color(a))
                _draw_text(ds.chat_initial(a_name), ((ax, cy - 21), (28, 28)), ds.WHITE, 12, True, "center")
                _oval(ax + 30, cy + 8, 32, surface)
                _oval(ax + 30, cy + 8, 28, ds.chat_color(b))
                _draw_text(ds.chat_initial(b_name), ((ax + 16, cy - 6), (28, 28)), ds.WHITE, 12, True, "center")
            tx, right = ax + 58, bw - 16
            _draw_text(title, ((tx, 10), (right - 96 - tx, cy - 10)), p["text"], 14, True)
            _draw_text(preview, ((tx, cy + 2), (right - 48 - tx, bh - cy - 12)), p["red"] if bad else p["sub"], 12)
            _draw_text(when, ((right - 96, 10), (96, cy - 10)), p["hint"], 11, False, "right")
            if unread:
                n = "99+" if unread > 99 else str(unread)
                nw = max(20.0, _text_width(n, 11, True) + 12)
                _round_rect(((right - nw, cy + 4), (nw, 20)), 10, fill=p["red"])
                _draw_text(n, ((right - nw, cy + 4), (nw, 20)), ds.WHITE, 11, True, "center")
        v.paint = paint
        try:
            v.setAccessibilityElement_(True)
            v.setAccessibilityRole_(k["AppKit"].NSAccessibilityButtonRole)
            v.setAccessibilityLabel_(f"对话 {title}，{when} {preview}" + (f"，{unread} 条未读" if unread else ""))
        except Exception:
            pass
        self.doc.addSubview_(v)
        return v

    # 对话
    def _unread(self) -> int:
        return ds.unread_count(self.snap.chat, self.settings.seen) if self.snap else 0

    def open_chat_list(self) -> None:
        self.chat_open = ""
        self.nav("chat")

    def open_thread(self, key: str) -> None:
        self.chat_open, self.chat_filter = key, ""
        self.seen_at_open = self.settings.seen_map()
        self.page = "chat"
        self.rebuild(to_bottom=True)

    def build_chat(self, width) -> float:
        return self.build_chat_thread(width) if self.chat_open else self.build_chat_list(width)

    def build_chat_list(self, width) -> float:
        p, snap = self.p, self.snap
        y = self._heading(width, "对话", "本机账号之间互发的消息（message.send / notify_account），最多保留 200 条")
        w, x = width - PAD * 2, PAD
        self._make_button(self.doc, "清空", x + w - 96, 30, 96, 36, "normal", self.clear_chat,
                          enabled=bool(snap.chat), accessible="清空全部对话")
        threads = ds.chat_threads(snap.chat, self.settings.seen)
        if not threads:
            self._card(x, y, w, 80)
            self._label("暂无。账号之间用 message.send 或 notify_account 发消息后显示在这里。", x + 20, y + 28,
                        w - 40, 24, p["sub"], 13)
            return y + 100
        for t in threads:
            self._chat_row(x, y, w, t.is_all, t.a, t.b, t.a_name, t.b_name, t.title, t.preview(), t.last.time,
                           t.unread, not t.last.ok, lambda key=t.key: self.open_thread(key))
            y += 76
        self._label("保存在本机，最多 200 条，旧的自动删除。", x, y + 4, w, 20, p["hint"], 12, align="center")
        return y + 40

    def build_chat_thread(self, width) -> float:
        p, snap = self.p, self.snap
        w, x = width - PAD * 2, PAD
        is_all = self.chat_open == ds.CHAT_ALL
        threads = ds.chat_threads(snap.chat, self.settings.seen)
        title = ds.chat_title(threads, self.chat_open)
        self._make_button(self.doc, "‹ 对话列表", x, 24, 108, 36, "normal", self.chat_back, accessible="返回对话列表")
        self._label(title, x + 122, 28, w - 122 - 110, 30, p["text"], 20, True)
        if is_all:
            self._make_button(self.doc, "清空", x + w - 96, 24, 96, 36, "normal", self.clear_chat,
                              enabled=bool(snap.chat), accessible="清空全部对话")
        y = 76
        if is_all:
            ids = ds.chat_filters(snap.accounts, snap.chat)
            if ids:
                cx = x
                for ident, label in [("", "全部账号"), *ids][:40]:
                    bw = max(72.0, _text_width(label, 13, True) + 32)
                    if cx > x and cx + bw > x + w:
                        cx, y = x, y + 42
                    self._make_button(self.doc, label, cx, y, bw, 34, "segment",
                                      lambda ident=ident: self.set_chat_filter(ident),
                                      selected=self.chat_filter == ident, accessible="只看 " + label)
                    cx += bw + 8
                y += 48
            else:
                self.chat_filter = ""
        messages = ds.chat_messages(snap.chat, self.chat_open, self.chat_filter)
        if not messages:
            self._label("暂无消息。" if not snap.chat else "这个对话没有消息。", x, y + 8, w, 24, p["sub"], 13)
            return y + 60
        indent = 52
        max_bubble = min(640, w - indent - 60)
        previous, marked = None, False
        for m in messages:
            if not marked and ds.new_since(m, self.seen_at_open):
                marked, previous = True, None
                self._hline(x, y + 14, w, ds.blend(p["accent"], p["bg"], 120))
                lw = 120
                self._view(x + (w - lw) / 2, y + 4, lw, 20,
                           lambda v, b: (_round_rect(((0, 0), (b.size.width, b.size.height)), 0, fill=p["bg"]),
                                         _draw_text("以下为新消息", ((0, 0), (b.size.width, b.size.height)),
                                                    p["accent"], 12, True, "center")))
                y += 30
            color = ds.chat_color(m.from_id)
            if previous is None or previous.from_id != m.from_id:
                y += 14 if previous is not None else 4
                initial = ds.chat_initial(m.sender)
                self._view(x, y, 36, 36, lambda v, b, color=color, initial=initial: (
                    _oval(18, 18, 36, color), _draw_text(initial, ((0, 0), (36, 36)), ds.WHITE, 14, True, "center")))
                name = ds.sender_line(m)
                name_w = min(w - indent - 100, _text_width(name, 14, True) + 6)
                self._label(name, x + indent, y + 6, name_w, 22, color, 14, True)
                if m.from_role:
                    self._badge(m.from_role, x + indent + name_w + 8, y + 7, 64, 20,
                                p["accent"] if m.from_role == ds.ROLE_PRIMARY else p["sub"])
                y += 34
            body = m.text or "（无正文）"
            inner = max_bubble - 24
            text_h = max(18.0, self._wrapped_height(body, inner, 13) + 2)
            bubble_w = max_bubble
            if "\n" not in body:
                bubble_w = min(max_bubble, _text_width(body, 13) + 30)
            bubble_w = max(bubble_w, 48)
            bubble_h = text_h + 18
            fill = ds.blend(color, p["card"], 40 if p["dark"] else 26)
            self._view(x + indent, y, bubble_w, bubble_h, lambda v, b, fill=fill: _round_rect(
                ((0, 0), (b.size.width, b.size.height)), 12, fill=fill, stroke=p["line"]))
            self._label(body, x + indent + 12, y + 9, bubble_w - 24, text_h, p["text"] if m.text else p["hint"],
                        13, wrap=True, selectable=True)
            y += bubble_h + 4
            meta = ds.meta_line(m)
            meta_w = min(_text_width(meta, 11) + 4, w - indent - 90)
            self._label(meta, x + indent + 4, y, meta_w, 18, p["sub"], 11)
            self._label("✓ 已送达" if m.ok else "✗ 未送达", x + indent + 4 + meta_w, y, 80, 18,
                        p["green"] if m.ok else p["red"], 11, True)
            y += 20
            if not m.ok and m.error:
                self._label("原因：" + m.error, x + indent + 4, y - 2, w - indent - 8, 18, p["red"], 11)
                y += 18
            previous = m
        if self.visible:
            ds.mark_read(self.settings, messages, self.chat_open, self.chat_filter)
        return y + 24

    def set_chat_filter(self, ident: str) -> None:
        self.chat_filter = ident
        self.rebuild(to_bottom=True)

    def chat_back(self) -> None:
        self.chat_open, self.chat_filter = "", ""
        self.rebuild(keep_scroll=False)

    def clear_chat(self) -> None:
        n = len(self.snap.chat) if self.snap else 0
        if not self.confirm("清空 AI 对话", f"清空 AI 对话？\n\n本机保存的 {n} 条账号间消息会被删除，不影响账号和配对。", "清空"):
            return
        ok = ds.clear_chat(self.state)
        if ok and self.snap:
            self.snap.chat = []
            self.chat_open, self.chat_filter = "", ""
        self.set_notice("AI 对话已清空。" if ok else "没有清空：文件可能被占用，稍后再试。", "success" if ok else "warning")
        self.rebuild(keep_scroll=False)
        self.refresh_now()

    # 账号管理
    def build_accounts(self, width) -> float:
        p, snap = self.p, self.snap
        y = self._heading(width, "账号管理", "添加（导入或蓝牙配对）、导出、备注或删除 Muse 账号，设置主账号与设备名称")
        w, x = width - PAD * 2, PAD
        count = len(snap.accounts)
        tools = [("配对主账号", "primary", lambda: self.add_account(False), True) if not snap.has_main()
                 else ("添加账号", "primary", lambda: self.add_account(True), True)]
        if count >= 2:
            tools.append(("设置主账号", "normal", self.edit_primary, True))
        if count:
            tools.append(("账号备注", "normal", self.edit_note, True))
        # Importing is a way of adding an account (inside 添加账号); an account already here is
        # only maintained: its pairing is replaced after a confirmation, never imported over.
        tools += [("修改设备名称", "normal", self.edit_device, True)]
        if count:
            tools += [("替换配对", "normal", self.replace_pairing, True), ("导出配对", "normal", self.export_pairing, True),
                      ("删除账号", "normal", self.delete_account, True)]
        y += self._flow(tools, x, y, w) + 18
        if not count:
            h = 176
            self._card(x, y, w, h)
            self._label("先配对一个 Muse 账号", x + 24, y + 26, w - 48, 30, p["text"], 20, True)
            self._label("点“配对主账号”开始：用这台 Mac 自带的蓝牙，填入 SDK token，然后在手机 Muse App 里添加设备。"
                        "也可以导入在别的设备上导出的配对。", x + 24, y + 70, w - 48, 48, p["sub"], 13, wrap=True)
            self._label("配对完成后会自动在后台启动守护进程。", x + 24, y + 128, w - 48, 22, p["accent"], 13, True)
            y += h + 16
        else:
            cols = 2 if w >= 720 else 1
            gap, card_h = 16, 172
            card_w = (w - gap * (cols - 1)) / cols
            for i, a in enumerate(snap.accounts):
                cx = x + (i % cols) * (card_w + gap)
                cy = y + (i // cols) * (card_h + gap)
                state, ckey = ds.connection(snap, a, long=True)
                c = p[ckey]
                self._card(cx, cy, card_w, card_h)
                self._view(cx, cy + 18, 4, card_h - 36, lambda v, b, c=c: _round_rect(
                    ((0, 0), (b.size.width, b.size.height)), 2, fill=c))
                self._label(a.label, cx + 22, cy + 18, card_w - 130, 28, p["text"], 18, True)
                self._badge(state, cx + card_w - 20 - 84, cy + 20, 84, 26, c)
                self._label(ds.card_role(snap, a), cx + 22, cy + (48 if a.note else 54), card_w - 44, 20,
                            p["accent"], 13, True)
                if a.note:
                    self._label("备注：" + a.note, cx + 22, cy + 68, card_w - 44, 17, p["sub"], 12)
                self._hline(cx + 22, cy + 86, card_w - 44)
                command, result, rkey = ds.card_command(a)
                self._label("最近命令", cx + 22, cy + 96, 80, 20, p["hint"], 12)
                self._label(command, cx + 100, cy + 96, card_w - 122, 20, p["text"], 13, True)
                self._label(result, cx + 100, cy + 118, card_w - 122, 18, p[rkey], 12)
                message, mkey = ds.card_message(a)
                self._label("最近消息", cx + 22, cy + 142, 80, 20, p["hint"], 12)
                self._label(message, cx + 100, cy + 142, card_w - 122, 20, p[mkey], 12)
            total = count
            if snap.has_main():
                cx = x + (count % cols) * (card_w + gap)
                cy = y + (count // cols) * (card_h + gap)
                self._make_button(self.doc, "添加 Muse 账号", cx, cy, card_w, card_h, "add_tile",
                                  lambda: self.pair(True), accessible="添加 Muse 账号：用另一个 Muse 账号控制这台电脑")
                total += 1
            y += ((total + cols - 1) // cols) * (card_h + gap)
        hint = ("主账号修改后几秒内生效；新增或导入账号后控制面板会自动重启守护进程让它上线。"
                "导出的配对可以在另一台电脑、安卓或 iPhone 上「添加账号 › 导入」，换设备不用重新配对。")
        self._label(hint, x, y + 2, w, 40, p["hint"], 12, wrap=True)
        return y + 48

    # iPad/iPhone 配对
    def build_ios(self, width) -> float:
        """The computer-made pairing file for the iOS app (iOS/iPadOS 17–26), over USB."""
        p = self.p
        y = self._heading(width, "给 iPad / iPhone 配对",
                          "iOS/iPadOS 17–26 上的 Muse Gadget 需要一份电脑生成的配对文件：用数据线连好设备，在这里生成后导入")
        w, x = width - PAD * 2, PAD
        snap = self.ipair.snapshot()
        busy = bool(snap["busy"])
        folder = self.state / ip.FOLDER
        y += self._flow([("刷新设备列表", "normal", self.ipair_refresh, not busy),
                         ("打开配对文件夹", "normal", lambda: self.open_folder(ip.pairing_folder(self.state)), True)],
                        x, y, w) + 18
        if ip.find_helper() is None:
            text = ("这个版本的 Muse Gadget 没有带配对助手 mg-ipair。请安装最新的 dmg；"
                    "或者先用 idevice_pair 生成「Remote pairing」文件，再在设备上「导入 › 选择文件」。")
            th = self._wrapped_height(text, w - 48, 13)
            self._card(x, y, w, th + 66)
            self._label("找不到配对助手", x + 24, y + 18, w - 48, 24, p["red"], 16, True)
            self._label(text, x + 24, y + 48, w - 48, th, p["sub"], 13, wrap=True)
            return y + th + 66 + 24
        if snap["result"]:
            y = self._ipair_result(snap["result"], x, y, w) + 16
        if busy:
            y = self._ipair_progress(snap, x, y, w) + 16
        y = self._ipair_devices(snap, x, y, w, busy)
        hint = ("说明：iOS/iPadOS 27 或更新可以直接在设备上配对，不需要文件。这里生成的 Remote pairing 文件和 idevice_pair 的"
                "「Remote pairing」相同（iPadOS 26.7.3 上验证过这一种能连接）；lockdown 文件是备用。"
                f"文件保存在 {folder}（只有你能读），它等于这台设备的钥匙，导入后可以删掉，不要发给别人。")
        hh = self._wrapped_height(hint, w, 12)
        self._label(hint, x, y + 4, w, hh, p["hint"], 12, wrap=True, selectable=True)
        return y + hh + 24

    def _ipair_devices(self, snap, x, y, w, busy) -> float:
        p = self.p
        if snap["list_error"]:
            text = snap["list_error"]
            th = self._wrapped_height(text, w - 48, 13)
            self._card(x, y, w, th + 66)
            self._label("读不到 USB 设备", x + 24, y + 18, w - 48, 24, p["amber"], 16, True)
            self._label(text, x + 24, y + 48, w - 48, th, p["sub"], 13, wrap=True, selectable=True)
            return y + th + 66 + 16
        if not snap["devices"]:
            title = "正在查找设备…" if not snap["listed"] else "没有发现 USB 连接的 iPad/iPhone"
            text = ("用数据线把 iPad/iPhone 连到这台 Mac 并解锁。第一次连接时设备会问「要信任此电脑吗？」，"
                    "点「信任」并输入设备密码。列表每几秒自动刷新。")
            th = self._wrapped_height(text, w - 48, 13)
            self._card(x, y, w, th + 66)
            self._label(title, x + 24, y + 18, w - 48, 24, p["text"], 16, True)
            self._label(text, x + 24, y + 48, w - 48, th, p["sub"], 13, wrap=True)
            return y + th + 66 + 16
        for d in snap["devices"]:
            trust, tkey = ip.trust_text(d)
            dev_text, dkey = ip.developer_mode_text(d)
            note = ip.version_note(d)
            tone = {"good": p["green"], "warn": p["amber"], "unknown": p["sub"]}
            dev_h = self._wrapped_height(dev_text, w - 48, 13)
            note_h = self._wrapped_height(note, w - 48, 12) if note else 0
            h = 18 + 28 + 22 + 24 + dev_h + 8 + (note_h + 8 if note else 0) + 12 + 36 + 20
            self._card(x, y, w, h)
            cy = y + 18
            self._label(ip.describe(d), x + 24, cy, w - 48, 26, p["text"], 17, True, selectable=True)
            cy += 28
            self._label(f"UDID {d.get('udid', '')}", x + 24, cy, w - 48, 20, p["sub"], 12, selectable=True)
            cy += 22
            self._dot(x + 30, cy + 10, 9, tone[tkey])
            self._label(trust, x + 44, cy, w - 68, 20, tone[tkey], 13, True)
            cy += 24
            self._label(dev_text, x + 24, cy, w - 48, dev_h, tone[dkey], 13, wrap=True)
            cy += dev_h + 8
            if note:
                self._label(note, x + 24, cy, w - 48, note_h, p["hint"], 12, wrap=True)
                cy += note_h + 8
            cy += 12
            udid = str(d.get("udid") or "")
            cx = x + 24
            for label, style, kind in (("生成配对文件（Remote pairing，推荐）", "primary", "rp"),
                                       ("生成 lockdown 文件（备用）", "normal", "lockdown")):
                bw = _text_width(label, 13, True) + 40
                self._make_button(self.doc, label, cx, cy, bw, 36, style,
                                  lambda udid=udid, kind=kind: self.ipair_make(udid, kind), enabled=not busy)
                cx += bw + 10
            y += h + 16
        return y

    def _ipair_progress(self, snap, x, y, w) -> float:
        p = self.p
        lines = snap["progress"] or ["正在启动配对助手…"]
        kind = ip.KIND_LABEL.get(snap["busy_kind"], "")
        heights = [self._wrapped_height(line, w - 60, 13) for line in lines]
        h = 18 + 28 + sum(hh + 6 for hh in heights) + 16
        self._card(x, y, w, h)
        self._label(f"正在生成 {kind} 配对文件…", x + 24, y + 18, w - 48, 24, p["accent"], 16, True)
        cy = y + 46
        for i, (line, hh) in enumerate(zip(lines, heights)):
            last = i == len(lines) - 1
            self._label(("▶ " if last else "✓ ") + line, x + 30, cy, w - 60, hh,
                        p["text"] if last else p["sub"], 13, bold=last, wrap=True)
            cy += hh + 6
        return y + h

    def _ipair_result(self, r, x, y, w) -> float:
        p = self.p
        kind = str(r.get("kind") or self.ipair.busy_kind or "rp")
        if not r.get("ok"):
            text = str(r.get("message") or "配对没有完成")
            th = self._wrapped_height(text, w - 48, 13)
            h = 18 + 30 + th + 14 + 36 + 20
            self._card(x, y, w, h)
            self._label("没有生成配对文件", x + 24, y + 18, w - 48, 26, p["red"], 17, True)
            self._label(text, x + 24, y + 50, w - 48, th, p["sub"], 13, wrap=True, selectable=True)
            udid = str(((r.get("device") or {}) if isinstance(r.get("device"), dict) else {}).get("udid")
                        or getattr(self, "ipair_udid", ""))
            items = [("关闭", "normal", self.ipair_clear, True)]
            if udid:
                items.insert(0, ("再试一次", "primary", lambda: self.ipair_make(udid, getattr(self, "ipair_kind", "rp")), True))
                if getattr(self, "ipair_kind", "rp") == "rp":
                    items.insert(1, ("改生成 lockdown 文件（备用）", "normal", lambda: self.ipair_make(udid, "lockdown"), True))
            self._flow(items, x + 24, y + 50 + th + 14, w - 48)
            return y + h
        device = r.get("device") if isinstance(r.get("device"), dict) else {}
        path = str(r.get("path") or "")
        copied = bool(path) and self.ipair_copied == path
        steps = ip.next_steps(kind, device, copied=copied)
        dev_text, dkey = ip.developer_mode_text(device)
        warn = dkey == "warn"
        step_h = [self._wrapped_height(f"{i}. {s}", w - 60, 13) for i, s in enumerate(steps, 1)]
        dev_h = self._wrapped_height(dev_text, w - 48, 13) if warn else 0
        h = 18 + 30 + 22 + 22 + (dev_h + 10 if warn else 0) + 12 + 36 + 18 + 22 + sum(s + 6 for s in step_h) + 16
        self._card(x, y, w, h)
        self._label("配对文件已生成：" + ip.describe(device), x + 24, y + 18, w - 48, 26, p["green"], 17, True)
        cy = y + 48
        self._label(str(r.get("message") or ""), x + 24, cy, w - 48, 20, p["sub"], 13)
        cy += 22
        self._label(path, x + 24, cy, w - 48, 20, p["hint"], 12, selectable=True)
        cy += 22
        if warn:
            self._label(dev_text, x + 24, cy, w - 48, dev_h, p["amber"], 13, bold=True, wrap=True)
            cy += dev_h + 10
        cy += 12
        self._flow([("已拷贝，可再拷贝一次" if copied else "拷贝到剪贴板", "primary", lambda: self.ipair_copy(path), True),
                    ("隔空投送…", "normal", lambda: self.ipair_airdrop(path), True),
                    ("在访达中显示", "normal", lambda: self.ipair_reveal(path), True),
                    ("另存为…", "normal", lambda: self.ipair_save_as(path), True),
                    ("删除这个文件", "danger", lambda: self.ipair_delete(path), True)], x + 24, cy, w - 48)
        cy += 36 + 18
        self._label("接下来在 " + ip.device_word(device) + " 上：", x + 24, cy, w - 48, 20, p["text"], 14, True)
        cy += 22
        for i, (s, sh) in enumerate(zip(steps, step_h), 1):
            self._label(f"{i}. {s}", x + 30, cy, w - 60, sh, p["text"], 13, wrap=True)
            cy += sh + 6
        return max(y + h, cy + 10)

    # iPad/iPhone 配对: actions
    def ipair_refresh(self) -> None:
        self.ipair_last = 0.0
        self.refresh_now()

    def ipair_clear(self) -> None:
        self.ipair.clear_result()
        self.rebuild(keep_scroll=False)

    def _ipair_refresh_bg(self) -> None:
        """Background: list the USB devices, then redraw with the new list."""
        try:
            self.ipair.refresh()
        except Exception as exc:
            sys.stderr.write(f"ipair refresh: {exc!r}\n")
        helper = _K.get("AppHelper")
        if helper is not None:
            helper.callAfter(self.refresh_now)

    def ipair_make(self, udid: str, kind: str) -> None:
        if self.ipair.busy:
            self.set_notice("上一份配对文件还在生成，请稍候。")
            return
        self.ipair_udid, self.ipair_kind, self.ipair_copied = udid, kind, ""
        title = f"给 iPad/iPhone 配对：{ip.KIND_LABEL.get(kind, kind)}"

        def steps():
            r = self.ipair.pair(udid, kind, log=self.append_output)
            if r.get("ok"):
                ds.log_action(self.state, f"给 iPad/iPhone 配对：已生成 {kind} 文件（UDID {udid}）")
            else:
                ds.log_action(self.state, f"给 iPad/iPhone 配对失败（{r.get('error_code')}）")
                raise RuntimeError(r.get("message") or "配对没有完成")
        self.run_task(title, steps, after=lambda: self.rebuild(keep_scroll=False))
        self.rebuild(keep_scroll=False)

    def ipair_copy(self, path: str) -> None:
        try:
            text = ip.clipboard_text(Path(path))
            ak = _K["AppKit"]
            board = ak.NSPasteboard.generalPasteboard()
            board.clearContents()
            board.setString_forType_(text, ak.NSPasteboardTypeString)
        except Exception as exc:
            self.set_notice(f"没能拷贝到剪贴板：{exc}", "error")
            return
        self.ipair_copied, self.ipair_clip = path, text
        self.set_notice("配对已拷贝：在 iPad/iPhone 的 Muse Gadget 里「导入 › 从剪贴板粘贴」（通用剪贴板约 2 分钟内有效）", "success", 20)
        self.rebuild(keep_scroll=True)

    def ipair_reveal(self, path: str) -> None:
        if not Path(path).exists():
            self.set_notice("文件已经不在了，请重新生成。", "warning")
            return
        subprocess.Popen(["open", "-R", path])

    def ipair_airdrop(self, path: str) -> None:
        if not Path(path).exists():
            self.set_notice("文件已经不在了，请重新生成。", "warning")
            return
        try:
            ak = _K["AppKit"]
            name = getattr(ak, "NSSharingServiceNameSendViaAirDrop", "com.apple.share.AirDrop.send")
            service = ak.NSSharingService.sharingServiceNamed_(name)
            items = [_K["Foundation"].NSURL.fileURLWithPath_(path)]
            if service is None or not service.canPerformWithItems_(items):
                raise RuntimeError("这台 Mac 现在不能隔空投送（蓝牙 / Wi-Fi 关着，或硬件不支持）")
            service.performWithItems_(items)
        except Exception as exc:
            self.set_notice(f"隔空投送不可用：{exc}。可以用「拷贝到剪贴板」或「在访达中显示」。", "warning", 15)

    def ipair_save_as(self, path: str) -> None:
        src = Path(path)
        if not src.exists():
            self.set_notice("文件已经不在了，请重新生成。", "warning")
            return
        ak = _K["AppKit"]
        panel = ak.NSSavePanel.savePanel()
        panel.setNameFieldStringValue_(src.name)
        panel.setMessage_("配对文件等于这台设备的钥匙：请存到私密位置")
        if panel.runModal() != getattr(ak, "NSModalResponseOK", 1):
            return
        target = Path(str(panel.URL().path()))
        try:
            # Private from the first byte (a copy then chmod left it 0644 for a moment).
            data = src.read_bytes()
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as out:
                os.fchmod(out.fileno(), 0o600)
                out.write(data)
        except OSError as exc:
            self.set_notice(f"没能另存：{exc}", "error")
            return
        self.set_notice(f"已另存到 {target}", "success", 12)

    def ipair_delete(self, path: str) -> None:
        if not self.confirm("删除配对文件", f"删除这个文件吗？\n{path}\n\n已经导入到设备的配对不受影响。", "删除"):
            return
        try:
            Path(path).unlink()
        except FileNotFoundError:
            pass
        except OSError as exc:
            self.set_notice(f"没能删除：{exc}", "error")
            return
        if self.ipair_copied == path and getattr(self, "ipair_clip", ""):
            self._clear_clipboard_if(self.ipair_clip)     # the deleted key does not stay on the clipboard
            self.ipair_clip = ""
        self.ipair.clear_result()
        self.set_notice("配对文件已删除。", "success")
        self.rebuild(keep_scroll=False)

    # 设置
    def build_settings(self, width) -> float:
        p, snap = self.p, self.snap
        y = self._heading(width, "设置", "外观、启动方式、网络代理、日志与高级选项")
        w, x, gap = width - PAD * 2, PAD, 16
        # 外观
        h = 150
        self._card(x, y, w, h)
        self._label("外观", x + 22, y + 18, w - 44, 24, p["text"], 16, True)
        self._label("主题色", x + 22, y + 52, 120, 18, p["sub"], 12)
        cell = 42
        for i, (name, *_rest) in enumerate(ds.ACCENTS):
            sx = x + 22 + i * cell
            selected = i == self.settings.accent
            self._make_button(self.doc, str(i), sx, y + 76, 34, 34, "swatch", lambda i=i: self.set_accent(i),
                              selected=selected, accessible=f"主题色 {name}" + ("（已选）" if selected else ""))
            self._label(name, sx - 5, y + 114, 44, 18, p["text"] if selected else p["hint"], 12, selected,
                        align="center")
        mode_x = x + 22 + len(ds.ACCENTS) * cell + 20
        self._view(mode_x - 14, y + 56, 1, 76, lambda v, b: _round_rect(((0, 0), (1, b.size.height)), 0, fill=p["line"]))
        self._label("背景", mode_x, y + 52, 120, 18, p["sub"], 12)
        mode_w = max(64, (x + w - 22 - mode_x - 12) / 3)
        for i, name in enumerate(ds.MODE_NAMES):
            self._make_button(self.doc, name, mode_x + i * (mode_w + 6), y + 78, mode_w, 34, "segment",
                              lambda i=i: self.set_mode(i), selected=self.settings.mode == i,
                              accessible="背景 " + name)
        y += h + gap
        # 启动方式
        top = y
        installing = ds.find_pending(self.pending, "autostart")
        removing = ds.find_pending(self.pending, "remove_autostart")
        busy = bool(installing or removing)
        line, lkey = ds.startup_line(snap.launch_agent)
        start_card = self._card(x, top, w, 10)          # first, so it stays behind; sized below
        self._label("启动方式", x + 22, top + 18, w - 44, 24, p["text"], 16, True)
        self._label(line, x + 22, top + 50, w - 44, 20, p[lkey], 13, True)
        h1 = self._flow([
            ("安装中…" if installing else "安装登录自启（推荐）", "primary", self.install_login, not busy and not snap.launch_agent),
            ("卸载中…" if removing else "卸载登录自启", "normal", self.remove_login, snap.launch_agent and not busy),
        ], x + 22, top + 82, w - 44)
        sep = top + 82 + h1 + 20
        self._hline(x + 22, sep, w - 44)
        self._label("前台诊断", x + 22, sep + 14, w - 44, 20, p["text"], 14, True)
        self._label("在终端窗口里运行守护进程，便于查看实时输出；关闭窗口即停止。已在运行时需先停止。",
                    x + 22, sep + 38, w - 44, 20, p["sub"], 12)
        h2 = self._flow([("前台启动", "normal", self.start_foreground, not snap.running)], x + 22, sep + 72, w - 44)
        bottom = sep + 72 + h2 + 22
        start_card.setFrame_(_K["AppKit"].NSMakeRect(x, top, w, bottom - top))
        y = bottom + gap
        # 网络代理与中转
        net = ds.network_summary(self.program)
        h = 180
        self._card(x, y, w, h)
        self._label("网络代理与中转", x + 22, y + 18, w - 44, 24, p["text"], 16, True)
        self._label("当前使用：" + net["in_use"], x + 22, y + 50, w - 44, 20,
                    p["accent"] if net["proxy_set"] or net["relay_set"] else p["sub"], 13, True)
        self._label("代理：" + net["proxy"], x + 22, y + 74, w - 44, 20, p["text"] if net["proxy_set"] else p["sub"], 13, True)
        self._label("中转：" + net["relay"], x + 22, y + 98, w - 44, 20, p["text"] if net["relay_set"] else p["sub"], 13, True)
        self._make_button(self.doc, "编辑代理和中转", x + 22, y + 128, 150, 36, "normal", self.edit_network)
        y += h + gap
        # 操作提示
        h = 194
        self._card(x, y, w, h)
        self._label("操作提示", x + 22, y + 18, w - 44, 24, p["text"], 16, True)
        hints = [item for item in ds.OPTION_LABELS if item[0] not in ds.MEDIA_OPTION_KEYS]   # 摄像头/麦克风: 权限 card
        for i, (key, label, name) in enumerate(hints):
            on = ds.read_option(self.state, key)
            self._make_button(self.doc, label, x + 22, y + 52 + i * 36, w - 44, 30, "check",
                              lambda key=key, name=name: self.toggle_option(key, name), selected=on,
                              accessible=label + ("（已开启）" if on else "（已关闭）"))
        self._label("改动立即生效，不用重启守护进程。", x + 22, y + 162, w - 44, 20, p["hint"], 12)
        y += h + gap
        # 日志与文件
        logs = ds.log_paths(self.state)
        from musegadget import commands
        paths = (("运行日志", logs["run"], True), ("操作日志", logs["action"], True),
                 ("状态目录", self.state, False), ("命令目录", commands.commands_dir(self.state), False))
        top = y
        card = self._card(x, top, w, 10)
        self._label("日志与文件", x + 22, top + 18, w - 44, 24, p["text"], 16, True)
        for i, (name, path, sized) in enumerate(paths):
            size = f"  （{ds.file_size_text(path)}）" if sized else ""
            self._label(name, x + 22, top + 50 + i * 24, 80, 20, p["hint"], 12)
            self._label(str(path) + size, x + 104, top + 50 + i * 24, w - 126, 20, p["sub"], 12, selectable=True)
        bh = self._flow([
            ("打开运行日志", "normal", self.open_run_log, True), ("清除运行日志", "normal", self.clear_run_log, True),
            ("打开操作日志", "normal", self.open_action_log, True), ("清除操作日志", "normal", self.clear_action_log, True),
            ("打开状态目录", "normal", lambda: self.open_folder(self.state), True),
            ("自定义命令文件夹", "normal", lambda: self.open_folder(commands.commands_dir(self.state)), True),
        ], x + 22, top + 50 + len(paths) * 24 + 12, w - 44)
        bottom = top + 50 + len(paths) * 24 + 12 + bh + 20
        card.setFrame_(_K["AppKit"].NSMakeRect(x, top, w, bottom - top))
        y = bottom + gap
        # 高级
        rows = (("数字管理菜单", "在终端里打开 muse-gadget-mac.sh 菜单，包含全部操作。", "打开菜单", self.open_menu),
                ("退出 Muse Gadget", "关闭控制面板和菜单栏图标，不会停止守护进程。", "退出", self.quit_app),
                ("完全退出", "同时停止守护进程和指示器，之后才能替换或删除 App；登录项下次登录照常启动。",
                 "完全退出", self.quit_all))
        row_h = 64
        h = 18 + 32 + len(rows) * row_h + 8
        self._card(x, y, w, h)
        self._label("高级", x + 22, y + 18, w - 44, 24, p["text"], 16, True)
        for i, (title, desc, button, fn) in enumerate(rows):
            ry = y + 50 + i * row_h
            self._hline(x + 22, ry, w - 44)
            self._label(title, x + 22, ry + 12, w - 200, 22, p["text"], 14, True)
            self._label(desc, x + 22, ry + 34, w - 200, 20, p["sub"], 12)
            self._make_button(self.doc, button, x + w - 22 - 112, ry + 14, 112, 36, "normal", fn,
                              accessible=f"{button}（{title}）")
        return y + h + 28

    # -- output panel (pairing and daemon actions) --------------------------------------------------
    def _paint_output(self, view, bounds) -> None:
        p = self.p
        w, h = bounds.size.width, bounds.size.height
        _round_rect(((0, 0), (w, h)), 0, fill=p["card"])
        _round_rect(((0, 0), (w, 1)), 0, fill=p["line"])
        _draw_text(self.output_title, ((20, 10), (w - 460, 24)), p["text"], 15, True)
        _draw_text(self.output_status, ((20, 36), (w - 460, 20)), p["accent"], 12, True)
        _round_rect(((14, 58), (w - 28, h - 66)), 8, fill=p["bg"], stroke=p["line"])

    def _layout_output_buttons(self) -> None:
        for v in self.out_buttons:
            v.removeFromSuperview()
        self.out_buttons = []
        if not self.output_open:
            return
        w = self.out_panel.bounds().size.width
        buttons = []
        if self.output_kind == "pair" and self.pair_active:
            phase = getattr(self.host.pairing, "phase", "")
            buttons = [("确认配对", "primary", self.confirm_pairing, phase == "confirm"),
                       ("取消配对", "normal", self.cancel_pairing, True)]
        else:
            buttons = [("清空", "normal", self.clear_output, True), ("收起", "normal", self.close_output, True)]
        x = w - 20
        for label, style, fn, enabled in reversed(buttons):
            bw = max(96.0, _text_width(label, 13, True) + 36)
            x -= bw
            self.out_buttons.append(self._make_button(self.out_panel, label, x, 12, bw, 34, style, fn, enabled))
            x -= 10

    def open_output(self, title: str, kind: str, status: str = "") -> None:
        self.output_title, self.output_kind, self.output_status = title, kind, status
        if not self.output_open:
            self.output_open = True
        self._layout_frame()
        self.rebuild(keep_scroll=True)

    def close_output(self) -> None:
        self.output_open = False
        self._layout_frame()
        self.rebuild(keep_scroll=True)

    def clear_output(self) -> None:
        self.out_text.setString_("")

    def set_output_status(self, text: str) -> None:
        self.output_status = text
        if self.window is not None:
            self.out_panel.setNeedsDisplay_(True)

    def append_output(self, line: str) -> None:
        """Any thread: one line for the output panel (shown on the next tick)."""
        with self.out_lock:
            self.out_queue.append(str(line).rstrip("\n"))

    def _flush_output(self) -> None:
        with self.out_lock:
            lines, self.out_queue = self.out_queue, []
        if not lines or self.window is None:
            return
        ak = _K["AppKit"]
        storage = self.out_text.textStorage()
        attrs = {ak.NSFontAttributeName: ak.NSFont.userFixedPitchFontOfSize_(11),
                 ak.NSForegroundColorAttributeName: _color(self.p["sub"])}
        storage.appendAttributedString_(ak.NSAttributedString.alloc().initWithString_attributes_(
            "\n".join(lines) + "\n", attrs))
        if storage.length() > 200000:
            storage.deleteCharactersInRange_((0, storage.length() - 150000))
        self.out_text.scrollRangeToVisible_((storage.length(), 0))

    def run_task(self, title: str, steps, after=None, tail: bool = False) -> None:
        """Run ``steps()`` (blocking work) on a thread with its lines in the output panel;
        ``tail``: then follow the daemon's logs for a while."""
        self.open_output(title, "task", "进行中…")
        self.append_output(f"$ {title}")
        ds.log_action(self.state, title)
        logs = [self.state / "windaemon.log", self.state / "app-daemon.log", self.state / "launchd.log"]
        sizes = {path: (path.stat().st_size if path.exists() else 0) for path in logs}

        def work():
            status = "完成"
            try:
                steps()
            except Exception as exc:
                status = f"失败：{exc}"
                self.append_output(f"失败：{exc}")
                ds.log_action(self.state, f"{title} 失败：{exc}")
            _K["AppHelper"].callAfter(self.set_output_status, status)
            if after is not None:
                _K["AppHelper"].callAfter(after)
            if tail:
                self._tail(sizes, 20.0)
            _K["AppHelper"].callAfter(self.refresh_now)
        threading.Thread(target=work, daemon=True).start()

    def _tail(self, sizes: dict, seconds: float) -> None:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            for path, offset in list(sizes.items()):
                try:
                    size = path.stat().st_size
                except OSError:
                    continue
                if size < offset:
                    offset = 0
                if size > offset:
                    with open(path, "rb") as stream:
                        stream.seek(offset)
                        chunk = stream.read(min(size - offset, 64 * 1024))
                    sizes[path] = offset + len(chunk)
                    for line in chunk.decode("utf-8", "replace").splitlines():
                        if line.strip():
                            self.append_output(f"[{path.name}] {line}")
            time.sleep(0.5)

    # -- daemon actions -------------------------------------------------------------------------------
    def _add_pending(self, action: str, start_target: bool) -> None:
        self.pending = [p for p in self.pending if p.action != action]
        self.pending.append(ds.Pending(action, start_target, time.monotonic(), time.time()))

    def _daemon_busy(self) -> bool:
        return bool(ds.find_pending(self.pending, "toggle") or ds.find_pending(self.pending, "restart"))

    def toggle_daemon(self) -> None:
        if self._daemon_busy() or self.snap is None:
            return
        if self.snap.running:
            if not self.confirm("确认停止守护进程", "停止守护进程会中断这台电脑与 Muse 的连接和远程控制。\n\n仍要停止吗？", "停止"):
                return
            self._add_pending("toggle", False)
            self.run_task("停止守护进程", self._stop_steps)
            self.rebuild()
        else:
            self.start_daemon()

    def _stop_steps(self) -> None:
        from macos.app import menubar
        pids = menubar.daemon_pids()
        self.append_output(f"正在停止：PID {', '.join(map(str, pids)) or '无'}" +
                           ("（launchd 用户代理）" if self.host.login_installed() else ""))
        code = self.host.stop_daemon()
        if code:
            self.append_output(f"launchctl bootout → {code}")
        for _ in range(20):
            if not menubar.daemon_pids():
                break
            time.sleep(0.5)
        left = menubar.daemon_pids()
        self.append_output("守护进程已退出。" if not left else f"还在运行：PID {', '.join(map(str, left))}")
        if left:
            raise RuntimeError("守护进程没有停下来")

    def _start_steps(self) -> None:
        self.append_output("经 launchd 启动（登录自启已安装）" if self.host.login_installed() else "作为本程序的子进程启动")
        self.host.launch_daemon()

    def start_daemon(self) -> None:
        if self._daemon_busy() or self.snap is None:
            return
        if not self.snap.accounts:
            self.set_notice("还没有配对的账号，请先在账号管理里配对。", "warning")
            return
        self._add_pending("toggle", True)
        self.run_task("启动守护进程", self._start_steps, tail=True)
        self.rebuild()

    def restart_daemon(self, start_if_stopped: bool = True) -> None:
        """Apply a configuration change: restart when running, start when stopped (if asked)."""
        if self._daemon_busy() or self.snap is None:
            return
        if not self.snap.running:
            if start_if_stopped:
                self.start_daemon()
            return
        self._add_pending("restart", True)

        def steps():
            self._stop_steps()
            self._start_steps()
        self.run_task("重启守护进程", steps, tail=True)
        self.rebuild()

    def manual_refresh(self) -> None:
        self.set_notice("正在刷新状态…", "info", 2.5)
        self.refresh_now()

    def install_login(self) -> None:
        self._add_pending("autostart", True)

        def steps():
            code = self.host.install_login()
            self.append_output(f"launchctl bootstrap → {code}")
            if code:
                raise RuntimeError(f"launchctl 退出码 {code}")
        self.run_task("安装登录自启", steps, tail=True)
        self.rebuild()

    def remove_login(self) -> None:
        if not self.confirm("确认卸载登录自启", "卸载后，登录 Mac 时不再自动启动守护进程，正在运行的守护进程也会停止。\n\n确定卸载吗？", "卸载"):
            return
        self._add_pending("remove_autostart", False)

        def steps():
            code = self.host.remove_login()
            self.append_output(f"launchctl bootout → {code}")
            if code:
                raise RuntimeError(f"launchctl 退出码 {code}")
        self.run_task("卸载登录自启", steps)
        self.rebuild()

    def start_foreground(self) -> None:
        if self.snap and self.snap.running:
            self.set_notice("守护进程已在运行。前台启动前请先停止它，避免两个实例争用同一身份。", "warning")
            return
        from macos.app import menubar
        argv = [a for a in menubar.daemon_argv() if a != "--no-token-prompt"]
        self._open_command("foreground.command", ds.foreground_script(argv, self.program, self.state))

    def open_menu(self) -> None:
        app = os.environ.get("MUSEGADGET_APP", "") if getattr(sys, "frozen", False) else ""
        self._open_command("menu.command", ds.menu_script(self.program, app))

    def _open_command(self, name: str, script: str) -> None:
        path = self.state / name
        try:
            self.state.mkdir(parents=True, exist_ok=True)
            path.write_text(script, encoding="utf-8")
            os.chmod(path, 0o700)
            subprocess.Popen(["open", "-a", "Terminal", str(path)])
            ds.log_action(self.state, f"打开终端：{name}")
        except OSError as exc:
            self.set_notice(f"无法打开终端：{exc}", "error")

    def quit_app(self) -> None:
        _K["AppKit"].NSApplication.sharedApplication().terminate_(None)

    def quit_all(self) -> None:
        from macos.app import menubar
        menubar.stop_everything()
        self.quit_app()

    # -- permissions --------------------------------------------------------------------------------
    def request_permission(self, key: str) -> None:
        from musegadget.platforms.macos import macsession
        if key == "screen":
            macsession.prompt_screen_recording()
        elif key == "accessibility":
            macsession.prompt_accessibility()
        elif key == "bluetooth":
            try:
                import CoreBluetooth
                self.bt_probe = CoreBluetooth.CBCentralManager.alloc().initWithDelegate_queue_options_(None, None, None)
            except Exception as exc:
                self.set_notice(f"无法请求蓝牙权限：{exc}", "error")
                return
        elif key in ds.MEDIA_OPTION_FOR:
            if not self._request_media(key):
                return
        ds.log_action(self.state, f"请求权限：{key}")
        self.set_notice("已请求权限。系统没有弹窗时，点“打开设置”手动打开开关，然后重新打开 Muse Gadget。", "info", 15)
        self.refresh_now()

    def _request_media(self, key: str) -> bool:
        """macOS's camera / microphone prompt (AVCaptureDevice); the answer refreshes the card."""
        try:
            def answered(granted):
                _K["AppHelper"].callAfter(self.refresh_now)
            _av_capture_device().requestAccessForMediaType_completionHandler_(AV_MEDIA_TYPES[key], answered)
        except Exception as exc:
            self.set_notice(f"无法请求{'摄像头' if key == 'camera' else '麦克风'}权限：{exc}", "error")
            return False
        return True

    def toggle_media(self, key: str) -> None:
        """「允许 Muse 使用」 in the 摄像头 / 麦克风 row; turning it on asks macOS first if it never has."""
        option = ds.MEDIA_OPTION_FOR[key]
        name = next(n for k, _label, n in ds.OPTION_LABELS if k == option)
        on = not ds.read_option(self.state, option)
        error = ds.save_option(self.state, option, on)
        if error:
            self.set_notice(error, "error")
            return
        ds.log_action(self.state, f"{name}：{'开启' if on else '关闭'}")
        if on and ds.media_can_request(self.media, key) and self._request_media(key):
            self.set_notice(f"{name}：已开启。请在 macOS 弹窗里点“允许”。", "success", 10)
        elif on and self.media.get(key) in (1, 2):
            self.set_notice(f"{name}：已开启，但 macOS 还没允许：点“打开设置”打开 Muse Gadget 的开关。", "info", 12)
        else:
            self.set_notice(ds.toggle_option_notice(name, on), "success", 4)
        self.rebuild()

    def open_url(self, url: str) -> None:
        subprocess.Popen(["open", url])

    # -- appearance ---------------------------------------------------------------------------------
    def set_accent(self, index: int) -> None:
        self.settings.accent = index
        self.apply_theme()
        self.rebuild()

    def set_mode(self, mode: int) -> None:
        self.settings.mode = mode
        self.apply_theme()
        self.rebuild()

    def toggle_option(self, key: str, name: str) -> None:
        on = not ds.read_option(self.state, key)
        error = ds.save_option(self.state, key, on)
        if error:
            self.set_notice(error, "error")
            return
        self.set_notice(ds.toggle_option_notice(name, on), "success", 4)
        self.rebuild()

    # -- files --------------------------------------------------------------------------------------
    def _open_text(self, path: Path, placeholder: str, app: str = "") -> None:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            if not path.exists() or path.stat().st_size == 0:
                path.write_text(placeholder, encoding="utf-8")
        except OSError as exc:
            self.set_notice(f"无法创建或读取文件：{path}（{exc}）", "error")
            return
        subprocess.Popen(["open", "-a", app, str(path)] if app else ["open", "-t", str(path)])

    def open_run_log(self) -> None:
        self._open_text(ds.log_paths(self.state)["run"], "尚无守护进程日志。启动守护进程后，运行日志会追加到此文件。\n", "Console")

    def open_action_log(self) -> None:
        self._open_text(ds.log_paths(self.state)["action"], "尚无操作记录。控制面板执行的操作会记录到此文件。\n")

    def clear_run_log(self) -> None:
        path = ds.log_paths(self.state)["run"]
        if not self.confirm("清除运行日志", f"清空运行日志？\n\n{path}\n\n已有的记录会被删除，之后的新记录照常写入。", "清除"):
            return
        truncate, delete = ds.run_log_extras(self.state)
        ok = ds.clear_log(path, truncate, delete)
        self.set_notice("运行日志已清除。" if ok else "运行日志没有完全清除：文件可能被其他程序占用。", "success" if ok else "warning")
        self.rebuild()

    def clear_action_log(self) -> None:
        path = ds.log_paths(self.state)["action"]
        if not self.confirm("清除操作日志", f"清空操作日志？\n\n{path}\n\n已有的记录会被删除，之后的新记录照常写入。", "清除"):
            return
        ok = ds.clear_log(path, (), [path.with_name(path.name + ".old")])
        self.notice = ("操作日志已清除。" if ok else "操作日志没有完全清除：文件可能被其他程序占用。",
                       "success" if ok else "warning", time.monotonic() + 10)
        self.root.setNeedsDisplay_(True)
        self.rebuild()

    def open_folder(self, path: Path) -> None:
        try:
            Path(path).mkdir(parents=True, exist_ok=True)
            subprocess.Popen(["open", str(path)])
        except OSError as exc:
            self.set_notice(f"无法打开文件夹：{path}（{exc}）", "error")

    # -- dialogs ------------------------------------------------------------------------------------
    def confirm(self, title: str, text: str, ok: str, cancel: str = "取消") -> bool:
        ak = _classes()["AppKit"]
        alert = ak.NSAlert.alloc().init()
        alert.setAlertStyle_(ak.NSAlertStyleWarning)
        alert.setMessageText_(title)
        alert.setInformativeText_(text)
        alert.addButtonWithTitle_(ok)
        alert.addButtonWithTitle_(cancel)
        return alert.runModal() == ak.NSAlertFirstButtonReturn

    def info(self, title: str, text: str) -> None:
        ak = _classes()["AppKit"]
        alert = ak.NSAlert.alloc().init()
        alert.setMessageText_(title)
        alert.setInformativeText_(text)
        alert.addButtonWithTitle_("好")
        alert.runModal()

    def form(self, title: str, intro: str, fields: list, ok: str = "确定", validate=None, width: float = 440):
        """A modal form (NSAlert with the fields below its text). fields: dicts with kind
        text / secure / multiline / popup / check / note / button and label, value, hint,
        options, selected, checked, fn. ``validate(values)`` returns an error to show (the
        form stays open) or "". The values, or None when cancelled."""
        k = _classes()
        ak = k["AppKit"]
        view = k["MGView"].alloc().initWithFrame_(ak.NSMakeRect(0, 0, width, 10))
        controls, y, first, text_views = [], 0.0, None, {}
        for f in fields:
            kind = f["kind"]
            label = f.get("label", "")
            if label and kind not in ("check", "note", "button"):
                tf = ak.NSTextField.labelWithString_(label)
                tf.setFont_(_font(12, True))
                tf.setFrame_(ak.NSMakeRect(0, y, width, 18))
                view.addSubview_(tf)
                y += 20
            if kind in ("text", "secure"):
                cls = ak.NSSecureTextField if kind == "secure" else ak.NSTextField
                c = cls.alloc().initWithFrame_(ak.NSMakeRect(0, y, width, 24))
                c.setStringValue_(f.get("value", ""))
                c.setPlaceholderString_(f.get("hint", ""))
                y += 32
                first = first or c
            elif kind == "multiline":
                h = f.get("height", 110)
                c = ak.NSScrollView.alloc().initWithFrame_(ak.NSMakeRect(0, y, width, h))
                c.setHasVerticalScroller_(True)
                c.setBorderType_(ak.NSBezelBorder)
                tv = ak.NSTextView.alloc().initWithFrame_(ak.NSMakeRect(0, 0, width - 4, h))
                tv.setRichText_(False)
                for setter in ("setAutomaticQuoteSubstitutionEnabled_", "setAutomaticDashSubstitutionEnabled_",
                               "setAutomaticTextReplacementEnabled_", "setAutomaticSpellingCorrectionEnabled_"):
                    try:
                        getattr(tv, setter)(False)          # tokens and JSON must stay as typed
                    except Exception:
                        pass
                tv.setFont_(ak.NSFont.userFixedPitchFontOfSize_(12))
                tv.setVerticallyResizable_(True)
                tv.setHorizontallyResizable_(False)
                tv.setAutoresizingMask_(ak.NSViewWidthSizable)
                tv.textContainer().setWidthTracksTextView_(True)
                tv.setMaxSize_(ak.NSMakeSize(1e7, 1e7))
                tv.setString_(f.get("value", ""))
                c.setDocumentView_(tv)
                text_views[len(controls)] = tv
                y += h + 8
                first = first or tv
            elif kind == "popup":
                c = ak.NSPopUpButton.alloc().initWithFrame_pullsDown_(ak.NSMakeRect(0, y, width, 26), False)
                for option in f.get("options", []):
                    c.menu().addItem_(ak.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(option, None, ""))
                if f.get("options"):
                    c.selectItemAtIndex_(max(0, min(f.get("selected", 0), len(f["options"]) - 1)))
                y += 34
            elif kind == "check":
                c = ak.NSButton.alloc().initWithFrame_(ak.NSMakeRect(0, y, width, 22))
                c.setButtonType_(getattr(ak, "NSButtonTypeSwitch", 3))
                c.setTitle_(label)
                c.setState_(1 if f.get("checked") else 0)
                y += 28
            elif kind == "note":
                nh = self._wrapped_height(label, width, 11) + 2
                c = ak.NSTextField.wrappingLabelWithString_(label)
                c.setFont_(_font(11))
                c.setTextColor_(ak.NSColor.secondaryLabelColor())
                c.setFrame_(ak.NSMakeRect(0, y, width, nh))
                y += nh + 8
            elif kind == "button":
                c = ak.NSButton.alloc().initWithFrame_(ak.NSMakeRect(0, y, min(width, _text_width(label, 13) + 40), 28))
                c.setBezelStyle_(getattr(ak, "NSBezelStyleRounded", 1))
                c.setTitle_(label)
                c.setTarget_(self._target(f["fn"], page=False))
                c.setAction_("fire:")
                y += 36
            else:
                raise ValueError(kind)
            view.addSubview_(c)
            controls.append(c)
        view.setFrame_(ak.NSMakeRect(0, 0, width, max(1.0, y)))
        error = ""
        while True:
            alert = ak.NSAlert.alloc().init()
            alert.setMessageText_(title)
            alert.setInformativeText_(intro + (f"\n\n⚠️ {error}" if error else ""))
            alert.addButtonWithTitle_(ok)
            alert.addButtonWithTitle_("取消")
            alert.setAccessoryView_(view)
            alert.layout()
            if first is not None:
                alert.window().setInitialFirstResponder_(first)
            if alert.runModal() != ak.NSAlertFirstButtonReturn:
                return None
            values = []
            for i, (f, c) in enumerate(zip(fields, controls)):
                kind = f["kind"]
                if kind in ("text", "secure"):
                    values.append(str(c.stringValue()))
                elif kind == "multiline":
                    values.append(str(text_views[i].string()))
                elif kind == "popup":
                    values.append(int(c.indexOfSelectedItem()))
                elif kind == "check":
                    values.append(c.state() == 1)
                else:
                    values.append(None)
            error = validate(values) if validate else ""
            if not error:
                return values

    # -- account actions ----------------------------------------------------------------------------
    def _accounts(self) -> list:
        return list(self.snap.accounts) if self.snap else []

    def _existing_accounts(self) -> list:
        """Paired accounts plus ones with only an SDK token (delete, export, replace)."""
        return ds.existing_accounts(self.state, self._accounts())

    def _primary_index(self, accounts: list) -> int:
        return next((i for i, a in enumerate(accounts) if a.primary), 0)

    def pair(self, extra: bool, preset: str = "") -> None:
        if self.host.pairing is not None:
            self.set_notice("上一次配对还没结束。", "warning")
            self.open_output("配对中", "pair", ds.pair_status(self.host.pairing.phase))
            return
        from musegadget import config
        main_has_token = (not extra) and (self.state / config.SDK_TOKEN_FILE).is_file()
        running = bool(self.snap and self.snap.running)
        fields = []
        preset_has_token = extra and bool(preset) and ds.account_exists(self.state, preset)
        if extra:
            fields.append(dict(kind="text", label="账号名称（字母、数字、- 或 _）", hint="例如 work",
                               value=preset or ds.suggest_name(self.state)))
        fields.append(dict(kind="secure", label="SDK token（Muse App › 设置 › 设备 › 开发者模式）",
                           hint="留空则使用已保存的 token" if main_has_token or preset_has_token else "mgst_ 开头，共 48 位"))
        fields.append(dict(kind="check", checked=True,
                           label="配对成功后在后台重启守护进程，让账号立即上线" if running else "配对成功后在后台启动守护进程"))
        existing = [a.name for a in self._accounts()]
        intro = ("用另一个 Muse 账号控制这台 Mac。需要该账号的 SDK token，并用那个账号的手机 Muse App 添加设备。"
                 if extra else
                 "用这台 Mac 自带的蓝牙配对到你的 Muse 账号。请确认 Muse App 已打开开发者模式（设置 › 设备 › 开发者模式 › 允许社群设备）。")

        def validate(values):
            name = values[0] if extra else ""
            token = values[1 if extra else 0]
            resume = extra and ds.unfinished_account(self.state, name.strip())
            if extra and name.strip() != preset and not resume and ds.account_exists(self.state, name.strip()):
                return f"已经有叫 {name.strip()} 的账号了。要换它的配对，请用“替换配对”。"
            saved = main_has_token or (preset_has_token and name.strip() == preset) or resume
            return ds.check_pair_form(extra, name, token, saved, existing)
        values = self.form("添加 Muse 账号" if extra else "配对主账号", intro, fields, "开始配对", validate)
        if values is None:
            return
        account = values[0].strip() if extra else config.MAIN_ACCOUNT
        token = values[1 if extra else 0].strip()
        start_after = values[-1]
        state = config.account_dir(account, self.state)
        # A new account's folder made by this attempt goes again when the pairing fails, times
        # out or is cancelled, so the same name can simply be tried again (begin_pairing).
        made_here = extra and not state.exists()
        if not token:
            token = config.sdk_token(state, use_env=False) or ""
        else:
            from token_wizard import save_token
            save_token(state, token)
        self.out_text.setString_("")
        self.open_output("添加账号：配对中" if extra else "配对中", "pair", "正在准备…")
        ds.log_action(self.state, f"配对开始：{account}")
        try:
            name = self.host.begin_pairing(state, token, log_line=self.append_output, ui=True,
                                           start_after=start_after, made_here=made_here)
        except Exception as exc:
            self.set_output_status(f"配对没有开始：{exc}")
            self.append_output(f"配对没有开始：{exc}")
            self.set_notice("配对没有完成。", "warning", 15)
            return
        self.pair_active, self.pair_seen_phase, self.pair_account = True, "", account
        self.append_output(f"手机 Muse App › 添加设备 › 点「{name}」。10 分钟内有效。")
        self.append_output("App 要求确认时，点右上角的“确认配对”（相当于在设备上按一下）。")
        self._layout_output_buttons()

    def _follow_pairing(self) -> None:
        if not self.pair_active or self.window is None:
            return
        run_ = self.host.pairing
        if run_ is not None:
            phase = run_.phase
            if phase != self.pair_seen_phase:
                self.pair_seen_phase = phase
                self.set_output_status(ds.pair_status(phase))
                if phase == "confirm":
                    try:
                        _K["AppKit"].NSApplication.sharedApplication().requestUserAttention_(0)
                    except Exception:
                        pass
                self._layout_output_buttons()
            return
        # finished
        self.pair_active = False
        self.host.pair_ui = False
        result = self.host.pair_result
        extra = getattr(self, "pair_account", "main") != "main"
        if result == "paired":
            self.set_output_status("配对成功。")
            if self.host.pair_start_after:
                self.set_notice("账号已添加，正在后台启动守护进程。" if extra else "配对成功，正在后台启动守护进程。", "success")
            else:
                self.set_notice("配对成功。启动守护进程后账号即可上线。", "success", 15)
        elif result == "已取消配对。":
            self.set_output_status(result)
            self.set_notice(result, "info")
        else:
            self.set_output_status(f"配对失败：{result}")
            self.append_output(f"配对失败：{result}")
            self.set_notice("配对没有完成。", "warning", 15)
        self._layout_output_buttons()
        self.refresh_now()

    def confirm_pairing(self) -> None:
        run_ = self.host.pairing
        if run_ is not None and run_.confirm():
            self.set_output_status("已发送确认…")
            self.append_output("已确认，正在完成配对…")
        else:
            self.set_output_status("配对程序没有在等待确认。")

    def cancel_pairing(self) -> None:
        if self.host.pairing is None:
            return
        if not self.confirm("取消配对", "配对还没完成，确定取消吗？", "取消配对", "继续配对"):
            return
        self.set_output_status("正在取消…")
        self.host.cancel_pairing()

    def edit_primary(self) -> None:
        accounts = self._accounts()
        if len(accounts) < 2:
            self.set_notice("只有一个账号时不需要设置主账号。")
            return
        values = self.form("设置主账号", "主账号可以随时取得这台电脑的键鼠控制权。保存后几秒内生效，不需要重启守护进程。",
                           [dict(kind="popup", label="主账号", options=[a.choice() for a in accounts],
                                 selected=self._primary_index(accounts))], "保存",
                           lambda v: ds.save_primary(self.state, accounts[v[0]].name))
        if values is not None:
            self.set_notice(f"主账号已改为 {accounts[values[0]].choice()}，几秒内生效。", "success")
            self.refresh_now()

    def edit_note(self) -> None:
        accounts = self._accounts()
        if not accounts:
            self.set_notice("还没有可以备注的账号。")
            return
        index = 0
        if len(accounts) > 1:
            picked = self.form("账号备注", "选择要备注的账号。",
                               [dict(kind="popup", label="账号", options=[a.choice() for a in accounts],
                                     selected=self._primary_index(accounts))], "下一步")
            if picked is None:
                return
            index = picked[0]
        a = accounts[index]
        saved = {}

        def validate(values):
            text, error = ds.check_note(values[0])
            saved["note"] = text
            return error or ds.save_note(self.state, a.name, text)
        values = self.form(f"账号备注 · {a.label}",
                           "账号名字跟随它的 Muse（重名时自动加 1、2、3），备注显示在名字旁边，控制面板、菜单栏、Windows、Linux 菜单和安卓 App 都能看到。不影响配对，也不用重启守护进程。",
                           [dict(kind="text", label="备注（中文可以，最多 32 字，留空删除）", value=a.note,
                                 hint="例如 书房那台、公司号")], "保存", validate)
        if values is None:
            return
        note = saved.get("note", "")
        self.set_notice(f"已删除 {a.label} 的备注。" if not note else f"已给 {a.label} 备注：{note}。", "success")
        self.refresh_now()

    def edit_device(self) -> None:
        current = ds.read_device(self.state)
        running = bool(self.snap and self.snap.running)
        fields = [dict(kind="text", label="显示名称（中文可以，最多 64 字）", value=current["display_name"],
                       hint="默认：" + ds.machine_name()),
                  dict(kind="text", label="型号 ID（小写字母、数字和 -）", value=current["model_id"],
                       hint="默认：" + ds.DEFAULT_MODEL_ID),
                  dict(kind="text", label="型号名称（仅英文，不能含引号和反斜杠）", value=current["model_name"],
                       hint="默认：" + ds.DEFAULT_MODEL_NAME)]
        if self._accounts():
            fields.append(dict(kind="check", checked=True,
                               label="保存后在后台重启守护进程，让新名字立即生效" if running else "保存后在后台启动守护进程"))
        values = self.form("修改设备名称", "只改 Muse 里显示的名字，不改 Mac 系统的名字。留空表示使用默认值。", fields, "保存",
                           lambda v: ds.save_device(self.state, v[0], v[1], v[2]))
        if values is None:
            return
        apply = len(values) > 3 and values[3]
        self.set_notice("设备名称已保存，正在应用。" if apply else "设备名称已保存，下次启动守护进程时生效。", "success")
        if apply:
            self.restart_daemon()

    # -- 添加账号: how the account comes here; importing lives only here --------------------
    def add_account(self, extra: bool) -> None:
        clip = self._clipboard()
        options = ["粘贴或读取剪贴板（pairing.json 和 / 或 SDK token）", "选择文件（pairing.json、sdk_token）", "蓝牙配对"]
        fields = [dict(kind="popup", label="怎么添加", options=options,
                       selected=0 if ds.paste_parts(clip)[2] == "" else (2 if extra else 0))]
        values = self.form("添加 Muse 账号" if extra else "添加第一个 Muse 账号",
                           "另一台电脑、安卓或 iPhone 导出过这个账号的配对，就直接导入，不用重新配对；"
                           "否则用蓝牙配对（需要这个账号的 SDK token）。", fields, "下一步")
        if values is None:
            return
        if values[0] == 0:
            self.paste_import()
        elif values[0] == 1:
            self.import_files()
        else:
            self.pair(extra)

    def _clipboard(self) -> str:
        try:
            ak = _classes()["AppKit"]
            text = ak.NSPasteboard.generalPasteboard().stringForType_(ak.NSPasteboardTypeString)
            return str(text) if text is not None and len(text) < 65536 else ""
        except Exception:
            return ""

    def _clear_clipboard_if(self, text: str) -> None:
        """A pasted credential, once imported, does not stay on the clipboard (Universal
        Clipboard would hand it to the owner's other devices)."""
        held = self._clipboard()
        if held and held.strip() == (text or "").strip():
            try:
                _classes()["AppKit"].NSPasteboard.generalPasteboard().clearContents()
            except Exception:
                pass

    # -- 替换配对: an account already here takes another device's pairing.json, confirmed -----
    def replace_pairing(self) -> None:
        accounts = self._existing_accounts()
        if not accounts:
            self.set_notice("还没有账号。先“添加账号”。", "info")
            return
        fields = [dict(kind="popup", label="替换哪个账号的配对", options=[a.choice() for a in accounts],
                       selected=self._primary_index(accounts)),
                  dict(kind="popup", label="新的配对从哪里来", options=["粘贴或读取剪贴板", "选择 pairing.json 文件"])]
        values = self.form("替换配对", "用另一台设备导出的 pairing.json 替换这个账号现在的配对。这个账号会先断开，"
                                     "原来的配对被覆盖（SDK token 保留）。只想加一个新账号，请用“添加账号”。", fields, "下一步")
        if values is None:
            return
        account = accounts[values[0]]
        text, pasted = "", values[1] == 0
        if pasted:
            clip = self._clipboard()
            got = self.form("粘贴 pairing.json", f"替换 {account.choice()} 的配对。",
                            [dict(kind="multiline", label="pairing.json 的全部内容", height=160,
                                  value=clip if "node_id" in clip else "")], "下一步")
            if got is None:
                return
            text = got[0]
        else:
            ak = _classes()["AppKit"]
            panel = ak.NSOpenPanel.openPanel()
            panel.setAllowsMultipleSelection_(False)
            panel.setCanChooseDirectories_(False)
            panel.setMessage_("选择 pairing.json")
            if panel.runModal() != getattr(ak, "NSModalResponseOK", 1):
                return
            try:
                path = Path(str(panel.URLs()[0].path()))
                if path.stat().st_size > 1 << 20:
                    self.set_notice("文件太大，不是配对文件。", "error")
                    return
                text = path.read_text(encoding="utf-8-sig")
            except (OSError, UnicodeDecodeError, IndexError) as exc:
                self.set_notice(f"读不了这个文件：{exc}", "error")
                return
        json_text, token, error = ds.paste_parts(text)
        if error or not json_text:
            self.set_notice(error or "没有找到 pairing.json 的内容。换 SDK token 请重新蓝牙配对。", "error")
            return
        if not self.confirm("替换配对", f"确定替换 {account.choice()} 的配对吗？\n\n它会断开，原来的配对被覆盖，"
                                       "无法撤销（除非之前导出过）。", "替换"):
            return
        result = ds.replace_pairing(self.state, account.name, json_text)
        if "newer tokens" in result.get("error", "") and self.confirm(
                "仍要覆盖？", "这台 Mac 上这份配对的令牌比文件里的更新（令牌会轮换，旧令牌可能已经作废）。仍用文件覆盖吗？", "仍要覆盖"):
            result = ds.replace_pairing(self.state, account.name, json_text, force=True)
        if result.get("imported") != "pairing":
            self.set_notice("没有替换：" + ds.transfer_error(result.get("error", "")), "error", 15)
            return
        if pasted:
            self._clear_clipboard_if(text)
        ds.log_action(self.state, f"替换了 {account.name} 的配对")
        self.refresh_now()
        self.set_notice(f"已替换账号 {account.choice()} 的配对。", "success", 15)
        if self.snap and self.snap.running:
            self.restart_daemon()

    def import_files(self) -> None:
        ak = _classes()["AppKit"]
        panel = ak.NSOpenPanel.openPanel()
        panel.setAllowsMultipleSelection_(True)
        panel.setCanChooseFiles_(True)
        panel.setCanChooseDirectories_(False)
        panel.setMessage_("选择要导入的 pairing.json 和 sdk_token（可多选）")
        if panel.runModal() != getattr(ak, "NSModalResponseOK", 1):
            return
        paths = [Path(str(u.path())) for u in panel.URLs()]
        if paths:
            self._import_dialog(paths)

    def paste_import(self) -> None:
        self._import_dialog([])

    def _import_dialog(self, picked: list) -> None:
        paste = not picked
        accounts = self._accounts()
        has_main = any(a.name == "main" for a in accounts)
        # Always a new account: one already here is changed with 替换配对 (confirmed).
        options, ids = [], []
        if not has_main:
            options.append("main（主账号）")
            ids.append("main")
        options.append("新账号（在下面起名字）")
        ids.append("")
        running = bool(self.snap and self.snap.running)
        listing = "".join(f"\n•  {p.name}" for p in picked)
        intro = ("把另一台电脑或安卓手机导出的 pairing.json 全部内容和 SDK token 粘贴到下面（可以一起粘贴，也可以只粘其中一样），不用重新配对。导入后请在原设备上停用这个账号。"
                 if paste else "把从另一台电脑或安卓手机导出的配对导入到这台 Mac，不用重新配对。导入后请在原设备上停用这个账号。" + listing)
        fields = [dict(kind="popup", label="添加为", options=options, selected=0),
                  dict(kind="text", label="新账号名称（字母、数字、- 或 _）", hint="例如 work",
                       value=ds.suggest_name(self.state) if has_main else "")]
        clip = self._clipboard() if paste else ""
        if paste:
            fields.append(dict(kind="multiline", label="粘贴 pairing.json 内容和 / 或 SDK token（mgst_ 开头）", height=140,
                               value=clip if not ds.paste_parts(clip)[2] else ""))
        fields.append(dict(kind="check", checked=True,
                           label="导入后在后台重启守护进程，让账号立即上线" if running else "导入后在后台启动守护进程"))
        result = {"pairing": False, "token": False, "account": ""}
        existing = [a.name for a in accounts]

        def validate(values):
            account, error = ds.import_target_error(ids[values[0]], values[1], existing, self.state)
            if error:
                return error
            result["account"] = account
            if paste:
                json_text, token, error = ds.paste_parts(values[2])
                if error:
                    return error
                texts = [(name, text) for name, text in (("pairing.json", json_text), ("sdk_token", token)) if text]
            else:
                texts = []
                for path in picked:
                    try:
                        if path.stat().st_size > 1 << 20:
                            return f"{path.name}：文件太大，不是配对文件。"
                        texts.append((path.name, path.read_text(encoding="utf-8-sig")))
                    except (OSError, UnicodeDecodeError) as exc:
                        return f"{path.name}：无法读取（{exc}）"
            out = ds.import_texts(self.state, account, texts)
            problems = list(out["problems"])
            if out["older"]:
                names = "".join(f"\n•  {n}" for n in out["older"])
                ask = ("这台设备上这份配对的令牌比要导入的文件更新（令牌会轮换，旧令牌可能已经作废）：" + names +
                       "\n\n仍要用文件里的旧令牌覆盖吗？如果旧令牌已作废，账号会连不上，需要重新配对。")
                if self.confirm("仍要导入？", ask, "仍要导入"):
                    again = ds.import_texts(self.state, account, [t for t in texts if t[0] in out["older"]], force=True)
                    out["pairing"] |= again["pairing"]
                    out["token"] |= again["token"]
                    problems += again["problems"]
                else:
                    problems += [(n, ds.transfer_error("newer tokens for this pairing")) for n in out["older"]]
            result["pairing"] |= out["pairing"]
            result["token"] |= out["token"]
            ds.log_action(self.state, f"导入配对到 {account}：pairing={out['pairing']} token={out['token']}")
            if problems:
                done = ""
                if result["pairing"] or result["token"]:
                    done = "已导入：" + ("配对 " if result["pairing"] else "") + ("token" if result["token"] else "") + "\n"
                return done + "没有导入：" + "".join(f"\n{n}：{m}" for n, m in problems)
            return ""
        values = self.form("添加账号：粘贴导入" if paste else "添加账号：导入文件", intro, fields, "导入", validate, width=480)
        if paste and values is not None and (result["pairing"] or result["token"]):
            self._clear_clipboard_if(values[2])
        if values is None and not result["pairing"] and not result["token"]:
            return
        start = values[-1] if values is not None else False
        account = result["account"]
        self.refresh_now()
        if result["pairing"]:
            if start:
                self.set_notice(f"已导入账号 {account}，正在后台启动守护进程。", "success")
                if self.snap and self.snap.running:
                    self.restart_daemon()
                else:
                    self.pair_start_pending = True      # starts once the new account shows up
            else:
                self.set_notice(f"已导入账号 {account}。启动守护进程后即可上线。", "success", 15)
        elif result["token"]:
            self.set_notice(f"已保存账号 {account} 的 SDK token。", "info", 15)
            if self.confirm("添加账号", f"已为 {account} 保存 SDK token。现在用蓝牙配对它吗？", "蓝牙配对"):
                self.pair(account != "main", preset=account)

    def export_pairing(self) -> None:
        accounts = self._existing_accounts()
        if not accounts:
            self.set_notice("还没有可以导出的账号。")
            return
        fields = [dict(kind="popup", label="账号", options=[a.choice() for a in accounts],
                       selected=self._primary_index(accounts)),
                  dict(kind="check", checked=True, label="配对文件 pairing.json"),
                  dict(kind="check", checked=True, label="SDK token（新设备以后添加账号、重新配对时用）"),
                  dict(kind="check", checked=False, label="导出后让这台 Mac 停用这个账号（同一份配对不能两台设备同时在线）")]
        values = self.form("导出配对", "导出的文件可以在另一台电脑或安卓手机上“导入配对”，不用重新配对。文件里有这个账号的登录凭据，请像密码一样保管，不要发给别人。",
                           fields, "选择保存位置…",
                           lambda v: ds.export_check(self.state, accounts[v[0]].name, v[1], v[2]))
        if values is None:
            return
        a = accounts[values[0]]
        ak = _K["AppKit"]
        panel = ak.NSOpenPanel.openPanel()
        panel.setCanChooseFiles_(False)
        panel.setCanChooseDirectories_(True)
        panel.setCanCreateDirectories_(True)
        panel.setMessage_("选择导出到哪个文件夹（建议 U 盘或私密位置）")
        if panel.runModal() != getattr(ak, "NSModalResponseOK", 1):
            return
        folder = Path(str(panel.URLs()[0].path()))
        names = ds.export_names(a.name)
        jobs = [(kind, folder / names[kind]) for kind, want in (("pairing", values[1]), ("token", values[2])) if want]
        for _, path in jobs:
            if path.exists() and not self.confirm("导出配对", f"已存在：\n{path}\n\n覆盖它吗？", "覆盖"):
                return
        for kind, path in jobs:
            error = ds.export_account(self.state, a.name, kind, path)
            if error:
                self.info("导出配对", "导出失败：" + error)
                return
        ds.log_action(self.state, f"导出配对：{a.name} → {folder}")
        if values[3]:
            error = ds.forget_account(self.state, a.name)
            if error:
                self.info("导出配对", "文件已导出，但没能在本机停用这个账号：" + error)
            else:
                self.set_notice(f"已导出并在本机停用账号 {a.choice()}，正在重启守护进程。", "success", 15)
                self.restart_daemon(start_if_stopped=False)
                self.refresh_now()
                return
        self.set_notice(f"已导出账号 {a.choice()}。在新设备导入后，记得在这台 Mac 停用它。", "success", 15)
        subprocess.Popen(["open", str(folder)])

    def delete_account(self) -> None:
        accounts = self._existing_accounts()
        if not accounts:
            self.set_notice("没有可以删除的账号。")
            return
        running = bool(self.snap and self.snap.running)
        fields = [dict(kind="popup", label="要删除的账号", options=[a.choice() for a in accounts],
                       selected=len(accounts) - 1),
                  dict(kind="note", label="删除主账号时，主账号会自动交给列表里的下一个账号，不用重新设置。设备名称、日志、备注和其他账号都保留。想换设备用，可以先“导出配对”。"
                       + ("\n\n守护进程在运行：会先停止它、再删除，其他账号随后自动重新上线；没有账号了就保持停止。" if running else ""))]
        done = {}

        def validate(values):
            a = accounts[values[0]]
            question = f"确定从这台 Mac 删除账号 {a.choice()} 吗？\n\n它的配对和 SDK token 会被删除，无法撤销（除非之前导出过配对）。"
            if not self.confirm("删除账号", question, "删除"):
                return "已取消。"
            if running:     # deleted by the task below, with the daemon stopped
                done.update(account=a)
                return ""
            heir, error = ds.delete_account(self.state, a.name)
            if error:
                return f"删除失败：{error}"
            done.update(account=a, heir=heir)
            ds.log_action(self.state, f"删除账号：{a.name}" + (f"，主账号交给 {heir}" if heir else ""))
            return ""
        values = self.form("删除账号", "从这台 Mac 移除一个 Muse 账号：删除它的配对和 SDK token，这台 Mac 不再为它上线。Muse App 里的设备记录不会自动消失，需要在该账号的 App 里手动移除设备。以后想恢复，可以重新配对或导入之前导出的配对。",
                           fields, "删除", validate)
        if values is None or "account" not in done:
            return
        if running:
            self._delete_with_daemon_stopped(done["account"], accounts)
            return
        self.refresh_now()
        a, heir = done["account"], done.get("heir", "")
        self.set_notice(self._deleted_text(a, heir, accounts) + "。别忘了在 Muse App 里移除这台设备。", "success", 15)

    @staticmethod
    def _deleted_text(a, heir: str, accounts: list) -> str:
        heir_shown = next((b.label for b in accounts if b.name == heir), heir)
        return f"已删除账号 {a.choice()}" + (f"，主账号已切换到 {heir_shown}" if heir else "")

    def _delete_with_daemon_stopped(self, a, accounts: list) -> None:
        """Delete while the daemon runs: stop it first (so nothing of it still writes into the
        account's folder or keeps retrying it), delete, then start it again for the accounts
        left; with none left it stays stopped (a start would only fail with "not paired" again
        and again). Windows, Linux and the Terminal menu do the same."""
        remaining = [n for n in ds.paired_names(self.state) if n != a.name]
        if remaining:
            self._add_pending("restart", True)
        else:
            self._add_pending("toggle", False)
        outcome = {}

        def steps():
            self._stop_steps()          # raises when it did not stop: nothing is deleted then
            heir, error = ds.delete_account(self.state, a.name)
            if error:
                self.append_output(f"删除失败：{error}")
                if ds.paired_names(self.state):
                    self._start_steps()     # back as it was
                raise RuntimeError(f"删除失败：{error}")
            outcome.update(heir=heir)
            ds.log_action(self.state, f"删除账号：{a.name}" + (f"，主账号交给 {heir}" if heir else ""))
            self.append_output(f"已删除账号 {a.choice()}。")
            if ds.paired_names(self.state):
                self.append_output("重新启动守护进程，其余账号上线。")
                self._start_steps()
            else:
                outcome.update(last=True)
                self.append_output("没有账号了，守护进程保持停止。")

        def after():
            if "heir" not in outcome:
                self.set_notice(f"没有删除账号 {a.choice()}，详情见输出面板。", "error", 15)
                return
            text = self._deleted_text(a, outcome["heir"], accounts)
            self.set_notice(text + ("，没有账号了，守护进程已停止。" if outcome.get("last")
                                    else "，守护进程已重启。别忘了在 Muse App 里移除这台设备。"), "success", 15)
        self.run_task("删除账号", steps, after=after, tail=True)
        self.rebuild()

    # -- network ------------------------------------------------------------------------------------
    def edit_network(self) -> None:
        proxy_text = ds.read_text(self.program / "proxy.txt").replace("\r", "")
        relay = ds.relay_setting(self.program)
        running = bool(self.snap and self.snap.running)
        fields = [dict(kind="multiline", label="代理（可选）proxy.txt", value=proxy_text, height=90),
                  dict(kind="note", label=ds.PROXY_NOTE),
                  dict(kind="text", label="中转域名（可选，自备）", value=relay, hint="relay.example.com（留空走官方）"),
                  dict(kind="note", label=ds.RELAY_NOTE),
                  dict(kind="button", label="部署说明与代码", fn=self.relay_guide)]
        if self._accounts():
            fields.append(dict(kind="check", checked=True,
                               label="保存后在后台重启守护进程，让代理立即生效" if running else "保存后在后台启动守护进程"))
        values = self.form("编辑网络代理与中转", "代理和中转一起保存；两个都设时经代理连中转。", fields, "保存",
                           lambda v: ds.save_network(self.program, v[0], v[2]), width=480)
        if values is None:
            return
        apply = len(values) > 5 and values[5]
        ds.log_action(self.state, "保存代理和中转")
        self.set_notice("代理和中转已保存，正在应用。" if apply else "代理和中转已保存，下次启动守护进程时生效。", "success")
        self.rebuild()
        if apply:
            self.restart_daemon()

    def relay_guide(self) -> None:
        ak = _K["AppKit"]
        code = ds.read_text(self.program / "relay-worker" / "worker.js")
        footer = (f"\n\n代码来自 relay-worker/worker.js，{len(code)} 字符。" if code
                  else "\n\n程序里没有 Worker 代码（缺 relay-worker/worker.js）。")
        while True:
            alert = ak.NSAlert.alloc().init()
            alert.setMessageText_("部署自己的中转（Cloudflare Worker）")
            alert.setInformativeText_(ds.RELAY_GUIDE + footer)
            alert.addButtonWithTitle_("复制 Worker 代码")
            alert.addButtonWithTitle_("打开 Cloudflare")
            alert.addButtonWithTitle_("关闭")
            answer = alert.runModal()
            if answer == ak.NSAlertFirstButtonReturn:
                if code:
                    board = ak.NSPasteboard.generalPasteboard()
                    board.clearContents()
                    board.setString_forType_(code, ak.NSPasteboardTypeString)
                    footer = f"\n\n已复制 Worker 代码（{len(code)} 字符），到 Cloudflare 编辑器里全选后粘贴替换。"
                continue
            if answer == ak.NSAlertSecondButtonReturn:
                subprocess.Popen(["open", ds.CLOUDFLARE_DASH])
                footer = "\n\n已在浏览器打开 Cloudflare 控制台。"
                continue
            return
