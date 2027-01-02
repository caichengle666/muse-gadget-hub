"""ui.tree / ui.find / ui.act on a Mac: the Accessibility API (AXUIElement), as
AT-SPI is on Linux and UI Automation on Windows. Needs the Accessibility
permission (the same one input needs).

A ref (refs.TABLE) remembers how to find its element again: the program (pid),
the path of child indexes from that program's window, and its role, name and
rectangle; a ref whose element changed (role, name, moved > 8 px) is refused as
stale unless stale_ok.
"""

from __future__ import annotations

import time

from musegadget import outcome, refs, treemeasure, uibudget
from musegadget import treelines
from musegadget.platforms.macos import macsession, mwindows
from musegadget.platforms.macos.macsession import MacError

DEFAULT_DEPTH, MAX_DEPTH = 4, 30
DEFAULT_LIMIT, MAX_LIMIT = 300, 1000
DEFAULT_FIND, MAX_FIND = 20, 100
STALE_PX = 8
ACTIONS = ("click", "invoke", "focus", "set_value", "set_text", "type", "get_text", "toggle",
           "expand", "collapse", "select", "scroll_into_view", "hover")
_AX_ACTION = {"invoke": "AXPress", "click": "AXPress", "toggle": "AXPress",
              "select": "AXPick", "scroll_into_view": "AXScrollToVisible"}
AX_TIMEOUT_S = 1.0              # per call to one program (the system default is 6 s)
CANNOT_COMPLETE = -25204        # kAXErrorCannotComplete: the program did not answer in time
API_DISABLED = -25211           # kAXErrorAPIDisabled: no Accessibility permission
WINDOW_SLACK_PT = 2             # a window list rect and its AX window agree within this
WAKE_S = 0.4                    # a Chromium/Electron app builds its tree after being asked

_WHERE = "Coordinates are screen points (what input.mouse takes). "
_WEB = ("Chrome, Edge, Brave and Electron apps are asked to expose their web content the first time "
        "(AXManualAccessibility, else AXEnhancedUserInterface), so their pages read like other apps. ")
SPECS = {
    "ui.tree": {
        "description": ("Read a Mac window's accessibility tree (AXUIElement): refs, roles, names, "
                        "values and screen rectangles. Defaults to the window in front. " + _WHERE + _WEB
                        + " " + treemeasure.SPEC),
        "required": {},
        "optional": {
            "window": {"type": "string", "description": "Window title substring or program name; default the front window."},
            "depth": {"type": "integer", "description": "Tree depth. Default 4, max 30."},
            "limit": {"type": "integer", "description": "Max elements. Default 300, max 1000."},
            "ref": {"type": "integer", "description": "Read under this element instead of the window."},
        },
    },
    "ui.find": {
        "description": ("Find Mac UI elements by name (title/description/value substring) and/or role "
                        "(AXButton, AXTextField, button...) and return refs, roles and rectangles. " + _WHERE + _WEB +
                        "The program's open menus (AXMenu: a context menu, an open pop-up button's list) are "
                        "searched first. A pop-up button opens its menu on click (AXPress) and closes it on a "
                        "second click: click once, then ui.find role=AXMenuItem name=... "
                        "Save panel: cmd+shift+D goes to Desktop, cmd+shift+G to a typed path. " + uibudget.SPEC),
        "required": {},
        "optional": {
            "window": {"type": "string", "description": "Window title substring or program name; default the front window."},
            "name": {"type": "string", "description": "Name substring, case-insensitive."},
            "role": {"type": "string", "description": "AX role, e.g. AXButton or button."},
            "control_type": {"type": "string", "description": "Same as role."},
            "exact": {"type": "boolean", "description": "Require an exact name match."},
            "limit": {"type": "integer", "description": "Max results. Default 20, max 100."},
        },
    },
    "ui.act": {
        "description": ("Act on a Mac UI element (a ref from ui.find/ui.tree/ui.element_at, or name/role): click "
                        "(AXPress, else a mouse click at its center), focus, set_value/set_text, type, "
                        "get_text, toggle, expand, select, scroll_into_view, hover. Clicking a pop-up "
                        "button opens its menu (again closes it): then act on the AXMenuItem."),
        "required": {"action": {"type": "string", "description": "One of: " + "/".join(ACTIONS) + "."}},
        "optional": {
            "ref": {"type": "integer", "description": "Element ref from ui.find/ui.tree."},
            "text": {"type": "string", "description": "For set_value/set_text and type."},
            "window": {"type": "string", "description": "Window title substring."},
            "name": {"type": "string", "description": "Name substring."},
            "role": {"type": "string", "description": "AX role."},
            "exact": {"type": "boolean", "description": "Require an exact name match."},
            "index": {"type": "integer", "description": "Which match, 0-based."},
            "stale_ok": {"type": "boolean", "description": "Act on the ref's live element even if it changed."},
        },
    },
    "ui.wait": {
        "description": ("Wait until one condition holds (or, with gone=true, stops holding): a Mac UI "
                        "element (name/role, optionally inside window), a window (window alone: title "
                        "substring, id or program), or ocr_text on screen. Returns ok, waited_ms, gone, "
                        "matched {kind: element/window/text, ...}. Errors on timeout, and at once when "
                        "the element cannot be looked for (no Accessibility permission, the program "
                        "not answering) instead of reporting it gone. " + _WEB),
        "required": {},
        "optional": {
            "window": {"type": "string", "description": "Alone: wait for a window whose title contains this. With name/role: the window to search."},
            "name": {"type": "string", "description": "Element name substring."},
            "role": {"type": "string", "description": "AX role."},
            "control_type": {"type": "string", "description": "Same as role."},
            "exact": {"type": "boolean", "description": "Require an exact name match."},
            "ocr_text": {"type": "string", "description": "Wait for this text in OCR of the screen (checked about once a second)."},
            "x": {"type": "integer", "description": "ocr_text area: left (with y, width, height)."},
            "y": {"type": "integer", "description": "ocr_text area: top."},
            "width": {"type": "integer", "description": "ocr_text area: width."},
            "height": {"type": "integer", "description": "ocr_text area: height."},
            "gone": {"type": "boolean", "description": "Wait for the condition to go away instead."},
            "timeout_ms": {"type": "integer", "description": "Default 10000, max 60000."},
        },
        "timeout_ms": 65_000,
    },
    "ui.element_at": {
        "description": "Read the Mac UI element at a screen point (Accessibility), with a ref.",
        "required": {"x": {"type": "number", "description": "Screen or screenshot X."},
                     "y": {"type": "number", "description": "Screen or screenshot Y."}},
        "optional": {"scale": {"type": "number", "description": "screen.capture scale."},
                     "origin_x": {"type": "integer", "description": "screen.capture origin X."},
                     "origin_y": {"type": "integer", "description": "screen.capture origin Y."}},
    },
}
treelines.add_specs(SPECS)


