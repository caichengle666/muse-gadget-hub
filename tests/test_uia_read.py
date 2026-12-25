"""Reading elements in one cached call, the tree walk, refs and write checks."""

import pytest

from musegadget import refs
from musegadget.platforms.windows import uia, uia_actions, winmgr
from musegadget.platforms.windows.uia import UiaError

FIELDS = {"Name": "name", "ControlType": "ctype", "AutomationId": "aid", "ClassName": "cls",
          "BoundingRectangle": "rect", "IsEnabled": "enabled", "IsOffscreen": "offscreen",
          "NativeWindowHandle": "hwnd", "ProcessId": "pid"}


class Rect:
    def __init__(self, left, top, right, bottom):
        self.left, self.top, self.right, self.bottom = left, top, right, bottom


class El:
    """A fake UIA element: same answers cached or live; counts live reads."""

    def __init__(self, name, rid, ctype=50000, children=(), available=(), toggle=None,
                 value=None, offscreen=False, password=False, aid=""):
        self.name, self.rid, self.ctype, self.aid, self.cls = name, rid, ctype, aid, ""
        self.rect, self.enabled, self.offscreen = Rect(0, 0, 100, 20), True, offscreen
        self.hwnd, self.pid, self.children = 0, 4, list(children)
        self.available, self.toggle, self.value, self.password = set(available), toggle, value, password
        self.live_reads = 0

    def _prop(self, prop):
        return {uia.PROP_RUNTIME_ID: self.rid, uia.PROP_IS_PASSWORD: self.password,
                uia.PROP_TOGGLE_STATE: self.toggle, uia.PROP_VALUE: self.value}.get(
                    prop, prop in self.available)

    def GetCachedPropertyValue(self, prop):
        return self._prop(prop)

    def GetCurrentPropertyValue(self, prop):
        self.live_reads += 1
        return self._prop(prop)

    def __getattr__(self, attr):
        for prefix in ("Cached", "Current"):
            if attr.startswith(prefix) and attr[len(prefix):] in FIELDS:
                if prefix == "Current":
                    self.__dict__["live_reads"] += 1
                return getattr(self, FIELDS[attr[len(prefix):]])
        raise AttributeError(attr)

    def BuildUpdatedCache(self, request):
        return self

    def GetCachedChildren(self):
        return Array(self.children) if self.children else None


class Array:
    def __init__(self, items):
        self.items, self.Length = items, len(items)

    def GetElement(self, i):
        return self.items[i]


@pytest.fixture
def table(monkeypatch):
    fresh = refs.Table()
    monkeypatch.setattr(refs, "TABLE", fresh)
    monkeypatch.setattr(uia, "_cache_request", lambda children=False: "request")
    return fresh


def test_read_cached_needs_no_live_calls():
    switch = El("夜间模式", (42, 7), ctype=50002, available=(30041,), toggle=1)
    props = uia.read(switch, cached=True)
    assert switch.live_reads == 0
    assert props["runtime_id"] == (42, 7) and props["actions"] == ["click", "focus", "toggle"]
    assert uia.describe(props)["toggle"] == "on"
    combo = uia.read(El("x", (1,), available=(30028,)), cached=False)
    assert combo["actions"] == ["click", "focus", "expand", "collapse"] and "toggle" not in combo


def test_password_values_are_never_shown():
    field = El("密码", (3,), ctype=50004, available=(30043,), value="hunter2", password=True)
    entry = uia.describe(uia.read(field, True))
    assert "set_value" in entry["actions"] and "value" not in entry
    plain = uia.describe(uia.read(El("用户名", (4,), available=(30043,), value="a\r\nb"), True))
    assert plain["value"] == "a\nb"


