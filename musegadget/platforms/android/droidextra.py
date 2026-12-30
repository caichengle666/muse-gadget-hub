"""Android commands brought over from the iPhone app (ios/App/Sources):

- ui.alert: the dialog on screen (a permission prompt, the installer's confirm screen,
  an app's AlertDialog): title, message, buttons; accept / dismiss / tap a button by text.
- app.stop / app.install / app.uninstall: what iOS does through its developer services;
  on Android without root the system asks the owner to confirm an install or an
  uninstall, so those two open the system's confirm screen and say so (ui.alert
  action=accept presses it), and app.stop sends the app home and ends its processes.
- location.set / location.clear: a simulated position through Android's test location
  providers (Muse Gadget chosen as the mock location app in Developer options).

Each command checks its parameters and the owner's rules here; the app (``droid``) acts.
"""

from __future__ import annotations

import logging
import time

from musegadget.platforms.android import droid, droidcmds, droidguard
from musegadget.platforms.android.droid import DroidError

log = logging.getLogger(__name__)

# The system apps whose windows are prompts (permissions, install / uninstall confirm).
ALERT_PACKAGES = frozenset({
    "com.android.permissioncontroller", "com.google.android.permissioncontroller",
    "com.android.packageinstaller", "com.google.android.packageinstaller",
    "com.miui.securitycenter", "com.lbe.security.miui", "com.coloros.securitypermission",
    "com.android.systemui",
})
# View ids of an AlertDialog's / the permission controller's buttons, by role.
POSITIVE_IDS = ("button1", "permission_allow_button", "permission_allow_foreground_only_button",
                "permission_allow_one_time_button", "permission_allow_all_button",
                "permission_allow_always_button", "ok_button", "install_button", "launch_button")
NEGATIVE_IDS = ("button2", "permission_deny_button", "permission_deny_and_dont_ask_again_button",
                "permission_no_upgrade_button", "cancel_button")
NEUTRAL_IDS = ("button3",)
TITLE_IDS = ("alertTitle", "permission_message", "title", "app_name", "install_confirm_question")
MESSAGE_IDS = ("message", "permission_rationale_message", "install_confirm_question_update",
               "uninstall_confirm", "detail_message")
# A window this much smaller than the screen, with a few buttons, is taken for a dialog.
DIALOG_AREA = 0.85
MAX_DIALOG_BUTTONS = 4
ALERT_NODES = 300
# System UI draws both its dialogs (USB, screen capture, …) and its bars. A bar is never a
# dialog: its Back / Home / Overview keys would read as negative / positive buttons.
SYSTEMUI = "com.android.systemui"
BAR_IDS = frozenset({"back", "home", "recent_apps", "home_handle", "ime_switcher", "rotate_suggestion",
                     "navigation_bar_frame", "navigation_inflater", "nav_buttons", "ends_group",
                     "center_group", "status_bar", "status_bar_container", "status_bar_contents",
                     "notification_icon_area", "system_icons", "statusIcons", "battery", "clock",
                     "notification_panel", "notification_stack_scroller", "quick_settings_panel"})
BAR_THICKNESS = 0.15   # a strip at most this share of the screen deep, along a whole edge
_SKIP_TYPES = ("keyboard", "overlay", "divider", "magnifier")

MAX_LAT, MAX_LON = 90.0, 180.0
INSTALL_WAIT_S = 6.0
INSTALL_POLL_S = 0.3