def _ax():
    try:
        import ApplicationServices as ax
    except ImportError:
        raise MacError("the accessibility tree needs pyobjc-framework-ApplicationServices") from None
    return ax


class WindowNotOpen(MacError):
    """The window named by window= is not open: for an element condition, the element is
    not there (as AtspiFinder on Linux), not an error."""


class Unresponsive(MacError):
    """The program stopped answering accessibility calls (kAXErrorCannotComplete): a walk
    stops there instead of waiting out the timeout on every element left."""


def attr(el, name: str, ax=None):
    ax = ax or _ax()
    try:
        err, value = ax.AXUIElementCopyAttributeValue(el, name, None)
    except Exception:
        return None
    if err == API_DISABLED:
        raise MacError(f"the accessibility tree needs the Accessibility permission: "
                       f"{macsession.ACCESSIBILITY_HINT}")
    if err == CANNOT_COMPLETE:
        raise Unresponsive("the program is not answering accessibility requests (busy or hung); "
                           "try again, or use screen.capture")
    return value if err == 0 else None


def app_element(pid: int, ax=None):
    """The program's AX element, its calls bounded to AX_TIMEOUT_S (a hung program would
    otherwise hold every call for the system's 6 s). The first time, a Chromium or
    Electron program is asked to build its tree (``_wake_manual``)."""
    ax = ax or _ax()
    app = _bounded_el(ax.AXUIElementCreateApplication(int(pid)), ax)
    _wake_manual(app, int(pid), ax)
    return app


# Programs already asked (pid -> True): Chromium and Electron build their accessibility
# tree only for a screen reader. AXManualAccessibility asks for it without the side effects
# of AXEnhancedUserInterface (which some window managers and animations dislike), so that
# one is tried only when the tree still has no web content.
_MANUAL: dict[int, bool] = {}
_ENHANCED: dict[int, bool] = {}
CHROMIUM_BUNDLES = ("com.google.chrome", "com.microsoft.edgemac", "com.brave.browser",
                    "org.chromium.chromium", "com.vivaldi.vivaldi", "com.operasoftware.opera",
                    "company.thebrowser.browser")


def _set_flag(el, name: str, ax) -> bool:
    try:
        return ax.AXUIElementSetAttributeValue(el, name, True) == 0
    except Exception:
        return False


