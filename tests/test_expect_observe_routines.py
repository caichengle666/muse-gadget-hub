import json

import pytest

from musegadget import observe, routines, sequence, triggers
from musegadget.raw_input import InputError
from musegadget.sequence import Runner, parse_steps


class FakeCondition:
    """Answers check() from a list of (hit, point) results; remembers close()."""

    def __init__(self, results):
        self.results, self.closed = list(results), False

    def check(self):
        hit, point = self.results.pop(0) if len(self.results) > 1 else self.results[0]
        return hit, point, {"seen": hit}

    def close(self):
        self.closed = True


@pytest.fixture
def fake_conditions(monkeypatch):
    made = []

    def make(params):
        condition = FakeCondition(params.pop("_results", [(True, (5, 6))]))
        condition.params = params
        made.append(condition)
        return condition
    monkeypatch.setattr(triggers, "make_condition", make)
    return made


class Recorder:
    def __init__(self):
        self.mouse, self.events = [], []

    def send(self, events):
        self.events.append(events)

    def send_mouse(self, action, x, y, **options):
        self.mouse.append((action, x, y))


# --- expect -----------------------------------------------------------------

def test_expect_parsed_and_lets_pointer_step_skip_point(fake_conditions):
    steps = parse_steps([{"do": "click", "expect": {"when": "image", "template": "ok",
                                                     "timeout_ms": 500}}], scale=0.5)
    assert steps[0]["expect"]["timeout_ms"] == 500
    assert fake_conditions[0].params["scale"] == 0.5
    assert "x" not in steps[0]


@pytest.mark.parametrize("expect, needle", [
    ("pixel", "must be an object"),
    ({"when": "change"}, "expect.when must be one of"),
    ({"when": "process"}, "expect.when must be one of"),
    ({"when": "pixel", "x": 1, "y": 1}, "needs a color"),
    ({"when": "window", "window": "a", "timeout_ms": 999_999}, "timeout_ms must be"),
])
def test_bad_expect_rejected_up_front(expect, needle, fake_conditions):
    with pytest.raises(InputError, match=needle):
        parse_steps([{"do": "key", "keys": "a", "expect": expect}])


def test_expect_match_point_is_clicked(fake_conditions):
    rec = Recorder()
    steps = parse_steps([{"do": "click", "expect": {"when": "window", "window": "w",
                                                     "_results": [(True, (40, 50))]}}])
    runner = Runner(send=rec.send, send_mouse=rec.send_mouse, sleep=lambda s: None)
    runner.run(steps)
    assert rec.mouse == [("click", 40, 50)]
    assert runner.timeline[0]["expect"]["seen"] is True


def test_expect_waits_then_holds(fake_conditions):
    rec = Recorder()
    steps = parse_steps([{"do": "click", "x": 1, "y": 2,
                          "expect": {"when": "window", "window": "w", "timeout_ms": 5000,
                                     "interval_ms": 20,
                                     "_results": [(False, None), (False, None), (True, (9, 9))]}}])
    Runner(send=rec.send, send_mouse=rec.send_mouse, sleep=lambda s: None).run(steps)
    assert rec.mouse == [("click", 1, 2)]       # its own x/y win over the match


def test_expect_not_met_stops_the_sequence(fake_conditions, monkeypatch):
    monkeypatch.setattr(sequence.raw_input, "_require_windows", lambda: None)
    rec = Recorder()
    runner = Runner(send=rec.send, send_mouse=rec.send_mouse, sleep=lambda s: None)
    result = sequence.run_sequence({"steps": [
        {"do": "click", "x": 1, "y": 1},
        {"do": "click", "x": 2, "y": 2, "expect": {"when": "window", "window": "w",
                                                    "_results": [(False, None)]}},
    ]}, runner=runner)
    assert result["completed"] is False and result["stopped_at"] == 1
    assert "did not hold" in result["error"]
    assert rec.mouse == [("click", 1, 1)]
    assert fake_conditions[0].closed


# --- observe ----------------------------------------------------------------

def frame(width, height, changed=None, value=200):
    data = bytearray(width * height * 4)
    if changed:
        x, y = changed
        i = (y * width + x) * 4
        data[i:i + 3] = bytes([value] * 3)
    return bytes(data)


def test_changed_rect_pads_and_clips():
    assert observe.changed_rect(frame(50, 40), frame(50, 40), 50, 40) is None
    rect = observe.changed_rect(frame(50, 40), frame(50, 40, (2, 30)), 50, 40)
    assert rect == {"left": 0, "top": 22, "width": 11, "height": 17}


def test_parse_observe_options(monkeypatch):
    monkeypatch.setattr(observe.raw_input, "_virtual_rect",
                        lambda: {"left": 0, "top": 0, "width": 100, "height": 80})
    assert observe.parse(None) is None
    opts = observe.parse(True)
    assert opts["area"] == {"left": 0, "top": 0, "width": 100, "height": 80}
    assert opts["image"] and not opts["text"]
    area = observe.parse({"x": 10, "y": 10, "width": 20, "height": 20})["area"]
    assert area == {"left": 10, "top": 10, "width": 20, "height": 20}
    with pytest.raises(InputError, match="does not take"):
        observe.parse({"nope": 1})
    with pytest.raises(InputError, match="settle_ms"):
        observe.parse({"settle_ms": -1})


