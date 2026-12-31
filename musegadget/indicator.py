"""The on-screen indicator: "Muse 正在操作" and what it is doing, while it acts.

Platform-neutral logic; each platform supplies a backend with ``show(text)``,
``hide()``, ``set_enabled(bool)``, ``state()`` and ``capture_guard()``. Windows
has one (platforms/windows/indicator_win: a click-through overlay in its own
child process); Android installs one with ``set_backend`` (platforms/android/
droidindicator: an accessibility overlay drawn by the app); Linux X11 has one
(platforms/linux/xindicator: the same overlay drawn with python-xlib, hidden around
each screenshot); Wayland and iOS use ``NullBackend``.

When it shows and hides:

- The executor calls ``begin(command, params)`` / ``end(token)`` around every
  action command (``outcome.is_action``). Read-only commands (screen.capture,
  ui.tree, get_text...) never touch it.
- The overlay appears, or its text changes, on the action's first
  ``outcome.sending()``: right before input really goes out. An action refused
  before sending (guard, a person using the PC, bad params) shows nothing.
- When the last running action ends, it hides ``HIDE_DELAY_S`` later; an action
  starting meanwhile cancels that, so a run of actions keeps one steady overlay.
  A command that reads the screen meanwhile (the AI's screen.capture / ui.tree /
  browser.* between steps) restarts that wait (``touch``), so the overlay stays
  while the AI is still looking and thinking, and goes once it has been quiet for
  ``HIDE_DELAY_S``. Status and health polls do not restart it.
- device.wait_auth shows "Muse 在等你" for the length of the wait and hides it the
  moment the wait ends.
- The text names the command and its target (control name, window title, app),
  never what is typed: typing reads "输入文本（N 字）".
- ``indicator.enabled`` (options.json, default on) off: no backend is ever
  created (no window, no process). ``device.indicator {enabled}`` switches it
  at run time.

A backend failure never reaches the command: it is logged and the indicator
reports ``degraded``.
"""

from __future__ import annotations

import contextlib
import logging
import os
import sys
import threading
from urllib.parse import urlparse

from musegadget import options, outcome, textlen

log = logging.getLogger(__name__)

TITLE = "Muse 正在操作"
BUSY_MARK = "\x01busy"            # _shown while media holds the overlay
WAIT_TITLE = "Muse 在等你"          # device.wait_auth: the person's turn
HIDE_DELAY_S = 15.0                 # AI think time between steps is often 5-15 s
MAX_NAME = 32
OPTION = "indicator.enabled"

ON, OFF, DEGRADED = "on", "off", "degraded"


class IndicatorError(Exception):
    """device.indicator was called wrong (shown to Muse, no traceback)."""


# --- what the overlay says ---------------------------------------------------------

def _name(value) -> str:
    text = " ".join(str(value).split())
    return text if len(text) <= MAX_NAME else text[:MAX_NAME - 1] + "…"


def _quoted(value) -> str:
    return f"「{_name(value)}」" if value not in (None, "") else ""


def typed(text) -> str:
    """Typing: the length only, never the text."""
    return textlen.typing_label(str(text or ""))


def _host(url) -> str:
    try:
        return urlparse(str(url)).netloc or ""
    except ValueError:
        return ""


def _app_label(name) -> str:
    text = str(name or "")
    if "://" in text:
        return _host(text) or "网页"
    return os.path.basename(text.replace("\\", "/").rstrip("/")) or text


_SAFE_MODIFIERS = {"ctrl", "control", "alt", "win", "lwin", "rwin", "cmd", "super", "meta", "windows"}


def _keys_label(keys) -> str:
    """A shortcut by name (ctrl+s, enter); keys that could spell text only counted."""
    presses = [str(k) for k in keys] if isinstance(keys, (list, tuple)) else \
        [p for p in str(keys or "").split(",") if p.strip()] or [str(keys or "")]
    presses = [p.strip() for p in presses if p.strip()]

    def safe(press: str) -> bool:
        parts = [p.strip().lower() for p in press.split("+")]
        return len(parts[-1]) > 1 or any(p in _SAFE_MODIFIERS for p in parts[:-1])

    if presses and all(safe(p) for p in presses):
        return "按键 " + _name(", ".join(presses))
    return f"按键（{len(presses)} 次）"