def _wake_manual(app, pid: int, ax) -> None:
    if pid in _MANUAL:
        return
    if len(_MANUAL) > 1000:
        _MANUAL.clear()
    _MANUAL[pid] = True
    if _set_flag(app, "AXManualAccessibility", ax):     # only Chromium/Electron take it
        time.sleep(WAKE_S)


def chromium_family(window: dict) -> bool:
    """Chrome, Edge, Brave and the like (by bundle id), or an Electron app (its bundle
    carries Electron Framework)."""
    bundle = str(window.get("class_name") or "").casefold()
    if any(bundle.startswith(b) for b in CHROMIUM_BUNDLES):
        return True
    try:
        path = mwindows.bundle_path(int(window.get("pid") or 0))
    except Exception:
        path = ""
    if not path:
        return False
    import os
    return os.path.isdir(os.path.join(path, "Contents", "Frameworks", "Electron Framework.framework"))


def _has_web_area(el, ax, budget: int = 400) -> bool:
    """Whether an AXWebArea shows up in the first ``budget`` elements (breadth first)."""
    queue, seen = [el], 0
    while queue and seen < budget:
        node = queue.pop(0)
        seen += 1
        if str(attr(node, "AXRole", ax) or "") == "AXWebArea":
            return True
        queue.extend(children(node, ax))
    return False


def _wake_enhanced(win, window: dict, ax) -> None:
    """A Chromium/Electron window whose tree has no web content yet: once per program,
    AXEnhancedUserInterface (what VoiceOver sets), then a moment to build it."""
    pid = int(window.get("pid") or 0)
    if pid in _ENHANCED or not chromium_family(window):
        return
    _ENHANCED[pid] = True
    try:
        if _has_web_area(win, ax):
            return
    except MacError:
        return
    app = _bounded_el(ax.AXUIElementCreateApplication(pid), ax)
    if _set_flag(app, "AXEnhancedUserInterface", ax):
        time.sleep(WAKE_S)


def _bounded_el(el, ax):
    """A timeout set on an element is that element's alone (no IPC: a local setting), so
    windows and children read for a walk get it too."""
    try:
        ax.AXUIElementSetMessagingTimeout(el, AX_TIMEOUT_S)
    except Exception:
        pass
    return el


def _point(value, ax):
    try:
        ok, p = ax.AXValueGetValue(value, ax.kAXValueCGPointType, None)
        return (p.x, p.y) if ok else None
    except Exception:
        return None


def _size(value, ax):
    try:
        ok, s = ax.AXValueGetValue(value, ax.kAXValueCGSizeType, None)
        return (s.width, s.height) if ok else None
    except Exception:
        return None


def props(el, ax=None, actions: bool = True) -> dict:
    """An element's properties. ``actions=False`` skips the action names (one more
    call per element): a search reads them only for its matches (``add_actions``)."""
    ax = ax or _ax()
    role = str(attr(el, "AXRole", ax) or "")
    title = attr(el, "AXTitle", ax)
    desc = attr(el, "AXDescription", ax)
    value = attr(el, "AXValue", ax)
    name = str(title or desc or "")
    out = {"role": role, "name": name}
    sub = attr(el, "AXSubrole", ax)
    if sub:
        out["subrole"] = str(sub)
    if desc and str(desc) != name:
        out["description"] = str(desc)
    if isinstance(value, (str, int, float)) and not isinstance(value, bool) and str(value) != name:
        out["value"] = str(value)[:500]
    elif isinstance(value, bool):
        out["value"] = value
    ident = attr(el, "AXIdentifier", ax)
    if ident:
        out["automation_id"] = str(ident)
    pos, size = attr(el, "AXPosition", ax), attr(el, "AXSize", ax)
    p = _point(pos, ax) if pos is not None else None
    s = _size(size, ax) if size is not None else None
    if p and s:
        out["rect"] = {"left": int(p[0]), "top": int(p[1]), "width": int(s[0]), "height": int(s[1])}
    if attr(el, "AXEnabled", ax) is False:
        out["enabled"] = False
    if attr(el, "AXFocused", ax):
        out["focused"] = True
    if actions:
        add_actions(el, out, ax)
    return out


def add_actions(el, out: dict, ax) -> dict:
    try:
        err, names = ax.AXUIElementCopyActionNames(el, None)
        if err == 0 and names:
            out["ax_actions"] = [str(n) for n in names][:12]
    except Exception:
        pass
    return out


def children(el, ax=None) -> list:
    ax = ax or _ax()
    return [_bounded_el(kid, ax) for kid in attr(el, "AXChildren", ax) or []]


def windows_of(app, ax) -> list:
    return [_bounded_el(w, ax) for w in attr(app, "AXWindows", ax) or []]