def test_tree_gives_refs_skips_loops_and_stops_at_limit(monkeypatch, table):
    leaf = El("确定", (1, 3))
    root = El("窗口", (1, 1), ctype=50032)
    looped = El("窗口", (1, 1), ctype=50032)            # a provider pointing back up
    hidden = El("隐藏", (1, 4), offscreen=True)
    root.children = [leaf, looped, hidden]
    monkeypatch.setattr(uia, "_root_for", lambda params: (root, 77))
    tree = uia.ui_tree({})
    assert [c["name"] for c in tree["tree"]["children"]] == ["确定"]
    assert tree["tree"]["ref"] != tree["tree"]["children"][0]["ref"]
    again = uia.ui_tree({})
    assert again["tree"]["children"][0]["ref"] == tree["tree"]["children"][0]["ref"]
    assert table.get(tree["tree"]["children"][0]["ref"])["window"] == 77
    root.children = [El(str(i), (2, i)) for i in range(5)]
    small = uia.ui_tree({"limit": 3})
    assert small["node_count"] == 3 and "nodes" not in small and small["truncated"]
    # How much was left and where to continue (2026-12-18).
    assert small["not_read"]["at_least"] == 3
    assert small["not_read"]["under"][0]["ref"] == small["tree"]["ref"]
    assert small["tree"]["children_not_read"] == 3 and "ref=" in small["hint"]
    deep = uia.ui_tree({"depth": 1})
    assert not deep["truncated"] and "depth 1" in deep["depth_reached"]


def test_children_fall_back_to_the_walker(monkeypatch):
    class Walker:
        def GetFirstChildElement(self, el):
            return el.children[0] if el.children else None

        def GetNextSiblingElement(self, el):
            return None

    class Automation:
        ControlViewWalker = Walker()
    monkeypatch.setattr(uia, "_cache_request", lambda children=False: None)
    monkeypatch.setattr(uia, "_load_uia", lambda: (Automation(), None))
    kid = El("a", (5,))
    assert uia._children(El("p", (6,), children=[kid])) == [(kid, False)]


class Automation:
    def __init__(self, root):
        self.root = root

    def ElementFromHandle(self, hwnd):
        return self.root

    def GetRootElement(self):
        return self.root


@pytest.fixture
def window(monkeypatch, table):
    """A window holding elements; resolve() searches it."""
    items = []
    monkeypatch.setattr(uia, "_load_uia", lambda: (Automation("root"), None))
    monkeypatch.setattr(winmgr, "is_window", lambda hwnd: hwnd != 404)
    monkeypatch.setattr(uia, "_candidates", lambda root, *criteria: iter([(el, True) for el in items]))
    monkeypatch.setattr(uia, "RESOLVE_GAP_S", 0)
    return items


def test_resolve_by_runtime_id_then_by_unique_twin(window, table):
    ok = El("保存", (9, 1))
    window.append(ok)
    ref = uia.remember(uia.read(ok, True), 55)
    element, props, note = uia.resolve(ref)
    assert element is ok and note is None
    window[:] = [El("保存", (9, 2))]                    # re-created with a new id
    element, _props, note = uia.resolve(ref)
    assert element is window[0] and "re-created" in note
    window[:] = [El("保存", (9, 3)), El("保存", (9, 4))]  # ambiguous: refuse
    with pytest.raises(UiaError, match="2 controls look like it"):
        uia.resolve(ref)
    window.clear()
    with pytest.raises(UiaError, match="it is gone.*Newest refs"):
        uia.resolve(ref)


def test_resolve_after_reload_new_id_renamed_and_position(window, table, monkeypatch):
    play = El("播放", (9, 1), aid="btn-1")
    window.append(play)
    ref = uia.remember(uia.read(play, True), 55)
    play.name = "暂停"                                 # same element, renamed: still it
    assert uia.resolve(ref)[0] is play
    window[:] = [El("暂停", (9, 2), aid="btn-77")]      # reload: new runtime id and new id
    element, _props, note = uia.resolve(ref)
    assert element is window[0] and "name and type" in note
    assert uia.remember(uia.read(window[0], True), 55) == ref   # ui.find now gives the same ref
    same_id = El("暂停", (9, 5), aid="btn-77")
    same_id.rect = Rect(900, 0, 1000, 20)
    window[:] = [El("暂停", (9, 6), aid="x"), same_id]  # alike, told apart by the old id
    element, _props, note = uia.resolve(ref)
    assert element is same_id and "id" in note
    near, far = El("暂停", (9, 7)), El("暂停", (9, 8))
    near.rect = Rect(880, 0, 980, 20)                  # two alike: the one where it was
    window[:] = [far, near]
    element, _props, note = uia.resolve(ref)
    assert element is near and "position" in note


