"""The on-screen indicator: while Muse acts on the device, a small overlay says so.

Platform-independent part. The interface every platform's overlay meets is
three calls: ``show(action_text)``, ``hide()``, ``set_enabled(bool)``; a
platform installs its drawing backend with ``set_backend`` (an object with
``show(text)`` and ``hide()``; Android: ``droidindicator``), and without one
nothing is drawn.

When: an action command starts -> shown with its one-line description (or the
line changed while it stays up); the last action ends -> hidden ``HIDE_AFTER_S``
later, unless another action starts first (no flicker between actions).
Read-only commands never show it. The line never holds what is typed: typing is
shown as 「输入文本（N 字）」 (``textlen``).

Setting: ``indicator.enabled`` (``indicator.json`` in the state folder,
default on; env ``MUSEGADGET_INDICATOR=0`` turns it off); off means no overlay
is ever created. ``device.indicator {enabled}`` switches it at run time and
says the state. ``status()`` is on / off / degraded (the backend failed: Muse
keeps working without the overlay) for device.health.
"""

from __future__ import annotations

import logging
import os
import threading

from musegadget import config, outcome, textlen

log = logging.getLogger(__name__)

HIDE_AFTER_S = 2.0
SETTINGS_FILE = "indicator.json"
ENV = "MUSEGADGET_INDICATOR"
TITLE = "Muse 正在操作"


class IndicatorError(ValueError):
    """device.indicator was given something it cannot take."""


# --- what an action is shown as ---------------------------------------------------

_TOUCH = {"tap": "点击", "double": "双击", "long": "长按", "swipe": "滑动", "drag": "拖动",
          "pinch": "缩放", "multi": "多指操作"}
_ACT = {"click": "点击", "long_click": "长按", "check": "勾选", "focus": "选中", "scroll_forward": "向后滚动",
        "scroll_backward": "向前滚动", "expand": "展开", "collapse": "收起", "dismiss": "关闭",
        "select": "选择", "copy": "复制", "cut": "剪切", "paste": "粘贴", "show_on_screen": "滚动到",
        "clear": "清空输入框"}
_KEYS = {"back": "返回", "home": "主页", "recents": "最近任务", "enter": "回车", "backspace": "删除",
         "delete": "删除", "notifications": "通知栏", "quick_settings": "快捷设置", "lock": "锁屏",
         "screenshot": "系统截图", "power": "电源菜单"}


