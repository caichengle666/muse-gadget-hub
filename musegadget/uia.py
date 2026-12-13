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
PATTERN_VALUE = 10002
PATTERN_TEXT = 10014

MAX_TREE_DEPTH = 10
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
            control_type=None, exact: bool = False) -> bool:
    """Does an element's props satisfy all given find criteria?"""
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
_MODIFIERS = {"ctrl", "control", "alt", "shift", "win", "windows"}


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
        else:
            raise UiaError(f"unknown key name: {part!r}")
    return vks


def unicode_events(text: str) -> list[tuple[int, bool]]:
    """Text -> (UTF-16 code unit, is_surrogate) pairs for KEYEVENTF_UNICODE."""
    events = []
    for char in text:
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
    _local.uia, _local.module = automation, module
    return automation, module


def _props(element) -> dict:
    rect = element.CurrentBoundingRectangle
    return {
        "name": element.CurrentName or "",
        "control_type": element.CurrentControlType,
        "automation_id": element.CurrentAutomationId or "",
        "class_name": element.CurrentClassName or "",
        "rect": {"left": rect.left, "top": rect.top,
                 "right": rect.right, "bottom": rect.bottom},
        "enabled": bool(element.CurrentIsEnabled),
        "offscreen": bool(element.CurrentIsOffscreen),
        "hwnd": element.CurrentNativeWindowHandle or 0,
        "process_id": element.CurrentProcessId or 0,
    }


def _foreground_hwnd() -> int:
    import ctypes
    return ctypes.windll.user32.GetForegroundWindow()


def _root_for(params: dict):
    """The element to search under: named window, else foreground window."""
    automation, _ = _load_uia()
    title = params.get("window")
    if title:
        for window in _top_windows():
            if title.lower() in (window["name"] or "").lower():
                return automation.ElementFromHandle(window["hwnd"])
        raise UiaError(f"no top-level window with title containing {title!r}")
    hwnd = _foreground_hwnd()
    if hwnd:
        try:
            return automation.ElementFromHandle(hwnd)
        except Exception:
            pass
    return automation.GetRootElement()


def _walk(root, max_depth: int, limit: int):
    """Yield (element, depth) breadth-first-ish via the control view."""
    automation, _ = _load_uia()
    walker = automation.ControlViewWalker
    stack = [(root, 0)]
    seen = 0
    while stack and seen < limit:
        element, depth = stack.pop(0)
        seen += 1
        yield element, depth
        if depth < max_depth:
            child = walker.GetFirstChildElement(element)
            children = []
            while child:
                children.append((child, depth + 1))
                child = walker.GetNextSiblingElement(child)
            stack = children + stack


def _top_windows() -> list[dict]:
    automation, _ = _load_uia()
    walker = automation.ControlViewWalker
    root = automation.GetRootElement()
    foreground = _foreground_hwnd()
    windows = []
    child = walker.GetFirstChildElement(root)
    while child:
        props = _props(child)
        if props["hwnd"] and (props["name"] or props["control_type"] == 50032):
            entry = serialize_element(props)
            entry["foreground"] = props["hwnd"] == foreground
            windows.append(entry)
        child = walker.GetNextSiblingElement(child)
    return windows


def _find_elements(params: dict, limit: int):
    name = params.get("name")
    automation_id = params.get("automation_id")
    control_type = params.get("control_type")
    if not (name or automation_id or control_type):
        raise UiaError("give at least one of name, automation_id, control_type")
    if control_type and control_type_id(control_type) is None:
        raise UiaError(f"unknown control_type: {control_type!r}")
    depth = min(int(params.get("depth") or MAX_TREE_DEPTH), MAX_TREE_DEPTH)
    found = []
    for element, _depth in _walk(_root_for(params), depth, MAX_TREE_NODES * 4):
        try:
            props = _props(element)
        except Exception:
            continue
        if matches(props, name, automation_id, control_type,
                   exact=bool(params.get("exact"))):
            found.append((element, props))
            if len(found) >= limit:
                break
    return found


def _find_one(params: dict):
    index = int(params.get("index") or 0)
    found = _find_elements(params, index + 1)
    if len(found) <= index:
        raise UiaError("no matching element found; try ui.tree or ui.find "
                       "to see what is on screen")
    return found[index]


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

