"""Batch 2, Windows: snapshots and stale refs, ui.wait window/ocr_text, ui.act find_text."""

import pytest

from musegadget import raw_input, refs, triggers
from musegadget.platforms.windows import uia, uia_actions, winmgr
from musegadget.raw_input import InputError
from musegadget.platforms.windows.uia import UiaError

FIELDS = {"Name": "name", "ControlType": "ctype", "AutomationId": "aid", "ClassName": "cls",
          "BoundingRectangle": "rect", "IsEnabled": "enabled", "IsOffscreen": "offscreen",
          "NativeWindowHandle": "hwnd", "ProcessId": "pid"}


class Rect:
    def __init__(self, left, top, right, bottom):
        self.left, self.top, self.right, self.bottom = left, top, right, bottom


class El:
    """A fake UIA element, same answers cached or live."""

    def __init__(self, name, rid, ctype=50000, offscreen=False, left=0, top=0, width=100, height=20):
        self.name, self.rid, self.ctype, self.aid, self.cls = name, rid, ctype, "", ""
        self.rect = Rect(left, top, left + width, top + height)
        self.enabled, self.offscreen, self.hwnd, self.pid = True, offscreen, 0, 4
        self.focused = False

    def _prop(self, prop):
        return {uia.PROP_RUNTIME_ID: self.rid}.get(prop, False)

    GetCachedPropertyValue = GetCurrentPropertyValue = _prop

    def __getattr__(self, attr):
        for prefix in ("Cached", "Current"):
            if attr.startswith(prefix) and attr[len(prefix):] in FIELDS:
                return getattr(self, FIELDS[attr[len(prefix):]])
        raise AttributeError(attr)

    def SetFocus(self):
        self.focused = True

    def move(self, dx=0, dy=0, grow=0):
        r = self.rect
        self.rect = Rect(r.left + dx, r.top + dy, r.right + dx + grow, r.bottom + dy)


class Listing(list):
    seen: dict


class Automation:
    def ElementFromHandle(self, hwnd):
        return "root"

    def GetRootElement(self):
        return "root"


@pytest.fixture
def window(monkeypatch):
    """A fresh ref table and a window whose elements resolve() searches."""
    monkeypatch.setattr(refs, "TABLE", refs.Table())
    monkeypatch.setattr(uia, "_handed", type(uia._handed)())
    monkeypatch.setattr(uia, "_cache_request", lambda children=False: "request")
    monkeypatch.setattr(uia, "_load_uia", lambda: (Automation(), None))
    monkeypatch.setattr(winmgr, "is_window", lambda hwnd: True)
    monkeypatch.setattr(winmgr, "window_at", lambda x, y: 0)
    monkeypatch.setattr(uia, "release_modifiers", lambda: [])
    items = Listing()
    monkeypatch.setattr(uia, "_candidates", lambda root, *c: iter([(el, True) for el in items]))
    monkeypatch.setattr(uia, "RESOLVE_GAP_S", 0)
    return items


def handed(window, el, monkeypatch):
    """ui.find hands ``el`` out: (ref, snapshot)."""
    window.append(el)
    monkeypatch.setattr(uia, "_find_elements", lambda p, n, *a, **k: [(el, uia.read(el, True))])
    monkeypatch.setattr(uia, "_window_hwnd", lambda p: 55)
    monkeypatch.setattr(uia, "_parent_summary", lambda e: None)
    monkeypatch.setattr(uia, "_background_note", lambda p: None)
    out = uia.ui_find({"name": el.name})
    return out["matches"][0]["ref"], out["snapshot"]


# --- 1. snapshots and stale refs ---------------------------------------------

def test_each_find_is_a_new_snapshot_and_keeps_the_ref(window, monkeypatch):
    ok = El("确定", (1,))
    ref, first = handed(window, ok, monkeypatch)
    again = uia.ui_find({"name": "确定"})
    assert again["matches"][0]["ref"] == ref and again["snapshot"] > first
    assert uia.snapshot_of(ref) == again["snapshot"]