def test_resolve_waits_for_a_reloading_page(window, table, monkeypatch):
    link = El("下一页", (3, 1))
    window.append(link)
    ref = uia.remember(uia.read(link, True), 55)
    window.clear()
    reloaded = El("下一页", (3, 2))
    monkeypatch.setattr(uia.time, "sleep", lambda s: window.append(reloaded))
    element, _props, note = uia.resolve(ref)
    assert element is reloaded and "re-created" in note


def test_resolve_errors(window, table):
    gone = uia.remember(uia.read(El("x", (8,)), True), 404)
    with pytest.raises(UiaError, match="window has closed"):
        uia.resolve(gone)
    with pytest.raises(UiaError, match="unknown ref 999"):
        uia.resolve(999)
    text = table.add_text("下一页", {"left": 0, "top": 0, "width": 50, "height": 10})
    with pytest.raises(UiaError, match="OCR text"):
        uia.resolve(text)
    with pytest.raises(UiaError, match="ref must be a number"):
        uia.ref_of({"ref": "abc"})


def test_ref_point_checks_the_element_is_usable(window, table):
    button = El("提交", (7,))
    window.append(button)
    ref = uia.remember(uia.read(button, True), 55)
    assert uia.ref_point(ref) == (50, 10)
    button.enabled = False
    with pytest.raises(UiaError, match="disabled"):
        uia.ref_point(ref)
    button.enabled, button.offscreen = True, True
    with pytest.raises(UiaError, match="offscreen"):
        uia.ref_point(ref)
    text = table.add_text("广告", {"left": 10, "top": 10, "width": 20, "height": 10})
    assert uia.ref_point(text) == (20, 15)


class ValuePattern:
    """A field; ``takes`` maps what is set to what it shows (None: as set)."""

    def __init__(self, value="", takes=None):
        self.CurrentValue, self.CurrentIsReadOnly, self.takes = value, False, takes

    def SetValue(self, value):
        self.CurrentValue = self.takes(value) if self.takes else value


@pytest.fixture
def typing(monkeypatch, window, table):
    """ui.act by ref on a field; keyboard input lands in ``field`` unless lost."""
    element = El("备注", (6,), ctype=50004, available=(30043,))
    element.SetFocus = lambda: None
    window.append(element)
    field = ValuePattern()
    state = {"lost": False, "keys": []}
    monkeypatch.setattr(uia, "_pattern", lambda el, pid, name: field if pid == uia.PATTERN_VALUE else None)

    def type_text(text):
        state["keys"].append(text)
        if not state["lost"]:
            field.CurrentValue += text
    monkeypatch.setattr(uia, "_type_text", type_text)

    def press(vks):
        state["keys"].append(vks)
        if vks == uia.parse_key_combo("ctrl+a"):
            field.CurrentValue = ""                         # typing replaces the selection
    monkeypatch.setattr(uia, "_press_keys", press)
    monkeypatch.setattr(uia_actions.time, "sleep", lambda s: None)
    monkeypatch.setattr(uia_actions, "READ_BACK_S", 0)
    ref = uia.remember(uia.read(element, True), 55)
    return ref, field, state


def test_type_is_read_back(typing):
    ref, field, state = typing
    done = uia_actions.ui_act({"action": "type", "ref": ref, "text": "你好"})
    assert done["verified"] is True and done["ref"] == ref and field.CurrentValue == "你好"
    state["lost"] = True                                  # keys went to another control
    lost = uia_actions.ui_act({"action": "type", "ref": ref, "text": "再见"})
    assert lost["verified"] is False and "another control" in lost["note"]


def test_set_value_falls_back_to_typing(typing):
    ref, field, state = typing
    assert uia_actions.ui_act({"action": "set_value", "ref": ref, "value": "a"})["method"] == "value"
    field.takes = lambda value: field.CurrentValue       # the app ignores SetValue
    done = uia_actions.ui_act({"action": "set_value", "ref": ref, "value": "第二行\n"})
    assert done["method"] == "keyboard" and done["verified"] is True
    assert field.CurrentValue == "第二行\n"
    field.takes = lambda value: value + ".00"             # it reformats: say so, no retyping
    typed = len(state["keys"])
    odd = uia_actions.ui_act({"action": "set_value", "ref": ref, "value": "5"})
    assert odd["method"] == "value" and odd["verified"] is False and odd["value"] == "5.00"
    assert len(state["keys"]) == typed


