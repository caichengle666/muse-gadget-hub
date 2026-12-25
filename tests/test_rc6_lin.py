"""rc6, Linux side: window matching by select/program name, ui.wait result shape
as on Windows, editable text not stale, find_text label vs control, input.mouse
ref/to_ref/stale_ok, ui.act top-level ref, find_text/ui.wait parameter edges,
wait steps capped at the run limit, Windows wording."""
import pytest

from musegadget.platforms.linux import xatspi
from musegadget.platforms.linux.xsession import XError

from tests.test_b2_lin import Clock, FakeAtspi, Node, desktop_with, no_x  # noqa: F401


def frames_desktop(*apps):
    """apps: (application name, [frames])."""
    return Node("desktop", "desktop", children=[Node("application", name, children=list(frames))
                                                 for name, frames in apps])


# --- 1. a plain title match wins over an alias-only one --------------------------------

def test_window_chrome_does_not_pick_an_active_firefox(monkeypatch):
    firefox = Node("frame", "Mozilla Firefox", rect=(0, 0, 500, 300),
                   states=("enabled", "showing", "active"),
                   children=[Node("push button", "In Firefox", rect=(1, 1, 30, 20))])
    chrome = Node("frame", "News - Google Chrome", rect=(0, 0, 500, 300),
                  children=[Node("push button", "In Chrome", rect=(1, 1, 30, 20))])
    desktop = frames_desktop(("Firefox", [firefox]), ("Google Chrome", [chrome]))
    monkeypatch.setattr(xatspi, "_api", lambda: (FakeAtspi, desktop))
    names = [e["name"] for e in xatspi.find({"window": "Chrome"})["elements"]]
    assert "In Chrome" in names and "In Firefox" not in names


def test_windows_like_keeps_only_plain_title_matches(monkeypatch):
    from musegadget.platforms.linux import xwindows
    monkeypatch.setattr(xwindows, "windows", lambda p: {"windows": [
        {"id": 1, "title": "Mozilla Firefox", "exe": "firefox", "foreground": True, "rect": None},
        {"id": 2, "title": "Chrome - Google Chrome", "exe": "chrome", "foreground": False, "rect": None}]})
    assert [w["id"] for w in xatspi._windows_like("Chrome")] == [2]
    assert [w["id"] for w in xatspi._windows_like("1")] == [1]      # an X window id


# --- 8. the program name -------------------------------------------------------------

def test_find_window_by_atspi_application_name(monkeypatch):
    viewer = Node("frame", "report.pdf", rect=(0, 0, 500, 300),
                  children=[Node("push button", "Zoom", rect=(1, 1, 30, 20))])
    files = Node("frame", "Home", rect=(0, 0, 500, 300), states=("enabled", "showing", "active"),
                 children=[Node("push button", "Back", rect=(1, 1, 30, 20))])
    desktop = frames_desktop(("evince", [viewer]), ("org.gnome.Nautilus", [files]))
    monkeypatch.setattr(xatspi, "_api", lambda: (FakeAtspi, desktop))
    assert [e["name"] for e in xatspi.find({"window": "evince", "name": "Zoom"})["elements"]] == ["Zoom"]
    assert [e["name"] for e in xatspi.find({"window": "nautilus", "name": "Back"})["elements"]] == ["Back"]
    with pytest.raises(XError, match="no AT-SPI window titled like 'gimp'"):
        xatspi.find({"window": "gimp"})


def test_wait_window_by_program_name(monkeypatch):
    from musegadget.platforms.linux import xwindows
    monkeypatch.setattr(xwindows, "windows", lambda p: {"windows": [
        {"id": 4, "title": "report.pdf", "exe": "evince", "foreground": False, "state": "normal",
         "rect": {"left": 0, "top": 0, "width": 10, "height": 10}}]})
    out = xatspi.wait({"window": "evince"}, clock=Clock(), sleep=lambda s: None)
    assert out["window"]["id"] == 4 and out["matched"]["kind"] == "window"


def test_xwindows_pick_falls_back_to_the_program():
    from musegadget.platforms.linux import xwindows
    items = [{"id": 1, "title": "report.pdf", "exe": "evince", "foreground": False, "state": "normal"},
             {"id": 2, "title": "Terminal", "exe": "bash", "foreground": True, "state": "normal"}]
    assert xwindows.pick(items, {"title": "evince"})["id"] == 1
    assert xwindows.pick(items, {"title": "report"})["id"] == 1
    with pytest.raises(XError, match="no window titled like"):
        xwindows.pick(items, {"title": "gimp"})


