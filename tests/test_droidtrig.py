"""Android triggers: the phone's conditions, steps and the shared engine."""
import base64
import threading

import pytest

from musegadget import host, triggers
from musegadget.platforms.android import droid, droidtrig
from musegadget.triggers import TriggerError


class FakeBridge:
    def __init__(self, answers=None):
        self.calls = []
        self.answers = answers or {}

    def __call__(self, op, args):
        if op == "windows" and "windows" not in self.answers:
            return {"windows": []}         # input.* guard lookups: not part of what these check
        self.calls.append((op, args))
        answer = self.answers.get(op, {"done": True})
        return answer(args) if callable(answer) else answer


@pytest.fixture
def bridge(monkeypatch):
    monkeypatch.setattr(host, "WINDOWS", False)
    monkeypatch.setattr(host, "ANDROID", True)
    fake = FakeBridge()
    droid.use(fake)
    yield fake
    droid.use(None)
    triggers.stop({"all": True}, reason="shutdown")


def bgra(r, g, b, count=1):
    return base64.b64encode(bytes([b, g, r, 255]) * count).decode()


def test_unknown_condition_on_the_phone(bridge):
    with pytest.raises(TriggerError, match="on the phone"):
        triggers.build({"when": "process", "exe": "x"})


def test_element_checks_keep_muse_refs_and_tap_the_match(bridge):
    nodes = []
    bridge.answers["find"] = lambda a: {"nodes": list(nodes)}
    trigger = triggers.build({"when": "element", "text": "OK", "steps": [{"do": "tap"}],
                              "max_fires": 1, "interval_ms": 50})
    assert trigger.interval_s == 0.05
    hit, _point, _ = trigger.condition.check()
    assert not hit
    assert bridge.calls[-1] == ("find", {"max": 1, "keep": False, "text": "OK"})
    nodes.append({"text": "OK", "class": "Button", "bounds": [100, 200, 300, 400]})
    triggers._launch(trigger)
    trigger.thread.join(3)
    assert trigger.state == "done" and trigger.fires == 1
    op, args = [c for c in bridge.calls if c[0] == "gesture"][0]
    assert args["strokes"][0]["points"] == [[200, 300]]
    assert trigger.status()["last_fires"][0]["point"] == {"x": 200, "y": 300}


def test_element_needs_criteria_and_gone_flips(bridge):
    with pytest.raises(TriggerError, match="element needs"):
        triggers.build({"when": "element", "package": "com.app"})
    bridge.answers["find"] = {"nodes": []}
    cond = triggers.make_condition({"when": "element", "id": "send", "gone": True})
    assert cond.check()[0] is True


def test_window_matches_title_or_package(bridge):
    bridge.answers["windows"] = {"windows": [
        {"id": 3, "type": "app", "package": "com.tencent.mm", "title": "微信", "bounds": [0, 0, 100, 200]}]}
    hit, point, detail = triggers.make_condition({"when": "window", "window": "tencent"}).check()
    assert hit and point == (50, 100) and detail["package"] == "com.tencent.mm"
    assert not triggers.make_condition({"when": "window", "window": "支付宝"}).check()[0]


def test_pixel_reads_one_screen_pixel(bridge):
    bridge.answers["pixels"] = lambda a: {"width": 1, "height": 1, "data_b64": bgra(255, 0, 0)}
    cond = triggers.make_condition({"when": "pixel", "x": 10, "y": 20, "color": "#FF0000"})
    hit, point, detail = cond.check()
    assert hit and point == (10, 20) and detail["color"] == "#FF0000"
    assert bridge.calls[-1][1]["area"] == {"x": 10, "y": 20, "width": 1, "height": 1}


def test_pixel_and_change_respect_the_screenshot_rate(bridge):
    with pytest.raises(TriggerError, match="interval_ms must be 350"):
        triggers.build({"when": "pixel", "x": 1, "y": 1, "color": "#000000", "interval_ms": 100})