# --- the window to read -----------------------------------------------------------

def root(params: dict, ax=None):
    """(the AX window element, pid, window description)."""
    ax = ax or _ax()
    macsession.need_accessibility("ui.tree")
    if params.get("window"):
        try:
            window = mwindows.find_window({"title": params["window"]})
        except MacError as exc:
            raise WindowNotOpen(str(exc)) from None
    else:
        window = next((i for i in mwindows._list() if i["foreground"]), None)
    if window is None:
        raise MacError("no window in front; give window")
    app = app_element(int(window["pid"]), ax)
    win = _ax_window(app, window, ax)
    _wake_enhanced(win, window, ax)
    return win, int(window["pid"]), window


def _ax_window(app, window: dict, ax):
    """The AX window that is ``window`` (a window list item): the one at the same place
    and size (within WINDOW_SLACK_PT), the title deciding between several. Titles alone
    mislead (two "Untitled" documents, an empty title without Screen Recording), and the
    focused window may be another one of the program's windows, so neither stands in."""
    wins = windows_of(app, ax)
    r = window.get("rect")

    def titled(cands):
        return [w for w in cands if str(attr(w, "AXTitle", ax) or "") == window["title"]]

    def placed(cands):
        want = (r["left"], r["top"], r["width"], r["height"])
        out = []
        for w in cands:
            pos, size = attr(w, "AXPosition", ax), attr(w, "AXSize", ax)
            p = _point(pos, ax) if pos is not None else None
            sz = _size(size, ax) if size is not None else None
            if p and sz and all(abs(a - b) <= WINDOW_SLACK_PT
                                for a, b in zip((p[0], p[1], sz[0], sz[1]), want)):
                out.append(w)
        return out

    for attempt in (0, 1):
        if attempt:                         # a window AXWindows leaves out (some apps)
            focused = attr(app, "AXFocusedWindow", ax)
            if focused is None or any(w == focused for w in wins):
                break
            wins = [_bounded_el(focused, ax)]
        if not wins:
            continue
        hits = placed(wins) if r else titled(wins)
        if len(hits) > 1 and r:
            hits = titled(hits) or hits
        if hits:
            return hits[0]
    if not windows_of(app, ax) and attr(app, "AXFocusedWindow", ax) is None:
        raise MacError(f"{window['exe']} shows no accessibility tree (no AX windows); use screen.capture")
    if not r:
        raise MacError(f"no accessibility window of {window['exe']} is titled {window['title']!r}; "
                       "use screen.capture")
    raise MacError(f"the accessibility tree of {window['exe']} has no window at "
                   f"{r['left']},{r['top']} {r['width']}x{r['height']} for {window['title']!r} "
                   "(it may be still opening, moving, or on another Space); try again, "
                   "or use screen.capture")


def _window_index(pid: int, win, ax) -> int:
    app = app_element(pid, ax)
    for i, w in enumerate(windows_of(app, ax)):
        if w == win:
            return i
    return 0


def _remember(p: dict, pid: int, path: tuple) -> int:
    entry_props = {"name": p.get("name"), "control_type": p.get("role"), "rect": _rb(p.get("rect")),
                   "runtime_id": (pid,) + path, "automation_id": p.get("automation_id", "")}
    return refs.TABLE.add_element(entry_props, pid, p.get("role", ""))


def _rb(rect):
    if not rect:
        return {}
    return {"left": rect["left"], "top": rect["top"], "right": rect["left"] + rect["width"],
            "bottom": rect["top"] + rect["height"]}


def walk(el, pid: int, path: tuple, depth: int, limit: int, out: list, ax,
         budget: uibudget.Budget | None = None) -> None:
    if len(out) >= limit or (budget is not None and not budget.tick()):
        return
    p = props(el, ax)
    p["ref"] = _remember(p, pid, path)
    p["depth"] = len(path) - 1
    out.append(p)
    if depth <= 0:
        kids = children(el, ax)
        if kids:
            p["not_read"] = len(kids)
        return
    for i, kid in enumerate(children(el, ax)):
        if len(out) >= limit:
            p["truncated"] = True
            return
        if budget is not None and budget.expired:
            return
        walk(kid, pid, path + (i,), depth - 1, limit, out, ax, budget)


def _bounded(params, key, default, top) -> int:
    try:
        return max(1, min(int(params.get(key) or default), top))
    except (TypeError, ValueError):
        raise MacError(f"{key} must be a number") from None


def _stale(ref, why: str) -> MacError:
    """A ref that no longer finds its element: ref_stale, so Muse finds it again."""
    err = MacError(f"ref {ref} no longer resolves ({why}); find it again with ui.find. "
                   f"Recent refs: {', '.join(refs.TABLE.recent(5)) or 'none'}")
    err.outcome_reason = outcome.REF_STALE
    return err


