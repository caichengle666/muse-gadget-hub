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
import threading
import time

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
            "foreground window; AT-SPI support varies by application."
        ),
        "required": {},
        "optional": {
            "window": {"type": "string", "description": "Window title substring; defaults to foreground."},
            "depth": {"type": "integer", "description": "Tree depth. Default 4, max 30."},
            "limit": {"type": "integer", "description": "Max elements. Default 300, max 1000."},
            "include_offscreen": {"type": "boolean", "description": "Include elements not currently showing."},
            "ref": {"type": "integer", "description": "Read under this element (from ui.tree's not_read or ui.find) instead of the window."},
        },
    },
    "ui.find": {
        "description": ("Find Linux UI elements by AT-SPI name/role and return refs, bounds, state and exposed text. "
                        "No match: reason no_tree (the window has no AT-SPI tree: use screen.capture) or not_found, with a hint."),
        "required": {},
        "optional": {
            "window": {"type": "string", "description": "Window title substring; defaults to foreground."},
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
            "Act on an AT-SPI element (a ref from ui.find/ui.tree, or name/role). get_text reads "
            "its text; click runs its click/press/activate action, else clicks its center; "
            "focus gives it keyboard focus; set_text replaces its text; type types text into it."
        ),
        "required": {"action": {"type": "string",
                                "description": "get_text, click, focus, set_text or type."}},
        "optional": {
            "text": {"type": "string", "description": "For set_text and type."},
            "ref": {"type": "integer", "description": "Element ref from ui.find/ui.tree."},
            "window": {"type": "string", "description": "Window title substring."},
            "name": {"type": "string", "description": "Name substring."},
            "role": {"type": "string", "description": "AT-SPI role."},
            "exact": {"type": "boolean", "description": "Require an exact name match."},
            "index": {"type": "integer", "description": "Which match, 0-based."},
        },
    },
    "ui.wait": {
        "description": "Wait for an AT-SPI element matching name and/or role to appear or disappear.",
        "required": {},
        "optional": {
            "window": {"type": "string", "description": "Window title substring."},
            "name": {"type": "string", "description": "Name substring."},
            "role": {"type": "string", "description": "AT-SPI role."},
            "exact": {"type": "boolean", "description": "Require an exact name match."},
            "gone": {"type": "boolean", "description": "Wait for no match instead."},
            "timeout_ms": {"type": "integer", "description": "Default 10000, max 60000."},
        },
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
    try:
        import pyatspi
    except ImportError:
        raise XError("Linux accessibility needs AT-SPI bindings; on Debian/Ubuntu install: "
                     "sudo apt install python3-pyatspi at-spi2-core gir1.2-atspi-2.0") from None
    try:
        desktop = pyatspi.Registry.getDesktop(0)
    except Exception as exc:
        raise XError(f"AT-SPI is unavailable in this graphical session: {exc}") from None
    if desktop is None:
        raise XError("AT-SPI returned no desktop; check the user's graphical session and accessibility bus")
    return pyatspi, desktop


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
        "runtime_id": ("atspi", role, name, *path),
        "backend": "atspi",
    }


def _entry(node, pyatspi, path: tuple[int, ...]) -> dict:
    props = _props(node, pyatspi, path)
    ref = refs.TABLE.add_element(props, 0, props["role"])
    return {k: v for k, v in props.items() if k != "runtime_id"} | {"ref": ref}


