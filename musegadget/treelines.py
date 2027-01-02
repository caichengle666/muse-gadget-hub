"""``ui.tree format=lines``, ``interactive=true`` and the ``ui.act diff`` algorithm,
the same on every platform (the iOS app has a line-for-line Swift copy in
ios/App/Sources/TreeLines.swift; both are checked against the same golden files in
tests/fixtures/lines/).

A reading becomes one header line and one line per element::

    screen 1080x2400 · app com.android.settings · portrait · keyboard hidden · focus [14]
    [7] button "网络和互联网" @540,660
    [12] switch "飞行模式" @589,1002 checked
    [20] field "搜索" ="abc" @540,440 focused

``[ref]`` is the number ui.act / input.* take, the role is a short common word
(button, text, field, switch, checkbox, list, cell, image...), then the label
(text and description, once when they are the same), ``="value"`` when the
element has a value other than its label, ``@x,y`` its centre in the coordinates
ui.act / input.touch use, then its states (checked/unchecked/mixed, selected,
expanded/collapsed, focused, editable, disabled, scrollable, password, hint,
covered, offscreen). Text is UTF-8 as it is (no \\u escapes); a quote, backslash or
line break inside a label is written \\" \\\\ \\n. Layout wrappers with nothing to
read or do are left out, and so are the app/window root (it is the header) and
the iPhone keyboard's keys (the header says keyboard shown).

``interactive=true`` keeps only what can be acted on (tap, edit, toggle, pick,
scroll) plus, for an actionable element that has no label of its own (an Android
settings row), the text inside it that names it.

The diff (``ui.act diff=true``) matches the elements of two readings by role and
label (in order among equals) and writes ``+`` added, ``-`` removed and ``~``
changed (value, states, or moved more than 8 px) lines; ``new_refs`` maps old ref
-> new ref for every matched element whose number changed.
"""

from __future__ import annotations

import json

SEP = " · "
LABEL_MAX = 160
MOVE_PX = 8                 # moved further than this: a ~ line
FALLBACK_SHARE = 0.6        # more than this share of the lines changed: the whole tree instead
STATE_ORDER = ("checked", "unchecked", "mixed", "selected", "expanded", "collapsed", "focused",
               "editable", "disabled", "scrollable", "password", "hint", "covered", "offscreen")
PLATFORMS = ("windows", "linux", "macos", "android", "ios")

SPEC_FORMAT = {"type": "string", "description": (
    "lines = compact text: a header line (screen, app, orientation, keyboard, focus) then one "
    "line per element `[ref] role \"label\" =\"value\" @x,y states` (x,y = what ui.act/input take). "
    "Default json.")}
SPEC_INTERACTIVE = {"type": "boolean", "description": (
    "Only elements you can act on (tap, edit, toggle, scroll) plus the text naming an unlabelled "
    "one. Default false.")}
SPEC_DIFF = {"type": "boolean", "description": (
    "After the action wait for the screen to settle, then return changes (+ added, - removed, "
    "~ changed lines as ui.tree format=lines) and new_refs (old ref -> new ref); refs are "
    "renewed as by ui.tree. Whole tree_lines instead, with diff_fallback (no_baseline, "
    "settle_timeout, app_changed, large_change >60%, read_failed).")}
SPEC_SETTLE = {"type": "boolean", "description": (
    "Wait until the screen stops changing (two equal tree reads) before returning; "
    "settle_ms_used, settled. Default false.")}
SPEC_SETTLE_MS = {"type": "integer", "description": (
    "Longest settle wait (diff / settle), default 1500, max 5000.")}
TREE_SPECS = {"format": SPEC_FORMAT, "interactive": SPEC_INTERACTIVE}
ACT_SPECS = {"diff": SPEC_DIFF, "settle": SPEC_SETTLE, "settle_ms": SPEC_SETTLE_MS}
TREE_DOC = "format=lines: compact text; interactive=true: actionable only. "
ACT_DOC = " diff=true: what changed after it settles; settle=true: wait for it to settle."


# ---------------------------------------------------------------- roles per platform

