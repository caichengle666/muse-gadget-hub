from types import SimpleNamespace

import pytest
import os

from musegadget.platforms.linux import xatspi, xobserve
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


class FakeNode:
    def __init__(self, role, name="", children=(), text="", rect=(0, 0, 100, 30), states=()):
        self.role, self.name, self.children, self.text = role, name, list(children), text
        self.rect = rect
        self.states = FakeState(states)
        self.childCount = len(self.children)

    def getRoleName(self):
        return self.role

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


def test_atspi_unknown_action_is_refused(monkeypatch):
    desktop = fake_tree()
    monkeypatch.setattr(xatspi, "_api", lambda: (FakeAtspi, desktop))
    with pytest.raises(XError, match="click, invoke, focus, set_text"):
        xatspi.act({"action": "drag", "name": "Save", "window": "Main"})
    with pytest.raises(XError, match="does not support invoke"):
        xatspi.act({"action": "invoke", "name": "Save", "window": "Main"})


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


# --- ui.act click / focus / set_text / type ---------------------------------------

class ActingNode(FakeNode):
    def __init__(self, *a, actions=(), editable=True, focusable=True, **k):
        super().__init__(*a, **k)
        self.actions, self.done = list(actions), []
        self.editable, self.focusable = editable, focusable
        self.nActions = len(self.actions)

    def queryAction(self):
        if not self.actions:
            raise NotImplementedError("no Action interface")
        return self

    def getName(self, *index):
        return self.actions[index[0]] if index else self.name

    def doAction(self, i):
        self.done.append(self.actions[i])
        return True

    def grabFocus(self):
        self.done.append("focus")
        return self.focusable

    def queryEditableText(self):
        if not self.editable:
            raise NotImplementedError("no EditableText")
        return self

    def setTextContents(self, text):
        self.text = text
        self.done.append(("set", text))
        return True


def acting_tree(node):
    frame = FakeNode("frame", "Main window", children=[node], rect=(0, 0, 500, 300),
                     states=("enabled", "showing", "active"))
    return FakeNode("desktop", "desktop", children=[FakeNode("application", "App", children=[frame])])


@pytest.fixture
def x_input(monkeypatch):
    """Record what would go through XTEST instead of a real display."""
    from musegadget.platforms.linux import xinput, xsteps
    sent = []
    monkeypatch.setattr(xatspi, "_x_input", lambda fn: fn("display"))
    monkeypatch.setattr(xinput, "_move", lambda d, x, y: sent.append(("move", x, y)))
    monkeypatch.setattr(xinput, "_click", lambda d, button, count: sent.append(("click", button)))
    monkeypatch.setattr(xinput, "HOVER_S", 0)
    monkeypatch.setattr(xsteps, "_type", lambda d, text: sent.append(("type", text)))
    monkeypatch.setattr(xsteps, "_combo", lambda d, keys: sent.append(("combo", len(keys))))
    monkeypatch.setattr(xatspi, "_keysym", lambda name: name)
    return sent


def test_click_uses_the_elements_own_action(monkeypatch, x_input):
    button = ActingNode("push button", "OK", actions=["press", "click"], rect=(10, 10, 40, 20),
                        states=("enabled", "showing"))
    monkeypatch.setattr(xatspi, "_api", lambda: (FakeAtspi, acting_tree(button)))
    out = xatspi.act({"action": "click", "name": "OK", "window": "Main"})
    assert out["method"] == "action click" and button.done == ["click"] and x_input == []


def test_click_without_an_action_clicks_the_center(monkeypatch, x_input):
    label = ActingNode("label", "Link", rect=(10, 20, 40, 20), states=("enabled", "showing"))
    monkeypatch.setattr(xatspi, "_api", lambda: (FakeAtspi, acting_tree(label)))
    out = xatspi.act({"action": "click", "name": "Link", "window": "Main"})
    assert x_input == [("move", 30, 30), ("click", 1)] and out["method"] == "mouse at 30,30"


