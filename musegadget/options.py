"""Device options the owner sets (options.json in the state dir), shared with the GUI.

Flat dotted keys, so the GUI (windows/Muse-Gadget-Gui.cpp) and the daemon read the
same file without nesting::

    {"indicator.enabled": true, "mouse.smooth": false}

A missing file or key is the default. The file is read again when it changes on
disk (mtime), so a toggle in the GUI takes effect without restarting the daemon.
"""

from __future__ import annotations

import logging
import os
import threading

from musegadget import config

log = logging.getLogger(__name__)

FILE = "options.json"
DEFAULTS = {
    "indicator.enabled": True,      # the on-screen "Muse is operating" overlay
    "mouse.smooth": False,          # glide the cursor (~0.2 s) instead of jumping
    "feedback.chat": False,         # operation feedback (human_input_started) to the chat
    "camera.enabled": False,        # camera.capture / camera.record (media)
    "microphone.enabled": False,    # audio.record and sound in camera.record
}

_lock = threading.Lock()
_write_lock = threading.Lock()      # set(): read-modify-write in this process
_cache: dict = {"mtime": None, "path": None, "data": {}}


def _path():
    return config.state_dir() / FILE


def _load() -> dict:
    try:
        path = _path()
        mtime = os.path.getmtime(path)
    except OSError:
        return {}
    with _lock:
        if _cache["path"] == path and _cache["mtime"] == mtime:
            return _cache["data"]
    try:
        data = config.load_json(FILE) or {}
    except (OSError, ValueError) as exc:
        log.warning("%s unreadable, using defaults: %s", FILE, exc)
        data = {}
    if not isinstance(data, dict):
        data = {}
    with _lock:
        _cache.update(mtime=mtime, path=path, data=data)
    return data


def get(key: str):
    value = _load().get(key, DEFAULTS.get(key))
    default = DEFAULTS.get(key)
    if isinstance(default, bool) and not isinstance(value, bool):
        return default
    return value


def flag(key: str) -> bool:
    return bool(get(key))


def set(key: str, value) -> dict:   # noqa: A001 - options.set reads naturally
    """Save one option (kept across restarts); the whole options dict back."""
    if key not in DEFAULTS:
        raise KeyError(key)
    # Read, change and write as one (this process: _write_lock; other processes such
    # as the console menu: the owner file lock), reading the file itself rather than
    # the cache, so two options set at once both stay.
    with _write_lock, config.owner_lock():
        try:
            data = config.load_json(FILE) or {}
        except (OSError, ValueError) as exc:
            log.warning("%s unreadable, starting from defaults: %s", FILE, exc)
            data = {}
        data = dict(data) if isinstance(data, dict) else {}
        data[key] = value
        config.save_json(FILE, data)
        with _lock:
            _cache.update(mtime=None, path=None, data={})
    return data


def reset_for_tests() -> None:
    with _lock:
        _cache.update(mtime=None, path=None, data={})


LABELS = {
    "indicator.enabled": "Muse 操作时在屏幕底部显示提示浮层（截图里不会出现）",
    "mouse.smooth": "平滑移动鼠标（约 0.2 秒移到目标，不再瞬间跳过去）",
    "feedback.chat": "操作反馈发到发起操作的那个聊天（关闭时只随 Muse 下一条回复）",
    "camera.enabled": "允许 Muse 使用摄像头（拍照、录像；使用时显示提示）",
    "microphone.enabled": "允许 Muse 使用麦克风（录音、录像的声音；使用时显示提示）",
}


def menu(read=input, write=print) -> None:
    """The console menus' 操作提示 item (muse-gadget.sh / Muse-Gadget.ps1 18):
    the on/off options, a number toggles one; takes effect at once."""
    keys = list(LABELS)
    while True:
        write("")
        for i, key in enumerate(keys, 1):
            write(f"  {i}  [{'开' if flag(key) else '关'}] {LABELS[key]}")
        write("  0  返回")
        try:
            pick = read("输入数字切换开关，回车返回：").strip()
        except EOFError:
            return
        if pick in ("", "0"):
            return
        if not pick.isdigit() or not 1 <= int(pick) <= len(keys):
            write("没有这个选项。")
            continue
        key = keys[int(pick) - 1]
        try:
            set(key, not flag(key))
        except (OSError, ValueError) as exc:
            write(f"保存失败：{exc}")
            continue
        write(f"{LABELS[key].split('（')[0]}：{'已开启' if flag(key) else '已关闭'}，立即生效。")


if __name__ == "__main__":
    menu()
