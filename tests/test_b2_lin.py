"""Batch 2, Linux side: AT-SPI ref snapshots / stale refs, ui.wait window and
ocr_text, ui.act find_text."""
from types import SimpleNamespace

import pytest

from musegadget.platforms.linux import xatspi
from musegadget.platforms.linux.xsession import XError


class FakeState:
    def __init__(self, values):
        self.values = set(values)

    def contains(self, state):
        return state in self.values


class FakeText:
    def __init__(self, text):
        self.text = text
        self.characterCount = len(text)

    def getText(self, start, end):
        return self.text[start:end]


class Node:
    def __init__(self, role, name="", children=(), text="", rect=(0, 0, 100, 30),
                 states=("enabled", "showing"), actions=(), description=""):
        self.role, self.name, self.children, self.text = role, name, list(children), text
        self.rect, self.states = rect, FakeState(states)
        self.actions, self.done = list(actions), []
        self.nActions = len(self.actions)
        self.description = description

    @property
    def childCount(self):
        return len(self.children)

    def getRoleName(self):
        return self.role

    def getName(self, *index):
        return self.actions[index[0]] if index else self.name

    def getState(self):
        return self.states

    def getChildAtIndex(self, i):
        return self.children[i]

    def queryText(self):
        if not self.text:
            raise RuntimeError("no text")
        return FakeText(self.text)

    def queryComponent(self):
        return self

    def getExtents(self, _coords):
        x, y, w, h = self.rect
        return SimpleNamespace(x=x, y=y, width=w, height=h)

    def grabFocus(self):
        self.done.append("focus")
        return True

    def queryAction(self):
        if not self.actions:
            raise NotImplementedError
        return self

    def doAction(self, i):
        self.done.append(self.actions[i])
        return True

    def queryEditableText(self):
        return self

    def setTextContents(self, text):
        self.text = text
        self.done.append(("set", text))
        return True


class FakeAtspi:
    STATE_ENABLED = "enabled"
    STATE_SHOWING = "showing"
    STATE_VISIBLE = "visible"
    STATE_FOCUSED = "focused"
    STATE_ACTIVE = "active"
    DESKTOP_COORDS = 0


def desktop_with(*nodes):
    frame = Node("frame", "Main window", children=list(nodes), rect=(0, 0, 500, 300),
                 states=("enabled", "showing", "active"))
    return Node("desktop", "desktop", children=[Node("application", "App", children=[frame])]), frame


@pytest.fixture
def no_x(monkeypatch):
    sent = []
    from musegadget.platforms.linux import xinput
    monkeypatch.setattr(xatspi, "_x_input", lambda fn: fn("d"))
    monkeypatch.setattr(xinput, "_move", lambda d, x, y: sent.append(("move", x, y)))
    monkeypatch.setattr(xinput, "_click", lambda d, b, c: sent.append(("click", b)))
    monkeypatch.setattr(xinput, "HOVER_S", 0)
    return sent


# --- 1. snapshot / stale refs ---------------------------------------------------------

def test_tree_find_element_at_carry_a_rising_snapshot(monkeypatch):
    ok = Node("push button", "OK", rect=(10, 10, 40, 20))
    desktop, _frame = desktop_with(ok)
    monkeypatch.setattr(xatspi, "_api", lambda: (FakeAtspi, desktop))
    a = xatspi.find({"window": "Main", "name": "OK"})["snapshot"]
    b = xatspi.tree({"window": "Main"})["snapshot"]
    c = xatspi.element_at({"x": 20, "y": 15, "window": "Main"})["snapshot"]
    assert isinstance(a, int) and a < b < c


def test_act_refuses_a_ref_whose_text_changed(monkeypatch, no_x):
    ok = Node("push button", "确定", rect=(10, 10, 40, 20), actions=["click"])
    desktop, _frame = desktop_with(ok)
    monkeypatch.setattr(xatspi, "_api", lambda: (FakeAtspi, desktop))
    found = xatspi.find({"window": "Main", "name": "确定"})
    ref, snap = found["elements"][0]["ref"], found["snapshot"]
    ok.name = "取消"
    with pytest.raises(XError) as err:
        xatspi.act({"action": "click", "ref": ref})
    msg = str(err.value)
    assert f"ref {ref} is stale (snapshot {snap})" in msg and '"确定"->"取消"' in msg
    assert "ui.find again" in msg and ok.done == []
    out = xatspi.act({"action": "click", "ref": ref, "stale_ok": True})
    assert ok.done == ["click"] and out["snapshot"] == snap
    # the ref now remembers the live state: no longer stale
    xatspi.act({"action": "click", "ref": ref})
    assert ok.done == ["click", "click"]


