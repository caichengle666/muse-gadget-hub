"""Linux X11 desktop parity: screen.find_image, trigger element/text, input.sequence expect element/text."""
import os
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image as Picture, ImageDraw

from musegadget import executor, host, imagefind, ocr, refs, sequence, triggers, xatspi, xscreen, xsteps, xwatch
from musegadget.imagefind import ImageError
from musegadget.triggers import TriggerError
from musegadget.xsession import XError

pytestmark = pytest.mark.skipif(os.name == "nt", reason="Linux only")


# --- fakes ----------------------------------------------------------------------------

def icon():
    image = Picture.new("RGB", (32, 32), (240, 240, 240))
    draw = ImageDraw.Draw(image)
    draw.rectangle((4, 4, 27, 27), fill=(200, 30, 30))
    draw.line((4, 4, 27, 27), fill=(20, 20, 20), width=3)
    draw.ellipse((18, 6, 26, 14), fill=(30, 30, 200))
    return image


def screen_with(positions, size=(400, 300)):
    image = Picture.new("RGB", size, (250, 250, 250))
    for x, y in positions:
        image.paste(icon(), (x, y))
    return image


class FakeState:
    def __init__(self, values):
        self.values = set(values)

    def contains(self, state):
        return state in self.values


class FakeNode:
    def __init__(self, role, name="", children=(), rect=(0, 0, 100, 30), states=()):
        self.role, self.name, self.children, self.rect = role, name, list(children), rect
        self.states = FakeState(states)
        self.childCount = len(self.children)

    def getRoleName(self):
        return self.role

    def getState(self):
        return self.states

    def getChildAtIndex(self, i):
        return self.children[i]

    def queryText(self):
        raise RuntimeError("no text interface")

    def queryComponent(self):
        return self

    def getExtents(self, _coords):
        x, y, width, height = self.rect
        return SimpleNamespace(x=x, y=y, width=width, height=height)


class FakeAtspi:
    STATE_ENABLED = "enabled"
    STATE_SHOWING = "showing"
    STATE_VISIBLE = "visible"
    STATE_FOCUSED = "focused"
    STATE_ACTIVE = "active"
    DESKTOP_COORDS = 0


def desktop_with(*buttons):
    nodes = [FakeNode("push button", name, rect=rect, states=("enabled", "showing"))
             for name, rect in buttons]
    frame = FakeNode("frame", "Dialog", children=nodes, rect=(0, 0, 500, 300),
                     states=("enabled", "showing", "active"))
    return FakeNode("desktop", "desktop", children=[FakeNode("application", "gedit", children=[frame])])


@pytest.fixture
def atspi(monkeypatch):
    """AT-SPI with a Dialog frame whose buttons the test sets."""
    state = {"desktop": desktop_with(("OK", (10, 20, 60, 24)))}
    monkeypatch.setattr(xatspi, "_api", lambda: (FakeAtspi, state["desktop"]))
    monkeypatch.setattr(xatspi, "availability", lambda: {"available": True})
    monkeypatch.setattr(host, "WINDOWS", False)
    return state


# --- screen.find_image ----------------------------------------------------------------

def test_linux_desktop_registers_find_image_without_background():
    spec = executor.LINUX_DESKTOP_SPECS["screen.find_image"]
    assert "background" not in spec["optional"]
    assert {"template", "template_rect", "save_as", "threshold", "max_matches", "scale", "list",
            "monitor", "window", "x", "y", "width", "height"} <= set(spec["optional"])
    assert "on the PC" not in spec["description"]
    assert executor.handlers(False, desktop=True)["screen.find_image"] is imagefind.find_image_x
    assert "screen.find_image" not in executor.handlers(False)
    assert "screen.find_image" not in executor.LINUX_SPECS
    # Windows keeps its own (with background).
    assert executor.handlers(True)["screen.find_image"] is imagefind.find_image
    assert "background" in executor.WINDOWS_SPECS["screen.find_image"]["optional"]


def test_find_image_on_x_cuts_saves_and_finds(monkeypatch, tmp_path):
    monkeypatch.setattr(refs, "TABLE", refs.Table())
    monkeypatch.setattr(imagefind, "templates_dir", lambda: tmp_path)
    cuts, areas = [], []
    monkeypatch.setattr(xwatch, "grab_picture", lambda rect: cuts.append(rect) or icon())

    def grab_image(params):
        areas.append(dict(params))
        return screen_with([(200, 100)]), {"left": 1000, "top": 50, "width": 400, "height": 300}
    monkeypatch.setattr(xscreen, "grab_image", grab_image)
    result = imagefind.find_image_x({"template_rect": {"x": 5, "y": 6, "width": 32, "height": 32},
                                     "save_as": "红点", "x": 1000, "y": 50, "width": 400,
                                     "height": 300, "background": True})
    assert cuts == [{"x": 5, "y": 6, "width": 32, "height": 32}]
    assert areas == [{"x": 1000, "y": 50, "width": 400, "height": 300}]     # no background on X
    match = result["matches"][0]
    assert result["count"] == 1 and result["saved_as"] == "红点"
    assert match["rect"] == {"left": 1200, "top": 150, "width": 32, "height": 32}
    assert match["center"] == {"x": 1216, "y": 166} and match["score"] > 0.99
    assert set(result) >= {"matches", "count", "template", "area", "capture_ms", "match_ms", "engine"}
    assert refs.TABLE.get(match["ref"])["kind"] == "text"
    # The saved one is found by name, and listed.
    again = imagefind.find_image_x({"template": "红点"})
    assert again["count"] == 1 and again["template"]["name"] == "红点"
    assert imagefind.find_image_x({"list": True}) == {
        "templates": [{"name": "红点", "width": 32, "height": 32}]}


