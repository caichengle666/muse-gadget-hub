import pytest

from musegadget.platforms.windows import uia, uia_actions
from musegadget.platforms.windows.uia import UiaError

PROPS = {"name": "自动保存", "control_type": 50002, "automation_id": "autosave",
         "class_name": "", "rect": {"left": 0, "top": 0, "right": 10, "bottom": 10},
         "enabled": True, "offscreen": False, "hwnd": 0, "process_id": 1}


class Toggle:
    def __init__(self, state=0):
        self.CurrentToggleState = state
        self.flips = 0

    def Toggle(self):
        self.flips += 1
        self.CurrentToggleState = (self.CurrentToggleState + 1) % 3   # off->on->indeterminate


class Value:
    CurrentIsReadOnly = False
    CurrentValue = ""

    def SetValue(self, value):
        self.CurrentValue = value


class Element:
    focused = False

    def SetFocus(self):
        self.focused = True


@pytest.fixture
def control(monkeypatch):
    element, patterns = Element(), {}
    monkeypatch.setattr(uia, "_find_one", lambda params: (element, PROPS))
    monkeypatch.setattr(uia, "_pattern", lambda el, pid, name: patterns.get(pid))
    return element, patterns


def test_set_value(control):
    _el, patterns = control
    patterns[uia.PATTERN_VALUE] = Value()
    result = uia_actions.ui_act({"action": "set_value", "value": "你好", "name": "x"})
    assert result["value"] == "你好" and result["element"]["name"] == "自动保存"
    with pytest.raises(UiaError, match="value is required"):
        uia_actions.ui_act({"action": "set_value", "name": "x"})
    patterns[uia.PATTERN_VALUE].CurrentIsReadOnly = True
    with pytest.raises(UiaError, match="read-only"):
        uia_actions.ui_act({"action": "set_value", "value": "a", "name": "x"})


def test_toggle_to_state_and_flip(control):
    _el, patterns = control
    toggle = patterns[uia.PATTERN_TOGGLE] = Toggle(state=1)
    assert uia_actions.ui_act({"action": "toggle", "state": "on", "name": "x"})["state"] == "on"
    assert toggle.flips == 0                              # already on: untouched
    toggle.CurrentToggleState = 2                         # indeterminate -> off in one flip
    assert uia_actions.ui_act({"action": "toggle", "state": "off", "name": "x"})["state"] == "off"
    assert uia_actions.ui_act({"action": "toggle", "name": "x"})["state"] == "on"


def test_missing_pattern_and_bad_action(control):
    with pytest.raises(UiaError, match="does not support expand"):
        uia_actions.ui_act({"action": "expand", "name": "x"})
    with pytest.raises(UiaError, match="action must be"):
        uia_actions.ui_act({"action": "fly", "name": "x"})
    element, _ = control
    uia_actions.ui_act({"action": "focus", "name": "x"})
    assert element.focused


@pytest.mark.parametrize("state, want", [(None, None), (True, 1), ("off", 0), ("Checked", 1), ("0", 0)])
def test_toggle_target(state, want):
    assert uia_actions.toggle_target(state) == want


def test_toggle_target_rejects():
    with pytest.raises(UiaError):
        uia_actions.toggle_target("maybe")


def test_poll_until():
    answers = iter([None, [], ["hit"]])
    ticks = iter(range(100))
    assert uia_actions.poll_until(lambda: next(answers), 5, sleep=lambda s: None,
                                  clock=lambda: next(ticks)) == ["hit"]
    ticks = iter(range(100))
    assert uia_actions.poll_until(lambda: None, 2, sleep=lambda s: None,
                                  clock=lambda: next(ticks)) is None


@pytest.fixture
def fast(monkeypatch):
    monkeypatch.setattr(uia_actions.time, "sleep", lambda s: None)


