"""rc6 Windows fixes: window aliases by program, find_text roots, invoke lookup,
refs after a click, ui.wait OCR time, BM_CLICK classes, snapshots."""

import threading
import time

import pytest

from musegadget import marks, ocr, winalias
from musegadget.platforms.windows import uia, uia_actions, winmgr
from musegadget.platforms.windows.uia import UiaError


def win(hwnd, title, exe="", foreground=False):
    return {"hwnd": hwnd, "title": title, "exe": exe, "foreground": foreground}


CHROME = win(1, "New Tab - Google Chrome", "chrome.exe", foreground=True)
EDGE = win(2, "Bing - Microsoft\u200b Edge", "msedge.exe")
WXWORK = win(3, "企业微信", "WXWork.exe", foreground=True)
WECHAT = win(4, "微信", "Weixin.exe")
NPP = win(5, "new 1 - Notepad++", "notepad++.exe", foreground=True)
NOTEPAD = win(6, "Untitled - Notepad", "notepad.exe")


def hwnds(windows, query, **kw):
    return [w["hwnd"] for w in winmgr.match_windows(windows, query, **kw)]


# --- 1. specific names are their own program; the program decides ---------------

def test_msedge_with_chrome_in_front_is_edge_only():
    for query in ("msedge", "msedge.exe", "Edge", "Microsoft Edge", "edge"):
        assert hwnds([CHROME, EDGE], query) == [2], query
    assert hwnds([CHROME], "msedge") == [] and hwnds([CHROME], "Edge") == []
    for query in ("chrome", "Chrome", "Google Chrome"):
        assert hwnds([CHROME, EDGE], query) == [1], query
    assert hwnds([EDGE], "Chrome") == []


def test_generic_browser_words_are_the_whole_family():
    for query in ("浏览器", "Browser", "browser"):
        assert hwnds([EDGE, CHROME, NOTEPAD], query) == [1, 2], query
    names, programs = winalias.expand("msedge")
    assert "chrome" not in programs and "google chrome" not in names
    assert "chrome" in winalias.expand("浏览器")[1]


def test_wechat_never_matches_wxwork():
    assert hwnds([WXWORK, WECHAT], "微信") == [4]
    assert hwnds([WXWORK], "微信") == []
    assert hwnds([WXWORK, WECHAT], "企业微信") == [3]
    # A WeChat window titled after the chat: found by its program.
    assert hwnds([WXWORK, win(7, "文件传输助手", "WeChat.exe")], "微信") == [7]
    # No process known: the longer name 企业微信 does not count as 微信.
    titles = [{"hwnd": 8, "title": "企业微信", "foreground": True}, {"hwnd": 9, "title": "微信"}]
    assert hwnds(titles, "微信") == [9]
    assert not winalias.matches("微信", "企业微信")
    assert not winalias.matches("微信", "企业微信", "WXWork.exe")
    assert winalias.matches("微信", "微信", "Weixin.exe")


def test_notepad_never_matches_notepad_plus_plus():
    assert hwnds([NPP, NOTEPAD], "记事本") == [6]
    assert hwnds([NPP, NOTEPAD], "Notepad") == [6]
    assert hwnds([NPP], "记事本") == [] and hwnds([NPP], "notepad") == []
    assert hwnds([NPP, NOTEPAD], "Notepad++") == [5]
    assert hwnds([NPP, NOTEPAD], "notepad++.exe") == [5]
    assert not winalias.matches("记事本", "new 1 - Notepad++")      # no process either
    assert winalias.matches("记事本", "无标题 - 记事本", "notepad.exe")


def test_unknown_or_host_process_still_matches_by_title():
    # UWP apps live in ApplicationFrameHost.exe: the title decides.
    calc = win(10, "Calculator", "ApplicationFrameHost.exe")
    assert hwnds([calc], "计算器") == [10]
    # A query that is no alias is a plain title substring as before.
    assert hwnds([CHROME, EDGE], "Bing") == [2]
    assert hwnds([CHROME, EDGE], "nothing") == []


