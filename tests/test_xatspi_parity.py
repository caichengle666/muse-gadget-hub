"""Linux AT-SPI ui.* parity with Windows UI Automation: the same actions,
params and result keys (fakes; no desktop needed)."""
from types import SimpleNamespace

import pytest

from musegadget import marks
from musegadget.platforms.linux import xatspi, xwindows
from musegadget.platforms.linux.xsession import XError


class States:
    def __init__(self, values):
        self.values = set(values)

    def contains(self, state):
        return state in self.values


class Atspi:
    DESKTOP_COORDS = 0
    SCROLL_ANYWHERE = 6
    for _name in ("ENABLED", "SHOWING", "VISIBLE", "FOCUSED", "EDITABLE", "CHECKED", "PRESSED",
                  "CHECKABLE", "INDETERMINATE", "EXPANDABLE", "EXPANDED", "SELECTABLE",
                  "SELECTED", "ACTIVE"):
        locals()["STATE_" + _name] = _name.lower()
    del _name


class Node:
    def __init__(self, role, name="", children=(), rect=(0, 0, 100, 30),
                 states=("enabled", "showing"), attrs=None, accessible_id="", actions=(),
                 on_action=None, value=None, editable_text=None, selection=False, scrolls=True):
        self.role, self.name, self.children = role, name, list(children)
        self.rect, self.states = rect, set(states)
        self.attrs, self.accessibleId = dict(attrs or {}), accessible_id
        self.actions, self.on_action = list(actions), on_action or {}
        self.value, self.text, self.selection, self.scrolls = value, editable_text, selection, scrolls
        self.done = []

    @property
    def childCount(self):
        return len(self.children)

    def getChildAtIndex(self, i):
        return self.children[i]

    def getRoleName(self):
        return self.role

    def getState(self):
        return States(self.states)

    def getAttributes(self):
        return [f"{k}:{v}" for k, v in self.attrs.items()]

    def queryText(self):
        if self.text is None:
            raise NotImplementedError
        return SimpleNamespace(characterCount=len(self.text), getText=lambda a, b: self.text[a:b])

    def queryComponent(self):
        return self

    def getExtents(self, _coords):
        x, y, w, h = self.rect
        return SimpleNamespace(x=x, y=y, width=w, height=h)

    def scrollTo(self, kind):
        self.done.append(("scrollTo", kind))
        return self.scrolls

    def grabFocus(self):
        self.done.append("focus")
        return True

    def queryAction(self):
        if not self.actions:
            raise NotImplementedError
        return SimpleNamespace(nActions=len(self.actions), getName=lambda i: self.actions[i],
                               doAction=self._do)

    def _do(self, i):
        name = self.actions[i]
        self.done.append(name)
        self.on_action.get(name, lambda node: None)(self)
        return True

    def queryValue(self):
        if self.value is None:
            raise NotImplementedError
        return self.value

    def queryEditableText(self):
        if self.text is None or "editable" not in self.states:
            raise NotImplementedError
        node = self

        class Editable:
            def setTextContents(self, text):
                node.text = text
                return True
        return Editable()

    def querySelection(self):
        if not self.selection:
            raise NotImplementedError
        node = self

        class Selection:
            def selectChild(self, index):
                node.done.append(("selectChild", index))
                node.children[index].states.add("selected")
                return True
        return Selection()


def desktop_with(*controls, frame_attrs=None):
    frame = Node("frame", "Main window", children=list(controls), rect=(0, 0, 500, 300),
                 states=("enabled", "showing", "active"), attrs=frame_attrs)
    return Node("desktop", "desktop", children=[Node("application", "app", children=[frame])])


@pytest.fixture
def api(monkeypatch):
    def install(desktop):
        monkeypatch.setattr(xatspi, "_api", lambda: (Atspi, desktop))
        return desktop
    return install


@pytest.fixture
def x_input(monkeypatch):
    from musegadget.platforms.linux import xinput
    sent = []
    monkeypatch.setattr(xatspi, "_x_input", lambda fn: fn("display"))
    monkeypatch.setattr(xinput, "_move", lambda d, x, y: sent.append(("move", x, y)))
    monkeypatch.setattr(xinput, "_click", lambda d, button, count: sent.append(("click", button, count)))
    monkeypatch.setattr(xinput, "HOVER_S", 0)
    monkeypatch.setattr(xatspi.time, "sleep", lambda s: None)
    return sent


# --- ui.find / ui.tree params ------------------------------------------------------