_ANDROID_ROLES = {
    "Button": "button", "MaterialButton": "button", "AppCompatButton": "button",
    "ImageButton": "button", "AppCompatImageButton": "button", "FloatingActionButton": "button",
    "EditText": "field", "AppCompatEditText": "field", "AutoCompleteTextView": "field",
    "TextInputEditText": "field", "MultiAutoCompleteTextView": "field", "SearchView": "search",
    "TextView": "text", "AppCompatTextView": "text", "MaterialTextView": "text",
    "CheckedTextView": "checkbox", "ImageView": "image", "AppCompatImageView": "image",
    "Switch": "switch", "SwitchCompat": "switch", "SwitchMaterial": "switch",
    "MaterialSwitch": "switch", "ToggleButton": "switch",
    "CheckBox": "checkbox", "AppCompatCheckBox": "checkbox", "MaterialCheckBox": "checkbox",
    "RadioButton": "radio", "AppCompatRadioButton": "radio", "MaterialRadioButton": "radio",
    "RecyclerView": "list", "ListView": "list", "GridView": "list", "ScrollView": "list",
    "NestedScrollView": "list", "HorizontalScrollView": "list", "ViewPager": "list",
    "ViewPager2": "list", "AbsListView": "list",
    "SeekBar": "slider", "AppCompatSeekBar": "slider", "Slider": "slider", "RatingBar": "slider",
    "Spinner": "dropdown", "AppCompatSpinner": "dropdown", "ProgressBar": "progress",
    "WebView": "web", "TabWidget": "tabs", "TabLayout": "tabs",
}

IOS_ROLES = {
    "Button": "button", "Cell": "cell", "StaticText": "text", "TextField": "field",
    "SecureTextField": "field", "TextView": "field", "SearchField": "search", "Switch": "switch",
    "Toggle": "switch", "CheckBox": "checkbox", "RadioButton": "radio", "Image": "image",
    "Icon": "icon", "Link": "link", "Tab": "tab", "TabBar": "tabs", "NavigationBar": "navbar",
    "Toolbar": "toolbar", "CollectionView": "list", "Table": "list", "ScrollView": "list",
    "WebView": "web", "Slider": "slider", "Stepper": "stepper", "SegmentedControl": "segmented",
    "PickerWheel": "picker", "Picker": "picker", "Key": "key", "Keyboard": "keyboard",
    "Alert": "alert", "Sheet": "sheet", "Dialog": "dialog", "MenuItem": "menuitem", "Menu": "menu",
    "PageIndicator": "pageindicator", "ProgressIndicator": "progress",
    "ActivityIndicator": "progress", "Other": "group", "Group": "group",
    "Application": "application", "Window": "window",
}
IOS_ACT = frozenset(("Button", "Cell", "Link", "Icon", "Tab", "MenuItem", "Key", "SegmentedControl",
                     "Switch", "Toggle", "Stepper", "PickerWheel", "SearchField", "TextField",
                     "SecureTextField", "TextView", "CheckBox", "RadioButton", "Slider"))
IOS_CHECKABLE = frozenset(("Switch", "Toggle", "CheckBox"))
IOS_SKIP = frozenset(("Application", "Window", "Keyboard", "Key"))

_WIN_ROLES = {
    "Button": "button", "SplitButton": "button", "Edit": "field", "Document": "document",
    "Text": "text", "CheckBox": "checkbox", "RadioButton": "radio", "ComboBox": "dropdown",
    "Hyperlink": "link", "ListItem": "item", "List": "list", "MenuItem": "menuitem", "Menu": "menu",
    "MenuBar": "menubar", "TabItem": "tab", "Tab": "tabs", "TreeItem": "treeitem", "Tree": "tree",
    "Slider": "slider", "Spinner": "spinner", "Image": "image", "Window": "window",
    "Pane": "group", "Group": "group", "Custom": "group", "TitleBar": "titlebar",
    "ToolBar": "toolbar", "AppBar": "toolbar", "DataItem": "cell", "DataGrid": "table",
    "Table": "table", "Header": "header", "HeaderItem": "header", "ProgressBar": "progress",
    "StatusBar": "status", "ScrollBar": "scrollbar", "Calendar": "calendar",
    "SemanticZoom": "group", "Separator": "separator", "Thumb": "thumb", "ToolTip": "tooltip",
}
_WIN_ACT = frozenset(("Button", "SplitButton", "CheckBox", "RadioButton", "ComboBox", "Hyperlink",
                      "ListItem", "MenuItem", "TabItem", "TreeItem", "Slider", "Spinner", "DataItem",
                      "HeaderItem", "Edit"))