def test_ui_window_close_msedge_closes_edge(monkeypatch):
    monkeypatch.setattr(winmgr, "list_windows", lambda: [CHROME, EDGE])
    assert winmgr.find_window({"title": "msedge"})["hwnd"] == 2
    assert winmgr.find_window({"window": "Edge"})["hwnd"] == 2


# --- 2. find_text: the searched window is no candidate ---------------------------

def _props(name, control_type, rect, rid, **extra):
    left, top, right, bottom = rect
    return {"name": name, "control_type": control_type, "automation_id": "", "class_name": "",
            "rect": {"left": left, "top": top, "right": right, "bottom": bottom},
            "enabled": True, "offscreen": False, "hwnd": 0, "process_id": 1,
            "runtime_id": rid, **extra}


def test_find_text_skips_the_window_searched(monkeypatch):
    window = _props("设置", 50032, (0, 0, 800, 600), (1,), search_root=True)
    button = _props("设置", 50000, (10, 10, 90, 40), (2,))
    monkeypatch.setattr(uia, "_find_elements", lambda search, limit: [("w", window), ("b", button)])
    monkeypatch.setattr(uia, "_window_hwnd", lambda params: 0)
    element, props, _ref = uia_actions._by_text("设置", {})
    assert element == "b" and props is button


def test_outermost_keeps_controls_inside_a_same_named_container():
    pane = ("p", _props("播放", 50033, (0, 0, 500, 500), (1,)))
    button = ("b", _props("播放", 50000, (10, 10, 90, 40), (2,)))
    label = ("t", _props("播放", 50020, (20, 15, 80, 35), (3,)))
    assert uia_actions._outermost([pane, button, label]) == [pane, button]
    for container in (50032, 50026, 50030, 50037):
        outer = ("o", _props("播放", container, (0, 0, 500, 500), (4,)))
        assert button in uia_actions._outermost([outer, button])


def test_scan_marks_each_search_root(monkeypatch):
    monkeypatch.setattr(uia, "_candidates", lambda root, *a: [(root, False), (root + "-child", False)])
    monkeypatch.setattr(uia, "read", lambda element, cached: {"runtime_id": (element,), "name": element})
    out = list(uia._scan([("r1", 0), ("r2", 7)], None, None, None, False))
    assert [(p["name"], bool(p.get("search_root"))) for _e, _pop, p in out] == \
        [("r1", True), ("r1-child", False), ("r2", True), ("r2-child", False)]


# --- 3. invoke: a cheap lookup with its own deadline ------------------------------

class _Point:
    def __init__(self, x, y):
        self.x, self.y = x, y


class _Module:
    tagPOINT = _Point


class _El:
    def __init__(self, rid, parent=None):
        self.rid, self.parent = rid, parent

    def GetCurrentPropertyValue(self, prop):
        return self.rid


def test_refind_uses_the_point_then_findfirst_never_a_full_scan(monkeypatch):
    wanted = _El((7, 8))
    inner = _El((9,), parent=wanted)
    calls = []

    class Walker:
        def GetParentElement(self, element):
            return element.parent

    class Root:
        def FindFirst(self, scope, condition):
            calls.append(("FindFirst", condition))
            return wanted

    class Automation:
        ControlViewWalker = Walker()
        point_hit = inner

        def ElementFromPoint(self, point):
            calls.append(("point", point.x, point.y))
            return self.point_hit

        def CreatePropertyCondition(self, prop, value):
            return ("id", prop, tuple(value))

        def ElementFromHandle(self, hwnd):
            return Root()
    automation = Automation()
    monkeypatch.setattr(uia, "_load_uia", lambda: (automation, _Module()))
    monkeypatch.setattr(uia, "_candidates", lambda *a: pytest.fail("full scan"))
    props = {"runtime_id": (7, 8), "rect": {"left": 0, "top": 0, "right": 10, "bottom": 20}}
    assert uia.refind(props, [5]) is wanted and calls == [("point", 5, 10)]
    automation.point_hit = _El((1,))            # something else under its center now
    calls.clear()
    assert uia.refind(props, [5]) is wanted
    assert calls[-1] == ("FindFirst", ("id", uia.PROP_RUNTIME_ID, (7, 8)))


