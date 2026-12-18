from types import SimpleNamespace

import pytest

from musegadget import xatspi, xobserve
from musegadget.xsession import XError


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


class FakeNode:
    def __init__(self, role, name="", children=(), text="", rect=(0, 0, 100, 30), states=()):
        self.role, self.name, self.children, self.text = role, name, list(children), text
        self.rect = rect
        self.states = FakeState(states)
        self.childCount = len(self.children)

    def getRoleName(self):
        return self.role

    def getName(self):
        return self.name

    def getState(self):
        return self.states

    def getChildAtIndex(self, i):
        return self.children[i]

    def queryText(self):
        if not self.text:
            raise RuntimeError("no text interface")
        return FakeText(self.text)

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
    DESKTOP_COORDS = 0


def fake_tree():
    save = FakeNode("push button", "Save", text="保存", rect=(10, 20, 50, 24),
                    states=("enabled", "showing", "focused"))
    frame = FakeNode("frame", "Main window", children=[save], rect=(0, 0, 500, 300),
                     states=("enabled", "showing"))
    app = FakeNode("application", "Example", children=[frame])
    desktop = FakeNode("desktop", "desktop", children=[app])
    return desktop


def test_atspi_find_and_get_text_resolves_ref(monkeypatch):
    desktop = fake_tree()
    monkeypatch.setattr(xatspi, "_api", lambda: (FakeAtspi, desktop))
    found = xatspi.find({"window": "Main", "name": "sav", "role": "button"})
    assert found["backend"] == "atspi"
    assert len(found["elements"]) == 1
    entry = found["elements"][0]
    assert entry["text"] == "保存" and entry["focused"] is True
    read = xatspi.act({"action": "get_text", "ref": entry["ref"]})
    assert read["text"] == "保存" and read["source"] == "atspi"


def test_atspi_tree_is_bounded_and_reports_more(monkeypatch):
    desktop = fake_tree()
    monkeypatch.setattr(xatspi, "_api", lambda: (FakeAtspi, desktop))
    tree = xatspi.tree({"window": "Main", "depth": 5, "limit": 1, "include_offscreen": True})
    assert tree["element"]["role"] == "frame"
    assert tree["more"] is True


def test_atspi_read_action_is_explicitly_read_only(monkeypatch):
    desktop = fake_tree()
    monkeypatch.setattr(xatspi, "_api", lambda: (FakeAtspi, desktop))
    with pytest.raises(XError, match="get_text only"):
        xatspi.act({"action": "click", "name": "Save", "window": "Main"})


def test_atspi_missing_binding_has_install_hint(monkeypatch):
    import sys
    monkeypatch.setitem(sys.modules, "pyatspi", None)
    with pytest.raises(XError, match="python3-pyatspi"):
        xatspi._api()


def test_linux_observe_area_converts_screenshot_coordinates(monkeypatch):
    monkeypatch.setattr(xobserve.xsession, "run", lambda fn: fn(object()))
    monkeypatch.setattr(xobserve.xscreen, "_whole", lambda _d: {
        "left": 0, "top": 0, "width": 1000, "height": 800})
    options = xobserve.parse({"x": 10, "y": 20, "width": 100, "height": 50},
                             scale=0.5, origin_x=100, origin_y=200)
    assert options["area"] == {"left": 120, "top": 240, "width": 200, "height": 100}


def test_linux_observer_reports_changed_pixels_and_new_atspi_text():
    from PIL import Image
    frames = [Image.new("RGB", (20, 20), "black"), Image.new("RGB", (20, 20), "white")]
    texts = [[], [{"text": "新文字", "rect": {"left": 3, "top": 4, "width": 20, "height": 10}, "ref": 8}]]
    options = {"area": {"left": 100, "top": 200, "width": 20, "height": 20},
               "settle_s": 0, "timeout_s": 0, "image": False, "text": True,
               "full": False, "max_width": 1280}
    observer = xobserve.Observer(options, grab=lambda *_: frames.pop(0),
                                 text_reader=lambda _area: texts.pop(0))
    result = observer.report()
    assert result["changed"] is True
    assert result["rect"]["left"] == 100 and result["rect"]["top"] == 200
    assert result["lines"][0]["text"] == "新文字"