SPECS = {
    "ui.alert": {
        "description": (
            "The dialog on screen (permission prompt, install/uninstall confirm, an app's alert): "
            "title, message, buttons with role (positive/negative/neutral) and center. "
            "action=accept presses the positive button (Allow/OK/Install), dismiss the negative "
            "(Deny/Cancel), or button=<text> the one with that text. No dialog: alert null."
        ),
        "required": {},
        "optional": {
            "action": {"type": "string", "description": "get (default), accept or dismiss."},
            "button": {"type": "string", "description": "Press the button with this text (contains, case-insensitive)."},
        },
    },
    "app.stop": {
        "description": (
            "Stop an app: sends it home if it is in front, then ends its background processes "
            "(no root: a foreground service may keep running; verified=false)."
        ),
        "required": {"package": {"type": "string", "description": "Package name (app.list)."}},
        "optional": {},
    },
    "app.install": {
        "description": (
            "Install an APK file on the phone (path from file.write/file.list). Android asks the owner "
            "to confirm: the answer says pending_user_action, then ui.alert action=accept presses Install."
        ),
        "required": {"path": {"type": "string", "description": "Path of the .apk on the phone."}},
        "optional": {},
    },
    "app.uninstall": {
        "description": (
            "Uninstall an app. Android shows its confirm dialog: ui.alert action=accept confirms."
        ),
        "required": {"package": {"type": "string", "description": "Package name (app.list)."}},
        "optional": {},
    },
    "location.set": {
        "description": (
            "Simulate the phone's position (GPS and network providers) until location.clear. "
            "Needs Muse Gadget picked as the mock location app in Developer options."
        ),
        "required": {
            "latitude": {"type": "number", "description": "Degrees, -90..90."},
            "longitude": {"type": "number", "description": "Degrees, -180..180."},
        },
        "optional": {
            "accuracy": {"type": "number", "description": "Metres. Default 5."},
            "altitude": {"type": "number", "description": "Metres. Default 0."},
        },
    },
    "location.clear": {
        "description": "Stop simulating the position (real location again).",
        "required": {},
        "optional": {},
    },
}


# --- ui.alert -------------------------------------------------------------------------

def _id(node: dict) -> str:
    return str(node.get("id") or "").rsplit("/", 1)[-1]


def _text(node: dict) -> str:
    return " ".join(str(node.get("text") or node.get("desc") or "").split())


def _clickable(node: dict) -> bool:
    can = str(node.get("can") or "")
    return "click" in can.split(",") and "disabled" not in can.split(",")


def _area(rect: dict) -> int:
    return max(0, rect["right"] - rect["left"]) * max(0, rect["bottom"] - rect["top"])