def _window_root(params: dict, pyatspi, desktop):
    """Select a top-level AT-SPI frame; use X11's foreground title by default and,
    when no frame carries that title, the focused/active application window."""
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
    stack = [(desktop, ())]
    seen = 0
    while stack and seen < 5000:
        node, path = stack.pop()
        seen += 1
        role = _role(node).lower()
        if role in ("frame", "window", "dialog"):
            name = _name(node)
            frames.append((node, path, name,
                           _state(node, pyatspi, "active") or _state(node, pyatspi, "focused"),
                           _state(node, pyatspi, "showing") or _state(node, pyatspi, "visible")))
            continue
        for index, child in reversed(_children(node)):
            stack.append((child, path + (index,)))
    if wanted:
        matches = [f for f in frames if wanted.lower() in f[2].lower()]
        if not matches and explicit:
            raise XError(f"no AT-SPI window titled like {wanted!r}")
        if matches:
            matches.sort(key=lambda f: (not f[3], not f[4]))
            return matches[0][0], matches[0][1]
    if frames:
        frames.sort(key=lambda f: (not f[3], not f[4]))
        return frames[0][0], frames[0][1]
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
    cuts: list = []             # (entry, children not read) where the limit stopped it
    at_depth = [0]

    def build(node, path, depth):
        nonlocal count, more
        count += 1
        props = _props(node, pyatspi, path)
        out = {k: v for k, v in props.items() if k != "runtime_id"}
        out["ref"] = refs.TABLE.add_element(props, 0, props["role"])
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
    result = {"element": entry, "more": more, "node_count": count, "backend": "atspi"}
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
    out = {"elements": [_entry(node, pyatspi, path) for node, path, _props_ in found],
           "more": more, "backend": "atspi"}
    if not found:
        out.update(_why_nothing(params, pyatspi))
    return out


THIN_TREE = 3           # a window with this few elements has no real accessibility tree
COUNT_CAP = 40
NO_TREE_FIX = ("it draws its own UI or runs without accessibility (Qt: "
               "QT_LINUX_ACCESSIBILITY_ALWAYS_ON=1, Electron/Chrome: --force-renderer-accessibility); "
               "use screen.capture and click by coordinates instead")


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
            raise XError(f"AT-SPI ref {value} is stale; find the element again")
        node = child
    return node, path


@_serialized
def act(params: dict) -> dict:
    action = str(params.get("action") or "").lower()
    if action not in ACTIONS:
        raise XError(f"ui.act action must be one of {', '.join(ACTIONS)} on Linux AT-SPI")
    text = params.get("text")
    if action in ("set_text", "type") and not isinstance(text, str):
        raise XError(f"ui.act {action} needs text")
    pyatspi, desktop = _api()
    if params.get("ref") is not None:
        node, path = _resolve_ref(params["ref"], pyatspi, desktop)
    else:
        index = _int(params.get("index"), "index", 0, MAX_FIND - 1, 0)
        _pyatspi, found, _more = _matches(params, index + 1)
        if len(found) <= index:
            raise XError("no matching AT-SPI element found")
        node, path, _props_ = found[index]
    props = _props(node, pyatspi, path)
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
    out["element"] = _entry(node, pyatspi, path)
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
def ref_point(ref) -> tuple[int, int]:
    """Screen center of an AT-SPI ref (its live position, else where it was last seen)."""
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
            node, _path = _resolve_ref(number, pyatspi, desktop)
            live = _rect(node, pyatspi)
            if live["width"] > 0 and live["height"] > 0:
                rect = live
        except XError:
            pass                    # stale or AT-SPI gone: where it was last seen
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


def wait(params: dict, clock=time.monotonic, sleep=time.sleep) -> dict:
    timeout_ms = _int(params.get("timeout_ms"), "timeout_ms", 0, 60_000, 10_000)
    if not (params.get("name") or params.get("role") or params.get("window")):
        raise XError("ui.wait needs window, name or role")
    gone = bool(params.get("gone"))
    deadline = clock() + timeout_ms / 1000
    while True:
        with _LOCK:             # per check, not across the sleeps
            _pyatspi, found, _more = _matches(params, 1)
            matched = bool(found)
            if matched != gone:
                out = {"matched": matched, "backend": "atspi"}
                if found:
                    node, path, _props_ = found[0]
                    out["element"] = _entry(node, _pyatspi, path)
                return out
        if clock() >= deadline:
            return {"matched": matched, "timed_out": True, "backend": "atspi"}
        sleep(0.2)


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
    return {"element": _entry(best[1], pyatspi, best[2]), "backend": "atspi"}


@_serialized
def text_snapshot(area: dict | None = None) -> list[dict]:
    """Visible text elements and bounds, for Linux sequence.observe."""
    pyatspi, desktop = _api()
    root, root_path = _window_root({}, pyatspi, desktop)
    out = []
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
        entry = _entry(node, pyatspi, path)
        out.append({"text": text[:MAX_TEXT_CHARS], "rect": rect, "ref": entry["ref"]})
    return out


OPERATIONS = {"ui.tree": tree, "ui.find": find, "ui.act": act,
              "ui.wait": wait, "ui.element_at": element_at}