def test_focus_and_set_text(monkeypatch, x_input):
    entry = ActingNode("text", "Name", rect=(0, 0, 100, 20), states=("enabled", "showing"))
    monkeypatch.setattr(xatspi, "_api", lambda: (FakeAtspi, acting_tree(entry)))
    assert xatspi.act({"action": "focus", "name": "Name"})["method"] == "grabFocus"
    out = xatspi.act({"action": "set_text", "name": "Name", "text": "你好"})
    assert out["method"] == "EditableText" and entry.text == "你好" and x_input == []
    with pytest.raises(XError, match="needs text"):
        xatspi.act({"action": "set_text", "name": "Name"})


def test_set_text_without_editable_text_types_over_it(monkeypatch, x_input):
    entry = ActingNode("text", "Name", editable=False, rect=(0, 0, 100, 20),
                       states=("enabled", "showing"))
    monkeypatch.setattr(xatspi, "_api", lambda: (FakeAtspi, acting_tree(entry)))
    out = xatspi.act({"action": "set_text", "name": "Name", "text": "abc"})
    assert out["method"] == "keyboard" and entry.done == ["focus"]
    assert x_input == [("combo", 2), ("type", "abc")]
    x_input.clear()
    xatspi.act({"action": "type", "name": "Name", "text": "d"})
    assert x_input == [("type", "d")]


def test_atspi_ref_is_clickable_in_steps(monkeypatch):
    from musegadget import sequence
    from musegadget.platforms.linux import xsteps
    desktop = fake_tree()
    monkeypatch.setattr(xatspi, "_api", lambda: (FakeAtspi, desktop))
    ref = xatspi.find({"window": "Main", "name": "Save"})["elements"][0]["ref"]
    assert xatspi.ref_point(ref) == (35, 32)
    steps = sequence.parse_steps([{"do": "click", "ref": ref}])
    clicks = []
    runner = xsteps.XRunner(send_mouse_=lambda kind, x, y, *a, **k: clicks.append((kind, x, y)),
                            check_window_=lambda w: None, x=lambda fn: None, sleep=lambda s: None)
    runner.run(steps)
    assert clicks == [("click", 35, 32)]
    # AT-SPI gone: the position it was last seen at is used.
    monkeypatch.setattr(xatspi, "_api", lambda: (_ for _ in ()).throw(XError("no bus")))
    assert xatspi.ref_point(ref) == (35, 32)


# --- window fallback, lock, availability ---------------------------------------------

def test_unmatched_x_title_falls_back_to_the_active_frame(monkeypatch):
    from musegadget.platforms.linux import xwindows
    desktop = fake_tree()
    monkeypatch.setattr(xatspi, "_api", lambda: (FakeAtspi, desktop))
    monkeypatch.setattr(xwindows, "windows", lambda _p: {"windows": [
        {"title": "Mozilla Firefox — a page", "foreground": True}]})
    assert xatspi.tree({})["element"]["name"] == "Main window"
    with pytest.raises(XError, match="no AT-SPI window"):
        xatspi.tree({"window": "Firefox"})          # an explicit title still must match


def test_pyatspi_calls_are_serialized(monkeypatch):
    import threading
    import time as _time
    inside, most = [0], [0]

    class Slow(FakeNode):
        @property
        def name(self):
            inside[0] += 1
            most[0] = max(most[0], inside[0])
            _time.sleep(0.002)
            inside[0] -= 1
            return self._name

        @name.setter
        def name(self, value):
            self._name = value
    frame = Slow("frame", "Main window", children=[Slow("push button", "b", states=("showing",))
                                                    for _ in range(5)], states=("showing",))
    desktop = FakeNode("desktop", "d", children=[FakeNode("application", "a", children=[frame])])
    monkeypatch.setattr(xatspi, "_api", lambda: (FakeAtspi, desktop))
    threads = [threading.Thread(target=xatspi.find, args=({"window": "Main"},)) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert most[0] == 1


def test_availability_reports_missing_bindings(monkeypatch):
    import importlib.util
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: None)
    out = xatspi.availability()
    assert out["available"] is False and "python3-pyatspi" in out["reason"]