_PATTERN_ACTS = frozenset(("invoke", "toggle", "select", "expand", "collapse", "set_value"))

_LINUX_ROLES = {
    "push button": "button", "toggle button": "switch", "check box": "checkbox",
    "radio button": "radio", "entry": "field", "password text": "field", "label": "text",
    "static": "text", "paragraph": "text", "heading": "heading", "menu item": "menuitem",
    "check menu item": "menuitem", "radio menu item": "menuitem", "tearoff menu item": "menuitem",
    "menu": "menu", "menu bar": "menubar", "page tab": "tab", "page tab list": "tabs",
    "combo box": "dropdown", "link": "link", "list item": "item", "list": "list",
    "list box": "list", "table": "table", "tree table": "table", "tree": "tree",
    "table cell": "cell", "table row": "row", "scroll pane": "list", "viewport": "group",
    "slider": "slider", "spin button": "spinner", "frame": "window", "window": "window",
    "dialog": "dialog", "alert": "alert", "file chooser": "dialog", "filler": "group",
    "panel": "group", "section": "group", "form": "group", "grouping": "group",
    "image": "image", "icon": "image", "document web": "document", "document frame": "document",
    "tool bar": "toolbar", "status bar": "status", "progress bar": "progress",
    "scroll bar": "scrollbar", "separator": "separator", "application": "window",
}
_LINUX_ACT = frozenset(("push button", "toggle button", "check box", "radio button", "menu item",
                        "check menu item", "radio menu item", "page tab", "combo box", "link",
                        "list item", "slider", "spin button", "entry", "password text"))

_MAC_ROLES = {
    "AXButton": "button", "AXTextField": "field", "AXTextArea": "field", "AXSearchField": "search",
    "AXStaticText": "text", "AXCheckBox": "checkbox", "AXRadioButton": "radio",
    "AXPopUpButton": "dropdown", "AXComboBox": "dropdown", "AXMenuButton": "button",
    "AXMenuItem": "menuitem", "AXMenu": "menu", "AXMenuBar": "menubar", "AXMenuBarItem": "menu",
    "AXLink": "link", "AXRow": "row", "AXCell": "cell", "AXTable": "table", "AXOutline": "table",
    "AXList": "list", "AXScrollArea": "list", "AXSlider": "slider", "AXIncrementor": "spinner",
    "AXImage": "image", "AXWindow": "window", "AXSheet": "sheet", "AXDrawer": "group",
    "AXGroup": "group", "AXSplitGroup": "group", "AXLayoutArea": "group", "AXToolbar": "toolbar",
    "AXTabGroup": "tabs", "AXRadioGroup": "group", "AXDisclosureTriangle": "button",
    "AXWebArea": "web", "AXHeading": "heading", "AXProgressIndicator": "progress",
    "AXBusyIndicator": "progress", "AXScrollBar": "scrollbar", "AXSplitter": "separator",
    "AXColorWell": "button", "AXDateField": "field", "AXApplication": "window",
}
_MAC_ACT_ROLES = frozenset(("AXButton", "AXTextField", "AXTextArea", "AXSearchField", "AXCheckBox",
                            "AXRadioButton", "AXPopUpButton", "AXComboBox", "AXMenuButton",
                            "AXMenuItem", "AXMenuBarItem", "AXLink", "AXSlider", "AXIncrementor",
                            "AXDisclosureTriangle", "AXColorWell", "AXDateField", "AXRow", "AXCell"))
_MAC_ACTIONS = frozenset(("AXPress", "AXIncrement", "AXDecrement", "AXPick", "AXShowMenu",
                          "AXConfirm", "AXOpen"))
_MAC_EDIT = frozenset(("AXTextField", "AXTextArea", "AXSearchField", "AXDateField"))
_FIELD_ROLES = ("field", "search")


# ---------------------------------------------------------------- small helpers

def _s(value) -> str:
    if value is None or isinstance(value, bool):
        return ""
    return str(value).replace("\r\n", "\n").replace("\r", "\n").strip()