def test_wait_for_element_after_window_opens(monkeypatch, fast):
    seen = iter([UiaError("no visible window with title containing 'x'"), [], [(None, PROPS)]])

    def find(params, limit):
        item = next(seen)
        if isinstance(item, Exception):
            raise item
        return item
    monkeypatch.setattr(uia, "_find_elements", find)
    result = uia_actions.ui_wait({"name": "自动", "window": "x", "timeout_ms": 5000})
    assert result["element"]["automation_id"] == "autosave" and not result["gone"]


def test_wait_gone_and_timeout(monkeypatch, fast):
    present = iter([[(None, PROPS)], []])
    monkeypatch.setattr(uia, "_find_elements", lambda p, n: next(present))
    assert uia_actions.ui_wait({"name": "x", "gone": True})["was_present"] is True
    monkeypatch.setattr(uia, "_find_elements", lambda p, n: [])
    never = uia_actions.ui_wait({"window": "记事本", "name": "x", "gone": True})
    assert never["was_present"] is False
    monkeypatch.setattr(uia, "_find_elements", lambda p, n: [])
    with pytest.raises(UiaError, match="timed out.*'name': 'x'"):
        uia_actions.ui_wait({"name": "x", "timeout_ms": 0})
    with pytest.raises(UiaError, match="give name"):
        uia_actions.ui_wait({})


def test_wait_for_window_only(monkeypatch, fast):
    windows = iter([[], [{"hwnd": 5, "title": "保存为"}]])
    monkeypatch.setattr(uia_actions.winmgr, "find_windows", lambda title: next(windows))
    assert uia_actions.ui_wait({"window": "保存"})["window"]["hwnd"] == 5


def test_element_at_needs_point():
    with pytest.raises(UiaError, match="x and y"):
        uia_actions.ui_element_at({"x": 3})


def test_get_text_empty_value_and_line_ends(monkeypatch):
    patterns = {}
    monkeypatch.setattr(uia, "_find_one", lambda params: (object(), {**PROPS, "name": "文本编辑器"}))
    monkeypatch.setattr(uia, "_pattern", lambda el, pid, name: patterns.get(pid))

    def get(**criteria):
        return uia_actions.ui_act({"action": "get_text", **criteria})
    patterns[uia.PATTERN_VALUE] = Value()            # empty document
    assert (get(control_type="Document")["text"], get(control_type="Document")["source"]) == ("", "value")
    patterns[uia.PATTERN_VALUE].CurrentValue = "剪贴板测试\rline 2\r\n3"
    assert get(control_type="Document")["text"] == "剪贴板测试\nline 2\n3"
    patterns.clear()                                 # a label
    assert get(name="x")["source"] == "name"


def test_click_prefers_the_element_own_action(monkeypatch):
    calls = []
    invoke = type("I", (), {"Invoke": lambda self: calls.append("invoke")})()
    monkeypatch.setattr(uia, "_find_one", lambda params: (object(), PROPS))
    monkeypatch.setattr(uia, "_pattern", lambda el, pid, name: invoke if pid == uia.PATTERN_INVOKE else None)
    monkeypatch.setattr(uia, "_mouse_click", lambda *a, **k: calls.append("mouse"))
    assert uia_actions.ui_act({"action": "click", "name": "OK"})["method"] == "invoke"
    assert uia_actions.ui_act({"action": "click", "name": "OK", "button": "right"})["method"] == "mouse"
    assert calls == ["invoke", "mouse"]


def test_find_by_supported_action(monkeypatch):
    group = {**PROPS, "name": "夜间模式", "actions": ["click", "focus"]}
    switch = {**PROPS, "name": "夜间模式", "actions": ["click", "focus", "toggle"]}
    monkeypatch.setattr(uia, "_root_for", lambda params: (None, 0))
    monkeypatch.setattr(uia, "_candidates", lambda root, *criteria: iter([("g", True), ("s", True)]))
    monkeypatch.setattr(uia, "read", lambda el, cached: switch if el == "s" else group)
    found = uia._find_elements({"name": "夜间"}, 5, action="toggle")
    assert [el for el, _ in found] == ["s"]
    assert len(uia._find_elements({}, 5, action="click")) == 2   # any element clicks
    assert len(uia._find_elements({}, 5, require_criteria=False)) == 2
    with pytest.raises(UiaError, match="give at least one"):
        uia._find_elements({}, 5)
    with pytest.raises(UiaError, match="unknown action"):
        uia._find_elements({}, 5, action="fly")
    assert uia.supports(switch, "") and not uia.supports(group, "expand")


