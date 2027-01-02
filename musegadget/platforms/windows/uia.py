# Copyright (c) Meta Platforms, Inc. and affiliates.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Windows UI Automation (accessibility) control: ``ui.*`` commands.

Lets Muse see and operate GUI programs through the same accessibility
tree screen readers use (UIAutomationClient via comtypes), plus
``SendInput`` for mouse clicks, Unicode text and key combos.

Limits: this runs in the signed-in user's session. The screen must be
unlocked, and elevated (admin/UAC) windows cannot be controlled unless
the daemon itself runs elevated (Windows UIPI). comtypes is imported
lazily, so the daemon still starts without it; ``ui.*`` commands then
return a clear install error.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from collections import OrderedDict

from musegadget import refs, treemeasure, ui_params, uibudget
from musegadget import treelines
from musegadget.platforms.windows import prune, surfaces

log = logging.getLogger(__name__)

# UIA control type ids (UIA_*ControlTypeId).
CONTROL_TYPES = {
    50000: "Button", 50001: "Calendar", 50002: "CheckBox",
    50003: "ComboBox", 50004: "Edit", 50005: "Hyperlink",
    50006: "Image", 50007: "ListItem", 50008: "List",
    50009: "Menu", 50010: "MenuBar", 50011: "MenuItem",
    50012: "ProgressBar", 50013: "RadioButton", 50014: "ScrollBar",
    50015: "Slider", 50016: "Spinner", 50017: "StatusBar",
    50018: "Tab", 50019: "TabItem", 50020: "Text",
    50021: "ToolBar", 50022: "ToolTip", 50023: "Tree",
    50024: "TreeItem", 50025: "Custom", 50026: "Group",
    50027: "Thumb", 50028: "DataGrid", 50029: "DataItem",
    50030: "Document", 50031: "SplitButton", 50032: "Window",
    50033: "Pane", 50034: "Header", 50035: "HeaderItem",
    50036: "Table", 50037: "TitleBar", 50038: "Separator",
    50039: "SemanticZoom", 50040: "AppBar",
}
_CONTROL_TYPE_IDS = {name.lower(): cid for cid, name in CONTROL_TYPES.items()}

# UIA pattern ids.
PATTERN_INVOKE = 10000
PATTERN_SELECTION_ITEM = 10010
PATTERN_TOGGLE = 10015
TOGGLE_NAMES = {0: "off", 1: "on", 2: "indeterminate"}
PATTERN_VALUE = 10002
PATTERN_RANGE_VALUE = 10003     # sliders, spinners, progress bars: a number in a range
PATTERN_TEXT = 10014
PATTERN_EXPAND_COLLAPSE = 10005
PATTERN_SCROLL_ITEM = 10017
# ui.act actions each pattern enables, reported per element as "actions".
PATTERN_ACTIONS = {
    PATTERN_INVOKE: ("invoke",), PATTERN_TOGGLE: ("toggle",),
    PATTERN_SELECTION_ITEM: ("select",), PATTERN_VALUE: ("set_value",),
    PATTERN_RANGE_VALUE: ("set_value",),
    PATTERN_EXPAND_COLLAPSE: ("expand", "collapse"),
    PATTERN_SCROLL_ITEM: ("scroll_into_view",),
}
BASIC_ACTIONS = ("click", "focus", "type", "get_text", "hover")   # any element
ALL_ACTIONS = tuple(dict.fromkeys(
    BASIC_ACTIONS + tuple(n for names in PATTERN_ACTIONS.values() for n in names)))
_IS_AVAILABLE = {  # UIA_Is<Pattern>PatternAvailablePropertyId
    PATTERN_INVOKE: 30031, PATTERN_TOGGLE: 30041, PATTERN_SELECTION_ITEM: 30036,
    PATTERN_VALUE: 30043, PATTERN_EXPAND_COLLAPSE: 30028, PATTERN_SCROLL_ITEM: 30035,
    PATTERN_RANGE_VALUE: 30033,
}

_ELEMENT = ui_params.ELEMENT     # the same params on the Linux desktop (xatspi)

SPECS = {
    "ui.tree": {
        "description": (
            "Accessibility tree of the foreground window (or `window`): per element "
            "ref (a number ui.act takes), name, control_type, automation_id, class, rect, center, enabled, the "
            "ui.act actions it supports, and toggle/value state where it has one. The window's open "
            "menus, dropdowns and dialogs come as popups. Scroll bars, tooltips, separators and "
            "empty layout wrappers are left out (pruned counts them). The elements are in tree; "
            "node_count is how many. A Chrome/Edge/Electron "
            "tree that looks empty needs the app started with --force-renderer-accessibility; "
            "Java apps need `jabswitch -enable`; games and canvases have no tree. "
            "snapshot numbers this reading: acting on a ref later refuses if its element's "
            "text, role or box (8 px) changed since (stale). " + treemeasure.SPEC
        ),
        "required": {},
        "optional": {
            "window": _ELEMENT["window"],
            "ref": {"type": "integer", "description": "Start at this element's ref (from ui.find)."},
            "name": {"type": "string", "description": "Start at the element with this name (like ui.find) instead of the window."},
            "automation_id": {"type": "string", "description": "Start at the element with this automation id."},
            "control_type": {"type": "string", "description": "Start at the first element of this type, e.g. Document."},
            "class_name": _ELEMENT["class_name"],
            "index": {"type": "integer", "description": "Which match to start at, 0-based."},
            "depth": {"type": "integer", "description": "Tree depth. Default 4, max 30."},
            "limit": {"type": "integer", "description": "Max nodes. Default 300, max 1000."},
            "include_offscreen": {"type": "boolean", "description": "Also scrolled-away/hidden elements. Default false."},
            "raw": {"type": "boolean", "description": "Everything as UI Automation reports it: nothing pruned, self-drawn windows read too."},
        },
    },
    "ui.find": {
        "description": (
            "Find elements by name, automation_id, control_type, class_name, inside_class and/or "
            "action at any depth (web pages included); same fields as ui.tree (ref included) plus parent "
            "(its control_type and class). No criteria lists every element in order, up to limit; "
            "more=true when it stopped at limit. The element with keyboard focus has focused=true. "
            "The window's open menus, dropdowns and dialogs are searched first (popup=true). "
            "No match: reason no_tree (the window draws its own UI: use screen.ocr) or not_found, with a hint. "
            + uibudget.SPEC +
            "snapshot numbers this reading (see ui.tree)."
        ),
        "required": {},
        "optional": {
            **_ELEMENT,
            "exact": {"type": "boolean", "description": "Exact name match. Default false."},
            "action": {"type": "string", "description": "Only elements supporting this ui.act action, e.g. toggle."},
            "focused": {"type": "boolean", "description": "Only the element that has keyboard focus now."},
            "limit": {"type": "integer", "description": "Max matches. Default 20."},
            "include_offscreen": {"type": "boolean", "description": "Also scrolled-away/hidden elements. Default false."},
            "raw": {"type": "boolean", "description": "Listing with no criteria: keep scroll bars, separators and empty wrappers; read self-drawn windows too."},
        },
    },
}
treelines.add_specs(SPECS)

MAX_TREE_DEPTH = 30
MAX_ANCESTOR_LEVELS = 12    # how far up inside_class looks
MAX_WALK_DEPTH = 60         # ui.find's fallback walk, when FindAll fails
MAX_SEARCH_NODES = 20_000
PROP_CONTROL_TYPE, PROP_NAME, PROP_AUTOMATION_ID = 30003, 30005, 30011
NAME_IGNORE_CASE, NAME_SUBSTRING = 1, 2     # PropertyConditionFlags
TREE_SCOPE_DESCENDANTS = 4
MAX_TREE_NODES = 1000
MAX_FIND_MATCHES = 100
MAX_TEXT_CHARS = 20000


class UiaError(Exception):
    """A ui.* command could not be carried out."""


# ---------------------------------------------------------------------------
# Pure helpers (unit-tested off Windows)
# ---------------------------------------------------------------------------

def control_type_name(control_type_id) -> str:
    try:
        return CONTROL_TYPES.get(int(control_type_id), f"Unknown({control_type_id})")
    except (TypeError, ValueError):
        return str(control_type_id)


