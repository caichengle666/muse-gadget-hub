"""Feature 3: a person using the device stops Muse's actions."""
from __future__ import annotations

import time

import pytest

from musegadget import humaninput, outcome, raw_input, sequence
from musegadget.executor import Executor, device_health
from musegadget.platforms.windows import humanhook, uia
from musegadget.raw_input import InputError
from musegadget.sequence import Runner


@pytest.fixture(autouse=True)
def fresh():
    humaninput.reset_for_tests()
    yield
    humaninput.reset_for_tests()


@pytest.fixture
def sends(monkeypatch):
    from tests.test_outcome import Sends
    return Sends(monkeypatch)


class Clock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now


@pytest.fixture
def clock(monkeypatch):
    c = Clock()
    monkeypatch.setattr(humaninput, "clock", c)
    return c


# --- what counts as a person's input ---------------------------------------------

def test_marked_input_is_not_a_person():
    magic = uia.MUSE_INPUT_MAGIC
    assert humanhook.classify(magic, True, magic, lambda: False) is False
    assert humanhook.classify(0, True, magic, lambda: True) is False      # unmarked, while Muse sends
    assert humanhook.classify(0, True, magic, lambda: False) is True      # someone else's injection
    assert humanhook.classify(0, False, magic, lambda: True) is True      # real hardware


def test_injected_marked_input_does_not_make_active(clock):
    magic = uia.MUSE_INPUT_MAGIC
    for _ in range(50):     # what the hook sees of Muse's own SendInput
        if humanhook.classify(magic, True, magic, humaninput.muse_sending):
            humaninput.note_human("mouse")
    assert humaninput.status()["active"] is False
    assert humaninput.status()["last_input_age_ms"] is None


def test_a_person_makes_active_for_three_seconds(clock):
    humaninput.note_human("keyboard")
    status = humaninput.status()
    assert status["active"] is True and status["last_input_age_ms"] == 0
    clock.now += 2.9
    assert humaninput.status()["active"] is True
    clock.now += 0.2
    status = humaninput.status()
    assert status["active"] is False and status["last_input_age_ms"] == 3100


def test_muse_sending_window_covers_unmarked_echo(clock):
    humaninput.note_injection()
    assert humaninput.muse_sending()
    clock.now += humaninput.INJECT_GRACE_S + 0.01
    assert not humaninput.muse_sending()
    with humaninput.injecting():
        clock.now += 5
        assert humaninput.muse_sending()


def test_sending_notes_muses_own_input(clock):
    outcome.sending()
    assert humaninput.muse_sending()


# --- refusing actions ---------------------------------------------------------------

def test_active_person_refuses_an_action_with_no_side_effect(sends, clock):
    humaninput.note_human("mouse")
    clock.now += 1.2
    result = Executor(windows=True).run("input.mouse", {"action": "click", "x": 5, "y": 5})
    assert result["ok"] is False
    assert (result["outcome"], result["outcome_reason"]) == ("not_sent", "human_interference")
    assert result["last_input_age_ms"] == 1200
    assert sends.calls == []


def test_force_lets_it_through(sends, clock):
    humaninput.note_human("mouse")
    result = Executor(windows=True).run("input.mouse", {"action": "click", "x": 5, "y": 5,
                                                         "force": True})
    assert result["ok"] is True and result["payload"]["outcome"] == "done"
    assert sends.calls


def test_quiet_for_three_seconds_runs_again(sends, clock):
    humaninput.note_human("mouse")
    clock.now += humaninput.WINDOW_S
    assert Executor(windows=True).run("input.mouse", {"action": "click", "x": 5, "y": 5})["ok"]


def test_read_only_commands_are_never_refused(clock, monkeypatch):
    humaninput.note_human("mouse")
    executor = Executor(windows=True)
    monkeypatch.setitem(executor._handlers, "ui.find", lambda p: {"elements": []})
    assert executor.run("ui.find", {})["ok"] is True


def test_exempt_lets_actions_through(sends, clock):
    humaninput.note_human("keyboard")
    with humaninput.exempt("waiting for the password"):
        assert humaninput.interference() is None
        assert humaninput.status()["exempt"] == "waiting for the password"
    assert humaninput.interference() is not None
    humaninput.exempt_for(10, "login")
    assert humaninput.interference() is None
    humaninput.exempt_for(0)
    assert humaninput.interference() is not None