def ref_number(ref) -> int:
    """A ref parameter (12, "12", "#12") as its number; MacError when it is not one."""
    try:
        number = refs.ref_param(ref)
    except ValueError as exc:
        raise MacError(str(exc)) from None
    if number is None:
        raise MacError("ref must be a number from ui.find, ui.tree or screen.ocr")
    return number


def resolve(ref, ax=None, stale_ok: bool = False):
    """(element, entry) for a ref, found again along its path."""
    ax = ax or _ax()
    ref = ref_number(ref)
    entry = refs.TABLE.get(ref)
    if entry and entry.get("kind") != "element":
        raise MacError(f"ref {ref} is text or an image screen.ocr/screen.find_image found, not a UI "
                       f"element: click it with input.mouse ref={ref}, or find the element with ui.find")
    if not entry or len(entry.get("runtime_id") or ()) < 2:
        raise _stale(ref, "unknown ref: not from ui.find/ui.tree here, or the daemon restarted")
    pid, wi, *path = entry["runtime_id"]
    app = app_element(int(pid), ax)
    if wi == MENU_ROOT:                     # in an open menu of the program (app_menus)
        menus = app_menus(app, ax)
        if not path or path[0] >= len(menus):
            raise _stale(ref, "its menu has closed")
        el, path = menus[path[0]], path[1:]
    else:
        wins = windows_of(app, ax)
        if wi >= len(wins):
            raise _stale(ref, "its window has closed")
        el = wins[wi]
    for i in path:
        kids = children(el, ax)
        if i >= len(kids):
            raise _stale(ref, "its element is gone")
        el = kids[i]
    now = props(el, ax)
    if not stale_ok:
        if now.get("role") != entry.get("control_type") or (now.get("name") or "") != (entry.get("name") or ""):
            raise _stale(ref, f"it is stale: now {now.get('role')} {now.get('name')!r}; or pass stale_ok")
        old, new = entry.get("rect") or {}, _rb(now.get("rect"))
        if old and new and any(abs(old[k] - new[k]) > STALE_PX for k in ("left", "top", "right", "bottom")):
            raise _stale(ref, "it is stale: it moved; or pass stale_ok")
    return el, now


def ref_point(ref, stale_ok: bool = False) -> tuple[int, int]:
    """Where to click a ref now: an element's live centre, or the centre of the box
    screen.ocr / screen.find_image found (as uia.ref_point and xatspi.ref_point)."""
    number = ref_number(ref)
    entry = refs.TABLE.get(number)
    if entry and entry.get("kind") != "element":
        left, top, right, bottom = refs.box(entry.get("rect") or {})
        if right <= left or bottom <= top:
            raise MacError(f"ref {ref} has no position on screen")
        point = refs.center(entry["rect"])
        return point["x"], point["y"]
    _el, p = resolve(number, stale_ok=stale_ok)
    r = p.get("rect")
    if not r:
        raise MacError(f"ref {ref} has no position on screen")
    return r["left"] + r["width"] // 2, r["top"] + r["height"] // 2


# --- commands ---------------------------------------------------------------------

def tree(params: dict) -> dict:
    ax = _ax()
    depth = _bounded(params, "depth", DEFAULT_DEPTH, MAX_DEPTH)
    limit = _bounded(params, "limit", DEFAULT_LIMIT, MAX_LIMIT)
    out: list = []
    if params.get("ref"):
        el, _p = resolve(params["ref"], ax, stale_ok=True)
        entry = refs.TABLE.get(ref_number(params["ref"]))
        result = {}
        _walk_or_stop(el, entry["runtime_id"][0], tuple(entry["runtime_id"][1:]), depth, limit, out, ax, result)
        return {**result, "elements": out, "count": len(out)}
    win, pid, window = root(params, ax)
    result = {"window": {"title": window["title"], "exe": window["exe"], "hwnd": window["id"]}}
    _walk_or_stop(win, pid, (_window_index(pid, win, ax),), depth, limit, out, ax, result)
    return {**result, "elements": out, "count": len(out)}


def _walk_or_stop(el, pid, path, depth, limit, out, ax, result: dict) -> None:
    """walk; a program that stops answering, or the time budget (uibudget), ends it
    with what was read so far."""
    budget = uibudget.Budget()
    try:
        walk(el, pid, path, depth, limit, out, ax, budget)
    except Unresponsive as exc:
        if not out:
            raise
        result["truncated"] = True
        result["note"] = str(exc)
    extra = budget.fields(len(out))
    extra.pop("count", None)
    uibudget.join_note(result, extra)