def test_renamed_or_moved_ref_is_refused_with_what_changed(window, monkeypatch):
    ok = El("确定", (1,))
    ref, snap = handed(window, ok, monkeypatch)
    ok.name = "取消"
    with pytest.raises(UiaError, match=rf'ref {ref} is stale \(snapshot {snap}\): text "确定"->"取消"; '
                                       "run ui.find again"):
        uia_actions.ui_act({"action": "focus", "ref": ref})
    assert not ok.focused
    ok.name = "确定"
    ok.move(dx=40)
    with pytest.raises(UiaError, match="stale.*moved 40 px"):
        uia_actions.ui_act({"action": "focus", "ref": ref})
    ok.move(dx=-40, grow=20)
    with pytest.raises(UiaError, match="resized 20 px"):
        uia_actions.ui_act({"action": "focus", "ref": ref})
    ok.move(grow=-20 + 5, dy=6)            # within 8 px: same element
    result = uia_actions.ui_act({"action": "focus", "ref": ref})
    assert ok.focused and result["snapshot"] == snap and result["ref"] == ref


def test_stale_ok_acts_and_the_act_refreshes_what_the_ref_remembers(window, monkeypatch):
    ok = El("确定", (1,))
    ref, _snap = handed(window, ok, monkeypatch)
    ok.move(dy=100)
    assert uia_actions.ui_act({"action": "focus", "ref": ref, "stale_ok": True})["ref"] == ref
    ok.focused = False
    uia_actions.ui_act({"action": "focus", "ref": ref})     # now remembered where it is
    assert ok.focused


def test_reading_never_refuses(window, monkeypatch):
    label = El("状态: 空闲", (2,), ctype=50020)
    ref, _snap = handed(window, label, monkeypatch)
    label.name = "状态: 忙"
    monkeypatch.setattr(uia, "_pattern", lambda *a: None)
    assert uia_actions.ui_act({"action": "get_text", "ref": ref})["text"] == "状态: 忙"
    monkeypatch.setattr(uia, "_children", lambda el: [])
    tree = uia.ui_tree({"ref": ref})
    assert tree["tree"]["name"] == "状态: 忙" and "snapshot" in tree


def test_typing_into_a_ref_skips_the_text_check(window, monkeypatch):
    field = El("搜索", (3,), ctype=50004)
    ref, _snap = handed(window, field, monkeypatch)

    class Value:
        CurrentIsReadOnly, CurrentValue = False, ""

        def SetValue(self, value):
            self.CurrentValue = value
            field.name = value              # a field named after its contents
    value = Value()
    monkeypatch.setattr(uia, "_pattern", lambda el, pid, name: value if pid == uia.PATTERN_VALUE else None)
    assert uia_actions.ui_act({"action": "set_value", "ref": ref, "value": "abc"})["verified"]
    assert uia_actions.ui_act({"action": "set_value", "ref": ref, "value": "abcd"})["verified"]
    field.name = "别的"                      # changed by someone else: a focus refuses
    with pytest.raises(UiaError, match="stale"):
        uia_actions.ui_act({"action": "focus", "ref": ref})


def test_input_mouse_ref_point_checks_stale(window, monkeypatch):
    button = El("提交", (4,))
    ref, _snap = handed(window, button, monkeypatch)
    button.move(dx=30)
    with pytest.raises(UiaError, match="stale.*moved 30 px"):
        uia.ref_point(ref)
    with pytest.raises(InputError, match="stale"):
        raw_input._ref_point(ref)
    assert raw_input._ref_point(ref, True) == (80, 10)
    assert uia.ref_point(ref) == (80, 10)               # remembered where it went


def test_changes_lists_each_difference():
    old = uia.look({"name": "a", "control_type": 50000, "rect": {"left": 0, "top": 0, "right": 10, "bottom": 10}})
    new = uia.look({"name": "b", "control_type": 50002, "rect": {"left": 9, "top": 0, "right": 19, "bottom": 10}})
    assert uia.changes(old, new) == ['text "a"->"b"', "role Button->CheckBox", "moved 9 px"]
    assert uia.changes(old, new, skip_text=True) == ["role Button->CheckBox", "moved 9 px"]


# --- 3. ui.act find_text -----------------------------------------------------

