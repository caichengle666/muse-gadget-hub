"""Read Linux desktop accessibility data through AT-SPI (pyatspi).

The module is optional at runtime: X11 input and screenshots continue to work
without the distribution-provided AT-SPI bindings. Accessible objects are never
retained between commands; ``ref`` stores a desktop child-index path and is
resolved afresh for each read.

pyatspi is not thread-safe: every call into it holds ``_LOCK`` (commands,
sequence.observe and triggers run on different threads). A daemon running
as root finds the desktop user's D-Bus session first (xsession).
"""
from __future__ import annotations

import functools
import importlib.util
import itertools
import threading
import time
from collections import OrderedDict

from musegadget import outcome, raw_input, refs, treemeasure, uibudget
from musegadget import treelines
from musegadget.platforms.linux.xsession import XError

MAX_DEPTH = 30
MAX_TREE_NODES = 1000
MAX_SEARCH_NODES = 20_000
MAX_FIND = 100
MAX_TEXT_CHARS = 20_000
CLICK_ACTIONS = ("click", "press", "activate", "jump", "toggle")
# ui.invoke: the element's own default action (Chromium names it doDefault).
INVOKE_ACTIONS = ("click", "press", "activate", "jump", "open", "dodefault", "default.activate",
                  "toggle")
EXPAND_ACTIONS = ("expand or contract", "expand or collapse")
# Windows' ui.act actions, plus set_text (Linux's older name for set_value).
ACTIONS = ("get_text", "click", "invoke", "focus", "set_text", "set_value", "type", "toggle",
           "select", "expand", "collapse", "scroll_into_view", "hover")
TOGGLE_ROLES = ("check box", "toggle button", "check menu item", "switch")
SELECT_ROLES = ("radio button", "radio menu item", "page tab", "list item", "tree item",
                "table cell", "table row", "option")
EXPAND_ROLES = ("combo box", "menu", "tree item")
VALUE_ROLES = ("slider", "spin button", "scroll bar", "progress bar", "dial", "level bar")
# Windows control types named in control_type/role, as the AT-SPI roles they are.
CONTROL_TYPE_ROLES = {
    "button": ("push button", "button", "toggle button"), "edit": ("entry", "text", "password text"),
    "checkbox": ("check box", "check menu item"), "radiobutton": ("radio button", "radio menu item"),
    "hyperlink": ("link",), "combobox": ("combo box",), "list": ("list", "list box"),
    "listitem": ("list item", "option"), "menuitem": ("menu item", "check menu item", "radio menu item"),
    "tabitem": ("page tab",), "tab": ("page tab list",), "treeitem": ("tree item",),
    "tree": ("tree", "tree table"), "dataitem": ("table cell",), "statictext": ("label", "static"),
    "window": ("frame", "window", "dialog"), "pane": ("panel", "filler", "scroll pane"),
    "spinner": ("spin button",), "slider": ("slider",), "document": ("document web", "document frame"),
    "toolbar": ("tool bar",), "menubar": ("menu bar",), "image": ("image", "icon"),
}
HOVER_MS, MAX_HOVER_MS = 800, 5000
POPUP_ROLES = ("tool tip", "window", "menu", "popup menu", "dialog", "alert", "notification",
               "list box", "frame")
SETTLE_S = 0.15         # after toggle/expand: how long the app gets to update its state

_LOCK = threading.RLock()

STALE_PX = 8            # a ref moved or resized by more than this is stale
WAIT_POLL_S = 0.2
OCR_POLL_S = 1.0        # ui.wait ocr_text: at most one screen read a second
MAX_SEEN = 5000
_SNAPSHOTS = itertools.count(1)
_SEEN: OrderedDict[int, dict] = OrderedDict()     # ref -> how it looked when handed out
_SEEN_LOCK = threading.Lock()

# Roles whose text the user (or our own typing) edits: a changed text there is
# not a different element, so stale checks compare their text no more than
# Windows compares a field's value.
EDITABLE_ROLES = ("text", "entry", "password text", "terminal", "editbar", "spin button",
                  "combo box", "paragraph")


def _editable_role(role: str, editable: bool = False) -> bool:
    role = (role or "").casefold()
    return editable or role in EDITABLE_ROLES or role.startswith("document")


def _program(app_name: str) -> str:
    """An AT-SPI application name as a program name: "org.gnome.Nautilus" -> "nautilus"."""
    name = str(app_name or "").strip()
    if "." in name and " " not in name:
        name = name.rsplit(".", 1)[-1]
    return name.casefold()


def _select_windows(query: str, items: list[dict]) -> list[dict]:
    """Windows (dicts with title/exe/foreground/hwnd) ``query`` names, as on Windows:
    a title substring, else an alias (winalias.select), else the program name.
    An all-digit query that is no window id is taken as a title."""
    from musegadget import winalias
    query = str(query or "").strip()
    if not query:
        return []
    if query.isdigit():
        by_id = [i for i in items if str(i.get("hwnd")) == query]
        if by_id:
            return by_id
        return winalias.select(query, items)
    return winalias.match_windows(items, query)


def _ui_specs():
    """The element params every desktop shares (ui_params, as on Windows)."""
    from musegadget import ui_params
    return ui_params.ELEMENT


_W = _ui_specs()
_RAW = {"type": "boolean", "description": (
    "Everything as AT-SPI reports it: on Linux the whole tree, offscreen elements included "
    "(nothing is pruned here).")}
_CONTROL_TYPE = {"type": "string", "description": (
    "Same as role; Windows names work too (Button = push button, Edit = entry/text, "
    "CheckBox, ListItem, MenuItem, TabItem, Hyperlink...).")}
_ACT_PARAMS = {
    "value": {"type": "string", "description": "set_value: the new value."},
    "state": {"type": "string", "description": "toggle: on or off (default: flip)."},
    "button": {"type": "string", "description": "click: mouse button when it falls back to the mouse. Default left."},
    "double": {"type": "boolean", "description": "click: double-click with the mouse. Default false."},
    "hover_ms": {"type": "integer", "description": f"hover: how long to rest before looking. Default {HOVER_MS}, max {MAX_HOVER_MS}."},
}
_FILTERS = {k: _W[k] for k in ("automation_id", "class_name", "inside_class", "not_inside_class")}
# Where AT-SPI keeps what Windows calls automation id and class.
_WHERE = ("automation_id is the AT-SPI accessible id (else the 'id'/'html-id' attribute); "
          "class_name the 'class' attribute (Chromium/Qt views, HTML class), else the role. ")