def toolbar_tree():
    back = Node("push button", "Back", attrs={"class": "BackForwardButton", "id": "view_1001"},
                actions=["press"], rect=(10, 10, 30, 20))
    reload_ = Node("push button", "Reload", accessible_id="reload-btn", attrs={"class": "ReloadButton"},
                   actions=["press"], rect=(50, 10, 30, 20))
    toolbar = Node("tool bar", "", children=[back, reload_], attrs={"class": "ToolbarView"},
                   rect=(0, 0, 500, 40))
    other = Node("push button", "Close", attrs={"class": "Caption"}, rect=(400, 50, 30, 20))
    hidden = Node("push button", "Hidden", states=("enabled",), rect=(0, 0, 10, 10))
    check = Node("check box", "Agree", actions=["check"], rect=(10, 60, 15, 15))
    return desktop_with(toolbar, other, hidden, check)


def test_find_by_class_name_and_automation_id(api):
    api(toolbar_tree())
    found = xatspi.find({"window": "Main", "class_name": "backforward"})["elements"]
    assert [e["name"] for e in found] == ["Back"]
    assert found[0]["automation_id"] == "view_1001" and found[0]["class_name"] == "BackForwardButton"
    assert "invoke" in found[0]["actions"]
    by_id = xatspi.find({"window": "Main", "automation_id": "reload-btn"})["elements"]
    assert [e["name"] for e in by_id] == ["Reload"]       # the accessible id wins over attributes
    assert xatspi.find({"window": "Main", "automation_id": "reload"})["elements"] == []   # exact


def test_class_falls_back_to_role_and_ancestor_filters(api):
    api(toolbar_tree())
    inside = xatspi.find({"window": "Main", "inside_class": "toolbarview", "control_type": "Button"})
    assert [e["name"] for e in inside["elements"]] == ["Back", "Reload"]
    outside = xatspi.find({"window": "Main", "not_inside_class": "ToolbarView", "role": "button"})
    assert [e["name"] for e in outside["elements"]] == ["Close"]
    check = xatspi.find({"window": "Main", "class_name": "check box"})["elements"]
    assert check[0]["class_name"] == "check box"        # no class attribute: the role


def test_control_type_takes_windows_names(api):
    api(toolbar_tree())
    assert xatspi.role_matches("Button", "push button") and xatspi.role_matches("CheckBox", "check box")
    assert xatspi.role_matches("Edit", "entry") and xatspi.role_matches("text", "text")
    assert not xatspi.role_matches("text", "label")
    found = xatspi.find({"window": "Main", "control_type": "CheckBox"})["elements"]
    assert [e["name"] for e in found] == ["Agree"]


def test_find_action_filter_and_toggle_state(api):
    api(toolbar_tree())
    found = xatspi.find({"window": "Main", "action": "toggle"})["elements"]
    assert [e["name"] for e in found] == ["Agree"] and found[0]["toggle"] == "off"


def test_raw_reads_offscreen_too(api):
    api(toolbar_tree())
    plain = xatspi.find({"window": "Main", "name": "Hidden"})
    assert plain["elements"] == []
    raw = xatspi.find({"window": "Main", "name": "Hidden", "raw": True})
    assert [e["name"] for e in raw["elements"]] == ["Hidden"] and "raw on Linux" in raw["note"]


def test_tree_starts_at_a_matching_element(api):
    api(toolbar_tree())
    tree = xatspi.tree({"window": "Main", "class_name": "ToolbarView", "depth": 1})
    assert tree["element"]["class_name"] == "ToolbarView"
    assert [c["name"] for c in tree["element"]["children"]] == ["Back", "Reload"]
    second = xatspi.tree({"window": "Main", "control_type": "Button", "index": 1, "depth": 0})
    assert second["element"]["name"] == "Reload" and "reason" not in second
    with pytest.raises(XError, match="no matching element"):
        xatspi.tree({"window": "Main", "automation_id": "nope"})


def test_window_by_x_window_id(api, monkeypatch):
    api(toolbar_tree())
    monkeypatch.setattr(xwindows, "windows", lambda _p: {"windows": [
        {"id": 77, "title": "Main window", "foreground": False}]})
    assert xatspi.find({"window": "77", "name": "Back"})["elements"][0]["name"] == "Back"