def _role_matches(role: str, wanted: str) -> bool:
    wanted = wanted.strip().lower().replace(" ", "")
    role = role.lower()
    return role == wanted or role == "ax" + wanted or wanted in role


def _name_matches(p: dict, needle: str, exact: bool) -> bool:
    texts = [p.get("name") or "", p.get("description") or "", str(p.get("value") or "")]
    if exact:
        return any(t == needle for t in texts)
    low = needle.casefold()
    return any(low in t.casefold() for t in texts)


MAX_SEARCH_NODES = 5000
MENU_ROOT = -1                  # a ref path's window index for an open menu (app_menus)
MENU_SCAN = 150                 # elements a look for open menus inside the window reads (2 calls each)
MENU_ROLES = ("AXMenu",)


def app_menus(app, ax) -> list:
    """The program's open menus that sit outside its windows: a context or pop-up menu
    is a child AXMenu of the program, and the focused element of an open menu is an
    AXMenuItem whose AXMenu is found by going up. The menu bar's closed menus are not."""
    out: list = []
    for kid in attr(app, "AXChildren", ax) or []:
        if str(attr(kid, "AXRole", ax) or "") in MENU_ROLES and not any(kid == m for m in out):
            out.append(_bounded_el(kid, ax))
    node = attr(app, "AXFocusedUIElement", ax)
    menu = None
    for _ in range(8):
        if node is None:
            break
        role = str(attr(node, "AXRole", ax) or "")
        if role in MENU_ROLES:
            menu = node
        elif role not in ("AXMenuItem",):
            break
        node = attr(node, "AXParent", ax)
    if menu is not None and not any(menu == m for m in out) and \
            str(attr(attr(menu, "AXParent", ax), "AXRole", ax) or "") != "AXMenuBarItem":
        out.append(_bounded_el(menu, ax))
    return out


def _window_menus(win, base: tuple, ax, budget: uibudget.Budget) -> list:
    """(menu element, path) of menus open inside the window (a pop-up button's AXMenu
    child), breadth first over the first MENU_SCAN elements, reading only roles."""
    queue, out, read = [(win, base)], [], 0
    while queue and read < MENU_SCAN and not budget.over():
        el, path = queue.pop(0)
        read += 1
        try:
            if str(attr(el, "AXRole", ax) or "") in MENU_ROLES:
                out.append((el, path))
                continue
            queue.extend((kid, path + (i,)) for i, kid in enumerate(children(el, ax)))
        except Unresponsive:
            break                           # the window walk meets it and says so
    return out


def _search(params: dict, limit: int, ax, info: dict | None = None,
            budget: uibudget.Budget | None = None) -> list[dict]:
    """Matches in the program's open menus first, then in the window, until ``limit``,
    MAX_SEARCH_NODES elements or the time budget (uibudget): what was found by then."""
    name = params.get("name")
    role = params.get("role") or params.get("control_type")
    if not name and not role:
        raise MacError("give name and/or role")
    budget = budget or uibudget.Budget()
    win, pid, _window = root(params, ax)
    found: list[dict] = []
    done: list = []                         # menus already searched

    def go(el, path, depth):
        if len(found) >= limit or budget.scanned >= MAX_SEARCH_NODES or depth > MAX_DEPTH:
            return
        if not budget.tick():
            return
        p = props(el, ax, actions=False)
        if (not name or _name_matches(p, str(name), bool(params.get("exact")))) and \
                (not role or _role_matches(p.get("role", ""), str(role))):
            add_actions(el, p, ax)
            p["ref"] = _remember(p, pid, path)
            found.append(p)
        for i, kid in enumerate(children(el, ax)):
            if budget.expired or len(found) >= limit:
                return
            if done and any(kid == m for m in done):
                continue                    # an open menu already searched first
            go(kid, path + (i,), depth + 1)
    try:
        app = app_element(pid, ax)
        for i, menu in enumerate(app_menus(app, ax)):
            done.append(menu)
            go(menu, (MENU_ROOT, i), 0)
        base = (_window_index(pid, win, ax),)
        if not done:                        # no open menu of the program: one inside the window?
            for menu, path in _window_menus(win, base, ax, budget):
                done.append(menu)
                go(menu, path, 0)
        go(win, base, 0)
    except Unresponsive as exc:
        if info is None:
            raise
        info["note"] = str(exc)             # the matches so far; the rest was not searched
    return found


POPUP_HINT = ("a pop-up button (AXPopUpButton) opens its menu on click (AXPress) and closes it "
              "on a second one: click it once, then ui.find role=AXMenuItem name=...")