def test_find_image_on_x_reports_x_errors_as_image_errors(monkeypatch, tmp_path):
    monkeypatch.setattr(imagefind, "templates_dir", lambda: tmp_path)
    icon().save(tmp_path / "dot.png")

    def broken(params):
        raise XError("window 'nothing' not found")
    monkeypatch.setattr(xscreen, "grab_image", broken)
    with pytest.raises(ImageError, match="not found"):
        imagefind.find_image_x({"template": "dot", "window": "nothing"})
    monkeypatch.setattr(xwatch, "grab_picture", lambda rect: (_ for _ in ()).throw(XError("no display")))
    with pytest.raises(ImageError, match="no display"):
        imagefind.find_image_x({"template_rect": {"x": 0, "y": 0, "width": 32, "height": 32}})


def test_executor_runs_find_image_on_the_x_desktop(monkeypatch, tmp_path):
    monkeypatch.setattr(imagefind, "templates_dir", lambda: tmp_path)
    monkeypatch.setattr(xscreen, "grab_image", lambda params: (
        screen_with([(10, 10), (300, 200)]), {"left": 0, "top": 0, "width": 400, "height": 300}))
    icon().save(tmp_path / "dot.png")
    out = executor.Executor(windows=False, desktop=True).run("screen.find_image", {"template": "dot"})
    assert out["ok"] and out["payload"]["count"] == 2


# --- trigger element (AT-SPI) ---------------------------------------------------------

def test_linux_trigger_spec_offers_element_and_text():
    spec = triggers.LINUX_SPECS["trigger.start"]
    assert "element" in spec["required"]["when"]["description"]
    assert "text" in spec["required"]["when"]["description"]
    for key in ("name", "role", "control_type", "exact", "text", "zoom", "rotate", "vertical", "window"):
        assert key in spec["optional"], key
    for key in ("automation_id", "inside_class"):
        assert key not in spec["optional"]
    assert "Windows" not in spec["description"]


def test_element_trigger_on_atspi(atspi):
    cond = triggers.make_condition({"when": "element", "name": "ok", "role": "button", "window": "Dialog"})
    assert cond.check() == (True, (40, 32), {"name": "OK", "control_type": "push button"})
    assert cond.summary() == {"name": "ok", "role": "button", "window": "Dialog"}
    # exact: the whole name; control_type is the role too.
    exact = triggers.make_condition({"when": "element", "name": "O", "exact": True,
                                     "control_type": "push button"})
    assert exact.check() == (False, None, {})
    gone = triggers.make_condition({"when": "element", "name": "OK", "gone": True})
    assert gone.check()[0] is False
    atspi["desktop"] = desktop_with(("Cancel", (0, 0, 10, 10)))
    assert cond.check() == (False, None, {})
    assert gone.check() == (True, None, {})


def test_element_trigger_window_not_open_is_not_found(atspi):
    cond = triggers.make_condition({"when": "element", "name": "OK", "window": "Preferences"})
    assert cond.check() == (False, None, {})
    gone = triggers.make_condition({"when": "element", "name": "OK", "window": "Preferences", "gone": True})
    assert gone.check()[0] is True


def test_element_trigger_without_geometry_acts_nowhere(atspi):
    atspi["desktop"] = desktop_with(("OK", (0, 0, 0, 0)))
    cond = triggers.make_condition({"when": "element", "name": "OK"})
    assert cond.check() == (True, None, {"name": "OK", "control_type": "push button"})


def test_element_trigger_holds_the_atspi_lock(atspi, monkeypatch):
    held = []

    def matches(params, limit):
        held.append(xatspi._LOCK._is_owned())
        return FakeAtspi, [], False
    monkeypatch.setattr(xatspi, "_matches", matches)
    triggers.make_condition({"when": "element", "name": "OK"}).check()
    assert held == [True]


def test_element_trigger_refusals_on_linux(atspi, monkeypatch):
    with pytest.raises(TriggerError, match="automation_id needs Windows"):
        triggers.make_condition({"when": "element", "automation_id": "btnOK"})
    with pytest.raises(TriggerError, match="class_name, inside_class needs Windows"):
        triggers.make_condition({"when": "element", "name": "OK", "class_name": "Btn",
                                 "inside_class": "Dlg"})
    with pytest.raises(TriggerError, match="needs name and/or role"):
        triggers.make_condition({"when": "element", "window": "Dialog"})
    monkeypatch.setattr(xatspi, "availability",
                        lambda: {"available": False, "reason": "AT-SPI bindings missing"})
    with pytest.raises(TriggerError, match="element needs AT-SPI: AT-SPI bindings missing"):
        triggers.make_condition({"when": "element", "name": "OK"})