def test_capabilities_report_accessibility_on_a_linux_desktop(monkeypatch):
    from musegadget import capabilities, host
    from musegadget.platforms.linux import xsession
    monkeypatch.setattr(host, "ANDROID", False)
    monkeypatch.setattr(capabilities.os, "name", "posix")
    monkeypatch.setattr(xsession, "desktop", lambda: True)
    monkeypatch.setattr(xatspi, "availability", lambda: {"available": True})
    assert capabilities.read()["accessibility"] == {"available": True}


# --- the desktop user's session bus (daemon as root) ------------------------------------

def _proc(tmp_path, pid, env, uid):
    folder = tmp_path / "proc" / str(pid)
    folder.mkdir(parents=True)
    (folder / "environ").write_bytes(b"\0".join(f"{k}={v}".encode() for k, v in env.items()))
    return uid


def test_session_bus_found_from_a_process_on_the_display(tmp_path):
    uids = {"1": 0, "2": 1000, "3": 1000}
    _proc(tmp_path, 1, {"DISPLAY": ":0", "DBUS_SESSION_BUS_ADDRESS": "unix:path=/root/bus"}, 0)
    _proc(tmp_path, 2, {"DISPLAY": ":0.0", "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/1000/bus",
                        "XDG_RUNTIME_DIR": "/run/user/1000", "AT_SPI_BUS_ADDRESS": "unix:path=/a11y"}, 1000)
    _proc(tmp_path, 3, {"DISPLAY": ":1", "DBUS_SESSION_BUS_ADDRESS": "unix:path=/other"}, 1000)
    from musegadget.platforms.linux import xsession
    found = xsession.find_session_bus(":0", proc=str(tmp_path / "proc"),
                                      uid_of=lambda path: uids[path.rsplit("/", 1)[1]])
    assert found == {"address": "unix:path=/run/user/1000/bus", "runtime_dir": "/run/user/1000",
                     "uid": 1000, "at_spi": "unix:path=/a11y"}


def test_session_bus_falls_back_to_run_user(tmp_path, monkeypatch):
    from musegadget.platforms.linux import xsession
    (tmp_path / "proc").mkdir()
    bus = tmp_path / "run" / "1000" / "bus"
    bus.parent.mkdir(parents=True)
    bus.write_text("")
    (tmp_path / "run" / "0").mkdir()
    found = xsession.find_session_bus(":0", proc=str(tmp_path / "proc"), run_user=str(tmp_path / "run"))
    assert found["address"] == f"unix:path={bus}" and found["uid"] == 1000
    for name in ("DBUS_SESSION_BUS_ADDRESS", "AT_SPI_BUS_ADDRESS", "MUSEGADGET_DBUS_ADDRESS",
                 "XDG_RUNTIME_DIR"):
        monkeypatch.setenv(name, "x")       # so teardown removes what the code sets
        monkeypatch.delenv(name)
    assert xsession.ensure_session_bus(display=":0", proc=str(tmp_path / "proc"),
                                       run_user=str(tmp_path / "run")) is True
    import os
    assert os.environ["DBUS_SESSION_BUS_ADDRESS"] == f"unix:path={bus}"
    assert os.environ["XDG_RUNTIME_DIR"] == str(bus.parent)


def test_atspi_tree_says_where_it_stopped_and_continues_by_ref(monkeypatch):
    desktop = fake_tree()
    monkeypatch.setattr(xatspi, "_api", lambda: (FakeAtspi, desktop))
    tree = xatspi.tree({"window": "Main", "depth": 5, "limit": 1, "include_offscreen": True})
    under = tree["not_read"]["under"][0]
    assert under["name"] == "Main window" and under["children_not_read"] == 1 and "ref=" in tree["hint"]
    again = xatspi.tree({"ref": under["ref"], "depth": 5, "include_offscreen": True})
    assert again["element"]["children"][0]["name"] == "Save" and not again["more"]