def find(params: dict) -> dict:
    ax = _ax()
    limit = _bounded(params, "limit", DEFAULT_FIND, MAX_FIND)
    info: dict = {}
    budget = uibudget.Budget()
    found = _search(params, limit, ax, info, budget)
    if not found:
        if info:
            raise Unresponsive(info["note"])
        if budget.expired:
            return {"elements": [], **budget.fields(0)}
        return {"elements": [], "count": 0, "reason": "not_found", "scanned": budget.scanned,
                "hint": ("ui.tree shows what this window exposes; some apps expose little: use "
                         "screen.capture / screen.ocr. Chrome/Edge/Brave/Electron were asked to expose "
                         "their pages; if still empty, read the page with browser.* or screen.ocr. "
                         "A menu item shows only while its menu is open: " + POPUP_HINT)}
    out = {"elements": found, "count": len(found), **({"truncated": True, **info} if info else {})}
    return uibudget.join_note(out, budget.fields(len(found)))


def act(params: dict) -> dict:
    ax = _ax()
    action = str(params.get("action") or "").lower()
    if action not in ACTIONS:
        raise MacError(f"action must be one of: {', '.join(ACTIONS)}")
    macsession.need_accessibility("ui.act")
    if params.get("ref"):
        ref = ref_number(params["ref"])
        el, p = resolve(ref, ax, bool(params.get("stale_ok")))
    else:
        budget = uibudget.Budget()
        matches = _search(params, int(params.get("index") or 0) + 1, ax, budget=budget)
        if len(matches) <= int(params.get("index") or 0):
            if budget.expired:
                raise MacError(f"no element matched before the {uibudget.BUDGET_S:g} s time budget "
                               f"ran out ({budget.scanned} elements scanned); narrow it, or ui.find first")
            raise MacError("no element matches; ui.find first")
        p = matches[int(params.get("index") or 0)]
        ref = p["ref"]
        el, p = resolve(ref, ax, True)
    result = {"action": action, "ref": ref, "element": {k: p.get(k) for k in ("role", "name", "rect") if p.get(k)}}
    if action == "get_text":
        result["text"] = str(attr(el, "AXValue", ax) or p.get("name") or "")
        return result
    from musegadget import outcome
    if action in ("set_value", "set_text"):
        outcome.sending()
        err = ax.AXUIElementSetAttributeValue(el, "AXValue", str(params.get("text") or ""))
        if err != 0:
            raise MacError(f"this element's value cannot be set (AX error {err}); try type")
        return result
    if action == "focus":
        outcome.sending()
        ax.AXUIElementSetAttributeValue(el, "AXFocused", True)
        return result
    if action == "type":
        outcome.sending()
        ax.AXUIElementSetAttributeValue(el, "AXFocused", True)
        time.sleep(0.1)
        from musegadget.platforms.macos import minput
        result["typed"] = minput.type_text(str(params.get("text") or ""))
        return result
    if action in ("expand", "collapse"):
        outcome.sending()
        err = ax.AXUIElementSetAttributeValue(el, "AXExpanded", action == "expand")
        if err != 0:
            raise MacError(f"{action} is not supported by this element (AX error {err})")
        return result
    if action == "hover":
        from musegadget.platforms.macos import minput
        x, y = ref_point(ref, True)
        minput._move(x, y)
        return result
    ax_action = _AX_ACTION.get(action, "AXPress")
    outcome.sending()
    err = ax.AXUIElementPerformAction(el, ax_action)
    if err != 0 and action in ("click", "toggle"):
        from musegadget.platforms.macos import minput
        x, y = ref_point(ref, True)
        minput._click("left", 1, x, y)
        result["clicked_at"] = {"x": x, "y": y}
    elif err != 0:
        raise MacError(f"{action} is not supported by this element (AX error {err})")
    return result


