"""The bridge to the Android app (Kotlin): one call, JSON in and out.

The app's ``Bridge.call(op, json)`` does what Python cannot on Android:
the accessibility service (windows, nodes, gestures, global actions,
screenshots), apps, the clipboard and BLE. Every answer is a JSON object;
``{"error": "..."}`` becomes a ``DroidError`` carrying that text.

Tests install a fake with ``use(fake)``: any callable ``(op, args) -> dict``.
"""

from __future__ import annotations

import json
import threading

from musegadget import outcome

BRIDGE_CLASS = "com.musegadget.hub.Bridge"
# Bridge operations that act on the phone (HumanInput.ACTION_OPS in the app): the
# app's answer to one that failed says acted=false when it failed before acting.
ACTION_OPS = frozenset({"launch", "clipboard_set", "act", "gesture", "fingers", "type", "key",
                        "app_stop", "app_install", "app_uninstall", "location_set",
                        "switcher_open"})
# Operations that read the screen (droidguard.READ_OPS): checked against the owner's rules first.
READ_OPS = frozenset({"screenshot", "pixels", "ocr", "find_image", "tree", "find"})


class DroidError(Exception):
    """The app could not do what a command asked."""


_lock = threading.Lock()
_impl = None


def use(impl) -> None:
    """Install the bridge: a callable (op, args) -> dict; None = the app's."""
    global _impl
    with _lock:
        _impl = impl


def _app_bridge():
    from java import jclass       # Chaquopy, only inside the app
    bridge = jclass(BRIDGE_CLASS)

    def call(op: str, args: dict) -> dict:
        return json.loads(str(bridge.call(op, json.dumps(args, ensure_ascii=False))))
    return call


def call(op: str, **args) -> dict:
    """Run one bridge operation; raises DroidError with the app's reason."""
    global _impl
    with _lock:
        if _impl is None:
            try:
                _impl = _app_bridge()
            except ImportError:
                raise DroidError("not running inside the Android app") from None
        impl = _impl
    if op in READ_OPS:
        # The owner's rules first: no read while paused or a blocked app is on screen.
        from musegadget.platforms.android import droidguard
        droidguard.check_read(op)
    acting = op in ACTION_OPS
    try:
        answer = impl(op, {k: v for k, v in args.items() if v is not None})
    except BaseException:
        if acting:
            outcome.sending()       # it may have acted before failing
        raise
    if acting and not (isinstance(answer, dict) and answer.get("error")
                       and answer.get("acted") is False):
        outcome.sending()           # acted, or cannot tell (no "acted": an older app)
    if not isinstance(answer, dict):
        raise DroidError(f"{op}: the app gave no answer")
    if answer.get("error"):
        raise DroidError(str(answer["error"]))
    return answer


def available() -> bool:
    """True inside the app (the bridge can be reached)."""
    try:
        call("ping")
        return True
    except DroidError:
        return False