_UI_ACT = {"click": "点击", "invoke": "点击", "toggle": "切换", "select": "选择",
           "expand": "展开", "collapse": "收起", "scroll_into_view": "滚动到",
           "focus": "聚焦", "hover": "悬停在"}
_MOUSE = {"click": "点击", "double": "双击", "right": "右键点击", "middle": "中键点击",
          "down": "按下鼠标", "up": "松开鼠标", "drag": "拖动", "scroll": "滚动",
          "move": "移动鼠标", "move_by": "移动鼠标"}
_WINDOW = {"focus": "切换到窗口", "minimize": "最小化", "maximize": "最大化", "restore": "还原窗口",
           "close": "关闭窗口", "move": "移动窗口", "topmost": "置顶窗口", "untopmost": "取消置顶"}


_TOUCH = {"tap": "点击", "double": "双击", "long": "长按", "swipe": "滑动", "drag": "拖动",
          "pinch": "缩放", "multi": "多指操作", "drag_collect": "多选拖动"}
_UI_ACT.update({k: v for k, v in {
    "long_click": "长按", "check": "勾选", "focus": "选中", "scroll_forward": "向后滚动",
    "scroll_backward": "向前滚动", "expand": "展开", "collapse": "收起", "dismiss": "关闭",
    "copy": "复制", "cut": "剪切", "paste": "粘贴", "show_on_screen": "滚动到", "clear": "清空输入框",
}.items() if k not in _UI_ACT})


def describe(command: str, params: dict | None) -> str:
    """One line for the overlay: the command and its target, no typed content."""
    p = params or {}
    action = str(p.get("action") or "").lower()
    if command == "ui.act":
        action = action or ("click" if p.get("find_text") else "")
        if action == "type":
            return typed(p.get("text"))
        if action == "set_value":
            return typed(p.get("value"))
        if action == "set_text":
            return typed(p.get("text"))
        target = p.get("name") or p.get("find_text") or p.get("automation_id") or \
            (f"#{p['ref']}" if p.get("ref") is not None else "")
        verb = "双击" if action == "click" and p.get("double") else _UI_ACT.get(action, "操作")
        return verb + _quoted(target)
    if command == "input.keyboard":
        if p.get("text"):
            return typed(p.get("text"))
        return _keys_label(p.get("keys"))
    if command == "input.mouse":
        verb = _MOUSE.get(action or "click", "操作鼠标")
        if p.get("window"):
            return verb + _quoted(p["window"])
        if p.get("ref") is not None:
            return verb + _quoted(f"#{p['ref']}")
        return verb
    if command == "input.touch":
        return _TOUCH.get(action or "tap", "触摸屏幕")
    if command == "input.post":
        if p.get("text"):
            return typed(p.get("text"))
        return "后台操作" + _quoted(p.get("window"))
    if command == "input.sequence":
        steps = p.get("steps")
        return f"执行操作序列（{len(steps)} 步）" if isinstance(steps, list) else "执行操作序列"
    if command == "routine.run":
        return "运行例程" + _quoted(p.get("name"))
    if command == "app.start":
        return "打开应用" + _quoted(_app_label(p.get("name")))
    if command == "clipboard.set":
        return "设置剪贴板"
    if command == "ui.window":
        return _WINDOW.get(action, "窗口操作") + _quoted(p.get("title") or p.get("exe") or p.get("hwnd"))
    if command == "browser.start":
        return "启动浏览器"
    if command == "browser.navigate":
        return "打开网页" + _quoted(_host(p.get("url")))
    if command == "browser.input":
        if p.get("text"):
            return typed(p.get("text"))
        return "操作网页"
    if command == "browser.eval":
        return "在网页中执行脚本"
    if command == "browser.dialog":
        return "处理网页对话框"
    if command == "browser.tabs":
        return "切换浏览器标签页"
    return command


# --- backends ------------------------------------------------------------------------