@pytest.fixture
def screen(window, monkeypatch):
    """Elements ui.act find_text searches (by name substring, like UIA)."""
    seen = {}

    def find(params, limit, *a, **k):
        seen.update(params)
        wanted = params["name"].lower()
        return [(el, uia.read(el, True)) for el in window if wanted in el.name.lower()][:limit]
    monkeypatch.setattr(uia, "_find_elements", find)
    monkeypatch.setattr(uia, "_window_hwnd", lambda p: 55)
    window.seen = seen
    return window


def test_find_text_acts_on_the_one_visible_match(screen):
    ok = El("确定", (1,))
    screen += [ok, El("确定并关闭", (2,), offscreen=True)]
    result = uia_actions.ui_act({"find_text": "确定", "action": "focus"})
    assert ok.focused and result["element"]["name"] == "确定" and result["snapshot"]
    assert refs.TABLE.get(result["ref"])["name"] == "确定"


def test_find_text_prefers_one_exact_match_and_defaults_to_click(screen, monkeypatch):
    save = El("保存", (1,))
    screen += [El("另存为…", (2,), left=200), save]
    clicked = []
    monkeypatch.setattr(uia_actions, "_click", lambda el, props, params, window=0: clicked.append(el) or "mouse")
    result = uia_actions.ui_act({"find_text": "保存", "window": "记事本", "role": "Button"})
    assert clicked == [save] and result["action"] == "click"
    assert screen.seen["control_type"] == "Button" and screen.seen["window"] == "记事本"


def test_find_text_none_visible_says_how_many_are_offscreen(screen):
    screen += [El("下一页", (1,), offscreen=True)]
    with pytest.raises(UiaError, match=r"no visible element with text '下一页'; 1 match is offscreen; "
                                       r"scroll first \(ui.act scroll_into_view on ref \d+\)"):
        uia_actions.ui_act({"find_text": "下一页"})
    with pytest.raises(UiaError, match="^no visible element with text '上一页'$"):
        uia_actions.ui_act({"find_text": "上一页"})


def test_find_text_several_lists_candidates(screen):
    screen += [El(f"文件{i}", (i,), top=30 * i) for i in range(7)]
    with pytest.raises(UiaError) as err:
        uia_actions.ui_act({"find_text": "文件"})
    message = str(err.value)
    assert message.startswith("7 visible elements match '文件' (+2 more): ref ")
    assert message.count("ref ") == 5 and "Button '文件1' at 0,30 100x20" in message
    assert "act on one by ref" in message


def test_find_text_rules(screen):
    with pytest.raises(UiaError, match="not both"):
        uia_actions.ui_act({"find_text": "x", "ref": 3, "action": "click"})
    with pytest.raises(UiaError, match="find_text or name"):
        uia_actions.ui_act({"find_text": "x", "name": "y"})
    with pytest.raises(UiaError, match="action must be"):
        uia_actions.ui_act({"ref": 3})                       # no default without find_text


# --- 2. ui.wait window / ocr_text / gone -------------------------------------

@pytest.fixture
def fast(monkeypatch):
    monkeypatch.setattr(uia_actions.time, "sleep", lambda s: None)


def test_wait_for_window_by_alias(monkeypatch, fast):
    notepad = {"hwnd": 9, "title": "Untitled - Notepad", "exe": "notepad.exe", "foreground": False}
    shown = iter([[], [notepad]])
    monkeypatch.setattr(winmgr, "find_windows", lambda title: [])
    monkeypatch.setattr(winmgr, "list_windows", lambda: next(shown))
    monkeypatch.setattr(uia_actions, "match_window",
                        lambda q, title, process="": q == "记事本" and process == "notepad.exe")
    result = uia_actions.ui_wait({"window": "记事本"})
    assert result["ok"] and result["window"]["hwnd"] == 9
    assert result["matched"] == {"kind": "window", **notepad}


def test_wait_window_gone(monkeypatch, fast):
    shown = iter([[{"hwnd": 9, "title": "保存"}], [{"hwnd": 9, "title": "保存"}], []])
    monkeypatch.setattr(winmgr, "find_windows", lambda title: next(shown))
    result = uia_actions.ui_wait({"window": "保存", "gone": True})
    assert result["ok"] and result["was_present"] is True
    assert result["matched"] == {"kind": "window", "window": "保存"}


class FakeText:
    """triggers.Text stand-in: reads come from ``screens``."""
    screens: list = []
    made: list = []

    def __init__(self, params):
        FakeText.made.append(params)

    def check(self):
        line = FakeText.screens.pop(0)
        if line is None:
            return False, None, {}
        return True, (10, 20), {"line": line}