def test_wait_takes_class_name_and_refuses_bare_narrowing(api):
    api(toolbar_tree())
    out = xatspi.wait({"window": "Main", "class_name": "ReloadButton", "inside_class": "Toolbar"},
                      sleep=lambda s: None)
    assert out["ok"] and out["element"]["name"] == "Reload"
    gone = xatspi.wait({"window": "Main", "automation_id": "x", "gone": True}, sleep=lambda s: None)
    assert gone["matched"] == {"kind": "element", "automation_id": "x", "window": "Main"}
    with pytest.raises(XError, match="narrow an element"):
        xatspi.wait({"inside_class": "Toolbar"})
    for key in ("automation_id", "class_name", "inside_class", "not_inside_class"):
        assert key in xatspi.SPECS["ui.wait"]["optional"] and key in xatspi.SPECS["ui.find"]["optional"]


# --- ui.act actions ------------------------------------------------------------------

def test_invoke_runs_the_default_action(api, x_input):
    button = Node("push button", "OK", actions=["showcontextmenu", "doDefault"])
    api(desktop_with(button))
    out = xatspi.act({"action": "invoke", "name": "OK"})
    assert out["method"] == "action dodefault" and button.done == ["doDefault"]
    assert out["ref"] == out["element"]["ref"] and x_input == []
    with pytest.raises(XError, match="does not support invoke"):
        api(desktop_with(Node("label", "L")))
        xatspi.act({"action": "invoke", "name": "L"})


def test_click_double_and_right_use_the_mouse(api, x_input):
    button = Node("push button", "OK", actions=["press"], rect=(10, 20, 40, 20))
    api(desktop_with(button))
    out = xatspi.act({"action": "click", "name": "OK", "double": True})
    assert out["method"] == "mouse at 30,30" and x_input == [("move", 30, 30), ("click", 1, 2)]
    x_input.clear()
    xatspi.act({"action": "click", "name": "OK", "button": "right"})
    assert x_input == [("move", 30, 30), ("click", 3, 1)] and button.done == []
    with pytest.raises(XError, match="left, right or middle"):
        xatspi.act({"action": "click", "name": "OK", "button": "side"})


def test_toggle_to_a_state(api, x_input):
    def flip(node):
        node.states ^= {"checked"}
    box = Node("check box", "Agree", actions=["check"], on_action={"check": flip})
    api(desktop_with(box))
    out = xatspi.act({"action": "toggle", "name": "Agree", "state": "on"})
    assert out["state"] == "on" and out["method"] == "action check" and box.done == ["check"]
    again = xatspi.act({"action": "toggle", "name": "Agree", "state": "on"})
    assert again["state"] == "on" and box.done == ["check"]          # already on: untouched
    flipped = xatspi.act({"action": "toggle", "name": "Agree"})
    assert flipped["state"] == "off" and flipped["element"]["toggle"] == "off"
    with pytest.raises(XError, match="on or off"):
        xatspi.act({"action": "toggle", "name": "Agree", "state": "maybe"})
    api(desktop_with(Node("push button", "Plain", actions=["press"])))
    with pytest.raises(XError, match="does not support toggle"):
        xatspi.act({"action": "toggle", "name": "Plain"})


def test_select_through_the_parents_selection(api, x_input):
    tab_a = Node("page tab", "A", states=("enabled", "showing", "selectable", "selected"))
    tab_b = Node("page tab", "B", states=("enabled", "showing", "selectable"))
    tabs = Node("page tab list", "", children=[tab_a, tab_b], selection=True)
    api(desktop_with(tabs))
    out = xatspi.act({"action": "select", "name": "B", "exact": True})
    assert out["method"] == "Selection" and tabs.done == [("selectChild", 1)]
    assert out["selected"] is True


def test_select_falls_back_to_the_items_action(api, x_input):
    radio = Node("radio button", "Blue", actions=["check"])
    api(desktop_with(radio))
    assert xatspi.act({"action": "select", "name": "Blue"})["method"] == "action check"
    api(desktop_with(Node("push button", "Go")))
    with pytest.raises(XError, match="does not support select"):
        xatspi.act({"action": "select", "name": "Go"})