class ElementFinder:
    """The element condition of trigger.start/expect: the first match, in Element.check's shape."""

    def __init__(self, criteria: dict) -> None:
        self.params = dict(criteria)
        if self.params.get("control_type") and not self.params.get("role"):
            self.params["role"] = self.params["control_type"]

    def __call__(self):
        """The match, None when there is none or its named window is not open; a MacError
        (no Accessibility, the program not answering, no window in front, bad criteria)
        is raised: ui.wait fails with it, a trigger skips that check."""
        try:
            found = _search(self.params, 1, _ax())
        except WindowNotOpen:
            return None
        if not found:
            return None
        p = found[0]
        r = p.get("rect")
        center = None if not r else {"x": r["left"] + r["width"] // 2, "y": r["top"] + r["height"] // 2}
        return {"name": p.get("name", ""), "control_type": p.get("role", ""), "center": center}


def element_at(params: dict) -> dict:
    from musegadget.raw_input import InputError, to_screen_point
    ax = _ax()
    macsession.need_accessibility("ui.element_at")
    try:
        x, y = to_screen_point(params.get("x"), params.get("y"), params.get("scale"),
                               params.get("origin_x") or 0, params.get("origin_y") or 0)
    except InputError as exc:
        raise MacError(str(exc)) from None
    system = ax.AXUIElementCreateSystemWide()
    err, el = ax.AXUIElementCopyElementAtPosition(system, float(x), float(y), None)
    if err != 0 or el is None:
        return {"x": x, "y": y, "element": None, "reason": "no_element"}
    p = props(el, ax)
    # Its path from its window, so the ref can be found again.
    path, node = [], el
    for _ in range(MAX_DEPTH + 5):
        parent = attr(node, "AXParent", ax)
        if parent is None or str(attr(node, "AXRole", ax) or "") == "AXWindow":
            break
        siblings = children(parent, ax)
        index = next((i for i, kid in enumerate(siblings) if kid == node), None)
        if index is None:
            path = None
            break
        path.insert(0, index)
        node = parent
    try:
        err, pid = ax.AXUIElementGetPid(el, None)
    except Exception:
        err, pid = 1, 0
    if path is not None and err == 0 and str(attr(node, "AXRole", ax) or "") == "AXWindow":
        p["ref"] = _remember(p, int(pid), (_window_index(int(pid), node, ax), *path))
    return {"x": x, "y": y, "element": p}


def text_snapshot(area: dict) -> list[dict]:
    """The texts (names and values) of the front window's elements inside ``area``, for observe."""
    ax = _ax()
    win, _pid, _window = root({}, ax)
    out: list[dict] = []
    l, t = area["left"], area["top"]
    r, b = l + area["width"], t + area["height"]

    def go(el, depth):
        if depth > 12 or len(out) >= 300:
            return
        p = props(el, ax)
        rect = p.get("rect")
        text = p.get("value") if isinstance(p.get("value"), str) else p.get("name")
        if text and rect and rect["left"] < r and rect["left"] + rect["width"] > l \
                and rect["top"] < b and rect["top"] + rect["height"] > t:
            out.append({"text": str(text)[:300], "rect": rect, "role": p.get("role")})
        for kid in children(el, ax):
            go(kid, depth + 1)
    try:
        go(win, 0)
    except Unresponsive:
        pass                                # what was read before the program stopped answering
    return out


def wait(params: dict, sleep=time.sleep, clock=time.monotonic) -> dict:
    try:
        timeout = max(0, min(int(params.get("timeout_ms") or 10000), 60000)) / 1000
    except (TypeError, ValueError):
        raise MacError("timeout_ms must be a number") from None
    gone = bool(params.get("gone"))
    element = params.get("name") or params.get("role") or params.get("control_type")
    if params.get("ocr_text"):
        kind = "text"
    elif element:
        kind = "element"
    elif params.get("window"):
        kind = "window"
    else:
        raise MacError("give name/role (an element), window, or ocr_text")

    def look():
        if kind == "element":
            found = ElementFinder(params)()
            return found and {"kind": "element", **found}
        if kind == "window":
            hits = mwindows.match(str(params["window"]), mwindows._list())
            return hits and {"kind": "window", "title": hits[0]["title"], "exe": hits[0].get("exe", ""),
                             "hwnd": hits[0]["id"]}
        from musegadget import ocr
        area = {k: params[k] for k in ("x", "y", "width", "height") if params.get(k) is not None}
        query = {"region": [area["x"], area["y"], area["width"], area["height"]]} if len(area) == 4 else {}
        result = ocr.ocr(query)
        needle = "".join(str(params["ocr_text"]).split()).casefold()
        for line in result.get("lines") or []:
            if needle in "".join(str(line.get("text") or "").split()).casefold():
                return {"kind": "text", "text": line.get("text"), "rect": line.get("rect")}
        return None

    began = clock()
    was_present = False
    interval = 1.0 if kind == "text" else 0.25
    while True:
        hit = look()
        was_present = was_present or bool(hit)
        if bool(hit) != gone:
            out = {"ok": True, "waited_ms": int((clock() - began) * 1000), "gone": gone}
            if gone:
                out["was_present"] = was_present
            else:
                out["matched"] = hit
            return out
        if clock() - began >= timeout:
            raise MacError(f"timed out after {int(timeout * 1000)} ms waiting for the {kind}"
                           f"{' to go' if gone else ''}")
        sleep(interval)


OPERATIONS = {"ui.tree": tree, "ui.find": find, "ui.act": act, "ui.wait": wait, "ui.element_at": element_at}