def _center(node: dict) -> list[int]:
    b = [int(v) for v in (node.get("bounds") or [0, 0, 0, 0])]
    return [(b[0] + b[2]) // 2, (b[1] + b[3]) // 2]


def _role(node: dict) -> str | None:
    vid = _id(node)
    if vid in POSITIVE_IDS:
        return "positive"
    if vid in NEGATIVE_IDS:
        return "negative"
    if vid in NEUTRAL_IDS:
        return "neutral"
    return None


def _label_inside(button: dict, nodes: list[dict]) -> str:
    """A clickable container's label: its own text, else the first text inside its box."""
    own = _text(button)
    if own:
        return own
    b = [int(v) for v in (button.get("bounds") or [0, 0, 0, 0])]
    for n in nodes:
        nb = [int(v) for v in (n.get("bounds") or [0, 0, 0, 0])]
        if n is not button and _text(n) and nb[0] >= b[0] and nb[1] >= b[1] and nb[2] <= b[2] and nb[3] <= b[3]:
            return _text(n)
    return ""


def parse_alert(nodes: list[dict], package: str, dialog_shaped: bool) -> dict | None:
    """The alert in one window's nodes, or None when the window is not one."""
    known = [n for n in nodes if _role(n)]
    buttons = [n for n in nodes if _clickable(n) and (_role(n) or str(n.get("class")) in ("Button", "ImageButton")
                                                     or _text(n))]
    if not known and package not in ALERT_PACKAGES and not dialog_shaped:
        return None
    if not buttons or (not known and len(buttons) > MAX_DIALOG_BUTTONS):
        return None
    if not known and any("edit" in str(n.get("can") or "").split(",") for n in nodes) and not dialog_shaped:
        return None
    title = next((_text(n) for n in nodes if _id(n) in TITLE_IDS and _text(n)), "")
    message = next((_text(n) for n in nodes if _id(n) in MESSAGE_IDS and _text(n)), "")
    if not title:
        texts = [_text(n) for n in nodes if _text(n) and not _clickable(n)]
        title = texts[0] if texts else ""
        if not message and len(texts) > 1:
            message = texts[1]
    out = []
    for n in buttons:
        label = _label_inside(n, nodes)
        if not label:
            continue
        out.append({"text": label, "role": _role(n) or "", "center": _center(n), "ref": n.get("ref")})
    if not out:
        return None
    if not any(b["role"] for b in out) and len(out) >= 2:
        # No ids to go by (a custom dialog): Android puts the confirming button last.
        out[0]["role"], out[-1]["role"] = "negative", "positive"
    return {"title": title, "message": message, "buttons": out, "app": package}


def is_bar(rect: dict, screen: dict) -> bool:
    """Whether a window is a strip along a whole edge of the screen (status bar, navigation
    bar at the bottom, or at the side in landscape)."""
    width, height = screen["right"] - screen["left"], screen["bottom"] - screen["top"]
    if width <= 0 or height <= 0:
        return False
    w, h = rect["right"] - rect["left"], rect["bottom"] - rect["top"]
    across = w >= 0.9 * width and h <= BAR_THICKNESS * height and (
        rect["top"] <= screen["top"] or rect["bottom"] >= screen["bottom"])
    down = h >= 0.9 * height and w <= BAR_THICKNESS * width and (
        rect["left"] <= screen["left"] or rect["right"] >= screen["right"])
    return across or down


def _systemui_dialog(w: dict, nodes: list[dict], screen: dict) -> bool:
    """A System UI window counts only when it is dialog-shaped: not a bar strip, nothing of a
    bar inside (Back / Home / Overview keys, status icons), smaller than the screen."""
    if is_bar(w["rect"], screen) or any(_id(n) in BAR_IDS for n in nodes):
        return False
    return _area(w["rect"]) < DIALOG_AREA * _area(screen)


def find_alert() -> tuple[dict | None, dict | None]:
    """(alert, its window) for the front-most window that is a dialog."""
    windows = droidcmds.guard_windows()
    biggest = max((_area(w["rect"]) for w in windows if w["type"] == "app"), default=0)
    rects = [w["rect"] for w in windows if _area(w["rect"]) > 0]
    screen = {"left": min((r["left"] for r in rects), default=0), "top": min((r["top"] for r in rects), default=0),
              "right": max((r["right"] for r in rects), default=0),
              "bottom": max((r["bottom"] for r in rects), default=0)}
    for w in windows:
        if w["type"] in _SKIP_TYPES or w.get("id") is None:
            continue
        shaped = w["type"] == "app" and biggest > 0 and _area(w["rect"]) < DIALOG_AREA * biggest
        if w["type"] == "system" and w["exe"] not in ALERT_PACKAGES:
            continue        # status / navigation bars, the shade
        if w["exe"] == SYSTEMUI and is_bar(w["rect"], screen):
            continue        # its bars, without reading their nodes
        # add: refs for the buttons without dropping the ones Muse holds from ui.tree/ui.find.
        found = droid.call("find", window=w["id"], max=ALERT_NODES, add=True)
        nodes = found.get("nodes") or []
        if w["exe"] == SYSTEMUI and not _systemui_dialog(w, nodes, screen):
            continue
        alert = parse_alert(nodes, w["exe"], shaped)
        if alert:
            return alert, w
    return None, None


def alert(params: dict) -> dict:
    action = str(params.get("action") or "get").lower()
    want = params.get("button")
    if action not in ("get", "accept", "dismiss"):
        raise DroidError("action must be get, accept or dismiss")
    found, _window = find_alert()
    if found is None:
        if want or action != "get":
            raise DroidError("no dialog on screen (ui.alert found none); screen.capture to look")
        return {"alert": None}
    buttons = found["buttons"]
    pick = None
    if want not in (None, ""):
        needle = str(want).casefold()
        pick = next((b for b in buttons if needle in b["text"].casefold()), None)
        if pick is None:
            raise DroidError(f"no button {want!r} on the dialog; it has: "
                             + ", ".join(repr(b["text"]) for b in buttons))
    elif action == "accept":
        pick = next((b for b in buttons if b["role"] == "positive"), None)
    elif action == "dismiss":
        pick = next((b for b in buttons if b["role"] == "negative"), None)
    shown = found
    if action == "get" and pick is None:
        return {"alert": shown}
    if pick is None:
        raise DroidError(f"the dialog has no {'positive' if action == 'accept' else 'negative'} button; "
                         "give button=<text>: " + ", ".join(repr(b["text"]) for b in buttons))
    droidguard.check_input("ui.alert", params)
    if pick.get("ref") is not None:
        droid.call("act", ref=int(pick["ref"]), action="click")
    else:
        x, y = pick["center"]
        droid.call("gesture", strokes=[{"points": [[x, y]], "start_ms": 0, "duration_ms": 60}])
    return {"alert": shown, "pressed": pick["text"], "role": pick["role"]}


# --- apps -------------------------------------------------------------------------------

def _package(params: dict) -> str:
    package = str(params.get("package") or "").strip()
    if not package or " " in package:
        raise DroidError("package must be an app's package name (app.list)")
    return package


def app_stop(params: dict) -> dict:
    package = _package(params)
    droidguard.check_input("app.stop", params)
    out = droid.call("app_stop", package=package)
    droidcmds.TARGET.clear()
    return out


def app_uninstall(params: dict) -> dict:
    package = _package(params)
    droidguard.check_input("app.uninstall", params)
    out = droid.call("app_uninstall", package=package)
    return {**out, "next": "Android shows its uninstall dialog: ui.alert action=accept confirms, dismiss cancels"}


def app_install(params: dict, clock=time.monotonic, sleep=time.sleep) -> dict:
    path = str(params.get("path") or "").strip()
    if not path.lower().endswith(".apk"):
        raise DroidError("path must be an .apk file on the phone")
    droidguard.check_input("app.install", params)
    started = droid.call("app_install", path=path)
    session = started.get("session")
    deadline = clock() + INSTALL_WAIT_S
    status = started
    while session is not None and clock() < deadline:
        status = droid.call("install_status", session=session)
        if status.get("state") in ("installed", "failed", "pending_user_action"):
            break
        sleep(INSTALL_POLL_S)
    out = {"session": session, **{k: v for k, v in status.items() if k != "session"}}
    if out.get("state") == "failed":
        raise DroidError(f"install failed: {out.get('message') or out.get('status')}")
    if out.get("state") == "pending_user_action":
        out["next"] = "Android asks to confirm: ui.alert action=accept presses Install"
    return out


# --- location ---------------------------------------------------------------------------

def _number(params: dict, key: str, low: float, high: float, default=None) -> float:
    value = params.get(key, default)
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise DroidError(f"{key} must be a number") from None
    if not low <= number <= high:
        raise DroidError(f"{key} must be between {low:g} and {high:g}")
    return number


def location_set(params: dict) -> dict:
    lat = _number(params, "latitude", -MAX_LAT, MAX_LAT)
    lon = _number(params, "longitude", -MAX_LON, MAX_LON)
    accuracy = _number(params, "accuracy", 0.1, 100_000, 5)
    altitude = _number(params, "altitude", -1000, 100_000, 0)
    droidguard.check_input("location.set", params)
    return droid.call("location_set", latitude=lat, longitude=lon, accuracy=accuracy, altitude=altitude)


def location_clear(_params: dict) -> dict:
    return droid.call("location_clear")


OPERATIONS = {
    "ui.alert": alert,
    "app.stop": app_stop, "app.install": app_install, "app.uninstall": app_uninstall,
    "location.set": location_set, "location.clear": location_clear,
}