def test_act_refuses_a_moved_ref_but_tolerates_small_moves(monkeypatch, no_x):
    ok = Node("push button", "OK", rect=(10, 10, 40, 20), actions=["click"])
    desktop, _frame = desktop_with(ok)
    monkeypatch.setattr(xatspi, "_api", lambda: (FakeAtspi, desktop))
    ref = xatspi.find({"window": "Main", "name": "OK"})["elements"][0]["ref"]
    ok.rect = (15, 12, 44, 20)          # 5 px, 4 px wider: fine
    xatspi.act({"action": "click", "ref": ref})
    ok.rect = (55, 12, 44, 20)          # 40 px
    with pytest.raises(XError, match="moved 40 px"):
        xatspi.act({"action": "click", "ref": ref})
    ok.rect = (15, 12, 80, 20)
    with pytest.raises(XError, match="resized 36 px"):
        xatspi.act({"action": "click", "ref": ref})


def test_ref_pointing_at_a_different_element_after_reorder_is_stale(monkeypatch, no_x):
    a = Node("push button", "A", rect=(0, 0, 40, 20), actions=["click"])
    b = Node("push button", "B", rect=(0, 50, 40, 20), actions=["click"])
    desktop, frame = desktop_with(a, b)
    monkeypatch.setattr(xatspi, "_api", lambda: (FakeAtspi, desktop))
    ref = xatspi.find({"window": "Main", "name": "A", "exact": True})["elements"][0]["ref"]
    frame.children.reverse()            # same path now leads to B
    with pytest.raises(XError, match='name "A"->"B"'):
        xatspi.act({"action": "click", "ref": ref})
    assert a.done == b.done == []


def test_gone_ref_keeps_the_gone_error(monkeypatch, no_x):
    ok = Node("push button", "OK", actions=["click"])
    desktop, frame = desktop_with(ok)
    monkeypatch.setattr(xatspi, "_api", lambda: (FakeAtspi, desktop))
    ref = xatspi.find({"window": "Main", "name": "OK"})["elements"][0]["ref"]
    frame.children.clear()
    with pytest.raises(XError, match="is gone"):
        xatspi.act({"action": "click", "ref": ref})


def test_set_text_is_not_stale_from_its_own_typing(monkeypatch, no_x):
    entry = Node("text", "Name", text="old", rect=(0, 0, 100, 20))
    desktop, _frame = desktop_with(entry)
    monkeypatch.setattr(xatspi, "_api", lambda: (FakeAtspi, desktop))
    ref = xatspi.find({"window": "Main", "name": "Name"})["elements"][0]["ref"]
    entry.text = "changed elsewhere"
    xatspi.act({"action": "set_text", "ref": ref, "text": "new"})    # text not compared
    assert entry.text == "new"
    xatspi.act({"action": "focus", "ref": ref})                       # remembered "new"
    entry.text = "other"            # a field's text is never compared (as on Windows)
    xatspi.act({"action": "focus", "ref": ref})


def test_read_only_uses_of_a_changed_ref_do_not_refuse(monkeypatch):
    ok = Node("push button", "OK", text="OK")
    desktop, frame = desktop_with(ok)
    monkeypatch.setattr(xatspi, "_api", lambda: (FakeAtspi, desktop))
    ref = xatspi.find({"window": "Main", "name": "OK"})["elements"][0]["ref"]
    ok.name, ok.text, ok.rect = "Done", "Done", (200, 200, 50, 50)
    assert xatspi.act({"action": "get_text", "ref": ref})["text"] == "Done"
    assert xatspi.tree({"ref": ref})["element"]["name"] == "Done"


def test_steps_ref_is_checked_for_staleness(monkeypatch):
    from musegadget import sequence
    from musegadget.platforms.linux import xsteps
    from musegadget.raw_input import InputError
    ok = Node("push button", "OK", rect=(10, 10, 40, 20))
    desktop, _frame = desktop_with(ok)
    monkeypatch.setattr(xatspi, "_api", lambda: (FakeAtspi, desktop))
    ref = xatspi.find({"window": "Main", "name": "OK"})["elements"][0]["ref"]
    assert xatspi.ref_point(ref) == (30, 20)
    ok.rect = (100, 10, 40, 20)
    with pytest.raises(XError, match="stale"):
        xatspi.ref_point(ref)
    assert xatspi.ref_point(ref, stale_ok=True) == (120, 20)
    assert xatspi.ref_point(ref) == (120, 20)          # remembered after use
    ok.name = "Gone soon"
    runner = xsteps.XRunner(send_mouse_=lambda *a, **k: None, check_window_=lambda w: None,
                            x=lambda fn: None, sleep=lambda s: None)
    with pytest.raises(InputError, match="stale"):
        runner.run(sequence.parse_steps([{"do": "click", "ref": ref}]))