class NullBackend:
    """No overlay on this platform (Linux Wayland, iOS, no desktop): every call is a no-op."""

    supported = False

    def show(self, text: str) -> None:
        pass

    def hide(self) -> None:
        pass

    def set_enabled(self, on: bool) -> None:
        pass

    def state(self) -> str:
        return OFF

    def details(self) -> dict:
        return {}

    def capture_guard(self):
        return contextlib.nullcontext()

    def close(self) -> None:
        pass


class _Installed:
    """A backend a platform installed with ``set_backend`` (Android: show/hide only).
    A reply carrying ``degraded`` counts as a failure (the indicator reports degraded)."""

    supported = True

    def __init__(self, backend) -> None:
        self._b = backend
        self._state = ON

    def _check(self, reply) -> None:
        if isinstance(reply, dict) and reply.get("degraded"):
            self._state = DEGRADED
            raise IndicatorError(str(reply["degraded"])[:120])
        self._state = ON

    def show(self, text: str) -> None:
        self._check(self._b.show(text))

    def hide(self) -> None:
        self._check(self._b.hide())

    def set_enabled(self, on: bool) -> None:
        fn = getattr(self._b, "set_enabled", None)
        if fn:
            fn(on)

    def state(self) -> str:
        return self._state

    def details(self) -> dict:
        return {}

    def capture_guard(self):
        fn = getattr(self._b, "capture_guard", None)
        return fn() if fn else contextlib.nullcontext()

    def close(self) -> None:
        with contextlib.suppress(Exception):
            self._b.hide()


def platform_backend():
    """The backend for this OS (created only when the indicator first shows)."""
    if os.name == "nt":
        from musegadget.platforms.windows import indicator_win
        return indicator_win.WindowsIndicator()
    if sys.platform.startswith("linux") and _x11_desktop():
        from musegadget.platforms.linux import xindicator
        return xindicator.X11Indicator()
    if sys.platform == "darwin" and _mac_desktop():
        from musegadget.platforms.macos import mindicator
        return mindicator.MacIndicator()
    return NullBackend()


def _mac_desktop() -> bool:
    """A Mac with its GUI session (and AppKit to draw with)."""
    try:
        from musegadget.platforms.macos import macsession
        return macsession.desktop()
    except Exception:
        return False


def _x11_desktop() -> bool:
    """A Linux X11 desktop (Wayland and no desktop keep the null backend)."""
    try:
        from musegadget.platforms.linux import xsession
        return xsession.desktop() and xsession._wayland() is None and xsession._has_xlib()
    except Exception:
        return False


# Commands that read the screen (the AI looking between steps) keep a lingering
# overlay up; anything else (status/health polls, file and message commands) does not.
LOOKING_PREFIXES = ("screen.", "ui.", "browser.")


def looks_at_screen(command: str) -> bool:
    return isinstance(command, str) and command.startswith(LOOKING_PREFIXES)


def _show_titled(backend, text: str, title: str) -> None:
    """show() with another title where the backend takes one (Windows, Linux X11);
    else the title's sense goes in front of the text (Android draws its own heading)."""
    import inspect
    try:
        takes_title = "title" in inspect.signature(backend.show).parameters
    except (TypeError, ValueError):
        takes_title = False
    if takes_title:
        backend.show(text, title=title)
    else:
        backend.show(f"等你操作：{text}")


# --- the controller ------------------------------------------------------------------

