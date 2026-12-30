"""Typing past an input method (拼音、搜狗、五笔、日文…) on a Mac.

minput types text as key events carrying a Unicode string. Those events still
carry a key code (0, the "a" key), and an input method that is switched on reads
the key code, not the string: 你好 comes out as "aa" or as pinyin candidates.

So while text is typed, the keyboard is switched to a plain ASCII layout (ABC /
U.S., whichever the user last used: TISCopyCurrentASCIICapableKeyboardLayoutInputSource)
and switched back afterwards. A plain layout passes the Unicode string through
untouched, so Chinese text still arrives as Chinese.

When the switch cannot be made (the Text Input Sources API is unavailable),
``ascii_input`` says so and minput pastes the text through the clipboard instead.

MUSEGADGET_MAC_IME overrides the choice: ``switch`` (default), ``paste`` (always
paste while an input method is on) or ``off`` (type as is).

The Text Input Sources calls live in Carbon (HIToolbox) and pyobjc has no
wrapper for them, so they go through ctypes. Pure Python apart from that; every
call is wrapped so a missing framework only means "not switched".
"""

from __future__ import annotations

import contextlib
import ctypes
import os
import threading
import time

CARBON = "/System/Library/Frameworks/Carbon.framework/Carbon"
CORE_FOUNDATION = "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"
SETTLE_S = 0.08          # the window server applies a selected layout asynchronously
MODES = ("switch", "paste", "off")

_lock = threading.Lock()
_api = None              # the loaded API, False once loading failed


class _Api:
    def __init__(self) -> None:
        carbon = ctypes.cdll.LoadLibrary(CARBON)
        cf = ctypes.cdll.LoadLibrary(CORE_FOUNDATION)
        vp = ctypes.c_void_p
        self.copy_current = carbon.TISCopyCurrentKeyboardInputSource
        self.copy_current.restype, self.copy_current.argtypes = vp, []
        self.copy_ascii = carbon.TISCopyCurrentASCIICapableKeyboardLayoutInputSource
        self.copy_ascii.restype, self.copy_ascii.argtypes = vp, []
        self.get_property = carbon.TISGetInputSourceProperty
        self.get_property.restype, self.get_property.argtypes = vp, [vp, vp]
        self.select = carbon.TISSelectInputSource
        self.select.restype, self.select.argtypes = ctypes.c_int32, [vp]
        self.equal = cf.CFEqual
        self.equal.restype, self.equal.argtypes = ctypes.c_bool, [vp, vp]
        self.release = cf.CFRelease
        self.release.restype, self.release.argtypes = None, [vp]
        self.prop_type = vp.in_dll(carbon, "kTISPropertyInputSourceType").value
        self.type_layout = vp.in_dll(carbon, "kTISTypeKeyboardLayout").value


def _load():
    global _api
    with _lock:
        if _api is None:
            try:
                _api = _Api()
            except (OSError, AttributeError, ValueError):
                _api = False
        return _api or None


def mode() -> str:
    value = (os.environ.get("MUSEGADGET_MAC_IME") or "switch").strip().lower()
    return value if value in MODES else "switch"


def is_input_method(api, source) -> bool:
    """True for an input method or one of its modes, False for a plain keyboard layout."""
    if not source:
        return False
    kind = api.get_property(source, api.prop_type)
    return bool(kind) and not api.equal(kind, api.type_layout)


def input_method_on(api=None) -> bool:
    api = api or _load()
    if api is None:
        return False
    current = api.copy_current()
    try:
        return is_input_method(api, current)
    finally:
        if current:
            api.release(current)


@contextlib.contextmanager
def ascii_input(api=None, sleep=time.sleep):
    """While inside, the keyboard is a plain ASCII layout. Yields
    {"input_method": was one on, "switched": switched away from it, "paste": type by pasting}."""
    state = {"input_method": False, "switched": False, "paste": False}
    chosen = mode()
    if chosen == "off":
        yield state
        return
    api = api or _load()
    if api is None:
        yield state
        return
    current = api.copy_current()
    if not current or not is_input_method(api, current):
        if current:
            api.release(current)
        yield state
        return
    state["input_method"] = True
    ascii_layout = None
    try:
        if chosen == "switch":
            ascii_layout = api.copy_ascii()
            if ascii_layout and api.select(ascii_layout) == 0:
                state["switched"] = True
                sleep(SETTLE_S)
        state["paste"] = not state["switched"]
        yield state
    finally:
        if state["switched"]:
            api.select(current)
            sleep(SETTLE_S)
        if ascii_layout:
            api.release(ascii_layout)
        api.release(current)
