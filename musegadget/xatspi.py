"""Read Linux desktop accessibility data through AT-SPI (pyatspi).

The module is optional at runtime: X11 input and screenshots continue to work
without the distribution-provided AT-SPI bindings. Accessible objects are never
retained between commands; ``ref`` stores a desktop child-index path and is
resolved afresh for each read.
"""
from __future__ import annotations

import time

from musegadget import raw_input, refs
from musegadget.xsession import XError

MAX_DEPTH = 30
MAX_TREE_NODES = 1000
MAX_SEARCH_NODES = 20_000
MAX_FIND = 100
MAX_TEXT_CHARS = 20_000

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
        },
    },
    "ui.find": {
        "description": "Find Linux UI elements by AT-SPI name/role and return refs, bounds, state and exposed text.",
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
        "description": "Read an element's exposed accessible text (read-only). Use a ref from ui.find/ui.tree or name/role.",
        "required": {"action": {"type": "string", "description": "Only get_text is supported on Linux AT-SPI."}},
        "optional": {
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
    """Select a top-level AT-SPI frame; use X11's foreground title by default."""
    wanted = str(params.get("window") or "").strip()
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
            frames.append((node, path, name, _state(node, pyatspi, "focused"),
                           _state(node, pyatspi, "showing") or _state(node, pyatspi, "visible")))
            continue
        for index, child in reversed(_children(node)):
            stack.append((child, path + (index,)))
    if wanted:
        matches = [f for f in frames if wanted.lower() in f[2].lower()]
        if not matches:
            raise XError(f"no AT-SPI window titled like {wanted!r}")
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


def tree(params: dict) -> dict:
    pyatspi, desktop = _api()
    root, root_path = _window_root(params, pyatspi, desktop)
    max_depth = _int(params.get("depth"), "depth", 0, MAX_DEPTH, 4)
    limit = _int(params.get("limit"), "limit", 1, MAX_TREE_NODES, 300)
    count, more = 0, False

    def build(node, path, depth):
        nonlocal count, more
        count += 1
        props = _props(node, pyatspi, path)
        out = {k: v for k, v in props.items() if k != "runtime_id"}
        out["ref"] = refs.TABLE.add_element(props, 0, props["role"])
        children = []
        if depth < max_depth:
            for index, child in _children(node):
                if count >= limit:
                    more = True
                    break
                child_props = _props(child, pyatspi, path + (index,))
                if child_props["offscreen"] and not params.get("include_offscreen"):
                    continue
                children.append(build(child, path + (index,), depth + 1))
        if children:
            out["children"] = children
        return out

    entry = build(root, root_path, 0)
    return {"element": entry, "more": more, "backend": "atspi"}


def find(params: dict) -> dict:
    limit = _int(params.get("limit"), "limit", 1, MAX_FIND, 20)
    pyatspi, found, more = _matches(params, limit)
    return {"elements": [_entry(node, pyatspi, path) for node, path, _props_ in found],
            "more": more, "backend": "atspi"}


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


def act(params: dict) -> dict:
    action = str(params.get("action") or "").lower()
    if action != "get_text":
        raise XError("Linux AT-SPI currently supports ui.act action=get_text only")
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
    text = props["text"] or props["name"]
    return {"action": "get_text", "element": _entry(node, pyatspi, path),
            "text": text[:MAX_TEXT_CHARS], "source": "atspi" if props["text"] else "name",
            "backend": "atspi"}


def wait(params: dict, clock=time.monotonic, sleep=time.sleep) -> dict:
    timeout_ms = _int(params.get("timeout_ms"), "timeout_ms", 0, 60_000, 10_000)
    if not (params.get("name") or params.get("role") or params.get("window")):
        raise XError("ui.wait needs window, name or role")
    gone = bool(params.get("gone"))
    deadline = clock() + timeout_ms / 1000
    while True:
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