class Indicator:
    def __init__(self, backend_factory=platform_backend, timer_factory=threading.Timer,
                 enabled=None) -> None:
        self._factory = backend_factory
        self._timer_factory = timer_factory
        self._enabled = enabled         # None: read options.json each time
        self._lock = threading.RLock()
        self._backend = None
        self._active = 0
        self._pending = ""              # what the newest running action is doing
        self._shown = ""                # what the overlay shows now ("" hidden)
        self._timer = None
        self._failed = ""

    # settings
    def enabled(self) -> bool:
        if self._enabled is not None:
            return self._enabled
        try:
            return options.flag(OPTION)
        except Exception:
            return True

    def set_enabled(self, on: bool, save: bool = True) -> dict:
        on = bool(on)
        if save:
            options.set(OPTION, on)
            if self._enabled is not None:
                self._enabled = on
        else:
            self._enabled = on
        with self._lock:
            if not on:
                self._cancel_timer()
                backend, self._backend = self._backend, None
                self._shown = ""
                if backend is not None:
                    self._safely(backend.close)
            elif self._backend is not None:
                self._safely(self._backend.set_enabled, True)
        return self.status()

    # the executor's hooks
    def begin(self, command: str, params: dict | None) -> bool:
        if not outcome.is_action(command, params):
            return False
        try:
            text = describe(command, params)
        except Exception:
            text = command
        with self._lock:
            self._active += 1
            self._pending = text
            self._cancel_timer()        # a run of actions keeps the overlay up
        return True

    def on_sending(self) -> None:
        """outcome.sending(): input is about to go out; show what is being done."""
        if not self._active:
            return
        with self._lock:
            if not self._active or not self._pending or self._pending == self._shown:
                return
            if not self.enabled():
                # Turned off in options.json (the GUI): close what an earlier show started.
                backend, self._backend = self._backend, None
                self._shown = ""    # nothing is on screen: turned on again, the same text shows
                if backend is not None:
                    self._safely(backend.close)
                return
            backend = self._get_backend()
            if backend is None:
                return
            text = self._pending
            if self._safely(backend.show, text):
                self._shown = text

    def end(self, token: bool) -> None:
        if not token:
            return
        with self._lock:
            self._active = max(0, self._active - 1)
            if self._active or not self._shown:
                if not self._active:
                    self._pending = ""
                return
            self._pending = ""
            self._start_hide_timer()

    def touch(self, command: str) -> None:
        """A command that reads the screen while the overlay lingers: start its hide
        wait again. Status and health polls (file.download_status, device.health...)
        are not the AI looking, so they leave the wait alone."""
        if not looks_at_screen(command):
            return
        with self._lock:
            if self._active or not self._shown or self._timer is None:
                return
            self._start_hide_timer()

    def _start_hide_timer(self) -> None:
        self._cancel_timer()
        timer = self._timer_factory(HIDE_DELAY_S, self._hide_if_idle)
        try:
            timer.daemon = True
        except AttributeError:
            pass
        self._timer = timer
        timer.start()

    @contextlib.contextmanager
    def waiting(self, reason: str):
        """device.wait_auth: "Muse 在等你 · reason" stays up until the wait ends."""
        with self._hold(reason, WAIT_TITLE):
            yield

    @contextlib.contextmanager
    def busy(self, text: str):
        """The camera or microphone in use (media): ``text`` stays up until it ends."""
        with self._hold(text, None):
            yield

    @contextlib.contextmanager
    def _hold(self, text: str, title: str | None):
        """Show ``text`` (under ``title``, else the usual heading) for the length of the block."""
        marker = (title or BUSY_MARK) + "\x00"
        with self._lock:
            self._active += 1
            self._cancel_timer()
            if self.enabled():
                backend = self._get_backend()
                if backend is not None:
                    if title:
                        shown = self._safely(_show_titled, backend, text, title)
                    else:
                        shown = self._safely(backend.show, text)
                    self._shown = marker + text if shown else self._shown
        try:
            yield
        finally:
            with self._lock:
                backend = self._backend
                if self._shown.startswith(marker) and backend is not None:
                    # Over: the text goes at once, or gives way to what an action
                    # running meanwhile is doing.
                    if self._active <= 1:
                        self._cancel_timer()
                        self._shown = ""
                        self._safely(backend.hide)
                    elif self._pending and self._safely(backend.show, self._pending):
                        self._shown = self._pending
                self.end(True)

    def _hide_if_idle(self) -> None:
        with self._lock:
            self._timer = None
            if self._active or not self._shown:
                return
            self._shown = ""
            if self._backend is not None:
                self._safely(self._backend.hide)

    # screen.capture
    @contextlib.contextmanager
    def capture_guard(self):
        """Around a screenshot: keeps the overlay out of it (the backend decides how)."""
        backend = self._backend
        if backend is None or not self._shown:
            yield
            return
        try:
            guard = backend.capture_guard()
            guard.__enter__()
        except Exception as exc:
            log.warning("indicator capture guard failed: %s", exc)
            yield
            return
        try:
            yield
        finally:
            with contextlib.suppress(Exception):
                guard.__exit__(None, None, None)

    def install(self, backend) -> None:
        installed = _Installed(backend)
        with self._lock:
            old, self._backend = self._backend, None
            self._factory = lambda: installed
            self._failed = ""
        if old is not None:
            self._safely(old.close)

    # health
    def status(self) -> dict:
        if not self.enabled():
            return {"enabled": False, "state": OFF}
        out = {"enabled": True, "visible": bool(self._shown)}
        backend = self._backend
        if self._failed:
            out["state"] = DEGRADED
            out["note"] = self._failed
        elif backend is None:
            supported = (os.name == "nt" or self._factory is not platform_backend
                         or (sys.platform.startswith("linux") and _x11_desktop())
                         or (sys.platform == "darwin" and _mac_desktop()))
            out["state"] = ON if supported else OFF
            if not supported:
                out["note"] = "no indicator on this platform yet"
        else:
            out["state"] = backend.state()
            with contextlib.suppress(Exception):
                out.update(backend.details())
        return out

    # internals
    def _get_backend(self):
        if self._backend is None:
            try:
                self._backend = self._factory()
            except Exception as exc:
                self._failed = f"indicator could not start: {type(exc).__name__}: {exc}"[:200]
                log.warning(self._failed)
                return None
        return self._backend

    def _cancel_timer(self) -> None:
        if self._timer is not None:
            with contextlib.suppress(Exception):
                self._timer.cancel()
            self._timer = None

    def _safely(self, fn, *args) -> bool:
        try:
            fn(*args)
            self._failed = ""
            return True
        except Exception as exc:        # never fails the command
            self._failed = f"indicator {getattr(fn, '__name__', 'call')} failed: {type(exc).__name__}"
            log.warning("%s: %s", self._failed, exc)
            return False