# --- 3. ui.wait result shape ---------------------------------------------------------

def test_wait_element_result_has_the_windows_shape(monkeypatch):
    ok = Node("push button", "OK", rect=(10, 10, 40, 20))
    desktop, _frame = desktop_with(ok)
    monkeypatch.setattr(xatspi, "_api", lambda: (FakeAtspi, desktop))
    out = xatspi.wait({"window": "Main", "name": "OK"}, clock=Clock(), sleep=lambda s: None)
    assert set(out) == {"ok", "waited_ms", "gone", "element", "matched"}
    assert out["matched"] == {"kind": "element", **out["element"]}
    out = xatspi.wait({"window": "Main", "name": "Missing", "gone": True},
                      clock=Clock(), sleep=lambda s: None)
    assert set(out) == {"ok", "waited_ms", "gone", "was_present", "matched"}
    assert out["was_present"] is False


def test_wait_gone_says_it_was_present(monkeypatch):
    ok = Node("push button", "OK", rect=(10, 10, 40, 20))
    desktop, frame = desktop_with(ok)
    monkeypatch.setattr(xatspi, "_api", lambda: (FakeAtspi, desktop))
    clock = Clock()

    def sleep(s):
        clock.sleep(s)
        frame.children.clear()
    out = xatspi.wait({"window": "Main", "role": "push button", "gone": True}, clock=clock, sleep=sleep)
    assert out["was_present"] is True
    assert out["matched"] == {"kind": "element", "role": "push button", "window": "Main"}


def test_wait_ocr_hit_has_text_and_center(monkeypatch):
    from musegadget import ocr
    monkeypatch.setattr(ocr, "read_area", lambda area: ([{"text": "Done", "words": [
        {"text": "Done", "rect": {"left": 10, "top": 20, "width": 40, "height": 10}}]}], {}))
    out = xatspi.wait({"ocr_text": "done"}, clock=Clock(), sleep=lambda s: None)
    assert out["text"]["text"] == "Done" and out["text"]["center"] == {"x": 30, "y": 25}
    assert out["matched"]["kind"] == "text"


# --- 4. editable text is not compared --------------------------------------------------

@pytest.mark.parametrize("role", ["text", "entry", "password text", "terminal", "document web"])
def test_typing_into_a_field_does_not_make_its_ref_stale(monkeypatch, no_x, role):
    field = Node(role, "Field", text="", rect=(10, 10, 100, 20), actions=["click"])
    desktop, _frame = desktop_with(field)
    monkeypatch.setattr(xatspi, "_api", lambda: (FakeAtspi, desktop))
    ref = xatspi.find({"window": "Main", "name": "Field"})["elements"][0]["ref"]
    field.text = "typed by the user"
    xatspi.act({"action": "click", "ref": ref})
    assert xatspi.ref_point(ref) == (60, 20)


def test_editable_state_skips_text_but_labels_still_compare(monkeypatch, no_x):
    class Atspi(FakeAtspi):
        STATE_EDITABLE = "editable"
    cell = Node("table cell", "Cell", text="a", rect=(0, 0, 40, 20), actions=["click"],
                states=("enabled", "showing", "editable"))
    label = Node("push button", "Status", text="idle", rect=(0, 40, 40, 20), actions=["click"])
    desktop, _frame = desktop_with(cell, label)
    monkeypatch.setattr(xatspi, "_api", lambda: (Atspi, desktop))
    cell_ref = xatspi.find({"window": "Main", "name": "Cell"})["elements"][0]["ref"]
    label_ref = xatspi.find({"window": "Main", "name": "Status"})["elements"][0]["ref"]
    cell.text, label.text = "b", "busy"
    xatspi.act({"action": "click", "ref": cell_ref})
    with pytest.raises(XError, match='text "idle"->"busy"'):
        xatspi.act({"action": "click", "ref": label_ref})


# --- 5. two exact matches: the one that is not a label ------------------------------------

def test_find_text_two_exact_matches_keeps_the_control(monkeypatch, no_x):
    label = Node("label", "Password", rect=(10, 10, 60, 20))
    field = Node("password text", "Password", rect=(80, 10, 100, 20), actions=["activate"])
    desktop, _frame = desktop_with(label, field)
    monkeypatch.setattr(xatspi, "_api", lambda: (FakeAtspi, desktop))
    out = xatspi.act({"action": "click", "find_text": "password"})
    assert field.done == ["activate"] and out["element"]["role"] == "password text"