def test_wait_for_ocr_text_polls_once_a_second(monkeypatch):
    FakeText.screens, FakeText.made = [None, None, "已 保存"], []
    monkeypatch.setattr(triggers, "Text", FakeText)
    naps = []
    monkeypatch.setattr(uia_actions.time, "sleep", naps.append)
    result = uia_actions.ui_wait({"ocr_text": "已保存", "x": 0, "y": 0, "width": 50, "height": 20})
    assert result["text"] == {"text": "已 保存", "center": {"x": 10, "y": 20}}
    assert result["matched"]["kind"] == "text" and naps == [1.0, 1.0]
    assert FakeText.made == [{"text": "已保存", "x": 0, "y": 0, "width": 50, "height": 20}]


def test_wait_for_ocr_text_gone_and_timeout(monkeypatch, fast):
    FakeText.screens = ["加载中", "加载中", None]
    monkeypatch.setattr(triggers, "Text", FakeText)
    result = uia_actions.ui_wait({"ocr_text": "加载中", "gone": True})
    assert result["was_present"] is True and result["matched"] == {"kind": "text", "ocr_text": "加载中"}
    FakeText.screens = [None] * 5
    with pytest.raises(UiaError, match="timed out after .* text '完成' \\(OCR\\) to appear"):
        uia_actions.ui_wait({"ocr_text": "完成", "timeout_ms": 0})


def test_wait_takes_one_condition(monkeypatch):
    with pytest.raises(UiaError, match="give one condition"):
        uia_actions.ui_wait({"ocr_text": "x", "name": "y"})
    with pytest.raises(UiaError, match="give one condition"):
        uia_actions.ui_wait({"ocr_text": "x", "window": "y"})
    with pytest.raises(UiaError, match="or ocr_text"):
        uia_actions.ui_wait({})

    def broken(params):
        raise triggers.TriggerError("OCR is not installed")
    monkeypatch.setattr(triggers, "Text", broken)
    with pytest.raises(UiaError, match="OCR is not installed"):
        uia_actions.ui_wait({"ocr_text": "x"})


def test_element_wait_reports_ok_and_matched(monkeypatch, fast):
    props = {"name": "完成", "control_type": 50000, "rect": {"left": 0, "top": 0, "right": 5, "bottom": 5}}
    monkeypatch.setattr(uia, "_find_elements", lambda p, n: [(None, props)])
    result = uia_actions.ui_wait({"name": "完成"})
    assert result["ok"] and result["element"]["name"] == "完成"
    assert result["matched"]["kind"] == "element" and result["matched"]["name"] == "完成"


def test_specs_document_the_new_params():
    act = uia_actions.SPECS["ui.act"]
    assert {"find_text", "stale_ok", "role", "action"} <= set(act["optional"]) and not act["required"]
    assert {"ocr_text", "x", "width"} <= set(uia_actions.SPECS["ui.wait"]["optional"])
    assert "snapshot" in uia.SPECS["ui.tree"]["description"]


def test_find_text_menu_item_and_its_text_child_are_one_match(screen, monkeypatch):
    item = El("打开", (1,), ctype=50011, left=0, top=0, width=200, height=30)
    label = El("打开", (2,), ctype=50020, left=30, top=5, width=40, height=20)
    screen += [item, label, El("保存", (3,), ctype=50011, top=40, width=200, height=30)]
    clicked = []
    monkeypatch.setattr(uia_actions, "_click", lambda el, props, params, window=0: clicked.append(el) or "mouse")
    uia_actions.ui_act({"find_text": "打开"})
    assert clicked == [item]


def test_find_text_prefers_control_over_label_beside_it(screen, monkeypatch):
    label = El("用户名", (1,), ctype=50020, left=0, top=0, width=60, height=20)
    box = El("用户名", (2,), ctype=50004, left=70, top=0, width=200, height=20)
    screen += [label, box]
    clicked = []
    monkeypatch.setattr(uia_actions, "_click", lambda el, props, params, window=0: clicked.append(el) or "mouse")
    uia_actions.ui_act({"find_text": "用户名"})
    assert clicked == [box]