def test_input_post_is_not_held_back_by_a_person():
    assert not outcome.human_checked("input.post")
    assert outcome.human_checked("input.mouse")


# --- a sequence stops mid-way --------------------------------------------------------

class Person:
    """Sends keys; a person grabs the mouse while step ``at`` is sent."""

    def __init__(self, at):
        self.at, self.keys = at, []

    def send(self, events):
        outcome.sending()
        self.keys.append(events)
        if len(self.keys) == self.at + 1:
            humaninput.note_human("mouse", at=humaninput.clock() + 0.001)

    def send_mouse(self, *a, **k):
        outcome.sending()


def _sequence(runner, force=False):
    with outcome.tracking(), humaninput.bypass(force), humaninput.watching(True):
        return sequence.run_sequence({"steps": [{"do": "key", "keys": k} for k in "abcd"]},
                                     runner=runner)


def test_sequence_stops_when_a_person_starts(monkeypatch, clock):
    monkeypatch.setattr(sequence.raw_input, "_require_windows", lambda: None)
    person = Person(at=1)
    result = _sequence(Runner(send=person.send, send_mouse=person.send_mouse, sleep=lambda s: None))
    assert len(person.keys) == 2                        # steps 0 and 1 ran, 2 and 3 did not
    assert result["completed"] is False and result["stopped_at"] == 2
    steps = result["step_outcomes"]
    assert [s["outcome"] for s in steps] == ["done", "done", "not_sent", "not_sent"]
    assert {s["outcome_reason"] for s in steps[2:]} == {"human_interference"}
    assert (result["outcome"], result["outcome_reason"]) == ("not_sent", "human_interference")
    assert result["outcome_stopped_at"] == 2


def test_forced_sequence_keeps_going(monkeypatch, clock):
    monkeypatch.setattr(sequence.raw_input, "_require_windows", lambda: None)
    person = Person(at=1)
    result = _sequence(Runner(send=person.send, send_mouse=person.send_mouse, sleep=lambda s: None),
                       force=True)
    assert len(person.keys) == 4 and result["outcome"] == "done"


def test_triggers_are_not_stopped_by_a_person(monkeypatch, clock):
    """A trigger's steps run outside any command: nobody asked to stop them."""
    person = Person(at=0)
    runner = Runner(send=person.send, send_mouse=person.send_mouse, sleep=lambda s: None)
    runner.run(sequence.parse_steps([{"do": "key", "keys": k} for k in "abc"]))
    assert len(person.keys) == 3


def test_sequence_through_the_executor_is_refused_while_active(sends, clock):
    humaninput.note_human("keyboard")
    result = Executor(windows=True).run("input.sequence", {"steps": [{"do": "key", "keys": "a"}]})
    assert result["outcome_reason"] == "human_interference" and sends.calls == []


# --- reporting human_input_started ---------------------------------------------------

def test_reported_once_on_the_edge_then_every_ten_seconds(clock, monkeypatch):
    sent = []
    humaninput.reporter = lambda text, detail, account: sent.append(detail)
    monkeypatch.setattr(humaninput.threading, "Thread", _Inline)
    humaninput.engaged("main")
    for step in range(0, 25):           # input every 0.5 s for 12 s
        humaninput.note_human("mouse")
        clock.now += 0.5
    assert [d["repeat"] for d in sent] == [False, True]
    assert sent[0]["event"] == "human_input_started"
    clock.now += 5                      # quiet past the window, then a new edge
    humaninput.engaged("main")
    humaninput.note_human("keyboard")
    assert [d["repeat"] for d in sent] == [False, True, False]


def test_report_goes_to_the_acting_account_and_the_log(clock, monkeypatch, caplog):
    sent = []
    humaninput.reporter = lambda text, detail, account: sent.append(account)
    monkeypatch.setattr(humaninput.threading, "Thread", _Inline)
    humaninput.engaged("work")
    with caplog.at_level("INFO", logger="musegadget.humaninput"):
        humaninput.note_human("keyboard")
    assert sent == ["work"]
    assert any("human_input_started" in r.getMessage() and "work" in r.getMessage()
               for r in caplog.records)