def _serialized(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        with _LOCK:
            return fn(*args, **kwargs)
    return wrapper

SPECS = {
    "ui.tree": {
        "description": (
            "Read the Linux accessibility tree using AT-SPI. Returns refs, names, "
            "roles, screen rectangles, state and exposed text. Defaults to the "
            "foreground window; AT-SPI support varies by application. Each element has the ui.act "
            "actions it supports and toggle state where it has one. " + _WHERE +
            "No AT-SPI window at all: reason no_tree, apps (the programs that registered) and a hint. "
            + treemeasure.SPEC
        ),
        "required": {},
        "optional": {
            "window": {"type": "string", "description": "Window title substring, program name or alias; defaults to foreground."},
            "depth": {"type": "integer", "description": "Tree depth. Default 4, max 30."},
            "limit": {"type": "integer", "description": "Max elements. Default 300, max 1000."},
            "include_offscreen": {"type": "boolean", "description": "Include elements not currently showing."},
            "ref": {"type": "integer", "description": "Read under this element (from ui.tree's not_read or ui.find) instead of the window."},
            "name": {"type": "string", "description": "Start at the element with this name (like ui.find) instead of the window."},
            "automation_id": {"type": "string", "description": "Start at the element with this automation id."},
            "control_type": {"type": "string", "description": "Start at the first element of this type, e.g. Document."},
            "role": {"type": "string", "description": "Start at the first element with this AT-SPI role."},
            "class_name": _W["class_name"],
            "index": {"type": "integer", "description": "Which match to start at, 0-based."},
            "raw": _RAW,
        },
    },
    "ui.find": {
        "description": ("Find Linux UI elements by AT-SPI name/role (or automation_id, class_name, "
                        "inside_class, action) and return refs, bounds, state, actions and exposed text. " + _WHERE +
                        "The program's open menus and pop-ups (separate AT-SPI windows) are searched first. "
                        "No match: reason no_tree (the window has no AT-SPI tree: use screen.capture) or not_found, with a hint. "
                        + uibudget.SPEC +
                        "Each result has a snapshot number; a ref is refused later if its element changed."),
        "required": {},
        "optional": {
            "window": {"type": "string", "description": "Window title substring, program name or alias; defaults to foreground."},
            "name": {"type": "string", "description": "Name substring, case-insensitive."},
            "role": {"type": "string", "description": "AT-SPI role, e.g. push button, text, frame."},
            "control_type": _CONTROL_TYPE,
            **_FILTERS,
            "exact": {"type": "boolean", "description": "Require an exact name match."},
            "action": {"type": "string", "description": "Only elements supporting this ui.act action, e.g. toggle."},
            "focused": {"type": "boolean", "description": "Only focused elements."},
            "include_offscreen": {"type": "boolean", "description": "Include elements not currently showing."},
            "limit": {"type": "integer", "description": "Max results. Default 20, max 100."},
            "raw": _RAW,
        },
    },
    "ui.act": {
        "description": (
            "Act on an AT-SPI element (a ref from ui.find/ui.tree, name/role, or find_text). get_text reads "
            "its text; click runs its click/press/activate action, else clicks its center (double or "
            "button: a real mouse click); invoke runs its own default action; "
            "focus gives it keyboard focus; set_value (or set_text) replaces its value or text; type types "
            "text into it; toggle flips it (state on/off: until it is); select selects it in its "
            "parent; expand/collapse open or close it; scroll_into_view scrolls it on screen; hover "
            "leaves the pointer on it and returns what appeared (menus, tooltips, windows), with refs. "
            "The result's ref is the element acted on. "
            "A ref whose element changed since it was handed out (name, role, text of a non-editable "
            "element, moved/resized > 8 px) is refused as stale; get_text never refuses; the result "
            "carries the ref's snapshot."
        ),
        "required": {"action": {"type": "string",
                                "description": "One of: " + "/".join(ACTIONS) + "."}},
        "optional": {
            "text": {"type": "string", "description": "For set_text and type."},
            **_ACT_PARAMS,
            "ref": {"type": "integer", "description": "Element ref from ui.find/ui.tree."},
            "window": {"type": "string", "description": "Window title substring."},
            "name": {"type": "string", "description": "Name substring."},
            "role": {"type": "string", "description": "AT-SPI role (narrows find_text too)."},
            "control_type": _CONTROL_TYPE,
            **_FILTERS,
            "exact": {"type": "boolean", "description": "Require an exact name match."},
            "index": {"type": "integer", "description": "Which match, 0-based."},
            "find_text": {"type": "string", "description": (
                "Instead of ref: act on the one visible element whose name/text/description contains "
                "this (an exact match wins); several matches are listed with refs to pick from.")},
            "stale_ok": {"type": "boolean", "description": "Act on the ref's live element even if it changed."},
        },
    },
    "ui.wait": {
        "description": ("Wait until one condition holds (or, with gone=true, stops holding): an AT-SPI "
                        "element (name/role/automation_id/class_name, optionally inside window; "
                        "inside_class/not_inside_class narrow it), a top-level window (window "
                        "alone: title substring, id, program name or alias), or ocr_text on screen. "
                        "Returns ok, waited_ms, gone, matched {kind: element/window/text, ...} and the "
                        "hit under its kind; gone=true adds was_present. Errors on timeout."),
        "required": {},
        "optional": {
            "window": {"type": "string", "description": "Alone: wait for a window whose title contains this. With name/role: the window to search."},
            "name": {"type": "string", "description": "Name substring."},
            "role": {"type": "string", "description": "AT-SPI role."},
            "control_type": _CONTROL_TYPE,
            **_FILTERS,
            "exact": {"type": "boolean", "description": "Require an exact name match."},
            "ocr_text": {"type": "string", "description": "Wait for this text in OCR of the screen (case/space-insensitive); checked about once a second."},
            "x": {"type": "integer", "description": "ocr_text area: left, screen pixels (with y, width, height)."},
            "y": {"type": "integer", "description": "ocr_text area: top."},
            "width": {"type": "integer", "description": "ocr_text area: width."},
            "height": {"type": "integer", "description": "ocr_text area: height."},
            "scale": {"type": "number", "description": "ocr_text: screen.capture scale, if x/y/width/height are image pixels."},
            "origin_x": {"type": "integer", "description": "ocr_text: screen.capture origin.x."},
            "origin_y": {"type": "integer", "description": "ocr_text: screen.capture origin.y."},
            "zoom": {"type": "number", "description": "ocr_text: OCR zoom, as screen.ocr."},
            "gone": {"type": "boolean", "description": "Wait for the condition to go away instead."},
            "timeout_ms": {"type": "integer", "description": "Default 10000, max 60000."},
        },
        "timeout_ms": 65_000,
    },
    "ui.element_at": {
        "description": "Read the AT-SPI element at a screen point, when the application exposes component geometry.",
        "required": {"x": {"type": "number", "description": "Screen or screenshot X."},
                     "y": {"type": "number", "description": "Screen or screenshot Y."}},
        "optional": {"scale": {"type": "number", "description": "screen.capture scale."},
                     "origin_x": {"type": "integer", "description": "screen.capture origin X."},
                     "origin_y": {"type": "integer", "description": "screen.capture origin Y."},
                     "window": {"type": "string", "description": "Window title substring."}},
    },
}
treelines.add_specs(SPECS)


def _api():
    from musegadget.platforms.linux import xsession
    xsession.ensure_session_bus()   # root/systemd: the desktop user's session, before connecting
    if importlib.util.find_spec("pyatspi") is None:
        raise XError("Linux accessibility needs AT-SPI bindings; on Debian/Ubuntu install: "
                     "sudo apt install python3-pyatspi at-spi2-core gir1.2-atspi-2.0")
    try:
        # Connections open with the uid of the thread that opens them (importing
        # pyatspi already connects), so the desktop and every application are
        # reached here, as the desktop user.
        with xsession.as_desktop_user() as switched:
            _enable_once(switched)
            import pyatspi
            desktop = pyatspi.Registry.getDesktop(0)
            if desktop is not None:
                for _index, app in _children(desktop):
                    try:
                        app.childCount          # opens that application's connection now
                    except Exception:
                        pass
    except OSError as exc:
        raise XError(f"AT-SPI: could not act as the desktop user: {exc}") from None
    except Exception as exc:
        raise XError(f"AT-SPI is unavailable in this graphical session: {exc}") from None
    if desktop is None:
        raise XError("AT-SPI returned no desktop; check the user's graphical session and accessibility bus")
    return pyatspi, desktop


_ENABLED = []


def _enable_once(switched=None) -> None:
    """Before AT-SPI first connects: turn the session's accessibility switch on
    (org.a11y.Status IsEnabled), as an assistive tool does, since Chromium, Brave,
    Firefox and Qt look at it when they start to decide whether to build their
    tree (programs already running keep what they read). And when this thread
    acts as the desktop user, hand libatspi the accessibility bus address itself:
    libdbus treats a switched thread as setuid and ignores the session bus
    address in the environment. Best effort, once per daemon run."""
    if _ENABLED:
        return
    _ENABLED.append(True)
    import logging
    log = logging.getLogger(__name__)
    try:
        from gi.repository import Gio, GLib
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    except Exception as exc:
        log.info("accessibility: no session bus: %s", exc)
        return
    try:
        bus.call_sync("org.a11y.Bus", "/org/a11y/bus", "org.freedesktop.DBus.Properties", "Set",
                      GLib.Variant("(ssv)", ("org.a11y.Status", "IsEnabled", GLib.Variant("b", True))),
                      None, Gio.DBusCallFlags.NONE, 3000, None)
    except Exception as exc:
        log.info("accessibility: could not switch AT-SPI on: %s", exc)
    if switched is not None and getattr(switched, "uid", None) is not None:
        import os
        try:
            address = bus.call_sync("org.a11y.Bus", "/org/a11y/bus", "org.a11y.Bus", "GetAddress",
                                    None, None, Gio.DBusCallFlags.NONE, 3000, None)[0]
            os.environ["AT_SPI_BUS_ADDRESS"] = address
            log.info("accessibility: bus %s, as uid %s", address, switched.uid)
        except Exception as exc:
            log.warning("accessibility: no accessibility bus address: %s", exc)


def _children(node):
    try:
        count = min(max(0, int(node.childCount)), MAX_SEARCH_NODES)
    except Exception:
        return []
    out = []
    for i in range(count):
        try:
            child = node.getChildAtIndex(i)
            if child is not None:
                out.append((i, child))
        except Exception:
            continue
    return out


def _role(node) -> str:
    try:
        return str(node.getRoleName() or "unknown")
    except Exception:
        return "unknown"


def _name(node) -> str:
    # pyatspi's Accessible has a ``name`` property and no getName() (Action has
    # getName(i)); reading getName() alone left every name empty.
    try:
        value = node.name
        if callable(value):
            value = value()
        if value is not None:
            return str(value)
    except Exception:
        pass
    try:
        return str(node.getName() or "")
    except Exception:
        return ""


def _has(states, pyatspi, state_name: str) -> bool:
    """Is state_name in a state set read once (getState() is one D-Bus call)?"""
    constant = getattr(pyatspi, "STATE_" + state_name.upper(), None)
    if constant is None or states is None:
        return False
    try:
        return bool(states.contains(constant))
    except Exception:
        try:
            return constant in states.getStates()
        except Exception:
            return False


def _states(node):
    try:
        return node.getState()
    except Exception:
        return None


def _state(node, pyatspi, state_name: str) -> bool:
    return _has(_states(node), pyatspi, state_name)


def _attributes(node) -> dict:
    """AT-SPI object attributes ("class:BackForwardButton", "id:view_1001") as a dict."""
    try:
        raw = node.getAttributes()
    except Exception:
        return {}
    if isinstance(raw, dict):
        return {str(k): str(v) for k, v in raw.items()}
    out = {}
    for item in raw or ():
        key, sep, value = str(item).partition(":")
        if sep:
            out.setdefault(key.strip(), value.strip())
    return out


def _automation_id(node, attrs: dict) -> str:
    """Windows' automation id: the AT-SPI accessible id, else the id attribute."""
    try:
        value = node.accessibleId
        if callable(value):
            value = value()
        if value:
            return str(value)
    except Exception:
        pass
    return attrs.get("id") or attrs.get("html-id") or ""


def _class_name(attrs: dict, role: str) -> str:
    """Windows' class: the toolkit's class attribute (Chromium views, Qt, HTML), else the role."""
    return attrs.get("class") or attrs.get("class-name") or role


def _rect(node, pyatspi) -> dict:
    try:
        component = node.queryComponent()
        extents = component.getExtents(getattr(pyatspi, "DESKTOP_COORDS", 0))
        left, top = int(extents.x), int(extents.y)
        width, height = max(0, int(extents.width)), max(0, int(extents.height))
        return {"left": left, "top": top, "right": left + width, "bottom": top + height,
                "width": width, "height": height}
    except Exception:
        return {"left": 0, "top": 0, "right": 0, "bottom": 0, "width": 0, "height": 0}


def _text(node) -> str:
    try:
        text_iface = node.queryText()
        count = max(0, int(text_iface.characterCount))
        return str(text_iface.getText(0, min(count, MAX_TEXT_CHARS)) or "")
    except Exception:
        return ""


def _props(node, pyatspi, path: tuple[int, ...], full: bool = True) -> dict:
    """What an element is. full=False skips the attributes (automation_id, class_name)
    while a search that does not ask for them walks the tree."""
    role = _role(node)
    name = _name(node)
    text = _text(node)
    rect = _rect(node, pyatspi)
    states = _states(node)
    attrs = _attributes(node) if full else {}
    return {
        "name": name,
        "text": text,
        "role": role,
        "control_type": role,
        "automation_id": _automation_id(node, attrs) if full else "",
        "class_name": _class_name(attrs, role),
        "rect": rect,
        "center": {"x": (rect["left"] + rect["right"]) // 2,
                   "y": (rect["top"] + rect["bottom"]) // 2},
        "enabled": _has(states, pyatspi, "enabled"),
        "offscreen": not (_has(states, pyatspi, "showing") or _has(states, pyatspi, "visible")),
        "focused": _has(states, pyatspi, "focused"),
        "editable": _has(states, pyatspi, "editable"),
        "runtime_id": ("atspi", role, name, *path),
        "backend": "atspi",
    }


def _action_names(node) -> list[str]:
    try:
        action = node.queryAction()
        return [str(action.getName(i) or "").lower() for i in range(int(action.nActions))]
    except Exception:
        return []


def _has_iface(node, name: str) -> bool:
    """Does the element implement this AT-SPI interface (Value, EditableText, Selection)?"""
    try:
        interfaces = node.get_interfaces()
    except Exception:
        interfaces = None
    if interfaces is not None:
        return name in list(interfaces)
    try:
        return getattr(node, "query" + name)() is not None
    except Exception:
        return False


def _toggleable(role: str, states, pyatspi, names: list[str]) -> bool:
    return (role.casefold() in TOGGLE_ROLES or _has(states, pyatspi, "checkable")
            or "toggle" in names)


def _toggle_state(states, pyatspi) -> str:
    if _has(states, pyatspi, "indeterminate"):
        return "indeterminate"
    return "on" if _has(states, pyatspi, "checked") or _has(states, pyatspi, "pressed") else "off"


def _expandable(role: str, states, pyatspi, names: list[str]) -> bool:
    return (_has(states, pyatspi, "expandable") or role.casefold() in EXPAND_ROLES
            or any(n in EXPAND_ACTIONS or n in ("expand", "collapse") for n in names))


def _selectable(role: str, states, pyatspi, names: list[str]) -> bool:
    return _has(states, pyatspi, "selectable") or role.casefold() in SELECT_ROLES or "select" in names


def _capabilities(node, pyatspi, props: dict) -> dict:
    """ui.act actions the element supports (Windows' "actions") and its toggle state."""
    role, states, names = props["role"], _states(node), _action_names(node)
    actions = ["click", "focus"]
    if any(n in INVOKE_ACTIONS for n in names):
        actions.append("invoke")
    toggle = _toggleable(role, states, pyatspi, names)
    if toggle:
        actions.append("toggle")
    if _selectable(role, states, pyatspi, names):
        actions.append("select")
    if _expandable(role, states, pyatspi, names):
        actions += ["expand", "collapse"]
    if props.get("editable") or _has_iface(node, "EditableText") or _has_iface(node, "Value"):
        actions.append("set_value")
    actions.append("scroll_into_view")
    out: dict = {"actions": actions}
    if toggle:
        out["toggle"] = _toggle_state(states, pyatspi)
    if "expand" in actions and _has(states, pyatspi, "expandable"):
        out["expanded"] = _has(states, pyatspi, "expanded")
    return out


def _public(node, pyatspi, props: dict) -> dict:
    """An element as ui.find/ui.tree report it (no runtime_id; actions, toggle state)."""
    out = {k: v for k, v in props.items() if k != "runtime_id"}
    out.update(_capabilities(node, pyatspi, props))
    return out


def _next_snapshot() -> int:
    return next(_SNAPSHOTS)


def _remember(ref: int, props: dict, snapshot: int) -> None:
    """What the element behind ref looked like when it was handed out (or last acted on)."""
    rect = props.get("rect") or {}
    with _SEEN_LOCK:
        _SEEN[ref] = {"snapshot": snapshot, "name": props.get("name") or "",
                      "text": (props.get("text") or "")[:500], "role": props.get("role") or "",
                      "editable": bool(props.get("editable")),
                      "rect": {k: int(rect.get(k, 0)) for k in ("left", "top", "width", "height")}}
        _SEEN.move_to_end(ref)
        while len(_SEEN) > MAX_SEEN:
            _SEEN.popitem(last=False)


def _seen(ref: int) -> dict | None:
    with _SEEN_LOCK:
        entry = _SEEN.get(ref)
        return dict(entry) if entry else None


def _hand_out(props: dict, snapshot: int) -> int:
    ref = refs.TABLE.add_element(props, 0, props["role"])
    if refs.is_quiet():
        return ref          # a settle read: what the ref was handed out as stays (refs.quiet)
    _remember(ref, props, snapshot)
    return ref


def _entry(node, pyatspi, path: tuple[int, ...], snapshot: int | None = None) -> dict:
    props = _props(node, pyatspi, path)
    ref = _hand_out(props, _next_snapshot() if snapshot is None else snapshot)
    return _public(node, pyatspi, props) | {"ref": ref}


def _short(text: str, limit: int = 30) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def changes(seen: dict, live: dict, compare_text: bool = True) -> list[str]:
    """How an element differs from when its ref was handed out (empty: not stale).
    Text is compared only on roles nobody types into (a field's or terminal's
    text changes with use, as a Windows field's value does)."""
    out = []
    if seen["role"] != (live.get("role") or ""):
        out.append(f'role {_short(seen["role"])}->{_short(live.get("role") or "")}')
    if seen["name"] != (live.get("name") or ""):
        out.append(f'name "{_short(seen["name"])}"->"{_short(live.get("name") or "")}"')
    if compare_text and (_editable_role(seen["role"], seen.get("editable", False))
                         or _editable_role(live.get("role") or "", bool(live.get("editable")))):
        compare_text = False
    if compare_text and seen["text"] != (live.get("text") or "")[:500]:
        out.append(f'text "{_short(seen["text"])}"->"{_short(live.get("text") or "")}"')
    old, new = seen["rect"], live.get("rect") or {}
    moved = max(abs(int(new.get("left", 0)) - old["left"]), abs(int(new.get("top", 0)) - old["top"]))
    if moved > STALE_PX:
        out.append(f"moved {moved} px")
    resized = max(abs(int(new.get("width", 0)) - old["width"]),
                  abs(int(new.get("height", 0)) - old["height"]))
    if resized > STALE_PX:
        out.append(f"resized {resized} px")
    return out


def _check_fresh(ref: int, live: dict, compare_text: bool = True) -> dict | None:
    """XError if the ref's element changed since it was handed out; its remembered state."""
    seen = _seen(ref)
    if seen is None:
        return None
    diff = changes(seen, live, compare_text)
    if diff:
        raise XError(f"ref {ref} is stale (snapshot {seen['snapshot']}): {', '.join(diff)}; "
                     "run ui.find again (or stale_ok=true to act on it anyway)")
    return seen


def _x_title(window_id: str) -> str:
    """The title of the X window with this id ("" when there is none)."""
    try:
        from musegadget.platforms.linux import xwindows
        return next((w.get("title") or "" for w in xwindows.windows({})["windows"]
                     if str(w.get("id")) == window_id), "")
    except Exception:
        return ""


def _window_root(params: dict, pyatspi, desktop):
    """Select a top-level AT-SPI frame; use X11's foreground title by default and,
    when no frame carries that title, the focused/active application window.
    ``window`` names a frame as on Windows: title substring, else an alias,
    else the program (the AT-SPI application the frame belongs to)."""
    wanted = str(params.get("window") or "").strip()
    explicit = bool(wanted)
    if not wanted:
        try:
            from musegadget.platforms.linux import xwindows
            active = next((w for w in xwindows.windows({})["windows"] if w.get("foreground")), None)
            wanted = active.get("title", "") if active else ""
        except Exception:
            wanted = ""
    frames = []
    stack = [(desktop, (), "")]
    seen = 0
    while stack and seen < 5000:
        node, path, app = stack.pop()
        seen += 1
        if len(path) == 1:
            app = _name(node)           # the application: the program the frames belong to
        role = _role(node).lower()
        if role in ("frame", "window", "dialog"):
            active = _state(node, pyatspi, "active") or _state(node, pyatspi, "focused")
            frames.append({"node": node, "path": path, "title": _name(node), "exe": _program(app),
                           "hwnd": None, "foreground": active,
                           "showing": _state(node, pyatspi, "showing") or _state(node, pyatspi, "visible")})
            continue
        for index, child in reversed(_children(node)):
            stack.append((child, path + (index,), app))

    def order(f):
        return (not f["foreground"], not f["showing"])
    if explicit and wanted.isdigit():
        wanted = _x_title(wanted) or wanted     # an X window id (ui.windows' id/hwnd): its title
    if wanted:
        matches = _select_windows(wanted, frames) if explicit else \
            [f for f in frames if wanted.casefold() in f["title"].casefold()]
        if not matches and explicit:
            raise XError(f"no AT-SPI window titled like {wanted!r} (title, alias or program name)")
        if matches:
            best = sorted(matches, key=order)[0]
            return best["node"], best["path"]
    if frames:
        best = sorted(frames, key=order)[0]
        return best["node"], best["path"]
    return desktop, ()


def _walk(root, root_path: tuple[int, ...], depth_limit: int, node_limit: int):
    stack = [(root, root_path, 0)]
    visited = 0
    while stack and visited < node_limit:
        node, path, depth = stack.pop()
        visited += 1
        yield node, path, depth
        if depth < depth_limit:
            for index, child in reversed(_children(node)):
                stack.append((child, path + (index,), depth + 1))


def _int(value, key, low, high, default):
    if value is None:
        return default
    if isinstance(value, bool):
        raise XError(f"{key} must be an integer")
    try:
        result = int(value)
    except (TypeError, ValueError):
        raise XError(f"{key} must be an integer") from None
    if result != value or not low <= result <= high:
        raise XError(f"{key} must be {low}..{high}")
    return result


FULL_KEYS = ("automation_id", "class_name", "inside_class", "not_inside_class")
CRITERIA_KEYS = ("name", "role", "control_type", "automation_id", "class_name")
MAX_ANCESTOR_LEVELS = 12    # how far up inside_class looks, as on Windows


def role_matches(wanted: str, role: str) -> bool:
    """role/control_type: an AT-SPI role substring, or a Windows control type
    (Button, Edit, CheckBox...) as the roles it stands for."""
    wanted, role = wanted.strip().casefold(), (role or "").casefold()
    if not wanted:
        return True
    key = wanted.replace(" ", "").replace("_", "")
    if key.endswith("control") and key != "control":
        key = key[:-len("control")]
    if key in CONTROL_TYPE_ROLES and role in CONTROL_TYPE_ROLES[key]:
        return True
    return wanted in role


def _wants_full(params: dict) -> bool:
    return any(params.get(k) for k in FULL_KEYS)


def _include_offscreen(params: dict) -> bool:
    return bool(params.get("include_offscreen") or params.get("raw"))


def _is_match(props, params, ancestors: list[str] = ()):
    name = str(params.get("name") or "")
    role = str(params.get("role") or params.get("control_type") or "")
    if name:
        candidate = props["name"]
        if params.get("exact"):
            if candidate.casefold() != name.casefold():
                return False
        elif name.casefold() not in candidate.casefold():
            return False
    if role and not role_matches(role, props["role"]):
        return False
    automation_id = params.get("automation_id")
    if automation_id and props.get("automation_id", "") != str(automation_id):
        return False
    class_name = str(params.get("class_name") or "").casefold()
    if class_name and class_name not in (props.get("class_name") or "").casefold():
        return False
    classes = [(props.get("class_name") or "").casefold(), *ancestors]
    inside = str(params.get("inside_class") or "").strip().casefold()
    if inside and not any(inside in c for c in classes):
        return False
    outside = str(params.get("not_inside_class") or "").strip().casefold()
    if outside and any(outside in c for c in classes):
        return False
    if params.get("focused") and not props["focused"]:
        return False
    if not _include_offscreen(params) and props["offscreen"]:
        return False
    return True


MENU_WINDOW_ROLES = ("menu", "popup menu", "window")


def _open_menus(desktop, pyatspi, root_path: tuple) -> list:
    """(node, path) of the program's open menus and pop-ups: on AT-SPI a menu is a
    separate top-level window of the application, so a search of one frame would not
    see it. Showing ones only, the frame itself left out."""
    if len(root_path) < 2:
        return []
    app = next((c for i, c in _children(desktop) if i == root_path[0]), None)
    if app is None:
        return []
    out = []
    for index, child in _children(app):
        if (root_path[0], index) == tuple(root_path[:2]):
            continue
        if _role(child).casefold() not in MENU_WINDOW_ROLES:
            continue
        if _state(child, pyatspi, "showing") or _state(child, pyatspi, "visible"):
            out.append((child, (root_path[0], index)))
    return out


def _matches(params: dict, max_results: int, root=None, budget: uibudget.Budget | None = None):
    """Up to max_results (node, path, props) params name, in tree order: the program's
    open menus first when searching a window, until the time budget (uibudget)."""
    pyatspi, desktop = _api()
    budget = budget if budget is not None else uibudget.Budget()
    roots = []
    if root is None:
        root, root_path = _window_root(params, pyatspi, desktop)
        roots = _open_menus(desktop, pyatspi, root_path)
    else:
        root, root_path = root
    roots.append((root, root_path))
    full = _wants_full(params)
    narrow = bool(params.get("inside_class") or params.get("not_inside_class"))
    wanted_action = str(params.get("action") or "").strip().lower()
    classes: dict = {}          # path -> class, for inside_class
    found = []
    more = False
    for node, path, top in _walk_roots(roots, budget):
        props = _props(node, pyatspi, path, full=full)
        ancestors = []
        if narrow:
            classes[path] = (props.get("class_name") or "").casefold()
            ancestors = [classes.get(path[:cut], "") for cut in
                         range(len(path) - 1, max(len(top), len(path) - MAX_ANCESTOR_LEVELS) - 1, -1)]
        if _is_match(props, params, ancestors):
            if wanted_action and wanted_action not in _capabilities(node, pyatspi, props)["actions"]:
                continue
            if len(found) == max_results:
                more = True
                break
            found.append((node, path, props))
    return pyatspi, found, more


def _walk_roots(roots: list, budget: uibudget.Budget):
    """(node, path, root path) under each root in turn, MAX_SEARCH_NODES in all,
    until the time budget runs out."""
    for root, root_path in roots:
        for node, path, _depth in _walk(root, root_path, MAX_DEPTH, MAX_SEARCH_NODES):
            if budget.scanned >= MAX_SEARCH_NODES or not budget.tick():
                return
            yield node, path, root_path


@_serialized
def tree(params: dict) -> dict:
    pyatspi, desktop = _api()
    started_at = False
    if params.get("ref") is not None:
        root, root_path = _resolve_ref(params["ref"], pyatspi, desktop)
    elif any(params.get(k) for k in CRITERIA_KEYS):
        # As on Windows: start at the index-th element ui.find would return.
        index = _int(params.get("index"), "index", 0, MAX_FIND - 1, 0)
        _pyatspi, found, _more = _matches(params, index + 1)
        if len(found) <= index:
            raise XError("no matching element found")
        root, root_path, _props_ = found[index]
        started_at = True
    else:
        root, root_path = _window_root(params, pyatspi, desktop)
    include_offscreen = _include_offscreen(params)
    max_depth = _int(params.get("depth"), "depth", 0, MAX_DEPTH, 4)
    limit = _int(params.get("limit"), "limit", 1, MAX_TREE_NODES, 300)
    count, more = 0, False
    snapshot = _next_snapshot()
    cuts: list = []             # (entry, children not read) where the limit stopped it
    at_depth = [0]
    budget = uibudget.Budget()

    def build(node, path, depth):
        nonlocal count, more
        count += 1
        budget.tick()
        props = _props(node, pyatspi, path)
        out = _public(node, pyatspi, props)
        out["ref"] = _hand_out(props, snapshot)
        children = []
        if depth < max_depth:
            kids = _children(node)
            for done, (index, child) in enumerate(kids):
                if count >= limit or budget.over():
                    more = True
                    cuts.append((out, len(kids) - done))
                    break
                if not include_offscreen and not (_state(child, pyatspi, "showing")
                                                  or _state(child, pyatspi, "visible")):
                    continue
                children.append(build(child, path + (index,), depth + 1))
        elif depth == max_depth:
            at_depth[0] += 1
        if children:
            out["children"] = children
        return out

    entry = build(root, root_path, 0)
    result = {"element": entry, "more": more, "node_count": count, "backend": "atspi",
              "snapshot": snapshot}
    if root_path == () and params.get("ref") is None and not started_at:
        result.update(_no_windows(desktop))
    if params.get("raw"):
        result["note"] = "raw on Linux: the whole AT-SPI tree, offscreen elements included"
    if more:
        # Same shape as Windows ui.tree: where it stopped, and how to go on.
        result["not_read"] = {
            "at_least": sum(n for _, n in cuts),
            "under": [{"ref": e.get("ref"), "name": e.get("name", ""), "role": e.get("role", ""),
                       "children_not_read": n} for e, n in cuts[:10]],
        }
        result["hint"] = (f"stopped at limit={limit} nodes: continue under one of not_read.under "
                          "with ui.tree ref=..., lower depth, or raise limit "
                          f"(max {MAX_TREE_NODES}); ui.find searches every depth")
    elif at_depth[0] and max_depth < MAX_DEPTH:
        result["depth_reached"] = (f"{at_depth[0]} elements sit at depth {max_depth}; any children "
                                   "they have were not read (raise depth, or ui.tree ref=... on one)")
    extra = budget.fields(count)
    extra.pop("count", None)
    return uibudget.join_note(result, extra)


@_serialized
def find(params: dict) -> dict:
    limit = _int(params.get("limit"), "limit", 1, MAX_FIND, 20)
    budget = uibudget.Budget()
    pyatspi, found, more = _matches(params, limit, budget=budget)
    snapshot = _next_snapshot()
    out = {"elements": [_entry(node, pyatspi, path, snapshot) for node, path, _props_ in found],
           "more": more, "backend": "atspi", "snapshot": snapshot, "count": len(found)}
    if params.get("raw"):
        out["note"] = "raw on Linux: the whole AT-SPI tree is searched, offscreen elements included"
    if not found and not budget.expired:
        out.update(_why_nothing(params, pyatspi))
    return uibudget.join_note(out, budget.fields(len(found)))


THIN_TREE = 3           # a window with this few elements has no real accessibility tree
COUNT_CAP = 40
NO_TREE_FIX = ("it draws its own UI or runs without accessibility (Qt: "
               "QT_LINUX_ACCESSIBILITY_ALWAYS_ON=1, Electron/Chrome: --force-renderer-accessibility); "
               "use screen.capture and click by coordinates instead")


def _no_windows(desktop) -> dict:
    """ui.tree found no AT-SPI window at all: say which programs did register and why
    the rest may be missing, instead of an empty desktop node."""
    apps = []
    for _index, app in _children(desktop):
        name = _name(app)
        try:
            kids = int(app.childCount)
        except Exception:
            kids = -1
        apps.append({"name": name or "?", "windows": kids if kids >= 0 else "unreadable"})
    if not apps:
        why = ("no program has registered with AT-SPI on this desktop: programs must start "
               "with the same DBUS_SESSION_BUS_ADDRESS as the daemon (the desktop session's bus, "
               "where at-spi-bus-launcher runs); restart them inside that session. "
               "Chromium/Brave/Electron: --force-renderer-accessibility; Qt: "
               "QT_LINUX_ACCESSIBILITY_ALWAYS_ON=1; GTK apps register by themselves")
    elif any(a["windows"] == "unreadable" for a in apps):
        why = ("some programs registered but cannot be read: the daemon and the programs run as "
               "different users or on different session buses; set MUSEGADGET_DESKTOP_UID to the "
               "desktop user's uid if the daemon guessed wrong")
    else:
        why = ("the registered programs expose no window (frame/window/dialog); "
               "browsers started before accessibility was switched on need a restart. " + NO_TREE_FIX)
    return {"reason": "no_tree", "apps": apps[:30],
            "hint": f"no AT-SPI window found: {why}. Meanwhile use screen.capture/screen.ocr and click by coordinates"}


def _why_nothing(params: dict, pyatspi) -> dict:
    """When ui.find matched nothing: was it not there, or does the window have no
    accessibility tree to search? Same reason/hint as on Windows."""
    try:
        _pyatspi, desktop = _api()
        root, root_path = _window_root(params, pyatspi, desktop)
    except Exception:
        return {}
    front = None
    if not params.get("window"):
        try:
            from musegadget.platforms.linux import xwindows
            front = next((w for w in xwindows.windows({})["windows"] if w.get("foreground")), None)
        except Exception:
            front = None
    info: dict = {}
    if front:
        info["window"] = {"title": front["title"], "exe": front.get("exe", "")}
        title = front["title"].strip().lower()
        if title and title not in _name(root).lower():
            # No AT-SPI frame carries the front window's title: it has no tree here.
            info.update(reason="no_tree", hint=f"{front['title']!r} exposes no AT-SPI tree: {NO_TREE_FIX}")
            return info
    count = sum(1 for _ in _walk(root, root_path, MAX_DEPTH, COUNT_CAP + 1)) - 1
    info["element_count"] = count if count < COUNT_CAP else f"{COUNT_CAP}+"
    label = repr(_name(root) or "the window")
    if count <= THIN_TREE:
        info.update(reason="no_tree", hint=f"{label} exposes only {count} accessibility elements: {NO_TREE_FIX}")
    else:
        info.update(reason="not_found", hint=(
            f"{label} has an accessibility tree but nothing matched: name is a substring "
            "match, so check the spelling, look with ui.tree, or add include_offscreen=true"))
    return info


def _resolve_ref(value, pyatspi, desktop):
    try:
        ref = refs.ref_param(value)
    except ValueError as exc:
        raise XError(str(exc)) from None
    entry = refs.TABLE.get(ref) if ref else None
    if not entry or entry.get("kind") != "element":
        raise XError(f"unknown AT-SPI ref {value}; refs come from ui.find or ui.tree")
    runtime_id = tuple(entry.get("runtime_id") or ())
    path = tuple(runtime_id[3:])
    node = desktop
    for index in path:
        children = _children(node)
        child = next((child for i, child in children if i == index), None)
        if child is None:
            raise XError(f"AT-SPI ref {value} is gone: its element no longer exists; run ui.find again")
        node = child
    return node, path


def _desc(node) -> str:
    try:
        value = node.description
        if callable(value):
            value = value()
        return str(value or "")
    except Exception:
        try:
            return str(node.getDescription() or "")
        except Exception:
            return ""


LABEL_ROLES = ("label", "static", "text")
MAX_CANDIDATES = 5          # find_text: how many matches an ambiguous error lists


def _by_text(params: dict, pyatspi, desktop):
    """The one visible element find_text names: (node, path, props); XError otherwise."""
    needle = params.get("find_text")
    if not isinstance(needle, str) or not needle.strip():
        raise XError("find_text must be non-empty text")
    wanted = needle.strip().casefold()
    role = str(params.get("role") or params.get("control_type") or "").casefold()
    root, root_path = _window_root(params, pyatspi, desktop)
    visible, offscreen = [], 0
    for node, path, _depth in _walk(root, root_path, MAX_DEPTH, MAX_SEARCH_NODES):
        if path == root_path:
            continue                        # the window itself
        props = _props(node, pyatspi, path, full=False)
        if role and role not in props["role"].casefold():
            continue
        fields = [f.strip().casefold() for f in (props["name"], props["text"], _desc(node)) if f.strip()]
        if not any(wanted in f for f in fields):
            continue
        if props["offscreen"]:
            offscreen += 1
            continue
        visible.append((node, path, props, wanted in fields))
    # A button's own label repeats its text: keep the button, not the label inside it.
    paths = {m[1]: m for m in visible}
    visible = [m for m in visible
               if not (m[2]["role"].casefold() in LABEL_ROLES
                       and any(m[1][:cut] in paths for cut in range(len(root_path) + 1, len(m[1]))))]
    exact = [m for m in visible if m[3]]
    if len(exact) > 1:      # a label beside its control: prefer the one that is not a plain label
        acting = [m for m in exact if m[2]["role"].casefold() not in LABEL_ROLES]
        exact = acting if len(acting) == 1 else exact
    if len(exact) == 1:
        return exact[0][:3]
    if len(visible) == 1:
        return visible[0][:3]
    if not visible:
        hint = (f"; {offscreen} match{'es are' if offscreen != 1 else ' is'} offscreen; scroll first"
                if offscreen else "; check the spelling or look with ui.find")
        raise XError(f"no visible element with text {needle!r}{hint}")
    snapshot = _next_snapshot()
    picks = sorted(visible, key=lambda m: not m[3])[:MAX_CANDIDATES]
    listed = []
    for node, path, props, _exact in picks:
        ref = _hand_out(props, snapshot)
        r = props["rect"]
        listed.append(f'ref {ref} {props["role"]} {(props["name"] or props["text"])[:40]!r} '
                      f'at {r["left"]},{r["top"]} {r["width"]}x{r["height"]}')
    more = f" (+{len(visible) - MAX_CANDIDATES} more)" if len(visible) > MAX_CANDIDATES else ""
    # Same wording as Windows ui.act find_text.
    raise XError(f"{len(visible)} visible elements match {needle!r}{more}: {'; '.join(listed)}; "
                 "act on one by ref, or narrow with window/role")


_BUTTONS = {"left": 1, "middle": 2, "right": 3}


def toggle_target(state) -> str | None:
    """Wanted toggle state for a state param ("on"/"off"); None means flip once."""
    if state in (None, ""):
        return None
    if isinstance(state, bool):
        return "on" if state else "off"
    key = str(state).strip().lower()
    if key in ("true", "1", "checked"):
        key = "on"
    if key in ("false", "0", "unchecked"):
        key = "off"
    if key not in ("on", "off"):
        raise XError("state must be on or off")
    return key


def _hover_ms(params: dict) -> int:
    try:
        wait_ms = int(params.get("hover_ms") or HOVER_MS)
    except (TypeError, ValueError):
        raise XError("hover_ms must be a whole number") from None
    if not 0 < wait_ms <= MAX_HOVER_MS:
        raise XError(f"hover_ms must be 1..{MAX_HOVER_MS}")
    return wait_ms


def _check_act_params(action: str, params: dict) -> None:
    """Refuse a bad parameter before anything is touched."""
    text = params.get("text")
    if action in ("set_text", "type") and not isinstance(text, str):
        if not (action == "set_text" and isinstance(params.get("value"), str)):
            raise XError(f"ui.act {action} needs text")
    if action == "set_value" and not isinstance(params.get("value"), str):
        if not isinstance(text, str):
            raise XError("value is required for set_value")
    if action == "click" and str(params.get("button") or "left").lower() not in _BUTTONS:
        raise XError("button must be left, right or middle")
    if action == "toggle":
        toggle_target(params.get("state"))
    if action == "hover":
        _hover_ms(params)


@_serialized
def act(params: dict) -> dict:
    by_text = params.get("find_text") not in (None, "")     # "" is not given, as on Windows
    action = str(params.get("action") or ("click" if by_text else "")).lower()
    if action not in ACTIONS:
        raise XError(f"ui.act action must be one of {', '.join(ACTIONS)} on Linux AT-SPI")
    _check_act_params(action, params)
    if by_text and (params.get("ref") is not None or params.get("name")):
        raise XError("give find_text or ref/name, not both")
    pyatspi, desktop = _api()
    number = None
    if by_text:
        node, path, props = _by_text(params, pyatspi, desktop)
    elif params.get("ref") is not None:
        node, path = _resolve_ref(params["ref"], pyatspi, desktop)
        number = refs.ref_param(params["ref"])
    else:
        index = _int(params.get("index"), "index", 0, MAX_FIND - 1, 0)
        criteria = {k: v for k, v in params.items() if k != "action"}     # not ui.find's filter
        budget = uibudget.Budget()
        _pyatspi, found, _more = _matches(criteria, index + 1, budget=budget)
        if len(found) <= index:
            if budget.expired:
                raise XError(f"no matching AT-SPI element found before the {uibudget.BUDGET_S:g} s "
                             f"time budget ran out ({budget.scanned} elements scanned)")
            raise XError("no matching AT-SPI element found")
        node, path, _props_ = found[index]
    props = _props(node, pyatspi, path)
    seen = _seen(number) if number else None
    writes = ("set_text", "set_value", "type")
    if number and action != "get_text" and not params.get("stale_ok"):
        # our own typing changes a text field: set_text/type do not compare its text
        _check_fresh(number, props, compare_text=action not in writes)
    out = {"action": action, "backend": "atspi"}
    _do(action, node, path, props, params, pyatspi, desktop, out)
    snapshot = seen["snapshot"] if seen else _next_snapshot()
    if by_text:
        out["matched_by"] = "find_text"
    if number:
        live = _props(node, pyatspi, path)
        out["element"] = _public(node, pyatspi, live) | {"ref": number}
        if action != "get_text":
            _remember(number, live, snapshot)       # now as we left it
    else:
        out["element"] = _entry(node, pyatspi, path, snapshot)
    out["ref"] = out["element"]["ref"]      # as on Windows: the ref acted on
    out["snapshot"] = snapshot
    return out


def _do(action: str, node, path, props: dict, params: dict, pyatspi, desktop, out: dict) -> None:
    text = params.get("text")
    if action == "get_text":
        value = props["text"] or props["name"]
        out.update(text=value[:MAX_TEXT_CHARS], source="atspi" if props["text"] else "name")
        return
    button = str(params.get("button") or "left").lower()
    if action == "click" and (params.get("double") or button != "left"):
        _offscreen_check(props)
    outcome.sending()       # from here the element (or the desktop) may be acted on
    if action == "click":
        if params.get("double") or button != "left":
            out["method"] = _click_center(props, _BUTTONS[button], 2 if params.get("double") else 1)
        else:
            out["method"] = _click(node, props)
    elif action == "invoke":
        out["method"] = _invoke(node)
    elif action == "focus":
        out["method"] = _focus(node, props)
    elif action == "set_text":
        out["method"] = _set_text(node, props, text if isinstance(text, str) else params["value"])
    elif action == "set_value":
        value = params.get("value")
        out.update(_set_value(node, props, value if isinstance(value, str) else text, pyatspi))
    elif action == "type":
        _focus(node, props)
        _x_input(lambda d: _xsteps()._type(d, text))
        out["method"] = "keyboard"
    elif action == "toggle":
        out.update(_toggle(node, props, params.get("state"), pyatspi))
    elif action == "select":
        out.update(_select(node, path, props, pyatspi, desktop))
    elif action in ("expand", "collapse"):
        out.update(_expand(node, props, action, pyatspi))
    elif action == "scroll_into_view":
        out["method"] = _scroll_into_view(node, pyatspi)
    else:
        out.update(_hover(node, props, params, pyatspi, desktop))


def _offscreen_check(props: dict) -> None:
    if props["offscreen"]:
        raise XError("element is offscreen; scroll_into_view it first")


def _do_named(node, wanted: tuple) -> str | None:
    """Run the first of the element's own actions named in wanted; its name, or None."""
    try:
        action = node.queryAction()
        names = [str(action.getName(i) or "").lower() for i in range(int(action.nActions))]
    except Exception:
        return None
    for name in wanted:
        if name in names:
            try:
                if action.doAction(names.index(name)):
                    return name
            except Exception:
                return None
    return None


def _invoke(node) -> str:
    done = _do_named(node, INVOKE_ACTIONS)
    if done is None:
        raise XError("element does not support invoke")
    return f"action {done}"


def _settled(read, done, sleep=None) -> object:
    """Read again until done(value) or about SETTLE_S has passed; the last value."""
    sleep = sleep or time.sleep
    value = read()
    for _ in range(5):
        if done(value):
            break
        sleep(SETTLE_S / 5)
        value = read()
    return value


def _toggle(node, props: dict, state, pyatspi) -> dict:
    names = _action_names(node)
    if not _toggleable(props["role"], _states(node), pyatspi, names):
        raise XError("element does not support toggle")
    wanted = toggle_target(state)
    current = lambda: _toggle_state(_states(node), pyatspi)     # noqa: E731
    method = None
    for _ in range(3):      # off -> on may pass through indeterminate
        before = current()
        if wanted is not None and before == wanted:
            break
        done = _do_named(node, ("toggle", "check", "uncheck", "click", "press", "activate"))
        method = f"action {done}" if done else _click_center(props)
        after = _settled(current, lambda v: v != before)
        if wanted is None:
            break
        if after == before:
            break           # it does not change: no point pressing again
    out = {"state": current(), "method": method or "unchanged"}
    if wanted is not None and out["state"] != wanted:
        out["note"] = f"the element stayed {out['state']} (wanted {wanted})"
    return out


def _node_at(desktop, path: tuple[int, ...]):
    node = desktop
    for index in path:
        node = next((child for i, child in _children(node) if i == index), None)
        if node is None:
            return None
    return node


def _select(node, path, props: dict, pyatspi, desktop) -> dict:
    """Select the element in its parent: the parent's Selection, else its own
    select/click action (a tab, a radio button), else a click on it."""
    names = _action_names(node)
    states = _states(node)
    parent = _node_at(desktop, path[:-1]) if path else None
    method = None
    if parent is not None:
        try:
            if parent.querySelection().selectChild(path[-1]):
                method = "Selection"
        except Exception:
            method = None
    if method is None:
        if not _selectable(props["role"], states, pyatspi, names):
            raise XError("element does not support select")
        done = _do_named(node, ("select", "switch", "check", "activate", "click", "press",
                                "dodefault"))
        method = f"action {done}" if done else _click_center(props)
    out = {"method": method}
    if _has(states, pyatspi, "selectable"):
        out["selected"] = _settled(lambda: _state(node, pyatspi, "selected"), bool)
    return out


def _expand(node, props: dict, action: str, pyatspi) -> dict:
    names = _action_names(node)
    states = _states(node)
    if not _expandable(props["role"], states, pyatspi, names):
        raise XError(f"element does not support {action}")
    want_open = action == "expand"
    knows = _has(states, pyatspi, "expandable")
    expanded = lambda: _state(node, pyatspi, "expanded")      # noqa: E731
    if knows and expanded() == want_open:
        return {"method": "already expanded" if want_open else "already collapsed",
                "expanded": want_open}
    wanted = (action,) + EXPAND_ACTIONS
    if props["role"].casefold() in ("combo box", "menu", "toggle button", "push button") or knows:
        wanted += ("press", "click", "open", "activate")
    done = _do_named(node, wanted)
    if done is None:
        raise XError(f"element does not support {action}")
    out = {"method": f"action {done}"}
    if knows:
        out["expanded"] = _settled(expanded, lambda v: v == want_open)
    elif done in EXPAND_ACTIONS:
        out["note"] = (f"the element does not say whether it is expanded; {done!r} flips it, "
                       "so check the result (ui.tree)")
    return out


def _scroll_into_view(node, pyatspi) -> str:
    try:
        if node.queryComponent().scrollTo(getattr(pyatspi, "SCROLL_ANYWHERE", 6)):
            return "scrollTo"
    except Exception:
        pass
    try:
        if node.queryComponent().grabFocus():
            return "grabFocus"      # focusing scrolls most lists and pages to the element
    except Exception:
        pass
    raise XError("element does not support scroll_into_view")


def _number(text: str):
    try:
        return float(str(text).strip().replace(",", "."))
    except (TypeError, ValueError):
        return None


MAX_STEPS = 500


def _step_value(node, iface, number: float, got: float) -> tuple[float, bool]:
    """A slider that ignores a written value (Chromium's range input): walk it there
    with its own increment/decrement actions while each step brings it closer."""
    names = _action_names(node)
    if "increment" not in names or "decrement" not in names:
        return got, False
    action = node.queryAction()
    stepped = False
    for _ in range(MAX_STEPS):
        if abs(got - number) < 1e-6:
            break
        index = names.index("increment" if number > got else "decrement")
        try:
            action.doAction(index)
            now = float(iface.currentValue)
        except Exception:
            break
        if abs(now - number) >= abs(got - number):
            if abs(now - number) > abs(got - number):     # overshot a step: one back
                try:
                    action.doAction(names.index("decrement" if number > got else "increment"))
                    now = float(iface.currentValue)
                except Exception:
                    pass
            got = now
            break
        got, stepped = now, True
    return got, stepped


def _set_value(node, props: dict, value: str, pyatspi) -> dict:
    """Windows' set_value: a slider/spin button's Value, else the text."""
    number = _number(value)
    if number is not None and (props["role"].casefold() in VALUE_ROLES
                               or not _has_iface(node, "EditableText")):
        try:
            iface = node.queryValue()
            iface.currentValue = number
            got = _settled(lambda: float(iface.currentValue), lambda v: abs(v - number) < 1e-6)
            method = "Value"
            if abs(got - number) >= 1e-6:
                got, stepped = _step_value(node, iface, number, got)
                method = "Value, then increment/decrement" if stepped else method
            out = {"method": method, "value": got, "verified": abs(got - number) < 1e-6}
            try:
                out["range"] = {"min": float(iface.minimumValue), "max": float(iface.maximumValue)}
            except Exception:
                pass
            if not out["verified"]:
                out["note"] = "the control settled on another value (it may move in steps)"
            return out
        except Exception:
            pass
    method = _set_text(node, props, value)
    got = _settled(lambda: _text(node), lambda v: v == value)
    out = {"method": method, "verified": got == value if got or method == "EditableText" else None}
    if got:
        out["value"] = got[:MAX_TEXT_CHARS]
    if out["verified"] is False:
        out["note"] = "the field shows something else after writing (it may reformat input)"
    return out


def _census(pyatspi, desktop) -> dict:
    """Top-level windows, menus and tooltips showing now: key -> (node, path)."""
    out = {}
    for app_index, app in _children(desktop):
        for index, child in _children(app):
            role = _role(child).casefold()
            if role not in POPUP_ROLES:
                continue
            if not (_state(child, pyatspi, "showing") or _state(child, pyatspi, "visible")):
                continue
            out[(app_index, index, role, _name(child))] = (child, (app_index, index))
    return out


def _hover(node, props: dict, params: dict, pyatspi, desktop) -> dict:
    """Rest the pointer on the element, then report what came up (as on Windows)."""
    wait_ms = _hover_ms(params)
    _offscreen_check(props)
    rect = props["rect"]
    if rect["width"] <= 0 or rect["height"] <= 0:
        raise XError("the element has no screen position to hover")
    before = _census(pyatspi, desktop)
    x, y = props["center"]["x"], props["center"]["y"]
    from musegadget.platforms.linux import xinput

    def go(d):      # two real moves: hover menus open on movement, not on a jump alone
        xinput._move(d, x - 2, y - 2)
        time.sleep(0.03)
        xinput._move(d, x, y)
    _x_input(go)
    time.sleep(wait_ms / 1000)
    snap = _next_snapshot()     # the refs of what appeared belong to this command
    shown = []
    after = _census(pyatspi, desktop)
    for key, (child, child_path) in after.items():
        if key not in before:
            shown.append(_entry(child, pyatspi, child_path, snap))
    out = {"method": "mouse", "point": {"x": x, "y": y}, "hover_ms": wait_ms,
           "appeared": shown[:20], "appeared_count": len(shown), "appeared_snapshot": snap}
    if len(shown) > 20:
        out["more"] = True
    return out


def _xsteps():
    from musegadget.platforms.linux import xsteps
    return xsteps


def _x_input(fn) -> None:
    """fn(display) through X input (XTEST), or the uinput seat on Wayland."""
    from musegadget.platforms.linux import xsession
    xsession.run_input(fn)


def _click_center(props: dict, button: int = 1, clicks: int = 1) -> str:
    rect = props["rect"]
    if rect["width"] <= 0 or rect["height"] <= 0:
        raise XError("the element has no action to click and no screen position")
    x, y = props["center"]["x"], props["center"]["y"]
    from musegadget.platforms.linux import xinput

    def go(d):
        xinput._move(d, x, y)
        time.sleep(xinput.HOVER_S)
        xinput._click(d, button, clicks)
    _x_input(go)
    return f"mouse at {x},{y}"


def _click(node, props: dict) -> str:
    """The element's own click/press/activate action, else a mouse click on its center."""
    try:
        action = node.queryAction()
        names = [str(action.getName(i) or "").lower() for i in range(int(action.nActions))]
    except Exception:
        names = []
    for wanted in CLICK_ACTIONS:
        if wanted in names:
            try:
                if action.doAction(names.index(wanted)):
                    return f"action {wanted}"
            except Exception:
                break
    return _click_center(props)


def _focus(node, props: dict) -> str:
    try:
        if node.queryComponent().grabFocus():
            return "grabFocus"
    except Exception:
        pass
    return _click_center(props)


def _set_text(node, props: dict, text: str) -> str:
    try:
        if node.queryEditableText().setTextContents(text):
            return "EditableText"
    except Exception:
        pass
    _focus(node, props)
    xsteps = _xsteps()

    def go(d):          # select all, then type over it
        xsteps._combo(d, [_keysym("Control_L"), _keysym("a")])
        xsteps._type(d, text)
    _x_input(go)
    return "keyboard"


def _keysym(name: str) -> int:
    from Xlib import XK
    return XK.string_to_keysym(name)


@_serialized
def ref_point(ref, stale_ok: bool = False) -> tuple[int, int]:
    """Screen center of an AT-SPI ref (its live position; where it was last seen when
    AT-SPI itself is unreachable). A ref whose element is gone or changed is refused."""
    try:
        number = refs.ref_param(ref)
    except ValueError as exc:
        raise XError(str(exc)) from None
    entry = refs.TABLE.get(number) if number else None
    if not entry:
        raise XError(f"unknown ref {ref}; refs come from ui.find, ui.tree or observe")
    rect = entry.get("rect") or {}
    runtime_id = tuple(entry.get("runtime_id") or ())
    if entry.get("kind") == "element" and runtime_id[:1] == ("atspi",):
        try:
            pyatspi, desktop = _api()
        except XError:
            pyatspi = None          # AT-SPI gone: where it was last seen
        if pyatspi is not None:
            node, path = _resolve_ref(number, pyatspi, desktop)     # gone: refused
            props = _props(node, pyatspi, path)
            seen = _seen(number)
            if not stale_ok:
                _check_fresh(number, props)
            if seen:
                _remember(number, props, seen["snapshot"])
            live = props["rect"]
            if live["width"] > 0 and live["height"] > 0:
                rect = live
    left, top = rect.get("left", 0), rect.get("top", 0)
    right, bottom = rect.get("right", left), rect.get("bottom", top)
    if right <= left or bottom <= top:
        raise XError(f"ref {ref} has no screen position; give x/y")
    return (left + right) // 2, (top + bottom) // 2


def availability() -> dict:
    """For capabilities: can ui.* read this desktop through AT-SPI (cheap; no D-Bus call)."""
    if importlib.util.find_spec("pyatspi") is None:
        return {"available": False,
                "reason": "AT-SPI bindings missing (apt install python3-pyatspi at-spi2-core)"}
    from musegadget.platforms.linux import xsession
    if not xsession.ensure_session_bus():
        return {"available": False, "reason": "no desktop D-Bus session found"}
    return {"available": True}


def _windows_like(query: str) -> list[dict]:
    """Top-level X11 windows whose title (or program) matches, front-most first,
    in the Windows shape (hwnd; rect with right/bottom; None when minimized)."""
    from musegadget.platforms.linux import xwindows
    items = [dict(i, hwnd=i.get("id"), foreground=bool(i.get("foreground")))
             for i in xwindows.windows({})["windows"]]
    found = sorted(_select_windows(query, items), key=lambda i: not i.get("foreground"))
    out = []
    for item in found:
        shaped = dict(item, hwnd=item.get("id"))
        box = item.get("rect")
        if box is not None:
            shaped["rect"] = {"left": box["left"], "top": box["top"],
                              "right": box["left"] + box["width"], "bottom": box["top"] + box["height"]}
        out.append(shaped)
    return out


ELEMENT_KEYS = ("name", "role", "control_type", "automation_id", "class_name")
NARROW_KEYS = ("inside_class", "not_inside_class")


def _wait_condition(params: dict):
    """(kind, check() -> (met, hit dict), poll seconds, what for messages).
    Kinds are Windows' own: element, window, text (OCR)."""
    from musegadget import triggers
    gone = bool(params.get("gone"))
    by_node = any(params.get(k) for k in ELEMENT_KEYS)
    ocr_text = params.get("ocr_text")
    kinds = [k for k, on in (("element", by_node), ("text", ocr_text not in (None, "")),
                             ("window", bool(params.get("window")) and not by_node)) if on]
    if not by_node and any(params.get(k) for k in NARROW_KEYS):
        raise XError("inside_class/not_inside_class narrow an element condition: "
                     "give name/automation_id/control_type/class_name too")
    if len(kinds) != 1:
        raise XError("ui.wait needs exactly one condition: name/role (an element), window "
                     "(a window), or ocr_text (text on screen)")
    kind = kinds[0]     # x/y/width/height without ocr_text: ignored, as on Windows
    if kind == "element":
        def check():
            with _LOCK:             # per check, not across the sleeps
                try:
                    pyatspi, found, _more = _matches(params, 1)
                except XError as exc:
                    if params.get("window") and "no AT-SPI window" in str(exc):
                        found = []  # its window is not open (yet / any more)
                    else:
                        raise
                if found and not gone:
                    node, path, _props_ = found[0]
                    return True, _entry(node, pyatspi, path)
                return bool(found) != gone, {}
        what = "element " + ", ".join(f"{k}={params[k]!r}" for k in ELEMENT_KEYS + NARROW_KEYS
                                      + ("window",) if params.get(k))
        return kind, check, WAIT_POLL_S, what
    if kind == "window":
        query = str(params["window"])
        condition = triggers.Window({"window": query, "gone": gone}, find=_windows_like)

        def check():
            met, _point, info = condition.check()
            if not met:
                return False, {}
            if gone:
                return True, {}
            found = _windows_like(query)
            return True, (found[0] if found else dict(info))
        return kind, check, WAIT_POLL_S, f"window {{'window': {query!r}}}"
    if not isinstance(ocr_text, str) or not ocr_text.strip():
        raise XError("ocr_text must be non-empty text")
    from musegadget import ocr
    area_keys = ("x", "y", "width", "height", "scale", "origin_x", "origin_y", "zoom")
    try:
        condition = triggers.Text({**{k: params[k] for k in area_keys if params.get(k) is not None},
                                   "text": ocr_text, "gone": gone}, read=lambda: [])
    except triggers.TriggerError as exc:
        raise XError(str(exc)) from None
    area = condition.area
    grab = ({"x": area["left"], "y": area["top"], "width": area["width"], "height": area["height"]}
            if area else {})
    if params.get("zoom") is not None:
        grab["zoom"] = condition.zoom

    def read():
        try:
            return ocr.read_area(dict(grab))[0]
        except ocr.OcrError as exc:
            raise XError(str(exc)) from None
    condition.read = read

    def check():
        met, point, info = condition.check()
        if not met:
            return False, {}
        if gone:
            return True, {}
        hit = {"text": info.get("line", "")}
        if point is not None:
            hit["center"] = {"x": point[0], "y": point[1]}
        return True, hit
    return kind, check, OCR_POLL_S, f"text {ocr_text!r} (OCR)"


def wait(params: dict, clock=time.monotonic, sleep=time.sleep) -> dict:
    """Same result as Windows ui.wait: ok, waited_ms, gone, (was_present),
    matched {kind, ...} and the hit under its kind (element/window/text)."""
    timeout_ms = _int(params.get("timeout_ms"), "timeout_ms", 0, 60_000, 10_000)
    gone = bool(params.get("gone"))
    kind, check, poll_s, what = _wait_condition(params)
    began = clock()
    deadline = began + timeout_ms / 1000
    was_present = None
    while True:
        started = clock()
        met, hit = check()
        if was_present is None:
            was_present = not met if gone else None
        if met:
            out = {"ok": True, "waited_ms": round((clock() - began) * 1000), "gone": gone}
            if gone:
                out["was_present"] = bool(was_present)
                given = {k: params[k] for k in ELEMENT_KEYS + NARROW_KEYS + ("window", "ocr_text")
                         if params.get(k)}
                out["matched"] = {"kind": kind, **given}
            else:
                out[kind] = hit
                out["matched"] = {"kind": kind, **hit}
            return out
        now = clock()
        if now >= deadline:
            raise XError(f"timed out after {round((now - began) * 1000)} ms waiting for {what} "
                         f"to {'disappear' if gone else 'appear'}")
        sleep(max(0.0, min(poll_s - (now - started), deadline - now)) if kind == "text"
              else min(poll_s, max(0.0, deadline - now)))


@_serialized
def element_at(params: dict) -> dict:
    for key in ("x", "y"):
        if isinstance(params.get(key), bool) or not isinstance(params.get(key), (int, float)):
            raise XError(f"{key} must be a number")
    try:
        x, y = raw_input.to_screen_point(params["x"], params["y"], params.get("scale"),
                                         params.get("origin_x") or 0, params.get("origin_y") or 0)
    except Exception as exc:
        raise XError(str(exc)) from None
    pyatspi, desktop = _api()
    root, root_path = _window_root(params, pyatspi, desktop)
    best = None
    for node, path, _depth in _walk(root, root_path, MAX_DEPTH, MAX_SEARCH_NODES):
        props = _props(node, pyatspi, path, full=False)
        r = props["rect"]
        if r["left"] <= x < r["right"] and r["top"] <= y < r["bottom"]:
            area = r["width"] * r["height"]
            if best is None or area < best[0]:
                best = (area, node, path)
    if best is None:
        raise XError("no AT-SPI element at that point; the app may not expose component geometry")
    snapshot = _next_snapshot()
    return {"element": _entry(best[1], pyatspi, best[2], snapshot), "backend": "atspi",
            "snapshot": snapshot}


# screen.capture marks=true: the AT-SPI roles a user acts on.
MARK_ROLES = frozenset({
    "push button", "button", "toggle button", "check box", "radio button", "link", "entry",
    "password text", "combo box", "menu item", "check menu item", "radio menu item", "menu",
    "page tab", "list item", "tree item", "table cell", "spin button", "slider", "switch",
    "option", "search box",
})
LABELLED_ROLES = ("list item", "tree item", "table cell", "menu item", "menu", "option")
MARK_SCAN = 400


def mark_actionable(entry: dict) -> bool:
    """For marks: a control by its AT-SPI role (items only with a label), or any editable field."""
    role = (entry.get("control_type") or "").casefold()
    if role in LABELLED_ROLES and not (entry.get("name") or entry.get("text") or "").strip():
        return False
    return role in MARK_ROLES or bool(entry.get("editable"))


@_serialized
def mark_source(params: dict):
    """marks.mark's source on Linux: the visible controls of the window (foreground,
    or ``window``) read through AT-SPI; refs are handed out for the ones drawn."""
    from musegadget import marks
    try:
        pyatspi, desktop = _api()
        root, root_path = _window_root({"window": params.get("window")} if params.get("window")
                                       else {}, pyatspi, desktop)
    except XError as exc:
        raise marks.NoMarks(str(exc)) from None
    if root_path == ():
        raise marks.NoMarks("no AT-SPI window to read (" + NO_TREE_FIX + ")")
    entries, seen = [], set()
    stack = [(root, root_path)]
    visited = 0
    while stack and visited < MAX_SEARCH_NODES and len(entries) < MARK_SCAN:
        node, path = stack.pop()
        visited += 1
        states = _states(node)
        if path != root_path and not (_has(states, pyatspi, "showing")
                                      or _has(states, pyatspi, "visible")):
            continue            # hidden: nothing under it shows either
        role = _role(node).casefold()
        if role in MARK_ROLES or _has(states, pyatspi, "editable"):
            props = _props(node, pyatspi, path, full=False)
            key = (props["name"], tuple(props["rect"].values()))
            entry = {k: v for k, v in props.items() if k != "runtime_id"}
            if key not in seen and mark_actionable(entry):
                seen.add(key)
                entry["_props"] = props
                entries.append(entry)
        for index, child in reversed(_children(node)):
            stack.append((child, path + (index,)))

    def assign(chosen):
        with _LOCK:
            snapshot = _next_snapshot()     # the refs drawn belong to this capture
            for entry in chosen:
                entry["ref"] = _hand_out(entry.pop("_props"), snapshot)
    note = "" if visited < MAX_SEARCH_NODES else f"stopped after {MAX_SEARCH_NODES} elements"
    return entries, assign, note, mark_actionable


@_serialized
def text_snapshot(area: dict | None = None) -> list[dict]:
    """Visible text elements and bounds, for Linux sequence.observe."""
    pyatspi, desktop = _api()
    root, root_path = _window_root({}, pyatspi, desktop)
    out = []
    snapshot = _next_snapshot()
    for node, path, _depth in _walk(root, root_path, MAX_DEPTH, MAX_SEARCH_NODES):
        props = _props(node, pyatspi, path, full=False)
        text = props["text"] or props["name"]
        rect = props["rect"]
        if not text.strip() or props["offscreen"] or rect["width"] <= 0 or rect["height"] <= 0:
            continue
        if area and not (rect["left"] < area["left"] + area["width"] and
                         rect["left"] + rect["width"] > area["left"] and
                         rect["top"] < area["top"] + area["height"] and
                         rect["top"] + rect["height"] > area["top"]):
            continue
        out.append({"text": text[:MAX_TEXT_CHARS], "rect": rect, "ref": _hand_out(props, snapshot)})
    return out


OPERATIONS = {"ui.tree": tree, "ui.find": find, "ui.act": act,
              "ui.wait": wait, "ui.element_at": element_at}
