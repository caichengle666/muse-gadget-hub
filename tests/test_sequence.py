import pytest

from musegadget import sequence
from musegadget.platforms.windows import uia
from musegadget.raw_input import InputError
from musegadget.sequence import Runner, parse_steps


def test_parse_valid_steps_and_coordinates():
    steps = parse_steps(([
        {"do": "key", "keys": "w", "repeat": 3, "gap_ms": 200},
        {"do": "click", "x": 100, "y": 50},
        {"do": "wait", "ms": 30},
        {"do": "type", "text": "你好"},
    ]), scale=0.5, origin_x=10, origin_y=20)
    assert [s["do"] for s in steps] == ["key", "click", "wait", "type"]
    assert steps[0]["repeat"] == 3 and steps[0]["vks"] == [ord("W")]
    assert (steps[1]["x"], steps[1]["y"]) == (210, 120)   # image px -> screen px


@pytest.mark.parametrize("raw, needle", [
    ("not json", "non-empty array"),
    ([], "non-empty"),
    ([{"do": "jump"}], "do must be one of"),
    ([{"do": "click"}], "needs x and y"),
    ([{"do": "click", "x": 1}], "both x and y"),
    ([{"do": "click", "x": 1, "y": 2, "key": "a"}], "does not take key"),
    ([{"do": "key", "keys": "nosuchkey"}], "unknown key name"),
    ([{"do": "key", "keys": "a", "repeat": 0}], "repeat must be"),
    ([{"do": "key", "keys": "a", "repeat": 1.5}], "whole number"),
    ([{"do": "wait", "ms": 600_000}, {"do": "wait", "ms": 1}], "waits add up"),
    ([{"do": "key", "keys": "a", "repeat": 1000}] * 3, "too many actions"),
    ([{"do": "scroll"}], "scroll needs"),
    ([{"do": "drag", "x": 1, "y": 1}], "drag needs"),
    ([{"do": "type", "text": ""}], "type needs text"),
    ([{"do": "click", "x": 1, "y": 1, "button": "side"}], "button must be"),
])
def test_parse_rejects_before_anything_runs(raw, needle):
    with pytest.raises(InputError, match=needle):
        parse_steps(raw)


def test_trigger_steps_may_leave_out_the_point():
    assert "x" not in parse_steps([{"do": "click"}], allow_match=True)[0]


class Recorder:
    def __init__(self, fail_on=None):
        self.events, self.mouse, self.fail_on = [], [], fail_on

    def send(self, events):
        self.events.append(events)

    def send_mouse(self, action, x, y, **options):
        if action == self.fail_on:
            raise InputError("SendInput was blocked")
        self.mouse.append((action, x, y, options))


def make_runner(recorder, waits):
    return Runner(send=recorder.send, send_mouse=recorder.send_mouse, sleep=waits.append)


def test_runner_repeats_with_gaps_and_uses_match_point():
    rec, waits = Recorder(), []
    steps = parse_steps([{"do": "key", "keys": "space", "repeat": 3, "gap_ms": 50},
                         {"do": "click"}, {"do": "wait", "ms": 20}], allow_match=True)
    runner = make_runner(rec, waits)
    assert runner.run(steps, match=(7, 9)) == 5
    assert len(rec.events) == 3 and waits == [0.05, 0.05, 0.02]
    first = runner.timeline[0]
    assert [t["do"] for t in runner.timeline] == ["key", "click", "wait"]
    assert len(first["at_ms"]) == 3 and "at_ms" not in runner.timeline[1]
    assert first["start_ms"] <= first["at_ms"][0] <= first["end_ms"]
    assert rec.mouse == [("click", 7, 9, {"button": "left"})]


def test_held_keys_and_buttons_released_when_a_step_fails():
    rec, waits = Recorder(fail_on="move"), []
    runner = make_runner(rec, waits)
    steps = parse_steps([{"do": "key_down", "keys": "shift+w"}, {"do": "down", "x": 1, "y": 1},
                         {"do": "move", "x": 5, "y": 5}])
    with pytest.raises(InputError, match="step 2 \\(move\\)"):
        runner.run(steps)
    ups = rec.events[-3:]
    assert [e[0][1]["wVk"] for e in ups[:2]] == [ord("W"), 0x10]
    assert all(e[0][1]["dwFlags"] & uia.KEYEVENTF_KEYUP for e in ups[:2])
    assert ups[2][0] == ("mouse", {"dwFlags": 0x0004})
    assert runner.released == ["key 0x57", "key 0x10", "left button"]


def test_key_up_clears_what_key_down_held():
    rec, waits = Recorder(), []
    runner = make_runner(rec, waits)
    runner.run(parse_steps([{"do": "key_down", "keys": "w"}, {"do": "key_up", "keys": "w"}]))
    assert runner.released == []


def test_stop_event_ends_between_actions():
    import threading
    rec, stop = Recorder(), threading.Event()
    stop.set()
    runner = Runner(send=rec.send, send_mouse=rec.send_mouse)
    assert runner.run(parse_steps([{"do": "key", "keys": "a", "repeat": 5}]), stop=stop) == 0


def test_runner_per_platform(monkeypatch):
    assert type(sequence.make_runner()) is sequence.Runner
    monkeypatch.setattr(sequence.host, "WINDOWS", False)
    from musegadget.platforms.linux import xsteps
    monkeypatch.setattr(xsteps.xsession, "desktop", lambda: False)
    assert isinstance(sequence.make_runner(), xsteps.XRunner)
    with pytest.raises(InputError, match="observe needs a Linux X11 desktop"):
        sequence.run_sequence({"steps": [{"do": "wait", "ms": 1}], "observe": {"settle_ms": 100}})


