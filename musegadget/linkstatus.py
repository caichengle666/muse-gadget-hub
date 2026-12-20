"""Where each account's connection to Muse stands: the step it is on, the
address it talks to, the last failure and how many attempts it took.

Every platform shares it. Each step is logged (logcat on Android, the log
file and console on computers), ``device.health`` lists it per account
(``accounts[].link``) and the Android screen shows ``text`` while it is
still connecting. Tokens are never part of it.
"""

from __future__ import annotations

import logging
import threading
import time

log = logging.getLogger("musegadget.link")

# The steps of one attempt, in order, and how the screen names them.
STEPS = {
    "start": "启动",
    "not_paired": "未配对",
    "token": "刷新设备令牌",
    "api": "查询 Muse 服务器",
    "vm": "已找到 Muse",
    "connect": "连接 Muse",
    "handshake": "加密握手",
    "register": "注册设备",
    "online": "在线",
    "wait": "等待重连",
    "stopped": "已停止",
}

_lock = threading.Lock()
_state: dict[str, dict] = {}


def _entry(account: str) -> dict:
    return _state.setdefault(account or "main", {
        "step": "start", "detail": "", "attempt": 0, "failures": 0,
        "since": time.time(), "last_error": None, "online_at": None})


def attempt(account: str) -> int:
    """A new attempt begins (one pass of the connect loop)."""
    with _lock:
        e = _entry(account)
        e["attempt"] += 1
        return e["attempt"]


def step(account: str, name: str, detail: str = "") -> None:
    with _lock:
        e = _entry(account)
        e.update(step=name, detail=detail, since=time.time())
        if name == "online":
            e.update(failures=0, online_at=time.time())
        n = e["attempt"]
    log.info("link[%s] attempt %d: %s%s", account or "main", n, name,
             f" ({detail})" if detail else "")


def failed(account: str, name: str, reason: str) -> None:
    """The attempt failed at step ``name`` because of ``reason``."""
    with _lock:
        e = _entry(account)
        e["failures"] += 1
        e["last_error"] = {"step": name, "reason": reason, "at": time.time()}
        n, count = e["attempt"], e["failures"]
    log.warning("link[%s] attempt %d failed at %s: %s (%d in a row)",
                account or "main", n, name, reason, count)


def text(e: dict) -> str:
    """One line for a screen: the step, the attempt and the last failure."""
    line = STEPS.get(e.get("step"), e.get("step") or "")
    if e.get("detail"):
        line += f"：{e['detail']}"
    if e.get("attempt", 0) > 1:
        line += f"（第 {e['attempt']} 次）"
    err = e.get("last_error")
    if err and e.get("step") != "online":
        line += f"；上次失败在「{STEPS.get(err['step'], err['step'])}」：{err['reason']}"
    return line


def get(account: str) -> dict | None:
    with _lock:
        e = _state.get(account or "main")
        if e is None:
            return None
        out = {**e, "last_error": dict(e["last_error"]) if e["last_error"] else None}
    out["text"] = text(out)
    return out


def snapshot() -> dict:
    with _lock:
        names = list(_state)
    return {name: get(name) for name in names}


def forget(account: str) -> None:
    """The account was removed or forgotten: drop its entry."""
    with _lock:
        _state.pop(account or "main", None)


def clear() -> None:
    with _lock:
        _state.clear()
