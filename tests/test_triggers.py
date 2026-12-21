import threading

import pytest

from musegadget import triggers
from musegadget.raw_input import InputError
from musegadget.triggers import TriggerError


@pytest.fixture(autouse=True)
def instant_settle(monkeypatch):
    """Condition tests take the first reading as the baseline."""
    monkeypatch.setattr(triggers, "SETTLE_S", 0)


class Script:
    """A condition answering from a list of hits, then False forever."""
    rebases = False

    def __init__(self, hits, point=(5, 6), fail=0):
        self.hits, self.point, self.fail = list(hits), point, fail

    def check(self):
        if self.fail:
            self.fail -= 1
            raise OSError("screen locked")
        hit = self.hits.pop(0) if self.hits else False
        return hit, self.point, {"n": len(self.hits)}

    def summary(self):
        return {"script": True}


class FakeRunner:
    def __init__(self, error=None):
        self.calls, self.error, self.released = [], error, []

    def run(self, steps, match=None, stop=None):
        self.calls.append(match)
        if self.error:
            raise InputError(self.error)
        return len(steps)

    def release(self):
        return []


def run(condition, runner=None, **params):
    params = {"when": "window", "interval_ms": 20, "duration_ms": 2000,
              "steps": [{"do": "click"}], **params}
    trigger = triggers.build(params, condition=condition)
    trigger.runner = runner or FakeRunner()
    trigger.start()
    trigger.thread.join(5)
    return trigger


def test_edge_fires_once_per_rise_at_the_matched_point():
    trigger = run(Script([False, True, True, False, True, True]), max_fires=2)
    status = trigger.status()
    assert status["state"] == "done" and status["ended_because"] == "max_fires"
    assert status["fires"] == 2 and trigger.runner.calls == [(5, 6), (5, 6)]
    assert status["last_fires"][0]["point"] == {"x": 5, "y": 6} and status["checks"] == 5


def test_level_fires_while_true_respecting_cooldown():
    trigger = run(Script([True] * 6), fire="level", cooldown_ms=0, max_fires=4)
    assert trigger.fires == 4 and trigger.checks == 4


def test_edge_cooldown_keeps_it_armed():
    trigger = run(Script([True, False, True, True, True]), cooldown_ms=50, max_fires=2)
    assert trigger.fires == 2           # second rise fired once its cooldown passed


def test_rebasing_condition_fires_on_each_change():
    cond = Script([True, True, False, True])
    cond.rebases, cond.rebase = True, lambda: None
    assert run(cond, max_fires=3).fires == 3


def test_duration_ends_it_and_no_steps_just_records():
    trigger = run(Script([True]), steps=None, duration_ms=150)
    status = trigger.status()
    assert status["ended_because"] == "duration" and status["fires"] == 1
    assert trigger.runner.calls == [] and "actions" not in status["last_fires"][0]


def test_check_errors_recover_then_give_up():
    assert run(Script([True], fail=3), max_fires=1).fires == 1
    trigger = run(Script([], fail=10_000))
    assert trigger.state == "failed" and "screen locked" in trigger.error


def test_action_errors_stop_it():
    trigger = run(Script([True, False] * 10), runner=FakeRunner("blocked"))
    assert trigger.state == "failed" and trigger.reason == "action errors"
    assert trigger.status()["last_fires"][-1]["error"].endswith("blocked")


def test_stop_ends_a_running_trigger(monkeypatch):
    trigger = triggers.build({"when": "window", "interval_ms": 20, "duration_ms": 60_000},
                             condition=Script([]))
    trigger.runner = FakeRunner()
    monkeypatch.setitem(triggers._triggers, trigger.id, trigger)
    trigger.start()
    listed = triggers.list_triggers({"id": trigger.id})
    assert listed["running"] == 1
    stopped = triggers.stop({"id": trigger.id})["stopped"][0]
    assert stopped["state"] == "stopped" and not trigger.thread.is_alive()
    with pytest.raises(TriggerError, match="give id"):
        triggers.stop({})
    with pytest.raises(TriggerError, match="no trigger"):
        triggers.list_triggers({"id": "t999"})


@pytest.mark.parametrize("params, needle", [
    ({"when": "sound"}, "when must be one of"),
    ({"when": "window"}, "window needs window"),
    ({"when": "pixel", "x": 1}, "pixel needs x and y"),
    ({"when": "pixel", "x": 1, "y": 1, "color": "nope"}, "color must be"),
    ({"when": "element", "window": "x"}, "element needs"),
    ({"when": "element", "control_type": "Wombat"}, "unknown control_type"),
    ({"when": "text"}, "text needs text"),
    ({"when": "text", "text": "a", "zoom": 10}, "zoom must be"),
    ({"when": "change"}, "change needs an area"),
    ({"when": "change", "x": 0, "y": 0, "width": 4000, "height": 4000}, "too large"),
    ({"when": "window", "window": "a", "fire": "sometimes"}, "fire must be"),
    ({"when": "window", "window": "a", "interval_ms": 1}, "interval_ms must be"),
    ({"when": "window", "window": "a", "steps": [{}]}, "do must be"),
    ({"when": "window", "window": "a", "wait": True, "duration_ms": 700_000}, "wait=true allows"),
])
def test_build_rejects_bad_params(params, needle):
    with pytest.raises(TriggerError, match=needle):
        triggers.build(params)