def test_refind_scan_fallback_stops_at_its_deadline(monkeypatch):
    class Automation:
        def ElementFromHandle(self, hwnd):
            return "root"

    def slow(*a):
        for i in range(1000):
            time.sleep(0.01)
            yield _El((i,)), False
    monkeypatch.setattr(uia, "_load_uia", lambda: (Automation(), None))
    monkeypatch.setattr(uia, "_candidates", slow)
    started = time.monotonic()
    assert uia.refind({"runtime_id": (99999,)}, [1], timeout_s=0.1) is None
    assert time.monotonic() - started < 1


def _invoke_props():
    return {"runtime_id": (1, 2), "hwnd": 0, "class_name": "", "control_type": 50000,
            "rect": {"left": 0, "top": 0, "right": 10, "bottom": 10}, "name": "OK",
            "automation_id": "", "enabled": True, "offscreen": False}


def test_invoke_lookup_timeout_says_not_clicked_and_never_clicks_late(monkeypatch):
    release, invoked = threading.Event(), []

    class Pattern:
        def Invoke(self):
            invoked.append(True)

    def refind(props, windows, timeout_s=None):
        release.wait(2)
        return None
    monkeypatch.setattr(uia_actions, "_need", lambda *a: Pattern())
    monkeypatch.setattr(uia, "refind", refind)
    monkeypatch.setattr(uia, "com_thread_setup", lambda: None)
    monkeypatch.setattr(uia_actions.winmgr, "window_at", lambda x, y: 0x700)
    monkeypatch.setattr(uia_actions, "REFIND_TIMEOUT_S", 0.05)
    monkeypatch.setattr(uia_actions, "INVOKE_TIMEOUT_S", 0.05)
    with pytest.raises(UiaError, match="NOT clicked") as err:
        uia_actions._invoke("el", _invoke_props())
    assert "most likely" not in str(err.value)
    release.set()
    time.sleep(0.1)
    assert invoked == []


def test_invoke_that_hangs_after_the_lookup_most_likely_happened(monkeypatch):
    gate = threading.Event()

    class Pattern:
        def Invoke(self):
            gate.wait(2)
    monkeypatch.setattr(uia_actions, "_need", lambda *a: Pattern())
    monkeypatch.setattr(uia, "refind", lambda props, windows, timeout_s=None: "fresh")
    monkeypatch.setattr(uia, "com_thread_setup", lambda: None)
    monkeypatch.setattr(uia_actions.winmgr, "window_at", lambda x, y: 0x700)
    monkeypatch.setattr(uia_actions, "REFIND_TIMEOUT_S", 0.05)
    monkeypatch.setattr(uia_actions, "INVOKE_TIMEOUT_S", 0.05)
    try:
        with pytest.raises(UiaError, match="most likely happened"):
            uia_actions._invoke("el", _invoke_props())
    finally:
        gate.set()


# --- 4. a ref after our own click is not stale ------------------------------------

@pytest.fixture
def ref_setup(monkeypatch):
    play = _props("播放", 50000, (10, 10, 90, 40), (55, 1))
    ref = uia.remember(play, 0)
    state = {"live": dict(play)}
    monkeypatch.setattr(uia, "resolve", lambda r: ("el", state["live"], None))
    monkeypatch.setattr(uia_actions, "_click", lambda *a, **k: "invoke")
    monkeypatch.setattr(uia_actions, "_unstick", lambda result: None)
    monkeypatch.setattr(uia_actions.winmgr, "remember_target", lambda hwnd: None)
    monkeypatch.setattr(uia_actions.winmgr, "window_at", lambda x, y: 0)
    return ref, play, state