def test_find_text_two_exact_controls_is_still_ambiguous(monkeypatch, no_x):
    a = Node("push button", "OK", rect=(0, 0, 40, 20), actions=["click"])
    b = Node("push button", "OK", rect=(0, 40, 40, 20), actions=["click"])
    desktop, _frame = desktop_with(a, b)
    monkeypatch.setattr(xatspi, "_api", lambda: (FakeAtspi, desktop))
    with pytest.raises(XError, match="2 visible elements match 'ok': ref .*; act on one by ref, "
                                     "or narrow with window/role"):
        xatspi.act({"action": "click", "find_text": "ok"})


# --- 6. input.mouse ref / to_ref / stale_ok ---------------------------------------------

@pytest.fixture
def mouse_env(monkeypatch):
    from musegadget.platforms.linux import xinput, xwindows
    sent = []
    monkeypatch.setattr(xinput.xsession, "run", lambda fn: fn("d"))
    monkeypatch.setattr(xinput, "_move", lambda d, x, y: sent.append(("move", x, y)))
    monkeypatch.setattr(xinput, "_click", lambda d, b, c: sent.append(("click", b)))
    monkeypatch.setattr(xinput, "_drag", lambda d, b, x, y, ex, ey: sent.append(("drag", x, y, ex, ey)))
    monkeypatch.setattr(xinput, "release_modifiers", lambda d: [])
    monkeypatch.setattr(xinput, "_cursor", lambda d: {"x": 0, "y": 0})
    monkeypatch.setattr(xinput, "_screen", lambda d: {})
    monkeypatch.setattr(xinput, "HOVER_S", 0)
    monkeypatch.setattr(xwindows, "remember_at", lambda x, y: None)
    return sent


def test_mouse_clicks_and_drags_by_ref(monkeypatch, mouse_env):
    from musegadget.platforms.linux import xinput
    src = Node("push button", "Src", rect=(10, 10, 40, 20))
    dst = Node("push button", "Dst", rect=(100, 100, 40, 20))
    desktop, _frame = desktop_with(src, dst)
    monkeypatch.setattr(xatspi, "_api", lambda: (FakeAtspi, desktop))
    a = xatspi.find({"window": "Main", "name": "Src"})["elements"][0]["ref"]
    b = xatspi.find({"window": "Main", "name": "Dst"})["elements"][0]["ref"]
    out = xinput.mouse({"ref": a, "check_foreground": False})
    assert (out["x"], out["y"]) == (30, 20) and ("click", 1) in mouse_env
    out = xinput.mouse({"action": "drag", "ref": a, "to_ref": b, "check_foreground": False})
    assert mouse_env[-1] == ("drag", 30, 20, 120, 110)
    src.rect = (200, 10, 40, 20)
    with pytest.raises(XError, match="stale"):
        xinput.mouse({"ref": a, "check_foreground": False})
    out = xinput.mouse({"ref": a, "stale_ok": True, "check_foreground": False})
    assert out["x"] == 220
    with pytest.raises(XError, match="not both"):
        xinput.mouse({"ref": a, "x": 1, "y": 1, "check_foreground": False})
    with pytest.raises(XError, match="only for action=drag"):
        xinput.mouse({"x": 1, "y": 1, "to_ref": b, "check_foreground": False})
    with pytest.raises(XError, match="ref must be a number"):
        xinput.mouse({"ref": "abc", "check_foreground": False})
    assert {"ref", "to_ref", "stale_ok"} <= set(xinput.SPECS["input.mouse"]["optional"])


def test_steps_locate_ref_passes_stale_ok(monkeypatch):
    from musegadget.platforms.linux import xsteps
    from musegadget.raw_input import InputError
    ok = Node("push button", "OK", rect=(10, 10, 40, 20))
    desktop, _frame = desktop_with(ok)
    monkeypatch.setattr(xatspi, "_api", lambda: (FakeAtspi, desktop))
    ref = xatspi.find({"window": "Main", "name": "OK"})["elements"][0]["ref"]
    ok.rect = (100, 10, 40, 20)
    with pytest.raises(InputError, match="stale"):
        xsteps._locate_ref(ref)
    assert xsteps._locate_ref(ref, stale_ok=True) == (120, 20)


# --- 9. ui.act top-level ref -----------------------------------------------------------