def _send_input(events: list) -> None:
    import ctypes

    class _MouseInput(ctypes.Structure):
        _fields_ = [("dx", ctypes.c_long), ("dy", ctypes.c_long),
                    ("mouseData", ctypes.c_ulong), ("dwFlags", ctypes.c_ulong),
                    ("time", ctypes.c_ulong),
                    ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong))]

    class _KeyInput(ctypes.Structure):
        _fields_ = [("wVk", ctypes.c_ushort), ("wScan", ctypes.c_ushort),
                    ("dwFlags", ctypes.c_ulong), ("time", ctypes.c_ulong),
                    ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong))]

    class _Input(ctypes.Structure):
        class _Union(ctypes.Union):
            _fields_ = [("mi", _MouseInput), ("ki", _KeyInput)]
        _anonymous_ = ("u",)
        _fields_ = [("type", ctypes.c_ulong), ("u", _Union)]

    array = (_Input * len(events))()
    for i, (kind, fields) in enumerate(events):
        array[i].type = 0 if kind == "mouse" else 1
        target = array[i].mi if kind == "mouse" else array[i].ki
        for key, value in fields.items():
            setattr(target, key, value)
    sent = ctypes.windll.user32.SendInput(
        len(events), ctypes.byref(array), ctypes.sizeof(_Input))
    if sent != len(events):
        raise UiaError("SendInput was blocked (screen locked, or the "
                       "target window runs elevated)")


def _mouse_click(x: int, y: int, double: bool = False,
                 button: str = "left") -> None:
    import ctypes
    user32 = ctypes.windll.user32
    user32.SetCursorPos(int(x), int(y))
    time.sleep(0.05)
    down, up = (0x0002, 0x0004) if button == "left" else (0x0008, 0x0010)
    events = []
    for _ in range(2 if double else 1):
        events += [("mouse", {"dwFlags": down}), ("mouse", {"dwFlags": up})]
    _send_input(events)


def _type_text(text: str) -> None:
    events = []
    for unit, _surrogate in unicode_events(text):
        if unit == 0x0D:
            events += [("key", {"wVk": 0x0D}),
                       ("key", {"wVk": 0x0D, "dwFlags": 0x0002})]
        else:
            events += [("key", {"wScan": unit, "dwFlags": 0x0004}),
                       ("key", {"wScan": unit, "dwFlags": 0x0004 | 0x0002})]
    # SendInput in chunks; very long single calls can drop events.
    for i in range(0, len(events), 200):
        _send_input(events[i:i + 200])


def _press_keys(vks: list[int]) -> None:
    events = [("key", {"wVk": vk}) for vk in vks]
    events += [("key", {"wVk": vk, "dwFlags": 0x0002})
               for vk in reversed(vks)]
    _send_input(events)


# ---------------------------------------------------------------------------
# ui.* operations
# ---------------------------------------------------------------------------

def ui_windows(params: dict) -> dict:
    return {"windows": _top_windows()}


def ui_focus_window(params: dict) -> dict:
    title = params.get("title") or params.get("name")
    if not title:
        raise UiaError("title is required")
    import ctypes
    user32 = ctypes.windll.user32
    for window in _top_windows():
        if title.lower() in (window["name"] or "").lower():
            hwnd = window["hwnd"]
            if user32.IsIconic(hwnd):
                user32.ShowWindow(hwnd, 9)  # SW_RESTORE
            user32.SetForegroundWindow(hwnd)
            time.sleep(0.2)
            window["foreground"] = _foreground_hwnd() == hwnd
            return {"focused": window}
    raise UiaError(f"no top-level window with title containing {title!r}")


def ui_tree(params: dict) -> dict:
    depth = min(int(params.get("depth") or 4), MAX_TREE_DEPTH)
    limit = min(int(params.get("limit") or 300), MAX_TREE_NODES)
    include_offscreen = bool(params.get("include_offscreen"))
    automation, _ = _load_uia()
    walker = automation.ControlViewWalker
    count = [0]
    truncated = [False]

    def build(element, level):
        count[0] += 1
        props = _props(element)
        children = []
        if level < depth:
            child = walker.GetFirstChildElement(element)
            while child:
                if count[0] >= limit:
                    truncated[0] = True
                    break
                try:
                    child_props_offscreen = bool(child.CurrentIsOffscreen)
                except Exception:
                    child_props_offscreen = False
                if include_offscreen or not child_props_offscreen:
                    children.append(build(child, level + 1))
                child = walker.GetNextSiblingElement(child)
        return serialize_element(props, children)

    tree = build(_root_for(params), 0)
    return {"tree": tree, "nodes": count[0], "truncated": truncated[0]}