def test_expand_and_collapse(api, x_input):
    def flip(node):
        node.states ^= {"expanded"}
    combo = Node("combo box", "Size", actions=["open"], on_action={"open": flip},
                 states=("enabled", "showing", "expandable"))
    api(desktop_with(combo))
    out = xatspi.act({"action": "expand", "name": "Size"})
    assert out["method"] == "action open" and out["expanded"] is True
    assert xatspi.act({"action": "expand", "name": "Size"})["method"] == "already expanded"
    out = xatspi.act({"action": "collapse", "name": "Size"})
    assert out["expanded"] is False and combo.done == ["open", "open"]
    cell = Node("table cell", "Devices", actions=["expand or contract", "activate"])
    api(desktop_with(cell))
    out = xatspi.act({"action": "collapse", "name": "Devices"})
    assert out["method"] == "action expand or contract" and "flips it" in out["note"]


def test_scroll_into_view(api, x_input):
    far = Node("push button", "Far", rect=(0, 2000, 50, 20))
    api(desktop_with(far))
    out = xatspi.act({"action": "scroll_into_view", "name": "Far"})
    assert out["method"] == "scrollTo" and far.done == [("scrollTo", 6)]
    far.scrolls = False
    assert xatspi.act({"action": "scroll_into_view", "name": "Far"})["method"] == "grabFocus"


def test_set_value_through_value_and_editable_text(api, x_input):
    value = SimpleNamespace(currentValue=10.0, minimumValue=0.0, maximumValue=100.0)
    slider = Node("slider", "Volume", value=value)
    field = Node("entry", "Name", editable_text="old", states=("enabled", "showing", "editable"))
    api(desktop_with(slider, field))
    out = xatspi.act({"action": "set_value", "name": "Volume", "value": "42"})
    assert out["method"] == "Value" and out["value"] == 42.0 and out["verified"] is True
    assert out["range"] == {"min": 0.0, "max": 100.0}
    out = xatspi.act({"action": "set_value", "name": "Name", "value": "新的"})
    assert out["method"] == "EditableText" and out["verified"] is True and field.text == "新的"
    with pytest.raises(XError, match="value is required"):
        xatspi.act({"action": "set_value", "name": "Name"})
    # set_text keeps working, and takes value too
    assert xatspi.act({"action": "set_text", "name": "Name", "value": "x"})["method"] == "EditableText"


def test_set_value_steps_a_slider_that_ignores_writes(api, x_input):
    class Stubborn:
        def __init__(self):
            self._v = 10.0
            self.minimumValue, self.maximumValue = 0.0, 100.0

        @property
        def currentValue(self):
            return self._v

        @currentValue.setter
        def currentValue(self, v):
            pass

    value = Stubborn()

    def step(delta):
        def go(node):
            value._v += delta
        return go
    slider = Node("slider", "Volume", value=value, actions=["decrement", "increment"],
                  on_action={"increment": step(1), "decrement": step(-1)})
    api(desktop_with(slider))
    out = xatspi.act({"action": "set_value", "name": "Volume", "value": "13"})
    assert out["value"] == 13.0 and out["verified"] and "increment" in out["method"]


def test_hover_reports_what_appeared(api, x_input, monkeypatch):
    button = Node("push button", "Tip", rect=(10, 20, 40, 20))
    desktop = api(desktop_with(button))
    app = desktop.children[0]
    tooltip = Node("tool tip", "Saves the file", rect=(20, 50, 100, 20))

    def move(d, x, y):
        x_input.append(("move", x, y))
        if tooltip not in app.children:
            app.children.append(tooltip)
    from musegadget.platforms.linux import xinput
    monkeypatch.setattr(xinput, "_move", move)
    out = xatspi.act({"action": "hover", "name": "Tip", "hover_ms": 300})
    assert out["method"] == "mouse" and out["point"] == {"x": 30, "y": 30} and out["hover_ms"] == 300
    assert x_input == [("move", 28, 28), ("move", 30, 30)]
    assert out["appeared_count"] == 1 and out["appeared"][0]["name"] == "Saves the file"
    assert out["appeared"][0]["ref"] and out["appeared_snapshot"]
    with pytest.raises(XError, match="hover_ms must be"):
        xatspi.act({"action": "hover", "name": "Tip", "hover_ms": 9000})


def test_act_by_criteria_is_not_filtered_by_its_own_action(api, x_input):
    api(desktop_with(Node("push button", "OK", rect=(10, 20, 40, 20))))
    assert xatspi.act({"action": "hover", "name": "OK", "hover_ms": 1})["method"] == "mouse"