# --- 3. find_text ---------------------------------------------------------------------

def test_find_text_acts_on_the_single_visible_match(monkeypatch, no_x):
    save = Node("push button", "Save file", rect=(10, 10, 40, 20), actions=["click"])
    other = Node("push button", "Open", rect=(10, 40, 40, 20), actions=["click"])
    desktop, _frame = desktop_with(save, other)
    monkeypatch.setattr(xatspi, "_api", lambda: (FakeAtspi, desktop))
    out = xatspi.act({"action": "click", "find_text": "save"})
    assert save.done == ["click"] and out["matched_by"] == "find_text" and "snapshot" in out
    out = xatspi.act({"find_text": "OPEN"})                # action defaults to click
    assert other.done == ["click"]


def test_find_text_prefers_one_exact_match_and_matches_description(monkeypatch, no_x):
    ok = Node("push button", "OK", rect=(10, 10, 40, 20), actions=["click"])
    ok_all = Node("push button", "OK to all", rect=(10, 40, 40, 20), actions=["click"])
    gear = Node("push button", "", description="Settings", rect=(10, 80, 20, 20), actions=["click"])
    desktop, _frame = desktop_with(ok, ok_all, gear)
    monkeypatch.setattr(xatspi, "_api", lambda: (FakeAtspi, desktop))
    xatspi.act({"action": "click", "find_text": "ok"})
    assert ok.done == ["click"] and ok_all.done == []
    xatspi.act({"action": "click", "find_text": "setting"})
    assert gear.done == ["click"]


def test_find_text_keeps_a_button_over_its_own_label(monkeypatch, no_x):
    label = Node("label", "Apply", rect=(12, 12, 30, 15))
    button = Node("push button", "Apply", children=[label], rect=(10, 10, 40, 20), actions=["click"])
    desktop, _frame = desktop_with(button)
    monkeypatch.setattr(xatspi, "_api", lambda: (FakeAtspi, desktop))
    xatspi.act({"action": "click", "find_text": "apply"})
    assert button.done == ["click"]


def test_find_text_errors_list_candidates_or_offscreen(monkeypatch, no_x):
    nodes = [Node("push button", f"Item {i}", rect=(0, i * 30, 40, 20)) for i in range(7)]
    hidden = Node("push button", "Hidden thing", states=("enabled",))
    desktop, _frame = desktop_with(*nodes, hidden)
    monkeypatch.setattr(xatspi, "_api", lambda: (FakeAtspi, desktop))
    with pytest.raises(XError) as err:
        xatspi.act({"action": "click", "find_text": "item"})
    msg = str(err.value)
    assert msg.startswith("7 visible elements match 'item'") and msg.count("ref ") == 5
    assert "push button" in msg and "at 0,0 40x20" in msg
    with pytest.raises(XError, match="no visible element with text 'hidden'; 1 match is offscreen; scroll first"):
        xatspi.act({"action": "click", "find_text": "hidden"})
    with pytest.raises(XError, match="no visible element with text 'nothing'"):
        xatspi.act({"action": "click", "find_text": "nothing"})
    with pytest.raises(XError, match="not both"):
        xatspi.act({"action": "click", "find_text": "item", "ref": 3})


def test_find_text_role_filter(monkeypatch, no_x):
    link = Node("link", "Help", rect=(0, 0, 40, 20), actions=["jump"])
    button = Node("push button", "Help", rect=(0, 40, 40, 20), actions=["click"])
    desktop, _frame = desktop_with(link, button)
    monkeypatch.setattr(xatspi, "_api", lambda: (FakeAtspi, desktop))
    xatspi.act({"action": "click", "find_text": "help", "role": "button"})
    assert button.done == ["click"] and link.done == []


def test_offscreen_flag_on_linux_nodes(monkeypatch):
    hidden = Node("push button", "Far", states=("enabled",))
    desktop, _frame = desktop_with(hidden)
    monkeypatch.setattr(xatspi, "_api", lambda: (FakeAtspi, desktop))
    assert xatspi.find({"window": "Main", "name": "Far"})["elements"] == []
    shown = xatspi.find({"window": "Main", "name": "Far", "include_offscreen": True})
    assert shown["elements"][0]["offscreen"] is True


# --- 2. ui.wait -----------------------------------------------------------------------

class Clock:
    def __init__(self):
        self.t, self.sleeps = 0.0, []

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.sleeps.append(s)
        self.t += s