def test_click_then_reread_keeps_the_ref_fresh(monkeypatch, ref_setup):
    ref, play, state = ref_setup
    pause = {**play, "name": "暂停"}
    monkeypatch.setattr(uia_actions, "_reread", lambda props, window=0: pause)
    uia_actions.ui_act({"action": "click", "ref": ref})
    state["live"] = pause
    assert uia_actions.ui_act({"action": "click", "ref": ref})["method"] == "invoke"


def test_click_unreadable_after_marks_the_ref_acted_once(monkeypatch, ref_setup):
    ref, play, state = ref_setup
    monkeypatch.setattr(uia_actions, "_reread", lambda props, window=0: None)
    uia_actions.ui_act({"action": "click", "ref": ref})
    state["live"] = {**play, "name": "暂停", "rect": {"left": 40, "top": 10, "right": 120, "bottom": 40}}
    monkeypatch.setattr(uia_actions, "_click", lambda *a, **k: "mouse")
    monkeypatch.setattr(uia_actions, "_reread", lambda props, window=0: props)   # readable now
    assert uia_actions.ui_act({"action": "click", "ref": ref})["method"] == "mouse"
    # A change nobody's action explains is still refused.
    state["live"] = {**play, "name": "下载"}
    with pytest.raises(UiaError, match="stale"):
        uia_actions.ui_act({"action": "click", "ref": ref})


def test_acted_mark_still_refuses_a_new_role():
    play = _props("播放", 50000, (10, 10, 90, 40), (56, 1))
    ref = uia.remember(play, 0)
    uia.acted(ref, None, play, fresh=False)
    with pytest.raises(UiaError, match="role"):
        uia.check_fresh(ref, {**play, "control_type": 50004, "name": "x"})


def test_ref_point_marks_the_ref_acted(monkeypatch):
    play = _props("播放", 50000, (10, 10, 90, 40), (57, 1))
    ref = uia.remember(play, 0)
    live = {"props": play}
    monkeypatch.setattr(uia, "resolve", lambda r: ("el", live["props"], None))
    assert uia.ref_point(ref) == (50, 25)
    live["props"] = {**play, "name": "暂停"}       # input.mouse clicked it
    assert uia.ref_point(ref) == (50, 25)


# --- 5. ui.wait ocr_text: time for a whole OCR read ---------------------------------

def test_wait_command_timeout_covers_an_ocr_read():
    assert uia_actions.SPECS["ui.wait"]["timeout_ms"] == \
        uia_actions.MAX_WAIT_MS + int((ocr.READ_BUDGET_S + 5) * 1000)


def test_wait_caps_ocr_reads_by_the_time_left(monkeypatch):
    caps = []
    real = ocr.read_until

    def record(until):
        caps.append(until - time.monotonic())
        return real(until)
    monkeypatch.setattr(ocr, "read_until", record)
    budget = []
    monkeypatch.setattr(uia_actions, "wait_condition",
                        lambda params: ("text", "text 'x' (OCR)",
                                        lambda: budget.append(ocr._remaining()) or [{"text": "x"}], 0))
    assert uia_actions.ui_wait({"ocr_text": "x", "timeout_ms": 2000})["ok"]
    assert len(caps) == 1 and 2 + ocr.READ_BUDGET_S - 1 < caps[0] <= 2 + ocr.READ_BUDGET_S
    assert budget and budget[0] <= ocr.READ_BUDGET_S


# --- 6. BM_CLICK only to real buttons ----------------------------------------------