def test_element_trigger_runs_its_steps_at_the_element(atspi, monkeypatch):
    monkeypatch.setattr(triggers, "_x_desktop", lambda: True)
    trigger = triggers.build({"when": "element", "name": "OK", "steps": [{"do": "click"}],
                              "max_fires": 1, "duration_ms": 2000})
    try:
        assert trigger.when == "element" and trigger.steps[0]["do"] == "click"
        hit, point, _detail = trigger.condition.check()
        assert hit and point == (40, 32)
    finally:
        triggers.discard(trigger)


# --- trigger text (OCR) ---------------------------------------------------------------

def ocr_lines(text, rect):
    return [{"text": text, "words": [{"text": text, "rect": rect}]}]


def test_text_trigger_reads_the_x_screen(monkeypatch):
    monkeypatch.setattr(host, "WINDOWS", False)
    monkeypatch.setattr(triggers, "_x_desktop", lambda: True)
    monkeypatch.setattr(ocr, "engine", lambda: object())
    reads = []
    shown = {"lines": []}

    def read_area(params):
        reads.append(dict(params))
        return shown["lines"], {"left": 0, "top": 0, "width": 1, "height": 1}
    monkeypatch.setattr(ocr, "read_area", read_area)
    cond = triggers.make_condition({"when": "text", "text": "保存 成功", "x": 100, "y": 50,
                                    "width": 300, "height": 80, "zoom": 2})
    assert cond.check() == (False, None, {})
    assert reads[-1] == {"x": 100, "y": 50, "width": 300, "height": 80, "zoom": 2.0}
    shown["lines"] = ocr_lines("保存成功", {"left": 120, "top": 60, "width": 40, "height": 20})
    assert cond.check() == (True, (140, 70), {"line": "保存成功", "lines": ["保存成功"]})
    gone = triggers.make_condition({"when": "text", "text": "保存成功", "gone": True})
    assert gone.check()[0] is False
    assert reads[-1] == {"zoom": None}          # whole screen
    assert gone.summary() == {"text": "保存成功"}


def test_text_trigger_needs_the_x_desktop_and_ocr(monkeypatch):
    monkeypatch.setattr(host, "WINDOWS", False)
    monkeypatch.setattr(triggers, "_x_desktop", lambda: False)
    with pytest.raises(TriggerError, match="X11 desktop"):
        triggers.make_condition({"when": "text", "text": "OK"})
    monkeypatch.setattr(triggers, "_x_desktop", lambda: True)

    def missing():
        raise ocr.OcrError("screen.ocr needs PaddleOCR")
    monkeypatch.setattr(ocr, "engine", missing)
    with pytest.raises(TriggerError, match="PaddleOCR"):
        triggers.make_condition({"when": "text", "text": "OK"})
    with pytest.raises(TriggerError, match="text needs text"):
        triggers.make_condition({"when": "text", "text": " "})


# --- input.sequence expect element / text ---------------------------------------------

def runner(clicks):
    return xsteps.XRunner(send_mouse_=lambda kind, x, y, *a, **k: clicks.append((kind, x, y)),
                          check_window_=lambda w: None, x=lambda fn: None, sleep=lambda s: None)


def test_sequence_expect_element_clicks_where_it_is(atspi):
    steps = sequence.parse_steps([{"do": "click", "expect": {"when": "element", "name": "OK",
                                                             "window": "Dialog", "timeout_ms": 500}}])
    clicks = []
    runner(clicks).run(steps)
    assert clicks == [("click", 40, 32)]
    assert steps[0]["expect"]["when"] == "element"


def test_sequence_expect_element_that_never_shows_stops(atspi):
    steps = sequence.parse_steps([{"do": "click", "expect": {"when": "element", "name": "Apply",
                                                             "timeout_ms": 0}}])
    clicks = []
    with pytest.raises(Exception, match="expect element did not hold"):
        runner(clicks).run(steps)
    assert clicks == []


def test_sequence_expect_text_clicks_the_words(monkeypatch):
    monkeypatch.setattr(host, "WINDOWS", False)
    monkeypatch.setattr(triggers, "_x_desktop", lambda: True)
    monkeypatch.setattr(ocr, "engine", lambda: object())
    monkeypatch.setattr(ocr, "read_area", lambda params: (
        ocr_lines("下一步", {"left": 300, "top": 400, "width": 60, "height": 20}), {}))
    steps = sequence.parse_steps([{"do": "click", "expect": {"when": "text", "text": "下一步",
                                                             "timeout_ms": 500}},
                                  {"do": "click", "x": 1, "y": 2,
                                   "expect": {"when": "text", "text": "下一步", "gone": True}}])
    clicks = []
    with pytest.raises(Exception, match="expect text did not hold"):
        runner(clicks).run(steps)
    assert clicks == [("click", 330, 410)]