class FakeArray:
    def __init__(self, items):
        self.items, self.Length = items, len(items)

    def GetElement(self, i):
        return self.items[i]


class FakeAutomation:
    """Records the UIA condition a search builds."""
    ControlViewCondition = ("view",)

    def __init__(self, ex_fails=False):
        self.ex_fails = ex_fails

    def CreatePropertyCondition(self, prop, value):
        return ("prop", prop, value)

    def CreatePropertyConditionEx(self, prop, value, flags):
        if self.ex_fails:
            raise OSError("no substring flag")
        return ("propex", prop, value, flags)

    def CreateAndCondition(self, a, b):
        return ("and", a, b)


class FakeRoot:
    def __init__(self, items):
        self.items, self.asked = items, None

    def FindAllBuildCache(self, scope, condition, request):
        self.asked = (scope, condition, request)
        return FakeArray(self.items)

    def BuildUpdatedCache(self, request):
        return self


def test_candidates_search_all_depths_in_uia(monkeypatch):
    monkeypatch.setattr(uia, "_load_uia", lambda: (FakeAutomation(), None))
    monkeypatch.setattr(uia, "_cache_request", lambda children=False: "req")
    root = FakeRoot(["a", "b"])
    got = list(uia._candidates(root, "标题", None, "Hyperlink", False))
    assert got == [(root, True), ("a", True), ("b", True)]     # props come with them
    scope, condition, request = root.asked
    assert request == "req"
    assert scope == uia.TREE_SCOPE_DESCENDANTS
    assert condition == ("and", ("and", ("view",), ("prop", 30003, 50005)),
                         ("propex", 30005, "标题", 3))
    monkeypatch.setattr(uia, "_load_uia", lambda: (FakeAutomation(ex_fails=True), None))
    root = FakeRoot([])
    list(uia._candidates(root, "标题", "id1", None, True))
    assert root.asked[1] == ("and", ("view",), ("prop", 30011, "id1"))   # name filtered later


def test_candidates_fall_back_to_walking(monkeypatch):
    class Broken:
        def FindAll(self, scope, condition):
            raise OSError("provider died")
    broken = Broken()
    monkeypatch.setattr(uia, "_load_uia", lambda: (FakeAutomation(), None))
    monkeypatch.setattr(uia, "_cache_request", lambda children=False: None)
    monkeypatch.setattr(uia, "_walk", lambda root, depth, limit: [(root, False, 0), ("deep", True, 25)])
    assert list(uia._candidates(broken, None, None, "Button", False)) == \
        [(broken, False), ("deep", True)]


def test_win32_button_click_is_posted_so_a_modal_dialog_cannot_hang_it(monkeypatch):
    from musegadget.platforms.windows import uia_actions
    posted, invoked = [], []

    class Invoke:
        def Invoke(self):
            invoked.append(True)
    monkeypatch.setattr(uia, "_pattern", lambda element, pid, name: Invoke())
    button = {"hwnd": 0x1234, "class_name": "Button"}
    assert uia_actions._invoke("el", button, post=lambda h, m: posted.append((h, m)) or True) \
        == "invoke (posted)"
    assert posted == [(0x1234, uia_actions.BM_CLICK)] and not invoked
    assert uia_actions._invoke("el", {"hwnd": 0, "class_name": "Button"}) == "invoke"
    assert uia_actions._invoke("el", button, post=lambda h, m: False) == "invoke"   # post refused
    assert len(invoked) == 2