def test_specs_carry_windows_names():
    act = xatspi.SPECS["ui.act"]["optional"]
    for key in ("value", "state", "button", "double", "hover_ms", "automation_id", "class_name"):
        assert key in act
    for action in ("invoke", "toggle", "select", "expand", "collapse", "scroll_into_view",
                   "hover", "set_value"):
        assert action in xatspi.ACTIONS
    from musegadget.platforms.windows import uia
    assert xatspi.SPECS["ui.find"]["optional"]["inside_class"] == uia._ELEMENT["inside_class"]
    for key in ("name", "automation_id", "control_type", "class_name", "index", "raw"):
        assert key in xatspi.SPECS["ui.tree"]["optional"]


# --- ui.window exe / hwnd ------------------------------------------------------------

def test_pick_by_exe_and_hwnd():
    items = [{"id": 1, "title": "Docs - Chromium", "exe": "chromium", "foreground": False, "state": "normal"},
             {"id": 2, "title": "Mail - Chromium", "exe": "chromium", "foreground": True, "state": "normal"},
             {"id": 3, "title": "tmp - Thunar", "exe": "thunar", "foreground": False, "state": "normal"}]
    assert xwindows.pick(items, {"exe": "chromium"})["id"] == 2           # front-most first
    assert xwindows.pick(items, {"exe": "Chromium.exe", "title": "docs"})["id"] == 1
    assert xwindows.pick(items, {"hwnd": 3})["id"] == 3
    with pytest.raises(XError, match="no window of program 'firefox'"):
        xwindows.pick(items, {"exe": "firefox"})
    with pytest.raises(XError, match="titled like 'calendar'"):
        xwindows.pick(items, {"exe": "thunar", "title": "calendar"})
    for key in ("exe", "hwnd"):
        assert key in xwindows.SPECS["ui.window"]["optional"]


# --- screen.capture marks ------------------------------------------------------------

def test_marks_from_atspi(api, monkeypatch):
    from PIL import Image
    monkeypatch.setattr(xwindows, "windows", lambda _p: {"windows": []})
    ok = Node("push button", "OK", rect=(10, 10, 40, 20))
    cell = Node("table cell", "", rect=(10, 40, 40, 20))              # unlabelled item: no mark
    label = Node("label", "Just text", rect=(10, 70, 40, 20))
    field = Node("text", "", rect=(60, 10, 100, 20), states=("enabled", "showing", "editable"))
    hidden_box = Node("panel", "", states=("enabled",),
                      children=[Node("push button", "Inside hidden", rect=(10, 100, 40, 20))])
    off = Node("push button", "Disabled", rect=(60, 40, 40, 20), states=("showing",))
    api(desktop_with(ok, cell, label, field, hidden_box, off))
    legend, note = marks.mark(Image.new("RGB", (300, 200)), {"left": 0, "top": 0, "width": 300, "height": 200},
                              {}, source=xatspi.mark_source)
    assert [(m["name"], m["control_type"]) for m in legend] == [("OK", "push button"), ("", "text")]
    assert note == ""
    acted = xatspi.act({"action": "get_text", "ref": legend[0]["ref"]})
    assert acted["text"] == "OK"


def test_marks_without_a_window_say_why(api):
    from PIL import Image
    api(Node("desktop", "desktop"))
    legend, note = marks.mark(Image.new("RGB", (10, 10)), {"left": 0, "top": 0, "width": 10, "height": 10},
                              {}, source=xatspi.mark_source)
    assert legend == [] and note.startswith("no marks: no AT-SPI window")


def test_linux_capture_spec_has_marks():
    from musegadget.platforms.linux import xscreen
    assert "marks" in xscreen.SPECS["screen.capture"]["optional"]


def test_linux_capture_draws_marks(monkeypatch):
    from PIL import Image
    from musegadget.platforms.linux import xscreen
    rect = {"left": 0, "top": 0, "width": 200, "height": 100}
    monkeypatch.setattr(xscreen.xsession, "run",
                        lambda fn: (Image.new("RGB", (200, 100)), rect, 0, "mss", 1.0))
    seen = []

    def mark(image, box, params, source=None):
        seen.append((box, params.get("window"), source))
        return [{"ref": 5, "name": "OK", "control_type": "push button"}], "a note"
    monkeypatch.setattr(marks, "mark", mark)
    shot = xscreen.capture({"marks": True, "window": "Main", "inline": True, "grid": False})
    assert shot["marks"] == [{"ref": 5, "name": "OK", "control_type": "push button"}]
    assert shot["note"] == "a note" and seen == [(rect, "Main", xatspi.mark_source)]
    plain = xscreen.capture({"inline": True, "grid": False})
    assert "marks" not in plain and len(seen) == 1