def test_act_always_reports_the_ref(monkeypatch, no_x):
    ok = Node("push button", "OK", rect=(10, 10, 40, 20), actions=["click"])
    desktop, _frame = desktop_with(ok)
    monkeypatch.setattr(xatspi, "_api", lambda: (FakeAtspi, desktop))
    ref = xatspi.find({"window": "Main", "name": "OK"})["elements"][0]["ref"]
    out = xatspi.act({"action": "click", "ref": ref})
    assert out["ref"] == ref and out["element"]["ref"] == ref and out["action"] == "click"
    out = xatspi.act({"find_text": "ok"})
    assert out["ref"] == out["element"]["ref"] and out["matched_by"] == "find_text"
    again = xatspi.act({"action": "get_text", "ref": out["ref"]})       # a usable ref
    assert again["text"] == "OK"
    out = xatspi.act({"action": "click", "name": "OK", "window": "Main"})
    assert out["ref"] == out["element"]["ref"]


# --- 12. parameter edges ---------------------------------------------------------------

def test_find_text_takes_control_type_and_empty_is_not_given(monkeypatch, no_x):
    link = Node("link", "Help", rect=(0, 0, 40, 20), actions=["jump"])
    button = Node("push button", "Help", rect=(0, 40, 40, 20), actions=["click"])
    desktop, _frame = desktop_with(link, button)
    monkeypatch.setattr(xatspi, "_api", lambda: (FakeAtspi, desktop))
    xatspi.act({"action": "click", "find_text": "help", "control_type": "link"})
    assert link.done == ["jump"] and button.done == []
    out = xatspi.act({"action": "click", "find_text": "", "name": "Help", "role": "button"})
    assert button.done == ["click"] and "matched_by" not in out


def test_wait_ignores_an_area_without_ocr_text(monkeypatch):
    from musegadget.platforms.linux import xwindows
    monkeypatch.setattr(xwindows, "windows", lambda p: {"windows": [
        {"id": 3, "title": "Editor", "exe": "gedit", "foreground": True, "state": "normal", "rect": None}]})
    out = xatspi.wait({"window": "Editor", "x": 1, "y": 1, "width": 2, "height": 2},
                      clock=Clock(), sleep=lambda s: None)
    assert out["window"]["id"] == 3


def test_wait_ocr_area_in_screenshot_pixels(monkeypatch):
    from musegadget import ocr
    reads = []

    def read_area(area):
        reads.append(area)
        return [{"text": "OK", "words": [{"text": "OK", "rect": {
            "left": 0, "top": 0, "width": 10, "height": 10}}]}], {}
    monkeypatch.setattr(ocr, "read_area", read_area)
    xatspi.wait({"ocr_text": "ok", "x": 10, "y": 20, "width": 100, "height": 50,
                 "scale": 0.5, "origin_x": 100, "origin_y": 200, "zoom": 2},
                clock=Clock(), sleep=lambda s: None)
    assert reads[0] == {"x": 120, "y": 240, "width": 200, "height": 100, "zoom": 2.0}
    for key in ("scale", "origin_x", "origin_y", "zoom", "control_type"):
        assert key in xatspi.SPECS["ui.wait"]["optional"]


# --- core-7. a wait step stops at the run limit ------------------------------------------

def test_wait_step_is_capped_at_the_run_limit(monkeypatch):
    from musegadget import sequence
    from musegadget.platforms.linux import xsteps
    from musegadget.raw_input import InputError
    waits = []
    runner = xsteps.XRunner(send_mouse_=lambda *a, **k: None, check_window_=lambda w: None,
                            x=lambda fn: None, sleep=waits.append)
    monkeypatch.setattr(runner, "_left", lambda: 2.0)
    steps = sequence.parse_steps([{"do": "wait", "ms": 5000}])
    with pytest.raises(InputError, match="ran past"):
        runner.run(steps)
    assert waits == [2.0]
    waits.clear()
    runner.run(sequence.parse_steps([{"do": "wait", "ms": 1000}]))
    assert waits == [1.0]


# --- 11. wording -----------------------------------------------------------------------

def test_stale_wording_matches_windows(monkeypatch, no_x):
    ok = Node("push button", "OK", rect=(10, 10, 40, 20), actions=["click"])
    desktop, _frame = desktop_with(ok)
    monkeypatch.setattr(xatspi, "_api", lambda: (FakeAtspi, desktop))
    ref = xatspi.find({"window": "Main", "name": "OK"})["elements"][0]["ref"]
    ok.role, ok.rect = "toggle button", (10, 10, 80, 20)
    with pytest.raises(XError) as err:
        xatspi.act({"action": "click", "ref": ref})
    msg = str(err.value)
    assert f"ref {ref} is stale (snapshot " in msg and "; run ui.find again" in msg
    assert "role push button->toggle button" in msg and "resized 40 px" in msg