def test_pixel_condition_color_and_change():
    colors = iter([(0, 200, 0), (10, 10, 10)])
    green = triggers.Pixel({"x": 3, "y": 4, "color": "#00FF00", "tolerance": 60},
                           read=lambda x, y: next(colors))
    assert green.check()[0] is True and green.check()[0] is False
    seq = iter([(1, 1, 1), (90, 1, 1), (90, 1, 1)])   # first check is the baseline
    change = triggers.Pixel({"x": 0, "y": 0}, read=lambda x, y: next(seq))
    assert change.rebases and change.check()[0] is False
    hit, point, detail = change.check()
    assert hit and point == (0, 0) and detail == {"color": "#5A0101"}
    change.rebase()
    assert change.check()[0] is False
    with pytest.raises(TriggerError, match="gone needs a color"):
        triggers.Pixel({"x": 0, "y": 0, "gone": True}, read=lambda x, y: (0, 0, 0))


def test_change_condition_on_window_area():
    shots = iter([bytes(16), bytes([200] * 16)])   # first check is the baseline
    window = {"rect": {"left": 10, "top": 20, "right": 12, "bottom": 22}, "state": "normal"}
    cond = triggers.Change({"window": "game"}, grab=lambda *a: next(shots),
                           find_window=lambda p: window)
    assert cond.area == {"left": 10, "top": 20, "width": 2, "height": 2}
    assert cond.check()[0] is False
    hit, point, detail = cond.check()
    assert hit and point == (11, 21) and detail["difference"] > 100


def test_change_ignores_what_its_own_actions_changed():
    shots = iter([bytes(16), bytes([200] * 16), bytes([90] * 16), bytes([90] * 16), bytes(16)])
    cond = triggers.Change({"x": 0, "y": 0, "width": 2, "height": 2}, grab=lambda *a: next(shots))
    assert cond.check()[0] is False and cond.check()[0] is True
    cond.rebase()                       # the fire's click turned the area to 90
    assert cond.check()[0] is False     # new baseline, taken after the actions
    assert cond.check()[0] is False and cond.check()[0] is True


def test_baseline_waits_for_the_picture_to_hold_still(monkeypatch):
    monkeypatch.setattr(triggers, "SETTLE_S", 0.25)
    t = [0.0]
    base = triggers.Baseline(lambda a, b: abs(a - b), 5, clock=lambda: t[0])
    for at, reading in [(0, 0), (0.1, 50), (0.2, 90), (0.3, 92)]:   # still rendering
        t[0] = at
        assert base.offer(reading) is None
    t[0] = 0.45
    assert base.offer(91) == 90         # held within tolerance for 0.25 s
    base.reset()
    for at in (1.0, 1.3, 1.6, 1.9):     # an animation that never stops
        t[0] = at
        assert base.offer(int(at * 100)) is None
    t[0] = 2.0
    assert base.offer(200) == 200       # SETTLE_MAX_S: take what it is


def test_area_scale_and_conflicts():
    area = triggers.area_of({"x": 100, "y": 50, "width": 200, "height": 100,
                             "scale": 0.5, "origin_x": 10, "origin_y": 0})
    assert area == {"left": 210, "top": 100, "width": 400, "height": 200}
    with pytest.raises(TriggerError, match="not both"):
        triggers.area_of({"x": 1, "y": 1, "width": 1, "height": 1, "window": "a"})
    with pytest.raises(TriggerError, match="minimized"):
        triggers.area_of({"window": "a"}, lambda p: {"state": "minimized", "rect": {}})


def test_window_element_and_text_conditions():
    win = triggers.Window({"window": "确认"}, find=lambda t: [
        {"title": "确认", "hwnd": 7, "rect": {"left": 0, "top": 0, "right": 100, "bottom": 50}}])
    assert win.check() == (True, (50, 25), {"title": "确认", "hwnd": 7})
    gone = triggers.Window({"window": "x", "gone": True}, find=lambda t: [])
    assert gone.check() == (True, None, {})
    element = triggers.Element({"name": "OK"}, find=lambda: {
        "name": "OK", "control_type": "Button", "center": {"x": 3, "y": 4}})
    assert element.check() == (True, (3, 4), {"name": "OK", "control_type": "Button"})
    words = [{"text": "开始", "rect": {"left": 0, "top": 0, "width": 20, "height": 10}}]
    toast = [{"text": "小马哥触发测试", "words": []}, {"text": "开始", "words": words},
             {"text": "正文第二行", "words": []}]
    text = triggers.Text({"text": "开始"}, read=lambda: toast)
    assert text.check() == (True, (10, 5), {"line": "开始",
                                            "lines": ["小马哥触发测试", "开始", "正文第二行"]})
    many = [{"text": "字" * 100, "words": []}] * 60
    assert len(triggers.texts(many)) == triggers.MAX_FIRE_CHARS // 100