def test_change_needs_an_area_and_shrinks_it(bridge):
    with pytest.raises(TriggerError, match="give x, y, width, height"):
        triggers.make_condition({"when": "change", "window": "x"})
    bridge.answers["pixels"] = lambda a: {"data_b64": bgra(0, 0, 0, 4)}
    cond = triggers.make_condition({"when": "change", "x": 0, "y": 0, "width": 800, "height": 600})
    cond.check()
    assert bridge.calls[-1][1]["max_side"] == droidtrig.CHANGE_SIDE


def test_notification_events_since_start(bridge):
    queue = {"seq": 7, "events": []}
    bridge.answers["events"] = lambda a: {"seq": 7} if a["after"] < 0 else dict(queue)
    cond = triggers.make_condition({"when": "notification", "package": "tencent", "text": "红包"})
    assert bridge.calls[-1] == ("events", {"after": -1})
    queue.update(seq=9, events=[
        {"seq": 8, "kind": "notification", "package": "com.tencent.mm", "title": "群", "body": "[微信红包]"},
        {"seq": 9, "kind": "notification", "package": "com.tencent.mm", "body": "你好"}])
    hit, _, detail = cond.check()
    assert hit and [e["seq"] for e in detail["events"]] == [8]
    assert bridge.calls[-1] == ("events", {"after": 7})
    cond.check()
    assert bridge.calls[-1] == ("events", {"after": 9})


def test_foreground_ignores_the_same_screen_redrawing(bridge):
    batches = [{"seq": 2, "events": [
        {"kind": "window", "package": "com.a", "class": "Main"},
        {"kind": "window", "package": "com.a", "class": "Main"},
        {"kind": "notification", "package": "com.a"}]},
        {"seq": 3, "events": [{"kind": "window", "package": "com.a", "class": "Main"}]}]
    bridge.answers["events"] = lambda a: {"seq": 1} if a["after"] < 0 else batches.pop(0)
    cond = triggers.make_condition({"when": "foreground", "package": "com.a"})
    hit, _, detail = cond.check()
    assert hit and len(detail["events"]) == 1
    assert not cond.check()[0]
    with pytest.raises(TriggerError, match="gone does not apply"):
        triggers.make_condition({"when": "foreground", "gone": True})


def test_steps_parse_and_run(bridge):
    steps = droidtrig.parse_steps([
        {"do": "swipe", "x": 10, "y": 20, "end_x": 30, "end_y": 40, "duration_ms": 200},
        {"do": "tap", "repeat": 2, "gap_ms": 1},
        {"do": "key", "keys": "back"}, {"do": "type", "text": "你好"}, {"do": "wait", "ms": 1}])
    sent = droidtrig.Runner().run(steps, (5, 6), threading.Event())
    assert sent == 6
    ops = [op for op, _ in bridge.calls]
    assert ops == ["gesture", "gesture", "gesture", "key", "type"]
    assert bridge.calls[1][1]["strokes"][0]["points"] == [[5, 6]]


@pytest.mark.parametrize("steps, error", [
    ([{"do": "click"}], "do must be one of"),
    ([{"do": "swipe", "x": 1, "y": 1}], "needs end_x"),
    ([{"do": "key", "keys": "f5"}], "keys must be one of"),
    ([{"do": "tap", "button": "left"}], "does not take button"),
])
def test_bad_steps(bridge, steps, error):
    with pytest.raises(TriggerError, match=error):
        droidtrig.parse_steps(steps)


def test_a_step_with_nothing_matched_fails_the_fire(bridge):
    steps = droidtrig.parse_steps([{"do": "tap"}])
    with pytest.raises(TriggerError, match="nothing matched"):
        droidtrig.Runner().run(steps, None, threading.Event())


def test_file_trigger_works_on_the_phone(bridge, tmp_path):
    trigger = triggers.build({"when": "file", "path": str(tmp_path)})
    try:
        assert trigger.when == "file" and trigger.steps is None
    finally:
        trigger.condition.close()
