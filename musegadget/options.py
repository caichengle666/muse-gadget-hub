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
}

_lock = threading.Lock()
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
    data = dict(_load())
    data[key] = value
    config.save_json(FILE, data)
    with _lock:
        _cache.update(mtime=None, path=None, data={})
    return data


def reset_for_tests() -> None:
    with _lock:
        _cache.update(mtime=None, path=None, data={})