def test_only_real_button_classes_are_posted(monkeypatch):
    monkeypatch.setattr(uia_actions, "_need", lambda *a: type("P", (), {"Invoke": lambda s: None})())
    posted = []

    def post(hwnd, message):
        posted.append(hwnd)
        return True
    for name in ("TrayShowDesktopButtonWClass", "Start", "ToolbarWindow32", "MSTaskSwWClass"):
        assert uia_actions._invoke("el", {"hwnd": 9, "class_name": name}, post=post,
                                   real_class=lambda h: "") == "invoke", name
    assert posted == []
    assert uia_actions._invoke("el", {"hwnd": 9, "class_name": "MyFancyButton"}, post=post,
                               real_class=lambda h: "Button") == "invoke (posted)"
    for name in ("button", "WindowsForms10.BUTTON.app.0.2bf8098_r6_ad1", "TButton",
                 "ThunderCommandButton", "ThunderRT6CommandButton"):
        assert uia_actions.is_button_class(name), name
    assert not uia_actions.is_button_class("TrayShowDesktopButtonWClass")


# --- 10. ui.wait class_name / inside_class ------------------------------------------

def test_wait_takes_class_name_and_narrowing(monkeypatch):
    seen = []

    def find(params, limit):
        seen.append(dict(params))
        return [(None, _props("", 50033, (0, 0, 10, 10), (3,), class_name="Chrome_WidgetWin_1"))]
    monkeypatch.setattr(uia, "_find_elements", find)
    result = uia_actions.ui_wait({"class_name": "Chrome_WidgetWin", "inside_class": "Root"})
    assert result["ok"] and result["element"]["class_name"] == "Chrome_WidgetWin_1"
    assert seen[0]["class_name"] == "Chrome_WidgetWin" and seen[0]["inside_class"] == "Root"
    monkeypatch.setattr(uia, "_find_elements", lambda params, limit: [])
    gone = uia_actions.ui_wait({"class_name": "X", "not_inside_class": "Y", "gone": True})
    assert gone["matched"] == {"kind": "element", "class_name": "X", "not_inside_class": "Y"}
    with pytest.raises(UiaError, match="narrow an element"):
        uia_actions.ui_wait({"inside_class": "Root"})


# --- 11. refs belong to this command's snapshot -------------------------------------

def test_marks_refs_get_a_new_snapshot(monkeypatch):
    from PIL import Image
    old = uia.new_snapshot()
    button = _props("OK", 50000, (10, 10, 60, 40), (77, 1))
    monkeypatch.setattr(uia, "_find_elements", lambda *a, **k: [("b", button)])
    monkeypatch.setattr(uia, "_window_hwnd", lambda query: 0)
    legend, _note = marks.mark(Image.new("RGB", (100, 100)),
                               {"left": 0, "top": 0, "width": 100, "height": 100}, {})
    assert legend and uia.snapshot_of(legend[0]["ref"]) > old


def test_hover_refs_get_a_new_snapshot(monkeypatch):
    old = uia.new_snapshot()
    props = _props("游戏中心", 50000, (0, 0, 10, 10), (78, 1), hwnd=5)
    monkeypatch.setattr(uia, "_find_one", lambda params: ("el", props))
    monkeypatch.setattr(uia_actions.winmgr, "root_window", lambda hwnd: 50)
    monkeypatch.setattr(uia, "census", lambda window: {})
    monkeypatch.setattr(uia_actions.raw_input, "send_mouse", lambda *a: None)
    monkeypatch.setattr(uia_actions.time, "sleep", lambda s: None)
    shown = _props("下载", 50011, (0, 20, 50, 40), (79, 1))
    monkeypatch.setattr(uia, "appeared",
                        lambda before, window: ([{"ref": uia.remember(shown, window)}], 1))
    result = uia_actions.ui_act({"action": "hover", "name": "游戏中心"})
    assert result["appeared_snapshot"] > old
    assert uia.snapshot_of(result["appeared"][0]["ref"]) == result["appeared_snapshot"]


def test_a_title_substring_still_counts_unless_the_program_is_a_rival():
    tab = win(11, "Settings - Google Chrome", "chrome.exe")
    assert hwnds([tab], "Settings") == [11]            # Chrome is no rival of Windows Settings
    edge_tab = win(12, "Edge cases - Google Chrome", "chrome.exe", foreground=True)
    assert hwnds([edge_tab, EDGE], "Edge") == [2]      # but it is Edge's
    assert hwnds([edge_tab], "Edge") == []