def test_move_by_step_never_jumps_to_the_match():
    rec, waits = Recorder(), []
    steps = parse_steps([{"do": "move_by", "dx": 30, "dy": 0, "repeat": 2}], allow_match=True)
    make_runner(rec, waits).run(steps, match=(1, 1))
    assert rec.mouse == [("move_by", None, None, {"button": "left", "dx": 30, "dy": 0})] * 2
    with pytest.raises(InputError, match="move_by needs"):
        parse_steps([{"do": "move_by"}])


def test_precise_wait_and_early_stop():
    import threading
    import time
    stop = threading.Event()
    began = time.perf_counter()
    sequence._precise_wait(stop, 0.03)
    assert 0.029 <= time.perf_counter() - began < 0.2
    stop.set()
    began = time.perf_counter()
    sequence._precise_wait(stop, 5)
    assert time.perf_counter() - began < 0.1


def test_ref_steps_are_located_right_before_they_run():
    rec, waits, located, checked = Recorder(), [], [], []

    def locate(ref):
        located.append(ref)
        return (300 + ref, 40)
    runner = Runner(send=rec.send, send_mouse=rec.send_mouse, sleep=waits.append,
                    locate=locate, check_window=checked.append)
    steps = parse_steps([{"do": "click", "ref": "#12", "window": "记事本"},
                         {"do": "double", "ref": 5, "repeat": 2},
                         {"do": "key", "keys": "enter", "window": 99}])
    runner.run(steps)
    assert located == [12, 5]                           # once per step, before its first action
    assert checked == ["记事本", "99"]
    assert rec.mouse[0][:3] == ("click", 312, 40) and rec.mouse[1][:3] == ("double", 305, 40)


def test_ref_step_that_no_longer_resolves_stops_the_run():
    rec = Recorder()

    def gone(ref):
        raise InputError(f"ref {ref} no longer resolves (it is gone)")
    runner = Runner(send=rec.send, send_mouse=rec.send_mouse, sleep=lambda s: None, locate=gone)
    steps = parse_steps([{"do": "key_down", "keys": "ctrl"}, {"do": "click", "ref": 3},
                         {"do": "key", "keys": "a"}])
    with pytest.raises(InputError, match="step 1 \\(click\\): ref 3 no longer"):
        runner.run(steps)
    assert runner.timeline[1]["failed"] and len(runner.timeline) == 2
    assert runner.released == ["key 0x11"]              # ctrl let go


def test_sequence_stopped_midway_reports_what_ran(monkeypatch):
    rec = Recorder()

    def not_in_front(window):
        if window == "B站":
            raise InputError("'B站' is not in front")
    monkeypatch.setattr(sequence.raw_input, "_require_windows", lambda: None)
    runner = Runner(send=rec.send, send_mouse=rec.send_mouse, sleep=lambda s: None,
                    check_window=not_in_front)
    result = sequence.run_sequence({"steps": ([
        {"do": "key", "keys": "a", "repeat": 2}, {"do": "click", "x": 5, "y": 5},
        {"do": "key", "keys": "b", "window": "记事本"}, {"do": "click", "x": 9, "y": 9, "window": "B站"},
        {"do": "key", "keys": "c"}])}, runner)
    assert result["completed"] is False and result["stopped_at"] == 3
    assert "step 3 (click)" in result["error"] and "not in front" in result["error"]
    assert result["actions"] == 4 and len(result["timeline"]) == 4
    assert all("end_ms" in entry for entry in result["timeline"])
    assert result["timeline"][3]["error"] == "'B站' is not in front"
    done = sequence.run_sequence({"steps": [{"do": "key", "keys": "a"}]},
                                 Runner(send=rec.send, send_mouse=rec.send_mouse))
    assert done["completed"] is True and "stopped_at" not in done and done["actions"] == 1


@pytest.mark.parametrize("raw, needle", [
    ([{"do": "click", "ref": 1, "x": 1, "y": 2}], "not both"),
    ([{"do": "click", "ref": "abc"}], "ref must be a number"),
    ([{"do": "click", "ref": 0}], "ref must be a number"),
    ([{"do": "key", "keys": "a", "ref": 2}], "does not take ref"),
    ([{"do": "wait", "ms": 5, "window": " "}], "window must be"),
])
def test_ref_and_window_fields_checked_up_front(raw, needle):
    with pytest.raises(InputError, match=needle):
        parse_steps(raw)


def test_drag_onto_a_ref_is_located_when_it_runs():
    rec, spots = Recorder(), {4: (100, 200), 9: (640, 360)}
    runner = Runner(send=rec.send, send_mouse=rec.send_mouse, sleep=lambda s: None,
                    locate=lambda ref: spots[ref])
    steps = parse_steps([{"do": "drag", "ref": 4, "to_ref": "#9"}])
    spots[9] = (700, 380)                               # the list moved after the find
    runner.run(steps)
    assert rec.mouse == [("drag", 100, 200, {"button": "left", "end_x": 700, "end_y": 380})]


@pytest.mark.parametrize("raw, needle", [
    ([{"do": "drag", "x": 1, "y": 1, "to_ref": 2, "end_x": 5, "end_y": 5}], "one of them"),
    ([{"do": "drag", "x": 1, "y": 1, "to_ref": "x"}], "to_ref: ref must be a number"),
    ([{"do": "click", "x": 1, "y": 1, "to_ref": 2}], "does not take to_ref"),
    ([{"do": "drag", "x": 1, "y": 1}], "end_x/end_y, dx/dy or to_ref"),
])
def test_to_ref_checked_up_front(raw, needle):
    with pytest.raises(InputError, match=needle):
        parse_steps(raw)