_default = Indicator()


def default() -> Indicator:
    return _default


def set_default(indicator: Indicator) -> Indicator:
    """Swap the process-wide indicator (tests); the old one back."""
    global _default
    old, _default = _default, indicator
    return old


def set_backend(backend) -> None:
    """A platform's own backend (an object with show(text) and hide()); created now,
    used from the next show."""
    _default.install(backend)


def begin(command: str, params: dict | None) -> bool:
    try:
        return _default.begin(command, params)
    except Exception:
        return False


def end(token: bool) -> None:
    with contextlib.suppress(Exception):
        _default.end(token)


def touch(command: str) -> None:
    with contextlib.suppress(Exception):
        _default.touch(command)


def _on_sending() -> None:
    _default.on_sending()


outcome.listeners.append(_on_sending)


def waiting(reason: str):
    """device.wait_auth: "Muse 在等你 · reason" on screen for the length of the wait."""
    return _default.waiting(reason)


def busy(text: str):
    """The camera or microphone in use: ``text`` on screen for the length of it."""
    return _default.busy(text)


def capture_guard():
    return _default.capture_guard()


def status() -> dict:
    try:
        return _default.status()
    except Exception as exc:
        return {"state": DEGRADED, "note": type(exc).__name__}


# --- device.indicator ----------------------------------------------------------------

SPECS = {
    "device.indicator": {
        "description": ("The on-screen overlay that shows a person at the device that Muse is acting and "
                        "what it does (never typed text; kept out of screen.capture). On by default. "
                        "Without enabled: its state (on/off/degraded)."),
        "required": {},
        "optional": {
            "enabled": {"type": "boolean", "description": "Turn the overlay on or off (kept)."},
        },
    },
}


def command(params: dict) -> dict:
    if "enabled" in params:
        if not isinstance(params["enabled"], bool):
            raise IndicatorError("enabled must be true or false")
        return _default.set_enabled(params["enabled"])
    return _default.status()


OPERATIONS = {"device.indicator": command}