def test_start_caps_running(monkeypatch):
    monkeypatch.setattr(triggers, "make_condition", lambda params: Script([False]))
    busy = {f"x{i}": type("T", (), {"state": "running"})() for i in range(triggers.MAX_RUNNING)}
    monkeypatch.setattr(triggers, "_triggers", busy)
    with pytest.raises(TriggerError, match="already running"):
        triggers.start({"when": "window", "window": "a"})


def test_watch_loop_closes_its_condition():
    cond = Script([True])
    closed = []
    cond.close = lambda: closed.append(True)
    run(cond, max_fires=1)
    assert closed == [True]


def test_status_says_how_the_screen_is_read():
    cond = Script([True])
    assert "capture" not in run(cond, max_fires=1).status()
    cond = Script([True])
    cond.reader = type("R", (), {"backend": "gdi", "note": "DuplicateOutput failed"})()
    status = run(cond, max_fires=1).status()
    assert status["capture"] == "gdi" and status["capture_note"] == "DuplicateOutput failed"


def test_pixel_reads_through_an_area_reader(monkeypatch):
    seen = []

    class Reader:
        backend, note = "dxgi", ""

        def __init__(self, *area):
            seen.append(area)

        def read(self):
            return bytes([0, 255, 0, 255])      # BGRA green

        def close(self):
            seen.append("closed")
    monkeypatch.setattr(triggers.pixels, "AreaReader", Reader)
    pixel = triggers.Pixel({"x": 3, "y": 4, "color": "#00FF00"})
    assert pixel.check()[0] is True and seen == [(3, 4, 1, 1)]
    pixel.close()
    assert seen[-1] == "closed"


def test_threads_are_daemons():
    trigger = triggers.build({"when": "window", "interval_ms": 20, "duration_ms": 100},
                             condition=Script([]))
    trigger.runner = FakeRunner()
    trigger.start()
    assert trigger.thread.daemon and isinstance(trigger.stop_event, threading.Event)
    trigger.thread.join(2)


def test_text_trigger_fails_fast_without_ocr(monkeypatch):
    from musegadget import ocr
    monkeypatch.setattr(ocr, "_engine", None)
    monkeypatch.setattr(ocr, "missing", lambda: ["rapidocr"])
    with pytest.raises(TriggerError, match="PaddleOCR"):
        triggers.build({"when": "text", "text": "开始"})


def test_steps_as_an_array_and_empty_array():
    trigger = run(Script([True]), steps=[{"do": "click"}], max_fires=1)
    assert trigger.runner.calls == [(5, 6)]
    assert run(Script([True]), steps=[], max_fires=1).steps is None


def test_notify_sends_each_fire_with_a_gap(monkeypatch):
    sent = []
    chats = []
    monkeypatch.setattr(triggers.notify, "send",
                        lambda text, on_error=None, chat=None, account=None, on_ok=None: sent.append(text) or chats.append(chat) or True)
    trigger = run(Script([True] * 4), fire="level", cooldown_ms=0, max_fires=3, notify="门铃亮了")
    assert trigger.fires == 3 and len(sent) == 1          # 5 s gap holds the next two
    assert sent[0].startswith("门铃亮了\n") and '"trigger":"' in sent[0]
    status = trigger.status()
    assert status["notified"] == 1 and status["notify_to"] == "main chat" and chats == [None]
    assert [f["notified"] for f in status["last_fires"]] == [True, False, False]
    trigger = run(Script([True]), max_fires=1, notify="门铃亮了", notify_chat=" side-1 ")
    assert chats[-1] == "side-1" and trigger.status()["notify_to"] == "side-1"


def test_notify_offline_and_failure(monkeypatch):
    sent = []
    monkeypatch.setattr(triggers.notify, "send", lambda text, on_error=None, chat=None, account=None, on_ok=None: sent.append(text) and False)
    trigger = run(Script([], fail=10_000), notify="watch")
    assert trigger.state == "failed" and '"state":"failed"' in sent[-1]
    trigger = run(Script([True]), max_fires=1, notify="watch")
    assert "not connected" in trigger.status()["last_error"]


def test_notify_must_be_text():
    with pytest.raises(TriggerError, match="notify must be"):
        triggers.build({"when": "window", "window": "a", "notify": "  "})
    with pytest.raises(TriggerError, match="needs notify"):
        triggers.build({"when": "window", "window": "a", "notify_chat": "side-1"})
    with pytest.raises(TriggerError, match="chat session id"):
        triggers.build({"when": "window", "window": "a", "notify": "x", "notify_chat": ""})
