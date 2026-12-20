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

from musegadget import raw_input, refs
from musegadget.xsession import XError

MAX_DEPTH = 30
MAX_TREE_NODES = 1000
MAX_SEARCH_NODES = 20_000
MAX_FIND = 100
MAX_TEXT_CHARS = 20_000
CLICK_ACTIONS = ("click", "press", "activate", "jump", "toggle")
ACTIONS = ("get_text", "click", "focus", "set_text", "type")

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
    from musegadget import winmgr
    query = str(query or "").strip()
    if not query:
        return []
    if query.isdigit():
        by_id = [i for i in items if str(i.get("hwnd")) == query]
        if by_id:
            return by_id
        from musegadget import winalias
        return winalias.select(query, items)
    return winmgr.match_windows(items, query)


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
            "foreground window; AT-SPI support varies by application. No AT-SPI window at all: "
            "reason no_tree, apps (the programs that registered) and a hint."
        ),
        "required": {},
        "optional": {
            "window": {"type": "string", "description": "Window title substring, program name or alias; defaults to foreground."},
            "depth": {"type": "integer", "description": "Tree depth. Default 4, max 30."},
            "limit": {"type": "integer", "description": "Max elements. Default 300, max 1000."},
            "include_offscreen": {"type": "boolean", "description": "Include elements not currently showing."},
            "ref": {"type": "integer", "description": "Read under this element (from ui.tree's not_read or ui.find) instead of the window."},
        },
    },
    "ui.find": {
        "description": ("Find Linux UI elements by AT-SPI name/role and return refs, bounds, state and exposed text. "
                        "No match: reason no_tree (the window has no AT-SPI tree: use screen.capture) or not_found, with a hint. "
                        "Each result has a snapshot number; a ref is refused later if its element changed."),
        "required": {},
        "optional": {
            "window": {"type": "string", "description": "Window title substring, program name or alias; defaults to foreground."},
            "name": {"type": "string", "description": "Name substring, case-insensitive."},
            "role": {"type": "string", "description": "AT-SPI role, e.g. push button, text, frame."},
            "exact": {"type": "boolean", "description": "Require an exact name match."},
            "focused": {"type": "boolean", "description": "Only focused elements."},
            "include_offscreen": {"type": "boolean", "description": "Include elements not currently showing."},
            "limit": {"type": "integer", "description": "Max results. Default 20, max 100."},
        },
    },
    "ui.act": {
        "description": (
            "Act on an AT-SPI element (a ref from ui.find/ui.tree, name/role, or find_text). get_text reads "
            "its text; click runs its click/press/activate action, else clicks its center; "
            "focus gives it keyboard focus; set_text replaces its text; type types text into it. "
            "The result's ref is the element acted on. "
            "A ref whose element changed since it was handed out (name, role, text of a non-editable "
            "element, moved/resized > 8 px) is refused as stale; get_text never refuses; the result "
            "carries the ref's snapshot."
        ),
        "required": {"action": {"type": "string",
                                "description": "get_text, click, focus, set_text or type."}},
        "optional": {
            "text": {"type": "string", "description": "For set_text and type."},
            "ref": {"type": "integer", "description": "Element ref from ui.find/ui.tree."},
            "window": {"type": "string", "description": "Window title substring."},
            "name": {"type": "string", "description": "Name substring."},
            "role": {"type": "string", "description": "AT-SPI role (narrows find_text too)."},
            "control_type": {"type": "string", "description": "Same as role."},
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
                        "element (name/role, optionally inside window), a top-level window (window "
                        "alone: title substring, id, program name or alias), or ocr_text on screen. "
                        "Returns ok, waited_ms, gone, matched {kind: element/window/text, ...} and the "
                        "hit under its kind; gone=true adds was_present. Errors on timeout."),
        "required": {},
        "optional": {
            "window": {"type": "string", "description": "Alone: wait for a window whose title contains this. With name/role: the window to search."},
            "name": {"type": "string", "description": "Name substring."},
            "role": {"type": "string", "description": "AT-SPI role."},
            "control_type": {"type": "string", "description": "Same as role."},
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


def _api():
    from musegadget import xsession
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


def _state(node, pyatspi, state_name: str) -> bool:
    constant = getattr(pyatspi, "STATE_" + state_name.upper(), None)
    if constant is None:
        return False
    try:
        return bool(node.getState().contains(constant))
    except Exception:
        try:
            return constant in node.getState().getStates()
        except Exception:
            return False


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


def _props(node, pyatspi, path: tuple[int, ...]) -> dict:
    role = _role(node)
    name = _name(node)
    text = _text(node)
    rect = _rect(node, pyatspi)
    enabled = _state(node, pyatspi, "enabled")
    showing = _state(node, pyatspi, "showing")
    visible = _state(node, pyatspi, "visible")
    return {
        "name": name,
        "text": text,
        "role": role,
        "control_type": role,
        "automation_id": "",
        "class_name": "",
        "rect": rect,
        "center": {"x": (rect["left"] + rect["right"]) // 2,
                   "y": (rect["top"] + rect["bottom"]) // 2},
        "enabled": enabled,
        "offscreen": not (showing or visible),
        "focused": _state(node, pyatspi, "focused"),
        "editable": _state(node, pyatspi, "editable"),
        "runtime_id": ("atspi", role, name, *path),
        "backend": "atspi",
    }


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
    _remember(ref, props, snapshot)
    return ref


def _entry(node, pyatspi, path: tuple[int, ...], snapshot: int | None = None) -> dict:
    props = _props(node, pyatspi, path)
    ref = _hand_out(props, _next_snapshot() if snapshot is None else snapshot)
    return {k: v for k, v in props.items() if k != "runtime_id"} | {"ref": ref}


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


def _window_root(params: dict, pyatspi, desktop):
    """Select a top-level AT-SPI frame; use X11's foreground title by default and,
    when no frame carries that title, the focused/active application window.
    ``window`` names a frame as on Windows: title substring, else an alias,
    else the program (the AT-SPI application the frame belongs to)."""
    wanted = str(params.get("window") or "").strip()
    explicit = bool(wanted)
    if not wanted:
        try:
            from musegadget import xwindows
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


def _is_match(props, params):
    name = str(params.get("name") or "")
    role = str(params.get("role") or params.get("control_type") or "")
    if name:
        candidate = props["name"]
        if params.get("exact"):
            if candidate.casefold() != name.casefold():
                return False
        elif name.casefold() not in candidate.casefold():
            return False
    if role and role.casefold() not in props["role"].casefold():
        return False
    if params.get("focused") and not props["focused"]:
        return False
    if not params.get("include_offscreen") and props["offscreen"]:
        return False
    return True


def _matches(params: dict, max_results: int):
    pyatspi, desktop = _api()
    root, root_path = _window_root(params, pyatspi, desktop)
    found = []
    more = False
    for node, path, _depth in _walk(root, root_path, MAX_DEPTH, MAX_SEARCH_NODES):
        props = _props(node, pyatspi, path)
        if _is_match(props, params):
            if len(found) == max_results:
                more = True
                break
            found.append((node, path, props))
    return pyatspi, found, more


@_serialized
def tree(params: dict) -> dict:
    pyatspi, desktop = _api()
    if params.get("ref") is not None:
        root, root_path = _resolve_ref(params["ref"], pyatspi, desktop)
    else:
        root, root_path = _window_root(params, pyatspi, desktop)
    max_depth = _int(params.get("depth"), "depth", 0, MAX_DEPTH, 4)
    limit = _int(params.get("limit"), "limit", 1, MAX_TREE_NODES, 300)
    count, more = 0, False
    snapshot = _next_snapshot()
    cuts: list = []             # (entry, children not read) where the limit stopped it
    at_depth = [0]

    def build(node, path, depth):
        nonlocal count, more
        count += 1
        props = _props(node, pyatspi, path)
        out = {k: v for k, v in props.items() if k != "runtime_id"}
        out["ref"] = _hand_out(props, snapshot)
        children = []
        if depth < max_depth:
            kids = _children(node)
            for done, (index, child) in enumerate(kids):
                if count >= limit:
                    more = True
                    cuts.append((out, len(kids) - done))
                    break
                child_props = _props(child, pyatspi, path + (index,))
                if child_props["offscreen"] and not params.get("include_offscreen"):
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
    if root_path == () and params.get("ref") is None:
        result.update(_no_windows(desktop))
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
    return result


@_serialized
def find(params: dict) -> dict:
    limit = _int(params.get("limit"), "limit", 1, MAX_FIND, 20)
    pyatspi, found, more = _matches(params, limit)
    snapshot = _next_snapshot()
    out = {"elements": [_entry(node, pyatspi, path, snapshot) for node, path, _props_ in found],
           "more": more, "backend": "atspi", "snapshot": snapshot}
    if not found:
        out.update(_why_nothing(params, pyatspi))
    return out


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
            from musegadget import xwindows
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
        props = _props(node, pyatspi, path)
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


@_serialized
def act(params: dict) -> dict:
    by_text = params.get("find_text") not in (None, "")     # "" is not given, as on Windows
    action = str(params.get("action") or ("click" if by_text else "")).lower()
    if action not in ACTIONS:
        raise XError(f"ui.act action must be one of {', '.join(ACTIONS)} on Linux AT-SPI")
    text = params.get("text")
    if action in ("set_text", "type") and not isinstance(text, str):
        raise XError(f"ui.act {action} needs text")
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
        _pyatspi, found, _more = _matches(params, index + 1)
        if len(found) <= index:
            raise XError("no matching AT-SPI element found")
        node, path, _props_ = found[index]
    props = _props(node, pyatspi, path)
    seen = _seen(number) if number else None
    if number and action != "get_text" and not params.get("stale_ok"):
        # our own typing changes a text field: set_text/type do not compare its text
        _check_fresh(number, props, compare_text=action not in ("set_text", "type"))
    out = {"action": action, "backend": "atspi"}
    if action == "get_text":
        value = props["text"] or props["name"]
        out.update(text=value[:MAX_TEXT_CHARS], source="atspi" if props["text"] else "name")
    elif action == "click":
        out["method"] = _click(node, props)
    elif action == "focus":
        out["method"] = _focus(node, props)
    elif action == "set_text":
        out["method"] = _set_text(node, props, text)
    else:
        _focus(node, props)
        _x_input(lambda d: _xsteps()._type(d, text))
        out["method"] = "keyboard"
    snapshot = seen["snapshot"] if seen else _next_snapshot()
    if by_text:
        out["matched_by"] = "find_text"
    if number:
        live = _props(node, pyatspi, path)
        out["element"] = {k: v for k, v in live.items() if k != "runtime_id"} | {"ref": number}
        if action != "get_text":
            _remember(number, live, snapshot)       # now as we left it
    else:
        out["element"] = _entry(node, pyatspi, path, snapshot)
    out["ref"] = out["element"]["ref"]      # as on Windows: the ref acted on
    out["snapshot"] = snapshot
    return out


def _xsteps():
    from musegadget import xsteps
    return xsteps


def _x_input(fn) -> None:
    """fn(display) through X input (XTEST)."""
    from musegadget import xsession
    xsession.run(fn)


def _click_center(props: dict) -> str:
    rect = props["rect"]
    if rect["width"] <= 0 or rect["height"] <= 0:
        raise XError("the element has no action to click and no screen position")
    x, y = props["center"]["x"], props["center"]["y"]
    from musegadget import xinput

    def go(d):
        xinput._move(d, x, y)
        time.sleep(xinput.HOVER_S)
        xinput._click(d, 1, 1)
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
    from musegadget import xsession
    if not xsession.ensure_session_bus():
        return {"available": False, "reason": "no desktop D-Bus session found"}
    return {"available": True}


def _windows_like(query: str) -> list[dict]:
    """Top-level X11 windows whose title (or program) matches, front-most first,
    in the Windows shape (hwnd; rect with right/bottom; None when minimized)."""
    from musegadget import xwindows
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


ELEMENT_KEYS = ("name", "role", "control_type")


def _wait_condition(params: dict):
    """(kind, check() -> (met, hit dict), poll seconds, what for messages).
    Kinds are Windows' own: element, window, text (OCR)."""
    from musegadget import triggers
    gone = bool(params.get("gone"))
    by_node = any(params.get(k) for k in ELEMENT_KEYS)
    ocr_text = params.get("ocr_text")
    kinds = [k for k, on in (("element", by_node), ("text", ocr_text not in (None, "")),
                             ("window", bool(params.get("window")) and not by_node)) if on]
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
        what = "element " + ", ".join(f"{k}={params[k]!r}" for k in ELEMENT_KEYS + ("window",)
                                      if params.get(k))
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
                given = {k: params[k] for k in ELEMENT_KEYS + ("window", "ocr_text") if params.get(k)}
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
        props = _props(node, pyatspi, path)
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


@_serialized
def text_snapshot(area: dict | None = None) -> list[dict]:
    """Visible text elements and bounds, for Linux sequence.observe."""
    pyatspi, desktop = _api()
    root, root_path = _window_root({}, pyatspi, desktop)
    out = []
    snapshot = _next_snapshot()
    for node, path, _depth in _walk(root, root_path, MAX_DEPTH, MAX_SEARCH_NODES):
        props = _props(node, pyatspi, path)
        text = props["text"] or props["name"]
        rect = props["rect"]
        if not text.strip() or props["offscreen"] or rect["width"] <= 0 or rect["height"] <= 0:
            continue
        if area and not (rect["left"] < area["left"] + area["width"] and
                         rect["left"] + rect["width"] > area["left"] and
                         rect["top"] < area["top"] + area["height"] and
                         rect["top"] + rect["height"] > area["top"]):
            continue
        entry = _entry(node, pyatspi, path, snapshot)
        out.append({"text": text[:MAX_TEXT_CHARS], "rect": rect, "ref": entry["ref"]})
    return out


OPERATIONS = {"ui.tree": tree, "ui.find": find, "ui.act": act,
              "ui.wait": wait, "ui.element_at": element_at}