def ui_find(params: dict) -> dict:
    limit = min(int(params.get("limit") or 20), MAX_FIND_MATCHES)
    found = _find_elements(params, limit)
    return {"matches": [serialize_element(props) for _el, props in found],
            "count": len(found)}


def ui_click(params: dict) -> dict:
    element, props = _find_one(params)
    method = (params.get("method") or "auto").lower()
    entry = serialize_element(props)
    if method in ("auto", "invoke"):
        invoke = _pattern(element, PATTERN_INVOKE, "IUIAutomationInvokePattern")
        if invoke is not None:
            invoke.Invoke()
            return {"clicked": entry, "method": "invoke"}
        select = _pattern(element, PATTERN_SELECTION_ITEM,
                          "IUIAutomationSelectionItemPattern")
        if select is not None:
            select.Select()
            return {"clicked": entry, "method": "select"}
        toggle = _pattern(element, PATTERN_TOGGLE, "IUIAutomationTogglePattern")
        if toggle is not None:
            toggle.Toggle()
            return {"clicked": entry, "method": "toggle"}
        if method == "invoke":
            raise UiaError("element has no Invoke/Select/Toggle pattern; "
                           "use method=mouse")
    if props["offscreen"]:
        raise UiaError("element is offscreen; scroll it into view first")
    center = entry["center"]
    _mouse_click(center["x"], center["y"],
                 double=bool(params.get("double")),
                 button=(params.get("button") or "left").lower())
    return {"clicked": entry, "method": "mouse"}


def ui_type(params: dict) -> dict:
    text = params.get("text")
    if not isinstance(text, str) or text == "":
        raise UiaError("text is required")
    if len(text) > MAX_TEXT_CHARS:
        raise UiaError(f"text too long (max {MAX_TEXT_CHARS} chars)")
    entry = None
    if params.get("name") or params.get("automation_id") \
            or params.get("control_type"):
        element, props = _find_one(params)
        entry = serialize_element(props)
        if (params.get("via") or "").lower() == "value":
            value = _pattern(element, PATTERN_VALUE,
                             "IUIAutomationValuePattern")
            if value is None or value.CurrentIsReadOnly:
                raise UiaError("element has no writable Value pattern; "
                               "drop via=value to type with the keyboard")
            value.SetValue(text)
            return {"typed": len(text), "method": "value", "element": entry}
        try:
            element.SetFocus()
        except Exception as exc:
            raise UiaError(f"could not focus element: {exc}")
        time.sleep(0.1)
    _type_text(text)
    return {"typed": len(text), "method": "keyboard", "element": entry}


def ui_key(params: dict) -> dict:
    combo = params.get("keys") or params.get("key")
    vks = parse_key_combo(combo)
    _press_keys(vks)
    return {"pressed": combo}


def ui_text(params: dict) -> dict:
    element, props = _find_one(params)
    entry = serialize_element(props)
    value = _pattern(element, PATTERN_VALUE, "IUIAutomationValuePattern")
    if value is not None and value.CurrentValue:
        return {"text": value.CurrentValue, "source": "value",
                "element": entry}
    text_pattern = _pattern(element, PATTERN_TEXT,
                            "IUIAutomationTextPattern")
    if text_pattern is not None:
        try:
            text = text_pattern.DocumentRange.GetText(-1)
        except Exception:
            text = ""
        if text:
            return {"text": text[:MAX_TEXT_CHARS], "source": "text",
                    "element": entry}
    return {"text": props["name"], "source": "name", "element": entry}


OPERATIONS = {
    "ui.windows": ui_windows,
    "ui.focus_window": ui_focus_window,
    "ui.tree": ui_tree,
    "ui.find": ui_find,
    "ui.click": ui_click,
    "ui.type": ui_type,
    "ui.key": ui_key,
    "ui.text": ui_text,
}
