"""Smooth mouse moves (options.json mouse.smooth): steps, timing, end point, and every
step inside humaninput.injecting() so a glide never reads as a person. SetCursorPos is
mocked (no Windows here)."""

import ctypes
import math
import types

import pytest

from musegadget import humaninput, options, outcome, raw_input, smoothmove
from musegadget.platforms.windows import uia


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setenv("MUSEGADGET_STATE_DIR", str(tmp_path))
    options.reset_for_tests()
    yield tmp_path
    options.reset_for_tests()


class Cursor:
    def __init__(self, x=0, y=0):
        self.x, self.y = x, y
        self.moves = []
        self.injecting = []

    def get(self):
        return self.x, self.y

    def set(self, x, y):
        self.moves.append((x, y))
        self.injecting.append(humaninput.muse_sending() and humaninput._injecting > 0)
        self.x, self.y = x, y
        return 1


def test_off_by_default_no_moves(state):
    assert options.get("mouse.smooth") is False
    cursor = Cursor()
    assert smoothmove.glide(500, 300, cursor.get, cursor.set, sleep=lambda s: None) == 0
    assert cursor.moves == []


def test_on_glides_in_steps_over_about_0_2_s(state):
    options.set("mouse.smooth", True)
    cursor, slept = Cursor(0, 0), []
    steps = smoothmove.glide(800, 600, cursor.get, cursor.set, sleep=slept.append)
    assert steps == smoothmove.MAX_STEPS == len(cursor.moves)
    assert cursor.moves[-1] == (800, 600)
    assert math.isclose(sum(slept), smoothmove.DURATION_S, rel_tol=1e-6)
    assert all(cursor.injecting)                       # every step is Muse's own input
    xs = [m[0] for m in cursor.moves]
    assert xs == sorted(xs) and len(set(xs)) > 10       # moves forward, really in steps
    first, last = xs[0], xs[-1] - xs[-2]
    assert first < 800 / steps and last < 800 / steps   # eased: slow start and stop


def test_short_moves_take_fewer_steps_tiny_none():
    assert smoothmove.steps_for((0, 0), (2, 1)) == 0
    assert smoothmove.steps_for((0, 0), (12, 0)) == 2
    assert smoothmove.steps_for((0, 0), (60, 0)) == 10
    assert smoothmove.steps_for((0, 0), (3000, 2000)) == smoothmove.MAX_STEPS
    assert smoothmove.path((0, 0), (10, -10), 3)[-1] == (10, -10)


def test_glide_never_counts_as_a_person(state):
    humaninput.reset_for_tests()
    options.set("mouse.smooth", True)
    cursor = Cursor()
    with outcome.tracking() as tracker:
        smoothmove.glide(400, 400, cursor.get, cursor.set, sleep=lambda s: None)
    assert tracker.sent                                  # moving the cursor is sending
    assert humaninput.muse_sending()                     # a hook seeing it now: Muse's
    humaninput.reset_for_tests()


class FakeUser32:
    def __init__(self, cursor):
        self.cursor = cursor

    def SetCursorPos(self, x, y):              # noqa: N802 - Win32 name
        return self.cursor.set(x, y)

    def GetCursorPos(self, pointer):           # noqa: N802
        point = pointer._obj
        point.x, point.y = self.cursor.get()
        return 1


def _fake_windows(monkeypatch, cursor):
    user32 = FakeUser32(cursor)
    monkeypatch.setattr(ctypes, "windll", types.SimpleNamespace(user32=user32), raising=False)
    monkeypatch.setattr(uia.time, "sleep", lambda s: None)
    monkeypatch.setattr(smoothmove.time, "sleep", lambda s: None)
    return user32


def test_ui_act_click_glides_then_clicks(state, monkeypatch):
    options.set("mouse.smooth", True)
    cursor = Cursor(10, 10)
    _fake_windows(monkeypatch, cursor)
    sent = []
    monkeypatch.setattr(uia, "_send_input", lambda events: sent.extend(events))
    uia._mouse_click(610, 410)
    glide = cursor.moves[:-1]
    assert len(glide) == smoothmove.MAX_STEPS and glide[-1] == (610, 410)
    assert cursor.moves[-1] == (610, 410)              # the exact set that is checked
    assert all(cursor.injecting)
    assert [e[1]["dwFlags"] for e in sent] == [0x0002, 0x0004]


def test_ui_act_click_without_smooth_jumps(state, monkeypatch):
    cursor = Cursor(10, 10)
    _fake_windows(monkeypatch, cursor)
    monkeypatch.setattr(uia, "_send_input", lambda events: None)
    uia._mouse_click(610, 410)
    assert cursor.moves == [(610, 410)]
    assert cursor.injecting == [True]


def test_input_mouse_glides_before_sendinput(state, monkeypatch):
    options.set("mouse.smooth", True)
    cursor = Cursor(0, 0)
    _fake_windows(monkeypatch, cursor)
    order = []
    monkeypatch.setattr(raw_input, "_virtual_rect", lambda: {"left": 0, "top": 0, "width": 1920, "height": 1080})
    monkeypatch.setattr(raw_input, "_send", lambda events: order.append(("send", len(events))))
    monkeypatch.setattr(uia, "paced_clicks", lambda send, down, up, n: order.append(("click", n)))
    original = cursor.set
    cursor.set = lambda x, y: (order.append(("glide", (x, y))), original(x, y))[1]
    raw_input.send_mouse("click", 900, 500, paced=True)
    glides = [o for o in order if o[0] == "glide"]
    assert len(glides) == smoothmove.MAX_STEPS and glides[-1][1] == (900, 500)
    assert order.index(glides[-1]) < order.index(("send", 1))   # glide, then the move event
    assert all(cursor.injecting)


def test_input_sequence_style_unpaced_never_glides(state, monkeypatch):
    options.set("mouse.smooth", True)
    called = []
    monkeypatch.setattr(raw_input, "_glide_to", lambda x, y: called.append((x, y)))
    monkeypatch.setattr(raw_input, "_virtual_rect", lambda: {"left": 0, "top": 0, "width": 100, "height": 100})
    monkeypatch.setattr(raw_input, "_send", lambda events: None)
    raw_input.send_mouse("click", 50, 50, paced=False)
    assert called == []


def test_gui_has_the_smooth_mouse_switch():
    from pathlib import Path
    gui = (Path(__file__).resolve().parents[1] / "windows" / "Muse-Gadget-Gui.cpp").read_text(encoding="utf-8")
    assert 'ReadOption(L"mouse.smooth", false)' in gui and "ACT_OPT_SMOOTH_MOUSE" in gui