def test_name_check_warns_but_acts(typing):
    ref, _field, _state = typing
    result = uia_actions.ui_act({"action": "get_text", "ref": ref, "name": "标题"})
    assert "warning" in result and result["source"] == "value"
    assert "warning" not in uia_actions.ui_act({"action": "get_text", "ref": ref, "name": "备注"})


def test_text_refs_click_where_ocr_read_them(monkeypatch, table):
    clicks = []
    monkeypatch.setattr(uia, "_mouse_click", lambda x, y, double=False, button="left": clicks.append((x, y)))
    ref = table.add_text("开始游戏", {"left": 100, "top": 200, "width": 80, "height": 20})
    result = uia_actions.ui_act({"action": "click", "ref": ref})
    assert clicks == [(140, 210)] and result["method"] == "mouse"
    assert uia_actions.ui_act({"action": "get_text", "ref": ref})["text"] == "开始游戏"
    with pytest.raises(UiaError, match="only click, get_text, type"):
        uia_actions.ui_act({"action": "toggle", "ref": ref})


def test_element_at_window_is_the_outermost_with_an_hwnd(monkeypatch):
    monkeypatch.setattr(uia_actions.winmgr, "root_window", lambda hwnd: hwnd + 1000)
    assert uia_actions.top_window({"hwnd": 0}, [{"hwnd": 5}, {"hwnd": 9}]) == 1005
    assert uia_actions.top_window({"hwnd": 3}, []) == 1003
    assert uia_actions.top_window({}, [{}]) == 0


def test_cache_request_brings_every_shown_property(monkeypatch):
    class Request:
        def __init__(self):
            self.props, self.TreeScope, self.TreeFilter = [], 1, None

        def AddProperty(self, prop):
            self.props.append(prop)

    class Auto:
        ControlViewCondition = "control view"

        def CreateCacheRequest(self):
            return Request()
    monkeypatch.setattr(uia, "_load_uia", lambda: (Auto(), None))
    for key in ("cache_element", "cache_children"):
        monkeypatch.delattr(uia._local, key, raising=False)
    element, children = uia._cache_request(), uia._cache_request(children=True)
    assert uia._cache_request() is element                  # one per thread
    assert set(uia.CACHED_PROPS) <= set(element.props) and element.TreeFilter == "control view"
    assert element.TreeScope == 1 and children.TreeScope == 3
    for key in ("cache_element", "cache_children"):
        monkeypatch.delattr(uia._local, key, raising=False)


def test_find_nothing_says_whether_the_window_has_a_tree(monkeypatch, table):
    """ui.find returned only [] for Telegram (2026-12-18): say no_tree vs not_found."""
    from musegadget.platforms.windows import winmgr
    root = El("Telegram", (9, 1), ctype=50032)
    root.children = [El("", (9, 2))]
    monkeypatch.setattr(uia, "_root_for", lambda params: (root, 77))
    monkeypatch.setattr(uia, "_window_hwnd", lambda params: 77)
    monkeypatch.setattr(uia.surfaces, "self_drawn", lambda hwnd: "")
    monkeypatch.setattr(uia, "_find_elements", lambda *a, **k: [])
    monkeypatch.setattr(winmgr, "root_window", lambda h: h)
    monkeypatch.setattr(winmgr, "describe", lambda h: {"hwnd": h, "title": "龙王群", "exe": "Telegram.exe"})
    out = uia.ui_find({"name": "发送"})
    assert out["count"] == 0 and out["reason"] == "no_tree" and "screen.ocr" in out["hint"]
    assert out["window"]["exe"] == "Telegram.exe"
    root.children = [El(f"项{i}", (9, 10 + i)) for i in range(8)]
    out = uia.ui_find({"name": "发送"})
    assert out["reason"] == "not_found" and out["element_count"] == 8