def test_slider_reports_its_range_and_set_value_sets_the_number(monkeypatch):
    from musegadget.platforms.windows import uia_actions
    props = {30033: True, uia.PROP_RANGE_VALUE: 100.0, uia.PROP_RANGE_MIN: 0.0,
             uia.PROP_RANGE_MAX: 100.0}
    state = uia.pattern_state(lambda prop: props.get(prop, False))
    assert state["actions"].count("set_value") == 1
    assert state["range"] == {"value": 100.0, "min": 0.0, "max": 100.0}

    class Range:
        CurrentMinimum, CurrentMaximum, CurrentIsReadOnly, CurrentValue = 0.0, 100.0, False, 100.0

        def SetValue(self, number):
            self.CurrentValue = round(number / 2) * 2        # moves in steps of 2
    slider = Range()
    monkeypatch.setattr(uia, "_pattern",
                        lambda el, pid, name: slider if pid == uia.PATTERN_RANGE_VALUE else None)
    monkeypatch.setattr(uia_actions, "READ_BACK_S", 0)
    out = uia_actions._set_value("el", {}, "60")
    assert out["method"] == "range" and out["value"] == 60 and out["verified"]
    out = uia_actions._set_value("el", {}, "63")
    assert out["value"] == 64 and not out["verified"] and "steps" in out["note"]
    with pytest.raises(UiaError, match="must be a number"):
        uia_actions._set_value("el", {}, "loud")
    with pytest.raises(UiaError, match="0..100"):
        uia_actions._set_value("el", {}, "150")


def test_find_skips_elements_inside_an_excluded_class(monkeypatch):
    cell = {**PROPS, "name": "a.txt", "class_name": "UIItem"}
    box = {**PROPS, "name": "文件名:", "class_name": "Edit"}
    monkeypatch.setattr(uia, "_root_for", lambda params: (None, 0))
    monkeypatch.setattr(uia, "_candidates", lambda root, *criteria: iter([("c", True), ("b", True)]))
    monkeypatch.setattr(uia, "read", lambda el, cached: cell if el == "c" else box)
    monkeypatch.setattr(uia, "_inside_class", lambda el, fragment: el == "c" and fragment == "directui")
    found = uia._find_elements({"not_inside_class": "DirectUI"}, 5, require_criteria=False)
    assert [el for el, _ in found] == ["b"]
    assert len(uia._find_elements({"not_inside_class": "uiitem"}, 5, require_criteria=False)) == 1


def test_find_says_more_and_marks_focus(monkeypatch):
    focused = {**PROPS, "focused": True}
    monkeypatch.setattr(uia, "_find_elements",
                        lambda params, limit, *a, **k: [("e", PROPS), ("f", focused)][:limit])
    monkeypatch.setattr(uia, "_window_hwnd", lambda params: 7)
    monkeypatch.setattr(uia, "_parent_summary", lambda el: None)
    monkeypatch.setattr(uia, "remember", lambda props, window: 1)
    monkeypatch.setattr(uia, "_background_note", lambda params: None)
    cut = uia.ui_find({"limit": 1})
    assert cut["more"] is True and "focused" not in cut["matches"][0]
    whole = uia.ui_find({"limit": 5})
    assert "more" not in whole and whole["matches"][1]["focused"] is True
    monkeypatch.setattr(uia, "_focused_element", lambda: ("f", focused, 7))
    only = uia.ui_find({"focused": True, "limit": 1})
    assert only["count"] == 1 and only["matches"][0]["focused"] is True and "more" not in only


def test_new_items_are_new_visible_and_sized():
    def item(rid, **extra):
        return {**PROPS, "runtime_id": rid, **extra}
    items = [item((1,)), item((2,)), item((3,), offscreen=True),
             item((4,), rect={"left": 5, "top": 5, "right": 5, "bottom": 9}), item((5,))]
    assert [p["runtime_id"] for p in uia.new_items({(1,)}, items)] == [(2,), (5,)]