def test_observer_waits_for_still_screen_and_reports_change():
    shots = [frame(20, 20), frame(20, 20, (5, 5)), frame(20, 20, (5, 5), 120),
             frame(20, 20, (5, 5), 120)]
    clock = {"t": 0.0}

    def grab(*_):
        return shots.pop(0) if len(shots) > 1 else shots[0]

    def sleep(s):
        clock["t"] += 0.1
    options = {"area": {"left": 100, "top": 200, "width": 20, "height": 20},
               "settle_s": 0.25, "timeout_s": 3, "image": True, "text": False,
               "full": False, "language": None, "max_width": 1280}
    obs = observe.Observer(options, grab=grab, clock=lambda: clock["t"], sleep=sleep)
    out = obs.report()
    assert out["settled"] and out["changed"]
    assert out["rect"]["left"] == 100 and out["rect"]["top"] == 200
    assert out["image"]["origin"] == {"x": 100, "y": 200}
    assert out["image"]["data_b64"]


def test_observer_nothing_changed_returns_no_image():
    clock = {"t": 0.0}
    options = {"area": {"left": 0, "top": 0, "width": 10, "height": 10},
               "settle_s": 0.1, "timeout_s": 1, "image": True, "text": False,
               "full": False, "language": None, "max_width": 1280}
    obs = observe.Observer(options, grab=lambda *_: frame(10, 10), clock=lambda: clock["t"],
                           sleep=lambda s: clock.__setitem__("t", clock["t"] + 0.05))
    assert obs.report() == {"settled": True, "settle_ms": 100, "changed": False}


def test_run_sequence_adds_observed(monkeypatch):
    monkeypatch.setattr(sequence.raw_input, "_require_windows", lambda: None)

    class FakeObserver:
        def report(self):
            return {"changed": True}
    rec = Recorder()
    runner = Runner(send=rec.send, send_mouse=rec.send_mouse, sleep=lambda s: None)
    result = sequence.run_sequence({"steps": [{"do": "key", "keys": "a"}]},
                                   runner=runner, observer=FakeObserver())
    assert result["observed"] == {"changed": True}


# --- routines ---------------------------------------------------------------

def test_placeholders_and_fill():
    steps = [{"do": "type", "text": "{{addr}} / {{ 城市 }}"}, {"do": "type", "text": "{{addr}}"}]
    assert routines.placeholders(steps) == ["addr", "城市"]
    assert routines.fill(steps, {"addr": "A1", "城市": "东莞"})[0]["text"] == "A1 / 东莞"


def test_save_run_list_delete(tmp_path):
    steps = [{"do": "type", "text": "{{addr}}"}, {"do": "key", "keys": "enter"}]
    saved = routines.save({"name": "填地址", "steps": steps, "description": "表单"}, tmp_path)
    assert saved == {"saved": "填地址", "replaced": False, "steps": 2, "placeholders": ["addr"]}
    ran = []

    def run_steps(request):
        ran.append(request)
        return {"completed": True, "actions": 2}
    with pytest.raises(InputError, match="vars missing for addr"):
        routines.run({"name": "填地址"}, tmp_path, run_steps)
    out = routines.run({"name": "填地址", "vars": {"addr": "东莞"}, "observe": True},
                       tmp_path, run_steps)
    assert ran[0]["steps"][0]["text"] == "东莞" and ran[0]["observe"] is True
    assert out["routine"] == {"name": "填地址", "runs": 1, "finished": 1}
    listed = routines.list_routines({}, tmp_path)["routines"][0]
    assert listed["runs"] == 1 and listed["last_ok"] is True and listed["steps"] == 2
    assert routines.list_routines({"name": "填地址"}, tmp_path)["steps"] == steps
    assert routines.save({"name": "填地址", "steps": steps}, tmp_path)["replaced"] is True
    assert json.loads((tmp_path / "填地址.json").read_text(encoding="utf-8"))["runs"] == 0
    assert routines.delete({"name": "填地址"}, tmp_path) == {"deleted": "填地址"}
    with pytest.raises(InputError, match="no routine"):
        routines.run({"name": "填地址"}, tmp_path, run_steps)


def test_failed_run_is_counted(tmp_path):
    routines.save({"name": "r", "steps": [{"do": "key", "keys": "a"}]}, tmp_path)
    out = routines.run({"name": "r"}, tmp_path, lambda req: {"completed": False})
    assert out["routine"] == {"name": "r", "runs": 1, "finished": 0}


@pytest.mark.parametrize("params, needle", [
    ({"name": "../x", "steps": [{"do": "key", "keys": "a"}]}, "name must be"),
    ({"name": "r", "steps": []}, "non-empty"),
    ({"name": "r", "steps": [{"do": "jump"}]}, "do must be one of"),
    ({"name": "r", "steps": [{"do": "key", "keys": "a"}], "description": 5}, "description"),
])
def test_save_rejects_bad_input(params, needle, tmp_path):
    with pytest.raises(InputError, match=needle):
        routines.save(params, tmp_path)
    assert not list(tmp_path.glob("*.json"))