def _int(value, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        try:
            return int(float(value))
        except (TypeError, ValueError):
            return default


def join_label(*parts) -> str:
    """The distinct non-empty texts, in order, joined with " / " (text == desc once)."""
    seen: list[str] = []
    for part in parts:
        s = _s(part)
        if s and s not in seen:
            seen.append(s)
    return " / ".join(seen)


def quote(text: str) -> str:
    chars = list(text)
    if len(chars) > LABEL_MAX:
        text = "".join(chars[:LABEL_MAX - 1]) + "…"
    text = text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\t", " ")
    return '"' + text + '"'


def _states(found) -> list[str]:
    found = set(found)
    return [s for s in STATE_ORDER if s in found]


def _elem(ref, role, label, value, box, states, act=False, edit=False, skip=False, src=None,
          center=None) -> dict:
    left, top, right, bottom = (_int(v) for v in (list(box) + [0, 0, 0, 0])[:4])
    if center is not None and len(center) >= 2:
        x, y = _int(center[0]), _int(center[1])
    else:
        x, y = (left + right) // 2, (top + bottom) // 2
    label = _s(label)
    value = _s(value)
    if value == label:
        value = ""
    st = set(states)
    if edit and role not in _FIELD_ROLES:
        st.add("editable")
    return {"ref": ref, "role": role, "label": label, "value": value, "x": x, "y": y,
            "box": (left, top, right, bottom), "states": _states(st), "act": bool(act or edit),
            "edit": bool(edit), "skip": bool(skip), "src": src}


# ---------------------------------------------------------------- normalizers

def _android(payload: dict) -> tuple[dict, list]:
    out = []
    for i, n in enumerate(payload.get("nodes") or []):
        if not isinstance(n, dict):
            continue
        cls = str(n.get("class") or "")
        can = [c for c in str(n.get("can") or "").split(",") if c]
        role = _ANDROID_ROLES.get(cls, "group")
        act = any(c in ("click", "long", "check", "checked") for c in can)
        edit = "edit" in can
        if edit and role not in _FIELD_ROLES:
            role = "field"
        if act and role in ("group", "text", "image"):
            role = "button"
        st = []
        if "checked" in can:
            st.append("checked")
        elif "check" in can:
            st.append("unchecked")
        for word, state in (("selected", "selected"), ("focused", "focused"),
                            ("disabled", "disabled"), ("scroll", "scrollable"),
                            ("password", "password")):
            if word in can:
                st.append(state)
        label = join_label(n.get("text"), n.get("desc"))
        if not label and n.get("hint"):
            label = _s(n.get("hint"))
            st.append("hint")
        if n.get("covered"):
            st.append("covered")
        if n.get("offscreen"):
            st.append("offscreen")
        out.append(_elem(n.get("ref"), role, label, "", n.get("bounds") or (), st, act, edit, src=i))
    header = {"app": _s(payload.get("package"))}
    size = payload.get("screen_size")
    if isinstance(size, (list, tuple)) and len(size) >= 2 and _int(size[0]) > 0:
        header["screen"] = (_int(size[0]), _int(size[1]))
        header["orientation"] = "landscape" if _int(size[0]) > _int(size[1]) else "portrait"
    if isinstance(payload.get("keyboard"), bool):
        header["keyboard"] = payload["keyboard"]
    header["scope"] = header["app"]
    return header, out


def ios_element(i: int, n: dict) -> dict:
    """One iPhone/iPad ui.tree node (CommandsMore.describe + selected/focused)."""
    cls = str(n.get("class") or "")
    actions = [str(a) for a in (n.get("actions") or [])]
    role = IOS_ROLES.get(cls, cls.lower() or "group")
    value = _s(n.get("value"))
    st = []
    if cls in IOS_CHECKABLE and value in ("0", "1"):
        st.append("checked" if value == "1" else "unchecked")
        value = ""
    if n.get("selected") is True:
        st.append("selected")
    if n.get("focused") is True:
        st.append("focused")
    if n.get("enabled") is False:
        st.append("disabled")
    if "scroll" in actions:
        st.append("scrollable")
    if cls == "SecureTextField":
        st.append("password")
    if n.get("offscreen") is True:
        st.append("offscreen")
    return _elem(n.get("ref"), role, join_label(n.get("text"), n.get("desc")), value,
                 n.get("bounds") or (), st, act=cls in IOS_ACT, edit="edit" in actions,
                 skip=cls in IOS_SKIP, src=i, center=n.get("center"))


def _ios(payload: dict) -> tuple[dict, list]:
    nodes = [n for n in (payload.get("nodes") or []) if isinstance(n, dict)]
    out = [ios_element(i, n) for i, n in enumerate(nodes)]
    header = {"app": _s(payload.get("app"))}
    w, h = _int(payload.get("image_width")), _int(payload.get("image_height"))
    if w > 0 and h > 0:
        header["screen"] = (w, h)
    if _s(payload.get("orientation")):
        header["orientation"] = _s(payload.get("orientation"))
    header["keyboard"] = any(str(n.get("class")) == "Keyboard" for n in nodes)
    header["scope"] = header["app"]
    return header, out


def _walk(root, fn, out: list, src: list) -> None:
    """Pre-order over a nested tree (Windows tree / Linux element)."""
    stack = [root]
    while stack:
        node = stack.pop()
        if not isinstance(node, dict):
            continue
        src.append(node)
        e = fn(node, len(src) - 1)
        if e is not None:
            out.append(e)
        stack.extend(reversed([k for k in node.get("children") or [] if isinstance(k, dict)]))


def _windows_elem(n: dict, i: int, root: bool) -> dict:
    ct = str(n.get("control_type") or "")
    actions = [str(a) for a in (n.get("actions") or [])]
    role = _WIN_ROLES.get(ct, ct.lower() or "group")
    edit = ct == "Edit" or (ct in ("Document", "ComboBox") and "set_value" in actions)
    act = ct in _WIN_ACT or bool(_PATTERN_ACTS.intersection(actions))
    st = []
    toggle = n.get("toggle")
    if toggle in ("on", "off", "indeterminate"):
        st.append({"on": "checked", "off": "unchecked", "indeterminate": "mixed"}[toggle])
    if n.get("focused"):
        st.append("focused")
    if n.get("enabled") is False:
        st.append("disabled")
    if n.get("offscreen"):
        st.append("offscreen")
    value = n.get("value")
    if value in (None, "") and isinstance(n.get("range"), dict):
        value = n["range"].get("value")
    rect = n.get("rect") or {}
    box = (rect.get("left", 0), rect.get("top", 0), rect.get("right", 0), rect.get("bottom", 0))
    c = n.get("center") or {}
    return _elem(n.get("ref"), role, n.get("name"), value, box, st, act, edit,
                 skip=root and ct == "Window", src=i,
                 center=(c.get("x"), c.get("y")) if "x" in c else None)


def _windows(payload: dict) -> tuple[dict, list]:
    out: list = []
    src: list = []
    tree = payload.get("tree")
    root = tree if isinstance(tree, dict) else None
    if root is not None:
        _walk(root, lambda n, i: _windows_elem(n, i, n is root), out, src)
    for popup in payload.get("popups") or []:
        _walk(popup, lambda n, i: _windows_elem(n, i, False), out, src)
    header = {}
    if root is not None:
        if _s(root.get("name")):
            header["window"] = _s(root.get("name"))
        header["scope"] = f"{root.get('hwnd') or ''}|{_s(root.get('name'))}"
    return header, out


def _linux_elem(n: dict, i: int, root: bool) -> dict:
    role_name = str(n.get("role") or "")
    low = role_name.casefold()
    role = _LINUX_ROLES.get(low, low or "group")
    edit = bool(n.get("editable"))
    if low == "text":
        role = "field" if edit else "text"
    actions = [str(a) for a in (n.get("actions") or [])]
    act = low in _LINUX_ACT or bool(_PATTERN_ACTS.intersection(actions) - {"set_value"}) or edit
    st = []
    toggle = n.get("toggle")
    if toggle in ("on", "off", "indeterminate"):
        st.append({"on": "checked", "off": "unchecked", "indeterminate": "mixed"}[toggle])
    if "expanded" in n:
        st.append("expanded" if n.get("expanded") else "collapsed")
    if n.get("focused"):
        st.append("focused")
    if n.get("enabled") is False:
        st.append("disabled")
    if low == "password text":
        st.append("password")
    if n.get("offscreen"):
        st.append("offscreen")
    name, text = _s(n.get("name")), _s(n.get("text"))
    label, value = (name, text) if name else (text, "")
    if low == "password text":
        value = ""
    rect = n.get("rect") or {}
    left, top = _int(rect.get("left")), _int(rect.get("top"))
    right = rect.get("right", left + _int(rect.get("width")))
    bottom = rect.get("bottom", top + _int(rect.get("height")))
    c = n.get("center") or {}
    return _elem(n.get("ref"), role, label, value, (left, top, right, bottom), st, act, edit,
                 skip=root and role == "window", src=i,
                 center=(c.get("x"), c.get("y")) if "x" in c else None)


def _linux(payload: dict) -> tuple[dict, list]:
    out: list = []
    src: list = []
    root = payload.get("element") if isinstance(payload.get("element"), dict) else None
    if root is not None:
        _walk(root, lambda n, i: _linux_elem(n, i, n is root), out, src)
    header = {}
    if root is not None:
        if _s(root.get("name")):
            header["window"] = _s(root.get("name"))
        header["scope"] = _s(root.get("name"))
    return header, out


def _mac(payload: dict) -> tuple[dict, list]:
    out = []
    items = [e for e in (payload.get("elements") or []) if isinstance(e, dict)]
    for i, n in enumerate(items):
        ax = str(n.get("role") or "")
        sub = str(n.get("subrole") or "")
        role = _MAC_ROLES.get(ax, ax[2:].lower() if ax.startswith("AX") else (ax.lower() or "group"))
        if ax == "AXCheckBox" and sub == "AXSwitch":
            role = "switch"
        if ax == "AXTextField" and sub == "AXSearchField":
            role = "search"
        names = [str(a) for a in (n.get("ax_actions") or [])]
        edit = ax in _MAC_EDIT
        act = ax in _MAC_ACT_ROLES or bool(_MAC_ACTIONS.intersection(names))
        st = []
        value = n.get("value")
        label = join_label(n.get("name"), n.get("description"))
        if ax in ("AXCheckBox", "AXRadioButton") and (isinstance(value, bool) or str(value) in ("0", "1", "2")):
            v = str(int(value)) if isinstance(value, bool) else str(value)
            st.append({"1": "checked", "0": "unchecked", "2": "mixed"}[v])
            value = ""
        elif isinstance(value, bool):
            value = ""
        if not label and ax == "AXStaticText":
            label, value = _s(value), ""
        if sub == "AXSecureTextField":
            st.append("password")
            value = ""
        if n.get("focused"):
            st.append("focused")
        if n.get("enabled") is False:
            st.append("disabled")
        rect = n.get("rect") or {}
        left, top = _int(rect.get("left")), _int(rect.get("top"))
        box = (left, top, left + _int(rect.get("width")), top + _int(rect.get("height")))
        out.append(_elem(n.get("ref"), role, label, value, box, st, act, edit,
                         skip=_int(n.get("depth"), 1) == 0 and ax == "AXWindow", src=i))
    header = {}
    window = payload.get("window") if isinstance(payload.get("window"), dict) else {}
    if _s(window.get("exe")):
        header["app"] = _s(window.get("exe"))
    if _s(window.get("title")):
        header["window"] = _s(window.get("title"))
    header["scope"] = f"{window.get('hwnd') or ''}|{_s(window.get('title'))}"
    return header, out


_NORMALIZERS = {"android": _android, "ios": _ios, "windows": _windows, "linux": _linux, "macos": _mac}


def normalize(payload: dict, platform: str, screen: tuple | None = None) -> tuple[dict, list]:
    """(header facts, elements) of one ui.tree payload of ``platform``."""
    header, elems = _NORMALIZERS[platform](payload if isinstance(payload, dict) else {})
    if screen and "screen" not in header:
        header["screen"] = (int(screen[0]), int(screen[1]))
    front = _s(payload.get("front_state")) if isinstance(payload, dict) else ""
    if front and front != "app":
        header["front"] = front
    return header, elems


# ---------------------------------------------------------------- choosing and writing lines

def informative(e: dict) -> bool:
    return bool(e["label"] or e["value"] or e["act"] or e["states"])


def _inside(e: dict, box) -> bool:
    left, top, right, bottom = box
    return left <= e["x"] <= right and top <= e["y"] <= bottom


def select(elems: list, interactive: bool = False) -> list:
    """The elements a lines reading shows (and an interactive JSON reading keeps)."""
    shown = [e for e in elems if not e["skip"] and informative(e)]
    if not interactive:
        return shown
    keep: list = []
    taken: set = set()
    for i, e in enumerate(shown):
        if not (e["act"] or "scrollable" in e["states"]):
            continue
        if i not in taken:
            keep.append(i)
            taken.add(i)
        if e["label"] or "scrollable" in e["states"] and not e["act"]:
            continue
        # An actionable element with no label: the texts inside it name it.
        for j in range(i + 1, len(shown)):
            t = shown[j]
            if not _inside(t, e["box"]):
                break
            if j not in taken and not t["act"] and "scrollable" not in t["states"] and t["label"]:
                keep.append(j)
                taken.add(j)
    return [shown[i] for i in sorted(keep)]


def line(e: dict, ref: bool = True) -> str:
    parts = []
    if ref:
        parts.append(f"[{e['ref']}]" if e.get("ref") is not None else "[-]")
    parts.append(e["role"])
    if e["label"]:
        parts.append(quote(e["label"]))
    if e["value"]:
        parts.append("=" + quote(e["value"]))
    parts.append(f"@{e['x']},{e['y']}")
    parts.extend(e["states"])
    return " ".join(parts)


def header_line(header: dict, shown: list) -> str:
    tokens = []
    if header.get("screen"):
        w, h = header["screen"]
        tokens.append(f"screen {w}x{h}")
    if header.get("app"):
        tokens.append(f"app {header['app']}")
    if header.get("window"):
        tokens.append(f"window {quote(header['window'])}")
    if header.get("orientation"):
        tokens.append(header["orientation"])
    if isinstance(header.get("keyboard"), bool):
        tokens.append("keyboard shown" if header["keyboard"] else "keyboard hidden")
    if header.get("front"):
        tokens.append(f"front {header['front']}")
    focused = next((e for e in shown if "focused" in e["states"]), None)
    if focused is not None and focused.get("ref") is not None:
        tokens.append(f"focus [{focused['ref']}]")
    return SEP.join(tokens) if tokens else "ui"


def ocr_lines(payload: dict) -> list[str]:
    out = []
    for item in (payload.get("ocr_items") or []) if isinstance(payload, dict) else []:
        if not isinstance(item, dict):
            continue
        c = item.get("center")
        if isinstance(c, dict):
            x, y = c.get("x"), c.get("y")
        elif isinstance(c, (list, tuple)) and len(c) >= 2:
            x, y = c[0], c[1]
        else:
            continue
        text = _s(item.get("text"))
        if text:
            out.append(f"ocr {quote(text)} @{_int(x)},{_int(y)}")
    return out


def render(header: dict, elems: list, interactive: bool = False, payload: dict | None = None) -> tuple[str, list]:
    """(the lines text, the elements shown)."""
    shown = select(elems, interactive)
    rows = [header_line(header, shown)] + [line(e) for e in shown]
    if payload is not None:
        rows += ocr_lines(payload)
    return "\n".join(rows), shown


def signature(shown: list) -> list[str]:
    """What two readings compare for settling (refs left out: they renumber)."""
    return [line(e, ref=False) for e in shown]


# ---------------------------------------------------------------- JSON with interactive=true

def filter_json(payload: dict, platform: str, screen=None) -> dict:
    """ui.tree interactive=true in the JSON format: the same elements as the lines,
    in the platform's own shape (a nested tree keeps its root and lifts kept
    elements out of dropped containers)."""
    header, elems = normalize(payload, platform, screen)
    kept = {e["src"] for e in select(elems, True)}
    out = dict(payload)
    if platform in ("android", "ios"):
        nodes = [n for i, n in enumerate(n for n in payload.get("nodes") or [] if isinstance(n, dict))
                 if i in kept]
        out["nodes"] = nodes
        out["count"] = len(nodes)
    elif platform == "macos":
        items = [e for e in payload.get("elements") or [] if isinstance(e, dict)]
        out["elements"] = [e for i, e in enumerate(items) if i in kept]
        out["count"] = len(out["elements"])
    else:
        key = "tree" if platform == "windows" else "element"
        counter = [0]

        def prune(node):
            index = counter[0]
            counter[0] += 1
            kids = []
            for k in node.get("children") or []:
                if isinstance(k, dict):
                    kids.extend(prune(k))
            if index in kept:
                copy = {k: v for k, v in node.items() if k != "children"}
                if kids:
                    copy["children"] = kids
                return [copy]
            return kids

        roots = []
        if isinstance(payload.get(key), dict):
            root = payload[key]
            counter[0] = 1
            kids = []
            for k in root.get("children") or []:
                if isinstance(k, dict):
                    kids.extend(prune(k))
            copy = {k: v for k, v in root.items() if k != "children"}
            copy["children"] = kids
            out[key] = copy
            roots.append(copy)
        if platform == "windows" and payload.get("popups"):
            popups = []
            for p in payload["popups"]:
                if isinstance(p, dict):
                    popups.extend(prune(p))
            out["popups"] = popups
    out["interactive"] = True
    return out


# ---------------------------------------------------------------- the diff

def _key(e: dict) -> tuple:
    return (e["role"], e["label"])


def _changed(a: dict, b: dict) -> bool:
    return (a["value"] != b["value"] or a["states"] != b["states"]
            or abs(a["x"] - b["x"]) > MOVE_PX or abs(a["y"] - b["y"]) > MOVE_PX)


def diff(old: list, new: list, old_scope: str = "", new_scope: str = "") -> dict:
    """{changes: [+/-/~ lines], new_refs: {old ref: new ref}, fallback: reason or None,
    share: changed share}. ``old``/``new`` are shown elements (select())."""
    if old_scope != new_scope:
        return {"changes": [], "new_refs": {}, "fallback": "app_changed", "share": 1.0}
    pending: dict = {}
    for i, e in enumerate(old):
        pending.setdefault(_key(e), []).append(i)
    matched_old: dict = {}            # new index -> old index
    for j, e in enumerate(new):
        queue = pending.get(_key(e))
        if queue:
            matched_old[j] = queue.pop(0)
    used = set(matched_old.values())
    changes = []
    removed = [i for i in range(len(old)) if i not in used]
    for i in removed:
        changes.append("- " + line(old[i]))
    new_refs: dict = {}
    count = len(removed)
    for j, e in enumerate(new):
        if j not in matched_old:
            changes.append("+ " + line(e))
            count += 1
            continue
        o = old[matched_old[j]]
        if _changed(o, e):
            changes.append("~ " + line(e))
            count += 1
        if o.get("ref") is not None and e.get("ref") is not None and o["ref"] != e["ref"]:
            new_refs[str(o["ref"])] = e["ref"]
    share = count / max(len(old), len(new), 1)
    return {"changes": changes, "new_refs": new_refs,
            "fallback": "large_change" if share > FALLBACK_SHARE else None, "share": round(share, 3)}


def golden(payload: dict, platform: str, interactive: bool = False) -> str:
    """The lines text of a fixture (tests and the Swift copy use the same files)."""
    header, elems = normalize(payload, platform)
    return render(header, elems, interactive, payload)[0]


def dumps(obj) -> str:
    return json.dumps(obj, ensure_ascii=False)


def add_specs(specs: dict) -> dict:
    """ui.tree format/interactive and ui.act diff/settle/settle_ms, the same words on
    every platform (the iOS app writes the same in CommandsMore)."""
    tree = specs.get("ui.tree")
    if isinstance(tree, dict) and "format" not in tree.get("optional", {}):
        specs["ui.tree"] = {**tree, "description": tree["description"].rstrip() + " " + TREE_DOC.strip(),
                            "optional": {**tree.get("optional", {}), **TREE_SPECS}}
    act = specs.get("ui.act")
    if isinstance(act, dict) and "diff" not in act.get("optional", {}):
        specs["ui.act"] = {**act, "description": act["description"].rstrip() + ACT_DOC,
                           "optional": {**act.get("optional", {}), **ACT_SPECS}}
    return specs