def test_appeared_reads_the_window_then_new_popups(monkeypatch):
    monkeypatch.setattr(uia, "_load_uia", lambda: (type("A", (), {"ElementFromHandle": lambda self, h: h})(), None))
    monkeypatch.setattr(uia_actions.winmgr, "visible_top_levels", lambda: {10, 20, 30})
    seen = {}

    def new_under(root, before_ids, include_root):
        seen[root] = (set(before_ids), include_root)
        return [{**PROPS, "name": f"in {root}", "runtime_id": (root,)}]
    monkeypatch.setattr(uia, "_new_under", new_under)
    monkeypatch.setattr(uia, "remember", lambda props, window: window)
    monkeypatch.setattr(uia, "MAX_APPEARED", 2)
    entries, total = uia.appeared({"ids": {(9,)}, "windows": {10}}, 10)
    assert total == 3 and [e["ref"] for e in entries] == [10, 20]
    assert seen == {10: ({(9,)}, False), 20: (set(), True), 30: (set(), True)}


def test_hover_moves_rests_and_reports_what_appeared(monkeypatch):
    moves, rests = [], []
    monkeypatch.setattr(uia, "_find_one", lambda params: (Element(), {**PROPS, "hwnd": 5}))
    monkeypatch.setattr(uia_actions.winmgr, "root_window", lambda hwnd: 50)
    monkeypatch.setattr(uia, "census", lambda window: {"window": window})
    monkeypatch.setattr(uia_actions.raw_input, "send_mouse", lambda action, x, y: moves.append((action, x, y)))
    monkeypatch.setattr(uia_actions.time, "sleep", rests.append)
    monkeypatch.setattr(uia, "appeared", lambda before, window: ([{"ref": 3, "name": "下载"}], 4))
    result = uia_actions.ui_act({"action": "hover", "name": "游戏中心", "hover_ms": 1200})
    assert moves == [("move", 3, 3), ("move", 5, 5)] and rests[-1] == 1.2
    assert result["appeared"] == [{"ref": 3, "name": "下载"}] and result["appeared_count"] == 4
    assert result["more"] is True and result["point"] == {"x": 5, "y": 5}
    with pytest.raises(UiaError, match="hover_ms must be"):
        uia_actions.ui_act({"action": "hover", "name": "x", "hover_ms": 9000})


def test_get_text_and_type_fall_back_to_ocr_on_a_canvas(monkeypatch):
    canvas = {**PROPS, "name": "", "rect": {"left": 0, "top": 0, "right": 400, "bottom": 300}}
    monkeypatch.setattr(uia, "_find_one", lambda params: (Element(), canvas))
    monkeypatch.setattr(uia, "_pattern", lambda el, pid, name: None)
    monkeypatch.setattr(uia, "_type_text", lambda text: None)
    monkeypatch.setattr(uia, "release_modifiers", lambda: [])
    monkeypatch.setattr(uia_actions.time, "sleep", lambda s: None)
    screen = {"lines": [{"text": "Hello  World"}]}
    monkeypatch.setattr(uia_actions, "_ocr_area", lambda props: screen["lines"])
    got = uia_actions.ui_act({"action": "get_text", "name": "x"})
    assert got["text"] == "Hello  World" and got["source"] == "ocr"
    typed = uia_actions.ui_act({"action": "type", "name": "x", "text": "hello world"})
    assert typed["verified"] is True and typed["verified_by"] == "ocr"
    screen["lines"] = [{"text": "something else"}]
    missed = uia_actions.ui_act({"action": "type", "name": "x", "text": "hello"})
    assert missed["verified"] is False and missed["ocr_text"] == "something else"
    monkeypatch.setattr(uia_actions, "_ocr_area", lambda props: None)
    assert uia_actions.ui_act({"action": "type", "name": "x", "text": "hi"})["verified"] is None
    secret = {**canvas, "password": True}
    monkeypatch.setattr(uia, "_find_one", lambda params: (Element(), secret))
    assert uia_actions._ocr_verify(secret, "pw") == {"verified": None}