def test_atspi_find_nothing_says_why(monkeypatch):
    from musegadget.platforms.linux import xwindows
    desktop = fake_tree()
    monkeypatch.setattr(xatspi, "_api", lambda: (FakeAtspi, desktop))
    front = {"title": "Telegram", "exe": "telegram-desktop", "foreground": True}
    monkeypatch.setattr(xwindows, "windows", lambda p: {"windows": [front]})
    out = xatspi.find({"name": "发送"})
    assert out["reason"] == "no_tree" and "Telegram" in out["hint"]
    out = xatspi.find({"window": "Main", "name": "发送"})
    assert out["reason"] == "no_tree" and out["elements"] == [] and out["element_count"] == 1


def test_tree_without_windows_says_why(monkeypatch):
    unreadable = FakeNode("application", "")
    unreadable.childCount = -1
    desktop = FakeNode("desktop", "main", children=[unreadable])
    monkeypatch.setattr(xatspi, "_api", lambda: (FakeAtspi, desktop))
    monkeypatch.setattr(xatspi, "_window_root", lambda p, a, d: (d, ()))
    out = xatspi.tree({})
    assert out["reason"] == "no_tree"
    assert out["apps"] == [{"name": "?", "windows": "unreadable"}]
    assert "different users" in out["hint"]
    empty = FakeNode("desktop", "main")
    monkeypatch.setattr(xatspi, "_api", lambda: (FakeAtspi, empty))
    out = xatspi.tree({})
    assert out["apps"] == [] and "DBUS_SESSION_BUS_ADDRESS" in out["hint"]


def test_name_reads_the_pyatspi_property():
    class Real:            # pyatspi's Accessible: a name property, no getName()
        name = "Home"
    assert xatspi._name(Real()) == "Home"


def test_desktop_uid_from_bus_socket_owner(monkeypatch, tmp_path):
    from musegadget.platforms.linux import xsession
    sock = tmp_path / "bus"
    sock.write_text("")
    monkeypatch.delenv("MUSEGADGET_DESKTOP_UID", raising=False)
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", f"unix:path={sock},guid=1")
    assert xsession.desktop_uid() == sock.stat().st_uid
    monkeypatch.setenv("MUSEGADGET_DESKTOP_UID", "1234")
    assert xsession.desktop_uid() == 1234


def test_as_desktop_user_is_a_no_op_unless_root(monkeypatch):
    from musegadget.platforms.linux import xsession
    monkeypatch.setattr(xsession.os, "geteuid", lambda: 1000)
    with xsession.as_desktop_user() as switched:
        assert getattr(switched, "uid", None) is None
    monkeypatch.setattr(xsession.os, "geteuid", lambda: 0)
    monkeypatch.setattr(xsession, "desktop_uid", lambda: 0)      # root's own desktop
    with xsession.as_desktop_user() as switched:
        assert getattr(switched, "uid", None) is None
    monkeypatch.setattr(xsession, "desktop_uid", lambda: 1000)
    ids = xsession.as_desktop_user()
    assert isinstance(ids, xsession._ThreadIds) or os.uname().machine not in xsession._SYSCALLS


def test_spawn_desktop_runs_as_desktop_user(monkeypatch):
    from musegadget.platforms.linux import xsession
    seen = {}

    class P:
        def __init__(self, argv, **kw):
            seen.update(kw, argv=argv)
    import subprocess
    monkeypatch.setattr(subprocess, "Popen", P)
    monkeypatch.setattr(xsession.os, "geteuid", lambda: 0)
    monkeypatch.setattr(xsession, "desktop_uid", lambda: os.getuid() or 0)
    monkeypatch.setattr(xsession, "ensure_session_bus", lambda **k: True)
    xsession.spawn_desktop(["true"], {"X": "1"})
    assert seen["argv"] == ["true"] and seen["env"]["X"] == "1" and seen["start_new_session"]
    if os.getuid():
        assert seen["user"] == os.getuid()