def test_wait_for_a_window_and_for_it_to_go(monkeypatch):
    from musegadget.platforms.linux import xwindows
    shown = []
    monkeypatch.setattr(xwindows, "windows", lambda p: {"windows": list(shown)})
    clock = Clock()

    def sleep(s):
        clock.sleep(s)
        if clock.t >= 0.5 and not shown:
            shown.append({"id": 7, "title": "Untitled - Text Editor", "exe": "gedit",
                          "foreground": True, "state": "normal",
                          "rect": {"left": 0, "top": 0, "width": 100, "height": 50}})
    out = xatspi.wait({"window": "text editor"}, clock=clock, sleep=sleep)
    assert out["ok"] is True and out["matched"]["kind"] == "window"
    assert out["matched"]["title"] == out["window"]["title"] == "Untitled - Text Editor"
    assert out["waited_ms"] >= 500 and out["gone"] is False
    shown.clear()
    out = xatspi.wait({"window": "text editor", "gone": True}, clock=clock, sleep=clock.sleep)
    assert out["matched"] == {"kind": "window", "window": "text editor"}
    assert out["gone"] is True and out["was_present"] is False
    with pytest.raises(XError, match="timed out after .* window {'window': 'nope'} to appear"):
        xatspi.wait({"window": "nope", "timeout_ms": 1000}, clock=clock, sleep=clock.sleep)


def test_wait_window_uses_winalias_when_present(monkeypatch):
    from musegadget.platforms.linux import xwindows
    monkeypatch.setattr(xwindows, "windows", lambda p: {"windows": [
        {"id": 1, "title": "Untitled - Notepad", "exe": "notepad", "foreground": False, "rect": None}]})
    out = xatspi.wait({"window": "记事本"}, clock=Clock(), sleep=lambda s: None)
    assert out["window"]["id"] == 1


def test_wait_for_ocr_text_polls_at_most_once_a_second(monkeypatch):
    from musegadget import ocr
    reads = []

    def read_area(area):
        reads.append(area)
        text = "Download  COMPLETE" if len(reads) >= 3 else "Downloading..."
        return [{"text": text, "words": [{"text": w, "rect": {"left": 0, "top": 0, "width": 10, "height": 10}}
                                         for w in text.split()]}], {}
    monkeypatch.setattr(ocr, "read_area", read_area)
    clock = Clock()
    out = xatspi.wait({"ocr_text": "download complete", "x": 10, "y": 20, "width": 300, "height": 40},
                      clock=clock, sleep=clock.sleep)
    assert out["ok"] and out["matched"]["kind"] == "text"
    assert out["matched"]["text"] == out["text"]["text"] == "Download  COMPLETE"
    assert reads[0] == {"x": 10, "y": 20, "width": 300, "height": 40}
    assert all(s >= 1.0 for s in clock.sleeps) and len(clock.sleeps) == 2
    out = xatspi.wait({"ocr_text": "downloading", "gone": True}, clock=clock, sleep=clock.sleep)
    assert out["gone"] is True and out["matched"] == {"kind": "text", "ocr_text": "downloading"}
    assert reads[-1] == {}


def test_wait_ocr_not_installed_is_a_clear_error(monkeypatch):
    from musegadget import ocr
    monkeypatch.setattr(ocr, "read_area", lambda a: (_ for _ in ()).throw(ocr.OcrError("OCR is not installed")))
    with pytest.raises(XError, match="OCR is not installed"):
        xatspi.wait({"ocr_text": "x"}, clock=Clock(), sleep=lambda s: None)


def test_wait_needs_exactly_one_condition():
    for params in ({}, {"name": "a", "ocr_text": "b"}, {"window": "w", "ocr_text": "b"}):
        with pytest.raises(XError, match="exactly one condition"):
            xatspi.wait(params)
    with pytest.raises(XError, match="non-empty"):
        xatspi.wait({"ocr_text": "  "})


def test_wait_element_inside_a_window_that_opens_later(monkeypatch):
    ok = Node("push button", "OK")
    app = Node("application", "App", children=[])
    desktop = Node("desktop", "desktop", children=[app])
    monkeypatch.setattr(xatspi, "_api", lambda: (FakeAtspi, desktop))
    clock = Clock()

    def sleep(s):
        clock.sleep(s)
        if not app.children:
            app.children.append(Node("frame", "Dialog", children=[ok], states=("showing", "active")))
    out = xatspi.wait({"window": "Dialog", "name": "OK"}, clock=clock, sleep=sleep)
    assert out["matched"]["kind"] == "element" and out["matched"]["name"] == "OK"
    assert out["element"]["ref"] and out["matched"]["ref"] == out["element"]["ref"]
    app.children[0].children.clear()
    out = xatspi.wait({"window": "Dialog", "name": "OK", "gone": True}, clock=clock, sleep=clock.sleep)
    assert out["matched"] == {"kind": "element", "name": "OK", "window": "Dialog"}
    assert out["gone"] is True and out["was_present"] is False