def test_not_reported_when_muse_is_not_acting(clock, monkeypatch):
    sent = []
    humaninput.reporter = lambda text, detail, account: sent.append(detail)
    monkeypatch.setattr(humaninput.threading, "Thread", _Inline)
    humaninput.note_human("mouse")
    assert sent == []
    humaninput.engaged("main")
    clock.now += humaninput.ENGAGED_S + 10
    humaninput.note_human("mouse")
    assert sent == []


class _Inline:
    def __init__(self, target, args=(), **_k):
        self.target, self.args = target, args

    def start(self):
        self.target(*self.args)


# --- health -------------------------------------------------------------------------

def test_health_has_human_input(clock):
    humaninput.set_source("windows_ll_hooks", True)
    humaninput.note_human("mouse")
    clock.now += 0.5
    health = device_health(windows=False)
    assert health["human_input"]["active"] is True
    assert health["human_input"]["last_input_age_ms"] == 500
    assert health["human_input"]["source"] == "windows_ll_hooks"


def test_health_before_any_input(clock):
    assert humaninput.status()["active"] is False
    assert humaninput.status()["last_input_age_ms"] is None


# --- Linux sources --------------------------------------------------------------------

def test_wayland_reads_only_person_devices():
    from musegadget.platforms.linux import xhuman

    def bits(*numbers):
        out = bytearray(xhuman.KEY_MAX // 8 + 1)
        for n in numbers:
            out[n // 8] |= 1 << (n % 8)
        return bytes(out)
    keyboard = bits(xhuman.KEY_A, xhuman.KEY_Z, xhuman.KEY_SPACE)
    assert xhuman.is_person_device("AT Translated Set 2 keyboard", keyboard)
    assert xhuman.is_person_device("Logitech mouse", bits(xhuman.BTN_LEFT))
    assert not xhuman.is_person_device("Muse Gadget virtual keyboard", keyboard)
    assert not xhuman.is_person_device("Muse Gadget virtual pointer", bits(xhuman.BTN_LEFT))
    assert not xhuman.is_person_device("Power Button", bits(116))
    accel = bytearray(4)
    accel[0] |= 1 << xhuman.INPUT_PROP_ACCELEROMETER
    assert not xhuman.is_person_device("Accelerometer", bits(xhuman.BTN_TOUCH), bytes(accel))
    assert xhuman.event_kind(xhuman.EV_KEY, 1) == "keyboard"
    assert xhuman.event_kind(xhuman.EV_KEY, 0) is None
    assert xhuman.event_kind(xhuman.EV_REL, 3) == "mouse"
    assert xhuman.event_kind(0, 0) is None              # EV_SYN


# --- Android source ---------------------------------------------------------------------

def test_android_poll_notes_new_events_only(clock):
    from musegadget.platforms.android import droidhuman
    notes, sources = [], []
    answers = [{"available": True, "at_ms": -1, "last_ms_ago": -1},
               {"available": True, "at_ms": 5000, "last_ms_ago": 200, "kind": "click"},
               {"available": True, "at_ms": 5000, "last_ms_ago": 450, "kind": "click"},
               {"available": True, "at_ms": 9000, "last_ms_ago": 10, "kind": "app_switch"}]
    source = droidhuman.Source(lambda kind, at=None: notes.append(kind),
                               lambda *a: sources.append(a), call=lambda op: answers.pop(0),
                               busy=lambda: True)
    for _ in range(4):
        source.poll()
    assert notes == ["click", "app_switch"]
    assert sources[-1][:2] == ("accessibility_events", True)


def test_android_poll_without_accessibility(clock):
    from musegadget.platforms.android import droid, droidhuman
    sources = []

    def off(op):
        raise droid.DroidError("the accessibility service is off")
    droidhuman.Source(lambda *a, **k: None, lambda *a: sources.append(a), call=off).poll()
    assert sources[-1][:2] == ("unavailable", False)


def test_disabled_by_env(monkeypatch):
    monkeypatch.setenv(humaninput.DISABLE_ENV, "0")
    assert humaninput.start(windows=True) == "off"
    assert humaninput.status()["source"] == "off"