def _short(name, limit: int = 24) -> str:
    text = " ".join(str(name or "").split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def describe(command: str, params: dict | None) -> str:
    """The one line an action is shown with: what it does and to what (a control's
    label, an app), never text being typed or put on the clipboard."""
    p = params if isinstance(params, dict) else {}
    if command == "input.keyboard":
        if isinstance(p.get("text"), str):
            return textlen.typing_label(p["text"])
        keys = p.get("keys")
        names = keys if isinstance(keys, list) else str(keys or "").split(",")
        shown = [_KEYS.get(str(k).strip().lower(), str(k).strip()) for k in names if str(k).strip()]
        return "按键 " + "、".join(_short(k, 12) for k in shown[:3]) if shown else "按键"
    if command == "input.touch":
        return _TOUCH.get(str(p.get("action") or "tap"), "触摸")
    if command == "ui.act":
        action = str(p.get("action") or "click")
        if action == "set_text":
            return textlen.typing_label(p.get("text") if isinstance(p.get("text"), str) else "")
        verb = _ACT.get(action, "操作")
        target = p.get("find_text")
        return f"{verb}『{_short(target)}』" if target not in (None, "") else verb
    if command == "app.start":
        name = p.get("name") or p.get("package")
        return f"打开应用『{_short(name)}』" if name else "打开链接"
    if command == "input.sequence":
        return "执行动作串"
    if command == "routine.run":
        return f"运行例程『{_short(p.get('name'))}』" if p.get("name") else "运行例程"
    if command == "clipboard.set":
        return "设置剪贴板"
    if command == "ui.window":
        return "切换窗口"
    if command == "input.mouse":
        return "鼠标操作"
    if command.startswith("browser."):
        return "操作浏览器"
    return "执行操作"


# --- the indicator ------------------------------------------------------------------

class Indicator:
    """show / hide / set_enabled over a platform backend; never raises into a command."""

    def __init__(self, backend=None, enabled: bool | None = None, timer=threading.Timer,
                 hide_after: float = HIDE_AFTER_S) -> None:
        self._backend = backend
        self._enabled = enabled
        self._timer_factory = timer
        self.hide_after = hide_after
        self._lock = threading.RLock()
        self._timer = None
        self._shown = ""            # the line on screen now ("" = hidden)
        self._active = 0            # actions running now
        self.degraded = ""          # why the backend failed last ("" = fine)

    # settings
    @property
    def enabled(self) -> bool:
        if self._enabled is None:
            self._enabled = load_enabled()
        return self._enabled

    def set_backend(self, backend) -> None:
        with self._lock:
            self._cancel()
            self._backend = backend
            self._shown = ""
            self.degraded = ""

    def set_enabled(self, enabled: bool, save: bool = True) -> dict:
        """Turn the overlay on or off (off: hidden now, never created again until on)."""
        enabled = bool(enabled)
        with self._lock:
            if not enabled:
                self._cancel()
                if self._shown:
                    self._call("hide")
                self._shown = ""
            self._enabled = enabled
        if save:
            try:
                config.save_json(SETTINGS_FILE, {"enabled": enabled})
            except OSError as exc:
                log.warning("indicator setting not saved: %s", exc)
        return self.state()

    def status(self) -> str:
        if not self.enabled or self._backend is None:
            return "off"
        return "degraded" if self.degraded else "on"

    def state(self) -> dict:
        out = {"enabled": self.enabled, "status": self.status(), "visible": bool(self._shown),
               "backend": bool(self._backend)}
        if self.degraded:
            out["degraded"] = self.degraded
        return out

    # the interface
    def show(self, action_text: str) -> None:
        """Show (or keep showing, with this line) the overlay; a pending hide is cancelled."""
        with self._lock:
            self._cancel()
            if not self.enabled or self._backend is None:
                return
            line = str(action_text or "")
            if line == self._shown:
                return              # already up with this line: nothing to redraw
            if self._call("show", line):
                self._shown = line

    def hide(self) -> None:
        """Hide the overlay now."""
        with self._lock:
            self._cancel()
            if self._shown:
                self._call("hide")
            self._shown = ""

    # what the executor calls
    def action_started(self, command: str, params: dict | None) -> None:
        if not outcome.is_action(command, params):
            return                  # read-only: never shown, no flicker
        with self._lock:
            self._active += 1
        try:
            self.show(describe(command, params))
        except Exception as exc:    # never fails the command
            log.debug("indicator show failed: %s", exc)

    def action_finished(self, command: str, params: dict | None) -> None:
        if not outcome.is_action(command, params):
            return
        with self._lock:
            self._active = max(0, self._active - 1)
            if self._active or not self._shown:
                return
            self._cancel()
            timer = self._timer_factory(self.hide_after, self._hide_if_idle)
            timer.daemon = True
            self._timer = timer
            timer.start()

    def _hide_if_idle(self) -> None:
        with self._lock:
            self._timer = None
            if self._active == 0 and self._shown:
                self._call("hide")
                self._shown = ""

    def _cancel(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def _call(self, what: str, *args) -> bool:
        try:
            answer = getattr(self._backend, what)(*args)
        except Exception as exc:    # the overlay failing never stops Muse
            self.degraded = f"{type(exc).__name__}: {exc}"[:200]
            log.warning("indicator %s failed (Muse goes on without it): %s", what, exc)
            return False
        why = answer.get("degraded") if isinstance(answer, dict) else ""
        self.degraded = str(why or "")[:200]
        return not (isinstance(answer, dict) and answer.get("shown") is False)


def load_enabled() -> bool:
    if os.environ.get(ENV, "").strip().lower() in ("0", "false", "no", "off"):
        return False
    try:
        saved = config.load_json(SETTINGS_FILE) or {}
    except OSError:
        saved = {}
    value = saved.get("enabled", True)
    return value if isinstance(value, bool) else True


INDICATOR = Indicator()


def show(action_text: str) -> None:
    INDICATOR.show(action_text)


def hide() -> None:
    INDICATOR.hide()


def set_enabled(enabled: bool) -> dict:
    return INDICATOR.set_enabled(enabled)


def set_backend(backend) -> None:
    INDICATOR.set_backend(backend)


def status() -> str:
    return INDICATOR.status()


def device_indicator(params: dict) -> dict:
    """device.indicator {enabled?}: switch the overlay; always answers its state."""
    enabled = params.get("enabled")
    if enabled is not None:
        if not isinstance(enabled, bool):
            raise IndicatorError("enabled must be true or false")
        return INDICATOR.set_enabled(enabled)
    return INDICATOR.state()


SPECS = {
    "device.indicator": {
        "description": ("The on-screen 「Muse 正在操作」 overlay shown while Muse acts (typing shows only "
                        "its length). enabled=true/false switches it (saved); answers its state "
                        "(status on/off/degraded)."),
        "required": {},
        "optional": {"enabled": {"type": "boolean", "description": "Show it (true) or never (false)."}},
    },
}
OPERATIONS = {"device.indicator": device_indicator}
