"""The input guard every platform shares: type and click only into the window being
worked on.

The window being worked on (the target) is the one last focused, clicked or tapped
into, started, or named with ``window=``. Before typing, the window in front must be
it; before a click or tap, the window at that point must be it or one of its own
popups or dialogs. Otherwise nothing is sent and the error says what is there and
what is in front. ``window=...`` acts on another window on purpose;
``check_foreground=false`` skips the check. With no target yet, input goes through
and the window it lands in becomes the target.

Each platform (winmgr on Windows, xwindows on Linux desktops, droidcmds on Android)
supplies its windows as dicts with id, title, exe (an Android package), rect, and
optionally owner (the window that owns a popup/dialog); the decisions and the
wording live here so the three behave and read the same.
"""

from __future__ import annotations

import threading

SWITCH_KEYS = {"win", "lwin", "rwin", "windows", "meta", "super"}
PHONE_SWITCH_KEYS = {"home", "recents", "back"}      # Android keys that leave the app


class Target:
    """The window being worked on, remembered per platform."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._window: dict = {}

    def remember(self, window: dict | None) -> None:
        if window and window.get("id") is not None:
            with self._lock:
                self._window = {k: window.get(k) for k in ("id", "title", "exe", "owner")}

    def get(self) -> dict:
        with self._lock:
            return dict(self._window)

    def clear(self) -> None:
        with self._lock:
            self._window = {}


def switches_windows(combo, phone: bool = False) -> bool:
    """Keys that switch or open windows on purpose (win+r, alt+tab; on a phone home,
    recents, back)."""
    keys = {k.strip().lower() for k in str(combo or "").split("+")}
    if phone:
        return bool(keys & PHONE_SWITCH_KEYS)
    return bool(keys & SWITCH_KEYS) or {"alt", "tab"} <= keys


def same_window(a: dict | None, b: dict | None) -> bool:
    """The same window, or one's popup/dialog: never just the same program (a browser's
    picture-in-picture is the same exe but not the page being worked on)."""
    if not (a and b):
        return False
    if a.get("id") == b.get("id"):
        return True
    root_a, root_b = a.get("owner") or a.get("id"), b.get("owner") or b.get("id")
    return root_a == root_b


def same_program(a: dict | None, b: dict | None) -> bool:
    """For typing: another window of the program in front (its dialog) is fine."""
    if same_window(a, b):
        return True
    return bool(a and b and a.get("exe") and a.get("exe") == b.get("exe"))


def contains(rect: dict | None, x: int, y: int) -> bool:
    if not rect:
        return False
    right = rect.get("right", rect.get("left", 0) + rect.get("width", 0))
    bottom = rect.get("bottom", rect.get("top", 0) + rect.get("height", 0))
    return rect.get("left", 0) <= x < right and rect.get("top", 0) <= y < bottom


def window_at(windows_top_first: list[dict], x: int, y: int) -> dict | None:
    """The front-most window whose visible rect holds the point."""
    for window in windows_top_first:
        if window.get("state") != "minimized" and contains(window.get("rect"), x, y):
            return window
    return None


def name(window: dict | None) -> str:
    if not window:
        return "no window"
    return f"{window.get('title') or '(untitled)'!r} ({window.get('exe') or '?'})"


def typing_refusal(front: dict | None, target: dict) -> str:
    """Why typing must not go ahead ('' when it may)."""
    if not target or not front or same_program(front, target):
        return ""
    return (f"the window in front is {name(front)}, not {target.get('title')!r} that was "
            "being worked on; bring it to front (ui.window action=focus), pass window=..., "
            "or check_foreground=false to type anyway")


def click_refusal(x: int, y: int, under: dict | None, target: dict,
                  front: dict | None = None, verb: str = "click") -> str:
    """Why a click/tap at (x, y) must not go ahead ('' when it may)."""
    if not target or same_window(under, target):
        return ""
    in_front = ""
    if front and not same_window(front, target):
        in_front = f"; {name(front)} is in front"
    return (f"at ({x}, {y}) is {name(under)}, not {target.get('title')!r} you were working "
            f"in{in_front}. Pass window=... to {verb} there on purpose (focus it first to "
            f"work in it), or check_foreground=false to {verb} anyway")


def wrong_window(x: int, y: int, under: dict | None, wanted: dict) -> str:
    """window= was given: why the point is not on it ('' when it is)."""
    if same_window(under, wanted):
        return ""
    return f"at ({x}, {y}) is {name(under)}, not {wanted.get('title')!r}"


# ---------------------------------------------------------------------------
# input.keyboard keys: one combo, a comma list, or a JSON list (every platform)
# ---------------------------------------------------------------------------

KEYS_EXAMPLE = ('keys is a combo like "ctrl+s" or "enter", several in order like '
                '"ctrl+a, delete", or a list like ["ctrl+a", "delete"] (["ctrl", "s"] is ctrl+s)')
MODIFIERS = frozenset({"ctrl", "control", "shift", "alt", "win", "cmd", "super", "meta", "lwin", "rwin"})
MAX_PRESSES = 50


class KeysError(ValueError):
    """keys in a shape input.keyboard does not take."""


def key_presses(value) -> list[str]:
    """The combos to press, in order: "ctrl+s" -> ["ctrl+s"]; "ctrl+a, delete" and
    ["ctrl+a", "delete"] -> both; ["ctrl", "s"] (modifiers then one key) -> ["ctrl+s"]."""
    if isinstance(value, str):
        text = value.strip()
        if not text:
            raise KeysError(KEYS_EXAMPLE)
        parts = [p.strip() for p in text.split(",")]
        # "," alone or "ctrl+," is the comma key, not a separator.
        if len(parts) > 1 and all(parts) and not text.endswith("+,"):
            presses = parts
        else:
            presses = [text]
    elif isinstance(value, (list, tuple)):
        if not value or not all(isinstance(v, str) and v.strip() for v in value):
            raise KeysError(KEYS_EXAMPLE)
        presses = [v.strip() for v in value]
        if (len(presses) > 1 and not any("+" in p for p in presses)
                and all(p.lower() in MODIFIERS for p in presses[:-1])):
            presses = ["+".join(presses)]
    else:
        raise KeysError(KEYS_EXAMPLE)
    if len(presses) > MAX_PRESSES:
        raise KeysError(f"at most {MAX_PRESSES} key presses at once")
    return presses


# Media and volume keys act on the whole system, not on the window in front: no
# typing check, and the app being worked on stays the same. Canonical names first.
MEDIA_KEYS = ("volume_up", "volume_down", "mute", "play_pause", "next_track", "prev_track", "media_stop")
MEDIA_ALIASES = {
    "volume_up": "volume_up", "volumeup": "volume_up", "vol_up": "volume_up", "volup": "volume_up",
    "volume_down": "volume_down", "volumedown": "volume_down", "vol_down": "volume_down", "voldown": "volume_down",
    "mute": "mute", "volume_mute": "mute", "volumemute": "mute",
    "play_pause": "play_pause", "playpause": "play_pause", "play": "play_pause", "media_play_pause": "play_pause",
    "next_track": "next_track", "nexttrack": "next_track", "media_next": "next_track",
    "prev_track": "prev_track", "prevtrack": "prev_track", "previous_track": "prev_track", "media_prev": "prev_track",
    "media_stop": "media_stop", "stop_media": "media_stop",
}


def media_key(press: str) -> str:
    """The canonical media key a press names ('' when it is not one alone)."""
    return MEDIA_ALIASES.get(press.strip().lower().replace("-", "_"), "")


def all_media(presses: list[str]) -> bool:
    return bool(presses) and all(media_key(p) for p in presses)


def any_switches(presses: list[str], phone: bool = False) -> bool:
    return any(switches_windows(p, phone) for p in presses)