def control_type_id(name) -> int | None:
    """'Button' / 'button' / 'ButtonControl' / 50000 -> 50000, else None."""
    if isinstance(name, int):
        return name
    if not isinstance(name, str) or not name.strip():
        return None
    key = name.strip().lower()
    if key.endswith("control"):
        key = key[: -len("control")]
    if key.isdigit():
        return int(key)
    return _CONTROL_TYPE_IDS.get(key)


def serialize_element(props: dict, children: list | None = None) -> dict:
    """Normalize raw element properties into the wire shape."""
    rect = props.get("rect") or {}
    left, top = int(rect.get("left", 0)), int(rect.get("top", 0))
    right, bottom = int(rect.get("right", 0)), int(rect.get("bottom", 0))
    out = {
        "name": props.get("name") or "",
        "control_type": control_type_name(props.get("control_type")),
        "automation_id": props.get("automation_id") or "",
        "class_name": props.get("class_name") or "",
        "rect": {"left": left, "top": top, "right": right, "bottom": bottom,
                 "width": max(0, right - left), "height": max(0, bottom - top)},
        "center": {"x": (left + right) // 2, "y": (top + bottom) // 2},
        "enabled": bool(props.get("enabled", True)),
        "offscreen": bool(props.get("offscreen", False)),
    }
    if props.get("hwnd"):
        out["hwnd"] = int(props["hwnd"])
    if props.get("process_id"):
        out["process_id"] = int(props["process_id"])
    if children is not None:
        out["children"] = children
    return out


def matches(props: dict, name: str | None = None,
            automation_id: str | None = None,
            control_type=None, exact: bool = False, class_name: str | None = None) -> bool:
    """Does an element's props satisfy all given find criteria?"""
    if class_name and class_name.lower() not in (props.get("class_name") or "").lower():
        return False
    if name:
        candidate = props.get("name") or ""
        if exact:
            if candidate.lower() != name.lower():
                return False
        elif name.lower() not in candidate.lower():
            return False
    if automation_id:
        if (props.get("automation_id") or "") != automation_id:
            return False
    if control_type is not None and control_type != "":
        wanted = control_type_id(control_type)
        if wanted is None or int(props.get("control_type") or 0) != wanted:
            return False
    return True


_VK = {
    "backspace": 0x08, "tab": 0x09, "enter": 0x0D, "return": 0x0D,
    "shift": 0x10, "ctrl": 0x11, "control": 0x11, "alt": 0x12,
    "pause": 0x13, "capslock": 0x14, "esc": 0x1B, "escape": 0x1B,
    "space": 0x20, "pageup": 0x21, "pagedown": 0x22, "end": 0x23,
    "home": 0x24, "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
    "printscreen": 0x2C, "insert": 0x2D, "delete": 0x2E, "del": 0x2E,
    "win": 0x5B, "windows": 0x5B, "menu": 0x5D,
    "numpad0": 0x60, "numpad1": 0x61, "numpad2": 0x62, "numpad3": 0x63,
    "numpad4": 0x64, "numpad5": 0x65, "numpad6": 0x66, "numpad7": 0x67,
    "numpad8": 0x68, "numpad9": 0x69, "multiply": 0x6A, "add": 0x6B,
    "subtract": 0x6D, "decimal": 0x6E, "divide": 0x6F,
    ";": 0xBA, "=": 0xBB, ",": 0xBC, "-": 0xBD, ".": 0xBE, "/": 0xBF,
    "`": 0xC0, "[": 0xDB, "\\": 0xDC, "]": 0xDD, "'": 0xDE,
}
_VK.update({f"f{i}": 0x6F + i for i in range(1, 25)})
_VK["plus"] = 0xBB  # "+" separates keys, so ctrl+plus names the =/+ key
# Media and volume keys (focusguard.MEDIA_ALIASES names them).
_MEDIA_VK = {"volume_up": 0xAF, "volume_down": 0xAE, "mute": 0xAD, "play_pause": 0xB3,
             "next_track": 0xB0, "prev_track": 0xB1, "media_stop": 0xB2}
# Keys SendInput must flag KEYEVENTF_EXTENDEDKEY: without it the arrows,
# Home/End, PageUp/PageDown, Insert/Delete arrive as their numpad twins
# (shift+arrow then fails to select) and the Windows key is ignored by some apps.
EXTENDED_VKS = frozenset({0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28,
                          0x2C, 0x2D, 0x2E, 0x5B, 0x5D, 0x6F,
                          0xAD, 0xAE, 0xAF, 0xB0, 0xB1, 0xB2, 0xB3})
KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004


def parse_key_combo(combo: str) -> list[int]:
    """'ctrl+shift+s' / 'enter' / 'alt+f4' -> virtual-key codes in press order.

    Modifiers come first (in the order given), then the final key.
    Raises UiaError on an unknown key name.
    """
    if not isinstance(combo, str) or not combo.strip():
        raise UiaError("keys is required, e.g. 'enter' or 'ctrl+c'")
    parts = [p.strip().lower() for p in combo.split("+") if p.strip()]
    if not parts:
        raise UiaError("keys is required, e.g. 'enter' or 'ctrl+c'")
    vks = []
    for part in parts:
        if len(part) == 1 and part.isalnum():
            vks.append(ord(part.upper()))
        elif part in _VK:
            vks.append(_VK[part])
        elif _media(part):
            vks.append(_MEDIA_VK[_media(part)])
        else:
            raise UiaError(f"unknown key name: {part!r}")
    return vks


def _media(part: str) -> str:
    from musegadget import focusguard
    return focusguard.media_key(part)


def unicode_events(text: str) -> list[tuple[int, bool]]:
    """Text -> (UTF-16 code unit, is_surrogate) pairs for KEYEVENTF_UNICODE."""
    events = []
    for char in text.replace("\r\n", "\n").replace("\r", "\n"):
        if char == "\n":
            events.append((0x0D, False))  # Enter, not a literal newline char
            continue
        encoded = char.encode("utf-16-le")
        units = [int.from_bytes(encoded[i:i + 2], "little")
                 for i in range(0, len(encoded), 2)]
        for unit in units:
            events.append((unit, len(units) > 1))
    return events


# ---------------------------------------------------------------------------
# COM layer (Windows only, lazily loaded)
# ---------------------------------------------------------------------------

# Commands run on a thread pool; COM objects belong to the apartment
# (thread) that created them, so keep one IUIAutomation per thread.
_local = threading.local()


def _load_uia():
    """Create the IUIAutomation object, or raise UiaError with the fix."""
    if getattr(_local, "uia", None) is not None:
        return _local.uia, _local.module
    if os.name != "nt":
        raise UiaError("ui.* commands need Windows UI Automation; "
                       "this daemon is not running on Windows")
    try:
        import comtypes
        import comtypes.client
    except ImportError:
        raise UiaError("comtypes is not installed; run: "
                       "python -m pip install comtypes")
    try:
        comtypes.CoInitialize()
    except Exception:
        pass  # already initialized on this thread
    try:
        comtypes.client.GetModule("UIAutomationCore.dll")
        from comtypes.gen import UIAutomationClient as module
        automation = comtypes.client.CreateObject(
            module.CUIAutomation, interface=module.IUIAutomation)
    except Exception as exc:
        raise UiaError(f"could not create UI Automation client: {exc}")
    set_timeouts(automation, module)
    _local.uia, _local.module = automation, module
    return automation, module


CONNECTION_TIMEOUT_MS = 5_000       # reaching an app's UI Automation provider
TRANSACTION_TIMEOUT_MS = 15_000     # one call into it (a hung app answers nothing)


def set_timeouts(automation, module) -> bool:
    """Bound how long a call into an unresponsive app can wait (IUIAutomation2,
    Windows 8 and later); False where the system does not offer it."""
    interface = getattr(module, "IUIAutomation2", None)
    if interface is None:
        return False
    try:
        second = automation.QueryInterface(interface)
        second.ConnectionTimeout = CONNECTION_TIMEOUT_MS
        second.TransactionTimeout = TRANSACTION_TIMEOUT_MS
        return True
    except Exception:
        return False


def com_thread_setup() -> None:
    """COM for a helper thread calling UI Automation objects (deadline.call):
    the multithreaded apartment, where UIA's client objects can be called from."""
    try:
        import comtypes
        comtypes.CoInitializeEx(getattr(comtypes, "COINIT_MULTITHREADED", 0))
    except Exception:
        pass



# Everything describe() shows comes from these properties, so one UIA call
# with a cache request brings an element (or all of an element's children,
# or every search match) across the process boundary at once, instead of
# a dozen calls per element.
PROP_RUNTIME_ID, PROP_IS_PASSWORD, PROP_HAS_FOCUS = 30000, 30019, 30008
PROP_TOGGLE_STATE, PROP_VALUE = 30086, 30045
PROP_RANGE_VALUE, PROP_RANGE_MIN, PROP_RANGE_MAX = 30047, 30049, 30050
CACHED_PROPS = (PROP_RUNTIME_ID, 30001, 30002, PROP_CONTROL_TYPE, PROP_NAME, 30010,
                PROP_AUTOMATION_ID, 30012, 30020, 30022, PROP_IS_PASSWORD, PROP_HAS_FOCUS,
                PROP_TOGGLE_STATE, PROP_VALUE, PROP_RANGE_VALUE, PROP_RANGE_MIN, PROP_RANGE_MAX,
                *_IS_AVAILABLE.values())
TREE_SCOPE_ELEMENT, TREE_SCOPE_CHILDREN = 1, 2


def pattern_state(get) -> dict:
    """actions / toggle / value from a property getter (cached or current)."""
    actions = ["click", "focus"]   # plus type/get_text, which any element takes
    has_range = False
    for pattern_id, names in PATTERN_ACTIONS.items():
        try:
            if get(_IS_AVAILABLE[pattern_id]):
                actions.extend(n for n in names if n not in actions)
                has_range = has_range or pattern_id == PATTERN_RANGE_VALUE
        except Exception:
            continue
    out: dict = {"actions": actions}
    if has_range:
        try:
            numbers = [get(prop) for prop in (PROP_RANGE_VALUE, PROP_RANGE_MIN, PROP_RANGE_MAX)]
            if all(isinstance(n, (int, float)) and not isinstance(n, bool) for n in numbers):
                out["range"] = {"value": numbers[0], "min": numbers[1], "max": numbers[2]}
        except Exception:
            pass
    if "toggle" in actions:
        try:
            state = get(PROP_TOGGLE_STATE)
            if isinstance(state, int) and not isinstance(state, bool):
                out["toggle"] = TOGGLE_NAMES.get(state, "unknown")
        except Exception:
            pass
    if "set_value" in actions:
        try:
            value = get(PROP_VALUE)
            if isinstance(value, str):
                out["value"] = value
        except Exception:
            pass
    return out


def read(element, cached: bool = False) -> dict:
    """An element's props: from its cache (one call fetched them all) or live."""
    prefix = "Cached" if cached else "Current"
    get = element.GetCachedPropertyValue if cached else element.GetCurrentPropertyValue

    def attr(name):
        return getattr(element, prefix + name)
    rect = attr("BoundingRectangle")
    hwnd = attr("NativeWindowHandle") or 0
    box = {"left": rect.left, "top": rect.top, "right": rect.right, "bottom": rect.bottom}
    if hwnd:    # a top-level window: its visible frame, same as ui.windows
        from musegadget.platforms.windows import winmgr
        box = winmgr.visible_rect(hwnd) or box
    props = {
        "name": attr("Name") or "",
        "control_type": attr("ControlType"),
        "automation_id": attr("AutomationId") or "",
        "class_name": attr("ClassName") or "",
        "rect": box,
        "enabled": bool(attr("IsEnabled")),
        "offscreen": bool(attr("IsOffscreen")),
        "hwnd": hwnd,
        "process_id": attr("ProcessId") or 0,
        "runtime_id": runtime_id(get),
        "password": _flag(get, PROP_IS_PASSWORD),
        "focused": _flag(get, PROP_HAS_FOCUS),
    }
    props.update(pattern_state(get))
    return props


def _props(element) -> dict:
    return read(element, cached=False)


def runtime_id(get) -> tuple:
    try:
        value = get(PROP_RUNTIME_ID)
        return tuple(int(part) for part in value) if value else ()
    except Exception:
        return ()


def _flag(get, prop) -> bool:
    try:
        return get(prop) is True
    except Exception:
        return False


def _cache_request(children: bool = False):
    """This thread's cache request (element, or element + its children); None if UIA lacks it."""
    key = "cache_children" if children else "cache_element"
    if not hasattr(_local, key):
        request = None
        try:
            automation, _ = _load_uia()
            request = automation.CreateCacheRequest()
            request.TreeFilter = automation.ControlViewCondition
            for prop in CACHED_PROPS:
                request.AddProperty(prop)
            if children:
                request.TreeScope = TREE_SCOPE_ELEMENT | TREE_SCOPE_CHILDREN
        except UiaError:
            raise
        except Exception as exc:
            log.debug("no UIA cache request (%s); reading properties one by one", exc)
            request = None
        setattr(_local, key, request)
    return getattr(_local, key)


def _cached(element):
    """(element, cached) with all of describe()'s properties fetched in one call."""
    request = _cache_request()
    if request is not None:
        try:
            return element.BuildUpdatedCache(request), True
        except Exception:
            pass
    return element, False


def _window_hwnd(params: dict) -> int:
    """The named window's hwnd, else the foreground window's (0: none)."""
    title = params.get("window")
    if title:
        from musegadget.platforms.windows import winmgr
        try:
            return winmgr.find_window({"title": str(title)})["hwnd"]
        except winmgr.WindowError as exc:
            raise UiaError(str(exc)) from None
    import ctypes
    from musegadget.platforms.windows import winmgr
    hwnd = ctypes.windll.user32.GetForegroundWindow() or 0
    return 0 if winmgr.is_indicator(hwnd) else hwnd      # never Muse's own overlay


def _root_for(params: dict):
    """(element, hwnd) to search under: named window, else foreground window."""
    automation, _ = _load_uia()
    hwnd = _window_hwnd(params)
    if params.get("window"):
        return automation.ElementFromHandle(hwnd), hwnd
    if hwnd:
        try:
            return automation.ElementFromHandle(hwnd), hwnd
        except Exception:
            pass
    return automation.GetRootElement(), 0


def _children(element) -> list:
    """(child, cached) pairs in order: one UIA call for all of them and their props."""
    request = _cache_request(children=True)
    if request is not None:
        try:
            array = element.BuildUpdatedCache(request).GetCachedChildren()
            if not array:           # NULL: no children
                return []
            return [(array.GetElement(i), True) for i in range(array.Length)]
        except Exception:
            pass                    # provider without caching: walk instead
    automation, _ = _load_uia()
    walker = automation.ControlViewWalker
    children = []
    try:
        child = walker.GetFirstChildElement(element)
        while child and len(children) < MAX_TREE_NODES:
            children.append((child, False))
            child = walker.GetNextSiblingElement(child)
    except Exception:
        pass                        # the element went away mid-walk
    return children


def _walk(root, max_depth: int, limit: int):
    """Yield (element, cached, depth) depth-first in tree order, each element once."""
    stack = [(root, False, 0)]
    seen: set = set()
    yielded = 0
    while stack and yielded < limit:
        element, cached, depth = stack.pop()
        yielded += 1
        yield element, cached, depth
        if depth < max_depth:
            fresh = []
            for child, child_cached in _children(element):
                key = runtime_id(child.GetCachedPropertyValue if child_cached
                                 else child.GetCurrentPropertyValue)
                if key and key in seen:
                    continue        # some providers loop back to an ancestor
                if key:
                    seen.add(key)
                fresh.append((child, child_cached, depth + 1))
            stack.extend(reversed(fresh))


def _search_roots(params: dict, notes: list | None = None) -> list:
    """[(root, popup hwnd or 0)]: the window's own popups first, then the window itself
    unless it draws its own UI."""
    root, hwnd = _root_for(params)
    roots = []
    for popup in surfaces.popups(hwnd):
        try:
            automation, _ = _load_uia()
            roots.append((automation.ElementFromHandle(popup), popup))
        except Exception:
            continue                # closed while we looked
    why = "" if params.get("raw") else surfaces.self_drawn(hwnd)
    if why:
        if notes is not None:
            notes.append(f"{why}; it was not read (raw=true reads it anyway), screen.* sees it")
    else:
        roots.append((root, 0))
    return roots


def _find_elements(params: dict, limit: int, visible_only: bool = False, action: str = "",
                   require_criteria: bool = True, notes: list | None = None,
                   prune_noise: bool = False, budget: uibudget.Budget | None = None):
    """(element, props) matches in tree order, at any depth.

    ``action`` keeps only elements ui.act can do it to. The search runs in
    UI Automation itself (FindAll over all descendants, every match's
    properties fetched in the same call), so it reaches deep trees such as
    web pages, which are far deeper than ui.tree shows. It stops at the time
    budget (uibudget) with the matches found by then.
    """
    budget = budget or uibudget.Budget()
    name = params.get("name")
    automation_id = params.get("automation_id")
    control_type = params.get("control_type")
    class_name = params.get("class_name")
    if require_criteria and not (name or automation_id or control_type or class_name or action):
        raise UiaError("give at least one of name, automation_id, control_type, class_name")
    if control_type and control_type_id(control_type) is None:
        raise UiaError(f"unknown control_type: {control_type!r}")
    if action and action not in ALL_ACTIONS:
        raise UiaError(f"unknown action {action!r}; one of {', '.join(ALL_ACTIONS)}")
    exact = bool(params.get("exact"))
    inside = str(params.get("inside_class") or "").strip().lower()
    outside = str(params.get("not_inside_class") or "").strip().lower()
    found = []
    for element, popup, props in _scan(_search_roots(params, notes), name, automation_id,
                                       control_type, exact):
        if not budget.tick():
            break
        if visible_only and props.get("offscreen"):
            continue
        if prune_noise and _is_noise(props):
            continue
        if matches(props, name, automation_id, control_type, exact=exact,
                   class_name=class_name) \
                and supports(props, action) \
                and (not inside or fragment_in(props.get("class_name"), inside)
                     or _inside_class(element, inside)) \
                and not (outside and (fragment_in(props.get("class_name"), outside)
                                      or _inside_class(element, outside))):
            if popup:
                props["popup_hwnd"] = popup
            found.append((element, props))
            if len(found) >= limit:
                break
    return found


def _scan(roots, name, automation_id, control_type, exact):
    """(element, popup hwnd or 0, props) of every candidate under each root, each once
    (some apps also show a popup inside the main window's tree). The root itself
    (the window or popup searched) comes with ``search_root`` set."""
    seen: set = set()
    for root, popup in roots:
        for index, (element, cached) in enumerate(
                _candidates(root, name, automation_id, control_type, exact)):
            try:
                props = read(element, cached)
            except Exception:
                continue            # gone while we looked
            if index == 0:          # _candidates yields the root itself first
                props["search_root"] = True
            key = props.get("runtime_id")
            if key and len(roots) > 1:
                if key in seen:
                    continue
                seen.add(key)
            yield element, popup, props


def _is_noise(props: dict) -> bool:
    """Never a target in a listing: scroll bars, separators, tooltips, empty wrappers."""
    entry = describe(props)
    return prune.noise(entry["control_type"]) or prune.anonymous_container(entry)


def fragment_in(class_name, fragment: str) -> bool:
    return fragment in (class_name or "").lower()


def _ancestors(element, levels: int):
    automation, _ = _load_uia()
    walker = automation.ControlViewWalker
    for _ in range(levels):
        try:
            element = walker.GetParentElement(element)
        except Exception:
            return
        if not element:
            return
        yield element


def _inside_class(element, fragment: str) -> bool:
    for ancestor in _ancestors(element, MAX_ANCESTOR_LEVELS):
        try:
            if fragment_in(ancestor.CurrentClassName, fragment):
                return True
        except Exception:
            return False
    return False


def _parent_summary(element) -> dict | None:
    for parent in _ancestors(element, 1):
        try:
            return {"control_type": control_type_name(parent.CurrentControlType),
                    "class": parent.CurrentClassName or ""}
        except Exception:
            return None
    return None


def _background_note(params: dict) -> str | None:
    """A named window that is not in front: say results may be partial."""
    if not params.get("window"):
        return None
    import ctypes
    from musegadget.platforms.windows import winmgr
    try:
        hwnd = winmgr.find_window({"title": str(params["window"])})["hwnd"]
    except winmgr.WindowError:
        return None
    if hwnd == ctypes.windll.user32.GetForegroundWindow():
        return None
    return ("this window is not in front; some apps (browsers especially) expose only "
            "part of their tree until focused - focus it with ui.window if results look thin")


def _candidates(root, name, automation_id, control_type, exact):
    """(element, cached) under ``root`` (itself included) that may match, in tree order.

    Narrowed by UI Automation where it can; matches() still checks each one.
    """
    yield _cached(root)
    automation, _ = _load_uia()
    request = _cache_request()
    try:
        conditions = [automation.ControlViewCondition]
        if control_type:
            conditions.append(automation.CreatePropertyCondition(
                PROP_CONTROL_TYPE, control_type_id(control_type)))
        if automation_id:
            conditions.append(automation.CreatePropertyCondition(PROP_AUTOMATION_ID, automation_id))
        if name:
            flags = NAME_IGNORE_CASE if exact else NAME_IGNORE_CASE | NAME_SUBSTRING
            try:
                conditions.append(automation.CreatePropertyConditionEx(PROP_NAME, name, flags))
            except Exception:
                pass                # older Windows: no substring flag, filter below
        condition = conditions[0]
        for extra in conditions[1:]:
            condition = automation.CreateAndCondition(condition, extra)
        cached = request is not None
        if cached:
            array = root.FindAllBuildCache(TREE_SCOPE_DESCENDANTS, condition, request)
        else:
            array = root.FindAll(TREE_SCOPE_DESCENDANTS, condition)
        count = min(array.Length, MAX_SEARCH_NODES)
    except Exception as exc:
        log.debug("FindAll failed (%s); walking the tree instead", exc)
        for element, was_cached, _depth in _walk(root, MAX_WALK_DEPTH, MAX_SEARCH_NODES):
            if element is not root:
                yield element, was_cached
        return
    for index in range(count):
        try:
            yield array.GetElement(index), cached
        except Exception:
            continue


MAX_APPEARED = 40


def _id_request():
    """A cache request for runtime ids alone: a cheap census of a window."""
    if not hasattr(_local, "cache_ids"):
        request = None
        try:
            automation, _ = _load_uia()
            request = automation.CreateCacheRequest()
            request.TreeFilter = automation.ControlViewCondition
            request.AddProperty(PROP_RUNTIME_ID)
        except UiaError:
            raise
        except Exception:
            request = None
        _local.cache_ids = request
    return _local.cache_ids


def _all_under(root, request):
    """(element, cached) for every control under ``root``, in tree order."""
    automation, _ = _load_uia()
    try:
        if request is not None:
            array = root.FindAllBuildCache(TREE_SCOPE_DESCENDANTS,
                                           automation.ControlViewCondition, request)
        else:
            array = root.FindAll(TREE_SCOPE_DESCENDANTS, automation.ControlViewCondition)
    except Exception:
        return
    for index in range(min(array.Length, MAX_SEARCH_NODES)):
        try:
            yield array.GetElement(index), request is not None
        except Exception:
            continue


def census(window: int) -> dict:
    """What is on screen now: the window's element ids and the top-level windows."""
    from musegadget.platforms.windows import winmgr
    automation, _ = _load_uia()
    request = _id_request()
    ids = set()
    root = None
    if window:
        try:
            root = automation.ElementFromHandle(window)
        except Exception:
            root = None
    if root is not None:
        for element, cached in _all_under(root, request):
            ids.add(runtime_id(element.GetCachedPropertyValue if cached
                               else element.GetCurrentPropertyValue))
    return {"ids": ids, "windows": winmgr.visible_top_levels()}


def new_items(before_ids: set, items) -> list[dict]:
    """The props (in order) of on-screen elements whose id was not there before."""
    out = []
    for props in items:
        rect = props.get("rect") or {}
        if props.get("offscreen") or props.get("runtime_id") in before_ids \
                or rect.get("right", 0) <= rect.get("left", 0) \
                or rect.get("bottom", 0) <= rect.get("top", 0):
            continue
        out.append(props)
    return out


def _new_under(root, before_ids: set, include_root: bool):
    """Props of elements under ``root`` not in ``before_ids``: ids first (cheap),
    full properties only for the new ones."""
    elements = [(root, False)] if include_root else []
    for element, cached in elements + list(_all_under(root, _id_request())):
        key = runtime_id(element.GetCachedPropertyValue if cached
                         else element.GetCurrentPropertyValue)
        if key and key in before_ids:
            continue
        try:
            yield read(*_cached(element))
        except Exception:
            continue                # gone again already


def appeared(before: dict, window: int) -> tuple[list[dict], int]:
    """Elements shown since ``before`` (census): new ones in the window, then
    everything in windows that opened since (menus, popups); (entries, total)."""
    from musegadget.platforms.windows import winmgr
    automation, _ = _load_uia()
    roots = [(window, False)] + [(hwnd, True) for hwnd in
                                 sorted(winmgr.visible_top_levels() - before["windows"])]
    entries, total = [], 0
    for hwnd, is_new in roots:
        if not hwnd:
            continue
        try:
            root = automation.ElementFromHandle(hwnd)
        except Exception:
            continue
        before_ids = set() if is_new else before["ids"]
        fresh = new_items(before_ids, _new_under(root, before_ids, is_new))
        total += len(fresh)
        for props in fresh[:max(0, MAX_APPEARED - len(entries))]:
            entries.append(describe(props, ref=remember(props, hwnd)))
    return entries, total


def top_level_count() -> int:
    """How many top-level windows UI Automation sees (0: it sees nothing)."""
    automation, _ = _load_uia()
    root = automation.GetRootElement()
    return int(root.FindAll(TREE_SCOPE_CHILDREN, automation.ControlViewCondition).Length)


def _find_one(params: dict):
    index = int(params.get("index") or 0)
    notes: list = []
    budget = uibudget.Budget()
    found = _find_elements(params, index + 1, notes=notes, budget=budget)
    if len(found) <= index:
        if budget.expired:
            notes.insert(0, f"the search stopped at its {uibudget.BUDGET_S:g} s time budget "
                            f"after {budget.scanned} elements")
        raise UiaError("; ".join(["no matching element found", *notes]))
    return found[index]


# ---------------------------------------------------------------------------
# refs: act on what was reported by its number
# ---------------------------------------------------------------------------

def ref_of(params: dict) -> int | None:
    try:
        return refs.ref_param(params.get("ref"))
    except ValueError as exc:
        raise UiaError(str(exc)) from None


# Snapshots: every ui.tree / ui.find / ui.element_at call is one snapshot
# (a process-wide counter). Each ref remembers what it looked like when it
# was last handed out, so acting on it later can refuse when the screen has
# changed under it (stale) instead of clicking something else.
STALE_PX = 8                # moved or resized by more than this: stale
_snap_lock = threading.Lock()
_snapshot = [0]
_handed: "OrderedDict[int, dict]" = OrderedDict()


_this_call = threading.local()     # the snapshot the running command hands refs out in


def new_snapshot() -> int:
    """Start a snapshot: refs this thread hands out next belong to it."""
    with _snap_lock:
        _snapshot[0] += 1
        _this_call.snapshot = _snapshot[0]
        return _snapshot[0]


def look(props: dict) -> dict:
    """What a caller saw of an element: its label, role, class and box."""
    return {"name": props.get("name") or "", "control_type": int(props.get("control_type") or 0),
            "class_name": props.get("class_name") or "",
            "rect": refs.box(props.get("rect") or {})}


def remember(props: dict, window: int, snapshot: int | None = None) -> int:
    """The ref for an element, handed out in ``snapshot`` (default: the latest)."""
    ref = refs.TABLE.add_element(props, window, control_type_name(props.get("control_type")))
    if refs.is_quiet():
        return ref          # a settle read: what the ref was handed out as stays (refs.quiet)
    with _snap_lock:
        if snapshot is None:
            snapshot = getattr(_this_call, "snapshot", None)
        if snapshot is None:
            if not _snapshot[0]:
                _snapshot[0] = 1
            snapshot = _snapshot[0]
        _handed[ref] = {"snapshot": snapshot, **look(props)}
        _handed.move_to_end(ref)
        while len(_handed) > refs.MAX_ENTRIES:
            _handed.popitem(last=False)
    return ref


def snapshot_of(ref: int) -> int | None:
    with _snap_lock:
        seen = _handed.get(ref)
        return seen["snapshot"] if seen else None


def changes(old: dict, new: dict, skip_text: bool = False) -> list[str]:
    """How an element differs from how it was handed out (empty: the same)."""
    out = []
    if not skip_text and old["name"] != new["name"]:
        out.append(f'text "{old["name"][:40]}"->"{new["name"][:40]}"')
    if old["control_type"] != new["control_type"]:
        out.append(f"role {control_type_name(old['control_type'])}->{control_type_name(new['control_type'])}")
    if old["class_name"] != new["class_name"]:
        out.append(f'class "{old["class_name"][:40]}"->"{new["class_name"][:40]}"')
    (ol, ot, orr, ob), (nl, nt, nr, nb) = old["rect"], new["rect"]
    moved = max(abs(nl - ol), abs(nt - ot))
    resized = max(abs((nr - nl) - (orr - ol)), abs((nb - nt) - (ob - ot)))
    if moved > STALE_PX:
        out.append(f"moved {moved} px")
    if resized > STALE_PX:
        out.append(f"resized {resized} px")
    return out


def check_fresh(ref: int, props: dict, stale_ok: bool = False, skip_text: bool = False) -> None:
    """Refuse to act on a ref whose element changed since it was handed out."""
    with _snap_lock:
        seen = _handed.get(ref)
    if stale_ok or not seen:
        return
    now = look(props)
    if seen.get("acted"):
        # We acted on it last and could not read it afterwards: what our own
        # click did to it (播放 -> 暂停, a row that moved) is not a change under it.
        what = [w for w in changes(seen, now, skip_text=True)
                if not w.startswith(("moved", "resized"))]
        if not what:
            with _snap_lock:
                seen.update(now)
                seen.pop("acted", None)
            return
    else:
        what = changes(seen, now, skip_text)
    if what:
        raise UiaError(f"ref {ref} is stale (snapshot {seen['snapshot']}): "
                       f"{', '.join(what)}; run ui.find again")


def acted(ref: int, element, props: dict, fresh: bool = True) -> None:
    """After acting: remember the element as it is now (our own typing or a
    click that moved it must not make the next act on this ref stale).

    ``fresh=False``: ``props`` is how it looked before the action (it could not
    be read afterwards), so the ref is marked acted and the next freshness
    check lets text and box differences pass once."""
    if element is not None:
        try:
            props = read(element, False)
        except Exception:
            fresh = False       # gone (a dialog closed by the click): keep what we had
    with _snap_lock:
        seen = _handed.get(ref)
        if seen:
            seen.update(look(props))
            if fresh:
                seen.pop("acted", None)
            else:
                seen["acted"] = True


def ref_entry(ref: int) -> dict:
    entry = refs.TABLE.get(ref)
    if entry is None:
        raise UiaError(f"unknown ref {ref}; refs come from ui.find, ui.tree, ui.element_at "
                       f"screen.ocr and screen.find_image. Newest: {'; '.join(refs.TABLE.recent()) or 'none yet'}")
    return entry


def same_control(entry: dict, props: dict) -> bool:
    """Same name and type: what survives an app re-creating a control (a
    page reload gives web controls new runtime ids and often new ids)."""
    return (props.get("name") or "") == entry["name"] \
        and int(props.get("control_type") or 0) == int(entry["control_type"] or 0)


RESOLVE_TRIES = 3           # a reloading page needs a moment to rebuild
RESOLVE_GAP_S = 0.4
NEAR_PX = 40                # a twin this close to where the control was


def pick_twin(entry: dict, twins: list):
    """The one re-created control among same-name same-type ``twins``:
    the only one, the only one with the old automation id, or the only one
    near the old spot. (element, props, how) or None when it is unclear."""
    if len(twins) == 1:
        return (*twins[0], "name and type")
    if entry["automation_id"]:
        same_id = [t for t in twins if (t[1].get("automation_id") or "") == entry["automation_id"]]
        if len(same_id) == 1:
            return (*same_id[0], "name, type and id")
    if entry.get("rect"):
        old = refs.center(entry["rect"])

        def distance(twin):
            point = refs.center(twin[1].get("rect") or {})
            return abs(point["x"] - old["x"]) + abs(point["y"] - old["y"])
        near = [t for t in twins if distance(t) <= NEAR_PX]
        if len(near) == 1:
            return (*near[0], "name, type and position")
    return None


def resolve(ref: int):
    """(element, props, note) for an element ref, looked up afresh in its window.

    Same runtime id: the very element. Else the control the app re-created
    in its place (same name and type, told apart by id or position when
    several share them), with a note; a reloading page gets a few short
    retries. Else UiaError naming the newest refs.
    """
    entry = ref_entry(ref)
    if entry["kind"] != "element":
        raise UiaError(f"ref {ref} is OCR text {entry['text']!r}, not a control")
    automation, _ = _load_uia()
    window = entry["window"]
    twins: list = []
    for attempt in range(RESOLVE_TRIES):
        if attempt:
            time.sleep(RESOLVE_GAP_S)
        if window:
            from musegadget.platforms.windows import winmgr
            if not winmgr.is_window(window):
                raise stale(ref, "its window has closed")
            root = automation.ElementFromHandle(window)
        else:
            root = automation.GetRootElement()
        twins = []
        # not narrowed by name: the very element may have been renamed
        for element, cached in _candidates(root, None, None, entry["control_type"], False):
            try:
                props = read(element, cached)
            except Exception:
                continue
            if entry["runtime_id"] and props["runtime_id"] == entry["runtime_id"]:
                refs.TABLE.touch(ref, props)
                return element, props, None
            if entry["name"] and same_control(entry, props):
                twins.append((element, props))
        picked = pick_twin(entry, twins)
        if picked:
            element, props, how = picked
            refs.TABLE.touch(ref, props)
            return element, props, f"the app re-created this control; matched it by {how}"
        if twins or not entry["name"]:
            break           # ambiguous, or nothing to match a new one by: waiting won't help
    raise stale(ref, f"{len(twins)} controls look like it" if twins
                else "it is gone" if entry["name"] else "it is gone and has no name to match")


REFIND_PARENTS = 6          # how far up from the element under its center to look


def refind(props: dict, windows: list[int], timeout_s: float | None = None):
    """The element with ``props``' runtime id, looked up afresh with this thread's
    own IUIAutomation; None when not found (or not within ``timeout_s``).

    Cheap first: the element under its center (and a few parents), then
    FindFirst on a RuntimeId condition under each window; a full scan of a
    window only where the condition is refused, stopped at the deadline.

    For a helper thread (deadline.call): a UIA pointer obtained on another
    thread's apartment must not be called there without marshaling."""
    wanted = props.get("runtime_id")
    if not wanted:
        return None
    wanted = tuple(wanted)
    stop = None if timeout_s is None else time.monotonic() + timeout_s

    def late():
        return stop is not None and time.monotonic() >= stop

    def key_of(element, cached=False):
        try:
            return runtime_id(element.GetCachedPropertyValue if cached
                              else element.GetCurrentPropertyValue)
        except Exception:
            return ()
    automation, module = _load_uia()
    found = _refind_at_point(automation, module, props, wanted, key_of)
    if found is not None:
        return found
    condition = None
    try:
        import array
        condition = automation.CreatePropertyCondition(PROP_RUNTIME_ID, array.array("i", wanted))
    except Exception:
        condition = None
    control_type = control_type_name(props.get("control_type")) if props.get("control_type") else None
    for hwnd in windows:
        if late():
            return None
        try:
            root = automation.ElementFromHandle(hwnd)
        except Exception:
            continue
        if condition is not None:
            try:
                element = root.FindFirst(TREE_SCOPE_DESCENDANTS, condition)
            except Exception:
                element = False         # the condition is refused: scan below
            if element is not False:
                if element and key_of(element) == wanted:
                    return element
                continue
        for element, cached in _candidates(root, None, None, control_type, False):
            if late():
                return None
            if key_of(element, cached) == wanted:
                return element
    return None


def _refind_at_point(automation, module, props: dict, wanted: tuple, key_of):
    """The element under ``props``' center, or one of its parents, with id ``wanted``."""
    rect = props.get("rect") or {}
    if module is None or not rect or rect.get("right", 0) <= rect.get("left", 0):
        return None
    try:
        point = module.tagPOINT((rect["left"] + rect["right"]) // 2,
                                (rect["top"] + rect["bottom"]) // 2)
        element = automation.ElementFromPoint(point)
        walker = automation.ControlViewWalker
    except Exception:
        return None
    for _ in range(REFIND_PARENTS + 1):
        if not element:
            return None
        if key_of(element) == wanted:
            return element
        try:
            element = walker.GetParentElement(element)
        except Exception:
            return None
    return None


def stale(ref: int, why: str) -> UiaError:
    return UiaError(f"ref {ref} no longer resolves ({why}); find it again with ui.find. "
                    f"Newest refs: {'; '.join(refs.TABLE.recent())}")


def name_warning(wanted, props: dict) -> str | None:
    """ref plus name: act anyway, but say so when the name no longer fits."""
    if not wanted or str(wanted).lower() in (props.get("name") or "").lower():
        return None
    return f"ref's element is now named {props.get('name')!r}, not {wanted!r}; acted on it anyway"


def ref_point(ref: int, stale_ok: bool = False) -> tuple[int, int]:
    """Where to click a ref now: an element's live center (it must be on
    screen, enabled and not stale unless ``stale_ok``), or the screen box
    OCR read the text in."""
    entry = ref_entry(ref)
    if entry["kind"] == "text":
        point = refs.center(entry["rect"])
        return point["x"], point["y"]
    element, props, _note = resolve(ref)
    check_fresh(ref, props, stale_ok)
    if props["offscreen"]:
        raise UiaError(f"ref {ref} is offscreen; scroll_into_view it first")
    if not props["enabled"]:
        raise UiaError(f"ref {ref} ({props['name']!r}) is disabled")
    point = serialize_element(props)["center"]
    acted(ref, None, props, fresh=False)    # the caller presses there next
    return point["x"], point["y"]


def _pattern(element, pattern_id, interface_name):
    _, module = _load_uia()
    try:
        unknown = element.GetCurrentPattern(pattern_id)
        if not unknown:
            return None
        return unknown.QueryInterface(getattr(module, interface_name))
    except Exception:
        return None


# ---------------------------------------------------------------------------
# SendInput (mouse / keyboard)
# ---------------------------------------------------------------------------

# dwExtraInfo of every input Muse sends: the human-input hook (humanhook) knows
# its own events by it ("MUSE"), so they never count as a person's.
MUSE_INPUT_MAGIC = 0x4D555345


def _send_input(events: list) -> None:
    import ctypes
    from musegadget import outcome

    class _MouseInput(ctypes.Structure):
        _fields_ = [("dx", ctypes.c_long), ("dy", ctypes.c_long),
                    ("mouseData", ctypes.c_ulong), ("dwFlags", ctypes.c_ulong),
                    ("time", ctypes.c_ulong),
                    ("dwExtraInfo", ctypes.c_size_t)]       # ULONG_PTR

    class _KeyInput(ctypes.Structure):
        _fields_ = [("wVk", ctypes.c_ushort), ("wScan", ctypes.c_ushort),
                    ("dwFlags", ctypes.c_ulong), ("time", ctypes.c_ulong),
                    ("dwExtraInfo", ctypes.c_size_t)]

    class _Input(ctypes.Structure):
        class _Union(ctypes.Union):
            _fields_ = [("mi", _MouseInput), ("ki", _KeyInput)]
        _anonymous_ = ("u",)
        _fields_ = [("type", ctypes.c_ulong), ("u", _Union)]

    array = (_Input * len(events))()
    for i, (kind, fields) in enumerate(events):
        fields = with_scan_code(kind, fields, _scan_code)
        array[i].type = 0 if kind == "mouse" else 1
        target = array[i].mi if kind == "mouse" else array[i].ki
        for key, value in fields.items():
            setattr(target, key, value)
        target.dwExtraInfo = MUSE_INPUT_MAGIC
    outcome.sending()
    sent = ctypes.windll.user32.SendInput(
        len(events), ctypes.byref(array), ctypes.sizeof(_Input))
    if sent != len(events):
        raise UiaError("SendInput was blocked (screen locked, or the "
                       "target window runs elevated)")


def with_scan_code(kind: str, fields: dict, scan) -> dict:
    """Key events also carry the hardware scan code: games reading raw or
    DirectInput keyboard input ignore the virtual-key code alone."""
    if kind != "key" or fields.get("wScan") or not fields.get("wVk") \
            or fields.get("dwFlags", 0) & KEYEVENTF_UNICODE:
        return fields
    return {**fields, "wScan": scan(fields["wVk"])}


_scan_codes: dict[int, int] = {}


def _scan_code(vk: int) -> int:
    if vk not in _scan_codes:
        import ctypes
        _scan_codes[vk] = ctypes.windll.user32.MapVirtualKeyW(vk, 0) & 0xFF  # MAPVK_VK_TO_VSC
    return _scan_codes[vk]


HOVER_S = 0.05          # cursor rests on the target before pressing (hover menus, tooltips)
PRESS_S = 0.03          # button held: some apps ignore a press and release in one instant
DOUBLE_GAP_S = 0.06     # between the clicks of a double click, well inside its time limit


def paced_clicks(send, down_event, up_event, count: int, sleep=None) -> None:
    """Press and release ``count`` times like a hand: held a moment, with a
    short gap between clicks. The cursor is already on the target."""
    sleep = sleep or time.sleep
    sleep(HOVER_S)
    for turn in range(count):
        if turn:
            sleep(DOUBLE_GAP_S)
        send([down_event])
        try:
            sleep(PRESS_S)
        finally:            # never leave the button held down
            send([up_event])


def _cursor_at(user32) -> tuple[int, int]:
    import ctypes
    from ctypes import wintypes
    point = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(point))
    return point.x, point.y


def _mouse_click(x: int, y: int, double: bool = False,
                 button: str = "left") -> None:
    """Put the cursor on (x, y), check it got there, then click, paced."""
    import ctypes
    from musegadget import humaninput, outcome
    from musegadget import smoothmove
    user32 = ctypes.windll.user32
    x, y = int(x), int(y)
    outcome.sending()
    # mouse.smooth on: glide there (~0.2 s, each step inside injecting()) before the exact set.
    smoothmove.glide(x, y, lambda: _cursor_at(user32), user32.SetCursorPos)
    for _ in range(3):
        with humaninput.injecting():        # SetCursorPos carries no mark of ours
            user32.SetCursorPos(x, y)
        time.sleep(0.02)
        at = _cursor_at(user32)
        if abs(at[0] - x) <= 1 and abs(at[1] - y) <= 1:
            break
    else:
        raise UiaError(f"the cursor would not move to ({x}, {y}); it is at {at} "
                       "(a window running elevated, or a full-screen app, may hold it)")
    flags = {"left": (0x0002, 0x0004), "right": (0x0008, 0x0010), "middle": (0x0020, 0x0040)}
    down, up = flags.get(button, flags["left"])
    paced_clicks(_send_input, ("mouse", {"dwFlags": down}), ("mouse", {"dwFlags": up}),
                 2 if double else 1)


MODIFIER_VKS = (0x10, 0x11, 0x12, 0x5B, 0x5C)       # shift, ctrl, alt, left/right win
MODIFIER_NAMES = {0x10: "shift", 0x11: "ctrl", 0x12: "alt", 0x5B: "win", 0x5C: "win"}


def release_modifiers(is_down=None, send=None) -> list[str]:
    """Let go of shift/ctrl/alt/win left held down (by a stopped run or a
    stuck key): typed text would turn into shortcuts and a click into a
    ctrl-click. Names of what was released."""
    if is_down is None:
        if os.name != "nt":
            return []
        import ctypes
        state = ctypes.windll.user32.GetAsyncKeyState
        is_down = lambda vk: bool(state(vk) & 0x8000)   # noqa: E731
    send = send or _send_input
    held = [vk for vk in MODIFIER_VKS if is_down(vk)]
    if held:
        send([("key", {"wVk": vk, "dwFlags": KEYEVENTF_KEYUP
                       | (KEYEVENTF_EXTENDEDKEY if vk in EXTENDED_VKS else 0)}) for vk in held])
    return sorted({MODIFIER_NAMES[vk] for vk in held})


def text_key_events(text: str) -> list:
    """SendInput key events typing text: Unicode units, Enter for newlines."""
    events = []
    for unit, _surrogate in unicode_events(text):
        if unit == 0x0D:
            events += [("key", {"wVk": 0x0D}),
                       ("key", {"wVk": 0x0D, "dwFlags": KEYEVENTF_KEYUP})]
        else:
            events += [("key", {"wScan": unit, "dwFlags": KEYEVENTF_UNICODE}),
                       ("key", {"wScan": unit,
                                "dwFlags": KEYEVENTF_UNICODE | KEYEVENTF_KEYUP})]
    return events


def combo_key_events(vks: list[int]) -> list:
    """Press the keys in order, release in reverse; extended keys flagged."""
    def event(vk, up):
        flags = (KEYEVENTF_EXTENDEDKEY if vk in EXTENDED_VKS else 0) \
            | (KEYEVENTF_KEYUP if up else 0)
        return ("key", {"wVk": vk, "dwFlags": flags})
    return [event(vk, False) for vk in vks] + \
        [event(vk, True) for vk in reversed(vks)]


TYPE_CHUNK = 32         # events (16 characters) per SendInput call
TYPE_GAP_S = 0.004      # between chunks: browsers and remote apps drop a flood of keys


def _type_text(text: str, sleep=None, send=None) -> None:
    from musegadget import inputlock
    sleep, send = sleep or time.sleep, send or _send_input
    events = text_key_events(text)
    # Even chunk size keeps each key's down/up pair together.
    for i in range(0, len(events), TYPE_CHUNK):
        if i:
            # A sequence past its time limit, or a stopped trigger, stops typing here.
            why = inputlock.stop_requested()
            if why:
                raise UiaError(f"typing stopped ({why}) after {i // 2} of {len(events) // 2} keys")
            sleep(TYPE_GAP_S)
        send(events[i:i + TYPE_CHUNK])


def _press_keys(vks: list[int]) -> None:
    _send_input(combo_key_events(vks))


# ---------------------------------------------------------------------------
# ui.* operations
# ---------------------------------------------------------------------------

def ui_tree(params: dict) -> dict:
    depth = min(int(params.get("depth") or 4), MAX_TREE_DEPTH)
    limit = min(int(params.get("limit") or 300), MAX_TREE_NODES)
    include_offscreen = bool(params.get("include_offscreen"))
    raw = bool(params.get("raw"))
    count = [0]
    skipped = [0]
    truncated = [False]
    cuts: list = []             # (element entry, children left unread) where the limit hit
    at_depth = [0]              # elements at the depth limit (their children not read)
    seen: set = set()
    ref = ref_of(params)
    snap = new_snapshot()
    budget = uibudget.Budget()

    def build(element, props, level, window):
        count[0] += 1
        budget.tick()
        if props["runtime_id"]:
            seen.add(props["runtime_id"])
        children = []
        left = 0
        if level >= depth:
            at_depth[0] += 1
        if level < depth:
            kids = _children(element)
            for index, (child, cached) in enumerate(kids):
                if count[0] >= limit or budget.over():
                    truncated[0] = True
                    left = len(kids) - index
                    break
                try:
                    child_props = read(child, cached)
                except Exception:
                    continue        # gone mid-walk
                if child_props["runtime_id"] in seen and child_props["runtime_id"]:
                    continue        # a provider looping back to an ancestor
                if not raw and prune.noise(control_type_name(child_props.get("control_type"))):
                    skipped[0] += 1
                    continue
                if include_offscreen or not child_props["offscreen"]:
                    children.append(build(child, child_props, level + 1, window))
        entry = describe(props, children, remember(props, window))
        if left:
            entry["children_not_read"] = left
            cuts.append((entry, left))
        return entry

    def finish(tree):
        if raw:
            return tree
        tree, removed = prune.collapse(tree)
        skipped[0] += removed
        return tree

    out: dict = {}
    if ref is not None:
        root, props, _note = resolve(ref)
        tree = finish(build(root, props, 0, ref_entry(ref)["window"]))
    elif any(params.get(k) for k in ("name", "automation_id", "control_type", "class_name")):
        root, props = _find_one(params)
        tree = finish(build(root, props, 0, props.get("popup_hwnd") or _window_hwnd(params)))
    else:
        root, window = _root_for(params)
        root, cached = _cached(root)
        props = read(root, cached)
        why = "" if raw else surfaces.self_drawn(window)
        if why:
            tree = describe(props, [], remember(props, window))
            out["note"] = f"{why}; it was not read (raw=true reads it anyway), screen.* sees it"
        else:
            tree = build(root, props, 0, window)
            surfaces.record(window, count[0] - 1)
            tree = finish(tree)
        popups = []
        for popup in surfaces.popups(window):
            if count[0] >= limit:
                truncated[0] = True
                break
            try:
                automation, _ = _load_uia()
                element, cached = _cached(automation.ElementFromHandle(popup))
                popups.append(finish(build(element, read(element, cached), 0, popup)))
            except Exception:
                continue            # closed while we looked
        if popups:
            out["popups"] = popups
    # node_count: how many elements tree holds (it was "nodes", which read like a list).
    out.update({"snapshot": snap, "tree": tree, "node_count": count[0], "truncated": truncated[0]})
    if truncated[0]:
        out["not_read"] = {
            "at_least": sum(n for _, n in cuts),
            "under": [{"ref": e.get("ref"), "name": e.get("name", ""),
                       "control_type": e.get("control_type", ""), "children_not_read": n}
                      for e, n in cuts[:10]],
        }
        out["hint"] = (f"stopped at limit={limit} nodes: continue under one of not_read.under with "
                       "ui.tree ref=..., narrow with name/control_type, lower depth, or raise limit "
                       f"(max {MAX_TREE_NODES}); ui.find searches every depth without a limit")
    elif at_depth[0] and depth < MAX_TREE_DEPTH:
        out["depth_reached"] = (f"{at_depth[0]} elements sit at depth {depth}; any children they have were "
                                "not read (raise depth, or ui.tree ref=... on one)")
    if skipped[0]:
        out["pruned"] = skipped[0]
    extra = budget.fields(count[0])
    extra.pop("count", None)
    return uibudget.join_note(out, extra)


def _focused_element():
    """(element, props, window) of the element with keyboard focus."""
    automation, _ = _load_uia()
    try:
        element = automation.GetFocusedElement()
    except Exception as exc:
        raise UiaError(f"could not read the focused element: {exc}") from None
    if not element:
        raise UiaError("no element has keyboard focus")
    element, cached = _cached(element)
    props = read(element, cached)
    props["focused"] = True
    import ctypes
    return element, props, ctypes.windll.user32.GetForegroundWindow() or 0


def ui_find(params: dict) -> dict:
    limit = min(int(params.get("limit") or 20), MAX_FIND_MATCHES)
    action = str(params.get("action") or "").strip().lower()
    notes: list = []
    budget = uibudget.Budget()
    if params.get("focused"):
        element, props, window = _focused_element()
        found = [(element, props)]
        budget.scanned = 1
    else:
        criteria = any(params.get(k) for k in ("name", "automation_id", "control_type",
                                               "class_name", "inside_class", "not_inside_class"))
        found = _find_elements(params, limit, not params.get("include_offscreen"), action,
                               require_criteria=False, notes=notes,
                               prune_noise=not (criteria or action or params.get("raw")),
                               budget=budget)
        window = _window_hwnd(params)
    entries = []
    snap = new_snapshot()
    for element, props in found:
        entry = describe(props, ref=remember(props, props.get("popup_hwnd") or window))
        parent = _parent_summary(element)
        if parent:
            entry["parent"] = parent
        entries.append(entry)
    out = {"snapshot": snap, "matches": entries, "count": len(entries)}
    if len(entries) >= limit and not params.get("focused"):
        out["more"] = True
    if not entries and not params.get("focused") and not params.get("ref") and not budget.expired:
        out.update(_why_nothing(params))
    note = "; ".join(filter(None, [_background_note(params), *notes]))
    if note:
        out["note"] = note
    return uibudget.join_note(out, budget.fields(len(entries)))


THIN_TREE = 3           # a window with this few elements has no real accessibility tree
COUNT_CAP = 40


def count_elements(root, cap: int = COUNT_CAP) -> int:
    """Elements under ``root`` (breadth first), stopping at ``cap``."""
    seen, queue = 0, [root]
    while queue and seen < cap:
        element = queue.pop(0)
        try:
            kids = _children(element)
        except Exception:
            continue
        seen += len(kids)
        queue.extend(child for child, _cached in kids)
    return min(seen, cap)


def _why_nothing(params: dict) -> dict:
    """When ui.find matched nothing: was it not there, or does the window have no
    accessibility tree to search (custom-drawn: Telegram, games, consoles)?"""
    try:
        root, hwnd = _root_for(params)
    except Exception:
        return {}
    info: dict = {}
    try:
        from musegadget.platforms.windows import winmgr
        window = winmgr.describe(winmgr.root_window(hwnd)) if hwnd else None
        if window:
            info["window"] = {"title": window["title"], "exe": window.get("exe", "")}
    except Exception:
        window = None
    name = repr(window["title"]) if window else "the window"
    why = surfaces.self_drawn(hwnd) if hwnd else ""
    if why:
        info.update(reason="no_tree", hint=f"{name}: {why}; use screen.ocr find=... instead")
        return info
    count = count_elements(root)
    info["element_count"] = count if count < COUNT_CAP else f"{COUNT_CAP}+"
    if count <= THIN_TREE:
        info.update(reason="no_tree", hint=(
            f"{name} exposes only {count} accessibility elements: it draws its own UI "
            "(Qt, Electron without --force-renderer-accessibility, a console or a game); "
            "use screen.ocr find=... instead"))
    else:
        info.update(reason="not_found", hint=(
            f"{name} has an accessibility tree but nothing matched: name is a substring "
            "match, so check the spelling, look with ui.tree, or add include_offscreen=true "
            "for scrolled-away items"))
    return info


def supports(props: dict, action: str) -> bool:
    """Can ui.act do ``action`` to an element with these props? (Always true for no action.)"""
    if not action or action in BASIC_ACTIONS:
        return True
    return action in props.get("actions", ())


def describe(props: dict, children: list | None = None, ref: int | None = None) -> dict:
    """serialize_element plus its ref, what ui.act can do with it and its state."""
    entry = serialize_element(props, children)
    if ref is not None:
        entry = {"ref": ref, **entry}
    entry["actions"] = list(props.get("actions") or ["click", "focus"])
    if "toggle" in props:
        entry["toggle"] = props["toggle"]
    if "range" in props:
        entry["range"] = props["range"]
    if "value" in props and not props.get("password"):
        entry["value"] = unix_lines(props["value"])[:200]
    if props.get("focused"):
        entry["focused"] = True
    if props.get("popup_hwnd"):
        entry["popup"] = True
    return entry


def unix_lines(text: str) -> str:
    """Controls report \\r\\n or a bare \\r (RichEdit); the wire uses \\n."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


OPERATIONS = {"ui.tree": ui_tree, "ui.find": ui_find}
