"""Feature 1: every action command's result says done / not_sent / unknown."""
from __future__ import annotations

import asyncio
import time

import pytest

from musegadget import humaninput, outcome, raw_input, sequence
from musegadget.executor import Executor
from musegadget.link_client import InvokeCache
from musegadget.platforms.windows import uia, winmgr
from musegadget.raw_input import InputError
from musegadget.sequence import Runner, parse_steps


@pytest.fixture(autouse=True)
def quiet_human():
    humaninput.reset_for_tests()
    yield
    humaninput.reset_for_tests()


class Sends:
    """Every input API a Windows action can reach, recorded (none may run on not_sent)."""

    def __init__(self, monkeypatch):
        self.calls = []
        monkeypatch.setattr(uia, "_send_input", self._send)
        monkeypatch.setattr(uia, "_mouse_click", lambda *a, **k: self._record("click", a))
        monkeypatch.setattr(uia, "_type_text", lambda text, **k: self._record("type", text))
        monkeypatch.setattr(uia, "_press_keys", lambda vks: self._record("keys", vks))
        monkeypatch.setattr(uia, "release_modifiers", lambda *a, **k: [])
        monkeypatch.setattr(raw_input, "_require_windows", lambda: None)
        monkeypatch.setattr(raw_input, "_virtual_rect",
                            lambda: {"left": 0, "top": 0, "width": 1920, "height": 1080})
        monkeypatch.setattr(raw_input, "_add_foreground", lambda result: None)
        monkeypatch.setattr(raw_input, "cursor", lambda p: {"cursor": {"x": 0, "y": 0}})
        monkeypatch.setattr(raw_input.time, "sleep", lambda s: None)
        monkeypatch.setattr(uia.time, "sleep", lambda s: None)
        monkeypatch.setattr(winmgr, "check_click_target", lambda x, y, w=None: None)
        monkeypatch.setattr(winmgr, "check_typing_target", lambda w=None: None)
        monkeypatch.setattr(winmgr, "remember_target", lambda h: None)
        monkeypatch.setattr(winmgr, "window_at", lambda x, y: 0)

    def _send(self, events):
        outcome.sending()           # as the real one does, right before SendInput
        self.calls.append(("send", len(events)))

    def _record(self, kind, what):
        outcome.sending()
        self.calls.append((kind, what))


@pytest.fixture
def sends(monkeypatch):
    return Sends(monkeypatch)


def run(command, params):
    return Executor(windows=True).run(command, params)


# --- not_sent: refused before anything is sent ---------------------------------

def test_stale_ref_click_is_not_sent_and_sends_nothing(sends, monkeypatch):
    def stale(ref, stale_ok=False):
        raise uia.UiaError(f"ref {ref} is stale (snapshot 3): name changed; run ui.find again")
    monkeypatch.setattr(uia, "ref_point", stale)
    result = run("input.mouse", {"action": "click", "ref": 7})
    assert result["ok"] is False
    assert (result["outcome"], result["outcome_reason"]) == ("not_sent", "ref_stale")
    assert "[outcome not_sent: ref_stale]" in result["error"]
    assert sends.calls == []                # no input API was called


def test_focus_guard_refusal_is_not_sent(sends, monkeypatch):
    def refuse(window=None):
        raise winmgr.WindowError("the window in front is 'Chat' (chat.exe), not 'Notes' that was "
                                 "being worked on; bring it to front")
    monkeypatch.setattr(winmgr, "check_typing_target", refuse)
    result = run("input.keyboard", {"text": "hello"})
    assert (result["outcome"], result["outcome_reason"]) == ("not_sent", "focus_changed")
    assert sends.calls == []


def test_click_guard_refusal_is_not_sent(sends, monkeypatch):
    def refuse(x, y, window=None):
        raise winmgr.WindowError("at (5, 5) is 'Ad' (ad.exe), not 'Notes' you were working in")
    monkeypatch.setattr(winmgr, "check_click_target", refuse)
    result = run("input.mouse", {"action": "click", "x": 5, "y": 5})
    assert (result["outcome"], result["outcome_reason"]) == ("not_sent", "focus_changed")
    assert sends.calls == []


def test_bad_params_are_not_sent(sends):
    result = run("input.keyboard", {})
    assert (result["outcome"], result["outcome_reason"]) == ("not_sent", "invalid_params")
    assert sends.calls == []


def test_guard_refusal_is_not_sent(sends):
    class Rules:
        def check(self, command, params):
            return "refused by the owner's rules: no typing"
        exec_guard = None
    result = Executor(windows=True, guard=Rules()).run("input.keyboard", {"text": "x"})
    assert (result["outcome"], result["outcome_reason"]) == ("not_sent", "guard_refused")
    assert sends.calls == []


# --- done / unknown --------------------------------------------------------------

def test_a_sent_action_without_a_check_is_done_sent(sends):
    result = run("input.mouse", {"action": "click", "x": 10, "y": 10})
    assert result["ok"] is True
    payload = result["payload"]
    assert (payload["outcome"], payload["outcome_reason"]) == ("done", "sent")
    assert sends.calls


def test_an_error_after_sending_is_unknown(sends, monkeypatch):
    def blocked(events):
        outcome.sending()
        raise uia.UiaError("SendInput was blocked (screen locked, or the target window runs elevated)")
    monkeypatch.setattr(uia, "_send_input", blocked)
    result = run("input.mouse", {"action": "click", "x": 10, "y": 10})
    assert (result["outcome"], result["outcome_reason"]) == ("unknown", "error_after_send")


def test_an_unexpected_exception_after_sending_is_unknown(sends, monkeypatch):
    def boom(events):
        outcome.sending()
        raise RuntimeError("driver hiccup")
    monkeypatch.setattr(uia, "_send_input", boom)
    result = run("input.mouse", {"action": "click", "x": 10, "y": 10})
    assert result["outcome"] == "unknown"


def test_read_back_decides_done_or_unknown():
    assert outcome.from_payload({"verified": True}, True)["outcome_reason"] == "confirmed"
    bad = outcome.from_payload({"verified": False}, True)
    assert (bad["outcome"], bad["outcome_reason"]) == ("unknown", "readback_mismatch")
    assert outcome.from_payload({"observed": {"changed": False}}, True)["outcome"] == "unknown"
    assert outcome.from_payload({"observed": {"changed": True}}, True)["outcome_reason"] == "observed"
    assert outcome.from_payload({}, False)["outcome_reason"] == "ok"


def test_an_exception_can_say_it_was_not_sent():
    error = uia.UiaError("could not find the element again; it was NOT clicked")
    error.outcome_state = outcome.NOT_SENT
    assert outcome.for_error(error, sent=True)["outcome"] == "not_sent"


def test_read_only_commands_carry_no_outcome(monkeypatch):
    executor = Executor(windows=True)
    monkeypatch.setitem(executor._handlers, "ui.find", lambda p: {"elements": []})
    result = executor.run("ui.find", {"name": "x"})
    assert "outcome" not in result["payload"]
    assert not outcome.is_action("ui.act", {"action": "get_text"})
    assert not outcome.is_action("browser.tabs", {})
    assert outcome.is_action("browser.tabs", {"action": "close"})


def test_worst_of():
    assert outcome.worst(["done", "not_sent", "done"]) == "not_sent"
    assert outcome.worst(["done", "not_sent", "unknown"]) == "unknown"
    assert outcome.worst([]) == "done"


# --- input.sequence: each step, then the worst -------------------------------------

class Recorder:
    def __init__(self, fail_at=None, after_send=True):
        self.keys, self.fail_at, self.after_send = [], fail_at, after_send

    def send(self, events):
        index = len(self.keys)
        if index == self.fail_at:
            if self.after_send:
                outcome.sending()
            raise InputError("SendInput was blocked")
        outcome.sending()
        self.keys.append(events)

    def send_mouse(self, *a, **k):
        outcome.sending()


def _keys_steps():
    return [{"do": "key", "keys": "a"}, {"do": "key", "keys": "b"}, {"do": "key", "keys": "c"}]


def test_sequence_second_step_unknown_makes_the_batch_unknown_and_stops(monkeypatch):
    monkeypatch.setattr(sequence.raw_input, "_require_windows", lambda: None)
    rec = Recorder(fail_at=1, after_send=True)
    runner = Runner(send=rec.send, send_mouse=rec.send_mouse, sleep=lambda s: None)
    result = sequence.run_sequence({"steps": _keys_steps()}, runner=runner)
    steps = result["step_outcomes"]
    assert [s["outcome"] for s in steps] == ["done", "unknown", "not_sent"]
    assert len(rec.keys) == 1                       # the third step never ran
    assert result["outcome"] == "unknown" and result["stopped_at"] == 1


def test_sequence_stopped_before_sending_is_not_sent_with_where(monkeypatch):
    monkeypatch.setattr(sequence.raw_input, "_require_windows", lambda: None)
    rec = Recorder()
    runner = Runner(send=rec.send, send_mouse=rec.send_mouse, sleep=lambda s: None,
                    check_window=lambda w: (_ for _ in ()).throw(InputError("'Notes' is not in front")))
    result = sequence.run_sequence({"steps": [{"do": "key", "keys": "a"},
                                              {"do": "key", "keys": "b", "window": "Notes"},
                                              {"do": "key", "keys": "c"}]}, runner=runner)
    assert [s["outcome"] for s in result["step_outcomes"]] == ["done", "not_sent", "not_sent"]
    assert result["step_outcomes"][1]["outcome_reason"] == "focus_changed"
    assert result["outcome"] == "not_sent" and result["outcome_stopped_at"] == 1
    assert "stopped at step 1" in result["outcome_detail"]


def test_sequence_all_sent_is_done(monkeypatch):
    monkeypatch.setattr(sequence.raw_input, "_require_windows", lambda: None)
    rec = Recorder()
    runner = Runner(send=rec.send, send_mouse=rec.send_mouse, sleep=lambda s: None)
    result = sequence.run_sequence({"steps": _keys_steps() + [{"do": "wait", "ms": 1}]}, runner=runner)
    assert (result["outcome"], result["outcome_reason"]) == ("done", "sent")
    assert result["step_outcomes"][-1]["outcome_reason"] == "ok"      # a wait sends nothing


class StillObserver:
    def __init__(self, changed):
        self.changed = changed

    def report(self):
        return {"settled": True, "settle_ms": 250, "changed": self.changed}

    def close(self):
        pass


def test_observe_without_change_is_unknown(monkeypatch):
    monkeypatch.setattr(sequence.raw_input, "_require_windows", lambda: None)
    rec = Recorder()
    runner = Runner(send=rec.send, send_mouse=rec.send_mouse, sleep=lambda s: None)
    result = sequence.run_sequence({"steps": [{"do": "click", "x": 1, "y": 1}]},
                                   runner=runner, observer=StillObserver(False))
    assert (result["outcome"], result["outcome_reason"]) == ("unknown", "no_change")
    result = sequence.run_sequence({"steps": [{"do": "click", "x": 1, "y": 1}]},
                                   runner=Runner(send=rec.send, send_mouse=rec.send_mouse,
                                                 sleep=lambda s: None),
                                   observer=StillObserver(True))
    assert (result["outcome"], result["outcome_reason"]) == ("done", "observed")


def test_parse_errors_of_a_sequence_are_not_sent(sends):
    result = run("input.sequence", {"steps": [{"do": "fly"}]})
    assert (result["outcome"], result["outcome_reason"]) == ("not_sent", "invalid_params")
    assert sends.calls == []


# --- Android bridge: acted=false is not_sent ----------------------------------------

def test_android_bridge_says_whether_it_acted():
    from musegadget.platforms.android import droid
    answers = {"act": {"error": "node 4 changed since ui.find", "acted": False},
               "gesture": {"error": "the gesture was cancelled", "acted": True},
               "key": {"error": "old app, no acted field"}}
    droid.use(lambda op, args: answers[op])
    try:
        for op, sent in (("act", False), ("gesture", True), ("key", True)):
            with outcome.tracking() as tracker:
                with pytest.raises(droid.DroidError):
                    droid.call(op)
            assert tracker.sent is sent, op
    finally:
        droid.use(None)


# --- the link never runs an action twice ---------------------------------------------

def test_a_repeat_after_the_result_expired_is_unknown_not_run():
    from tests.test_robustness import _session
    now = [0.0]
    cache = InvokeCache(size=64, ttl=600, clock=lambda: now[0])
    calls = []

    def runner(name, params, timeout_ms):
        calls.append(name)
        return {"ok": True, "payload": {"outcome": "done", "outcome_reason": "sent"}}

    async def body():
        first, _ = _session(runner, cache)
        await first._invoke({"id": "a1", "command": "input.mouse", "params": {"x": 1, "y": 1}})
        now[0] = 3600                  # the result aged out of the cache
        second, sent = _session(runner, cache)
        await second._invoke({"id": "a1", "command": "input.mouse", "params": {"x": 1, "y": 1}})
        return sent

    sent = asyncio.run(body())
    assert calls == ["input.mouse"]
    assert sent[0]["ok"] is False
    assert (sent[0]["outcome"], sent[0]["outcome_reason"]) == ("unknown", "replay_refused")


def test_an_interrupted_action_is_kept_as_unknown_for_its_repeat():
    from tests.test_robustness import _session
    cache = InvokeCache()

    class Crash(BaseException):
        pass

    def crash(name, params, timeout_ms):
        raise Crash()               # a BaseException escapes the run

    async def body():
        first, _ = _session(crash, cache)
        await asyncio.gather(first._invoke({"id": "b1", "command": "input.keyboard", "params": {}}),
                             return_exceptions=True)
        calls = []
        second, sent = _session(lambda *a: calls.append(a) or {"ok": True, "payload": {}}, cache)
        await second._invoke({"id": "b1", "command": "input.keyboard", "params": {}})
        return calls, sent

    calls, sent = asyncio.run(body())
    assert calls == []
    assert sent[0]["outcome"] == "unknown"


# --- cost -----------------------------------------------------------------------------

def test_outcome_and_human_check_add_under_a_millisecond(monkeypatch):
    executor = Executor(windows=True)
    monkeypatch.setitem(executor._handlers, "input.mouse", lambda p: {"x": 1})
    monkeypatch.setitem(executor._handlers, "ui.find", lambda p: {"x": 1})
    monkeypatch.setattr("musegadget.inputlock.needs_lock", lambda c, p: False)
    humaninput.note_human("mouse", at=time.monotonic() - 60)       # a stale input to compare

    def average(command):
        n = 400
        began = time.perf_counter()
        for _ in range(n):
            executor._run_command(command, {"action": "move", "x": 1, "y": 1})
        return (time.perf_counter() - began) / n

    average("input.mouse"), average("ui.find")          # warm up
    action, plain = min(average("input.mouse") for _ in range(3)), min(average("ui.find") for _ in range(3))
    assert action - plain < 0.001, (action, plain)
    # the parts alone, far below
    began = time.perf_counter()
    for _ in range(10_000):
        with outcome.tracking() as tracker:
            humaninput.interference()
        outcome.apply({"ok": True, "payload": {}}, tracker.sent)
    assert (time.perf_counter() - began) / 10_000 < 0.0001


# --- Android and Linux through the executor ------------------------------------------

def test_android_stale_node_is_not_sent_and_gesture_failure_unknown(monkeypatch):
    from musegadget import host
    from musegadget.platforms.android import droid
    from tests.test_android import FakeBridge
    monkeypatch.setattr(host, "WINDOWS", False)
    monkeypatch.setattr(host, "ANDROID", True)
    fake = FakeBridge({"center": {"error": "node 4 changed since ui.find; find it again"},
                       "gesture": {"error": "the gesture was cancelled", "acted": True}})
    droid.use(fake)
    try:
        executor = Executor(windows=False, android=True)
        stale = executor.run("input.touch", {"ref": 4})
        assert (stale["outcome"], stale["outcome_reason"]) == ("not_sent", "ref_stale")
        assert not [op for op, _ in fake.calls if op in droid.ACTION_OPS]
        cancelled = executor.run("input.touch", {"x": 5, "y": 5})
        assert cancelled["outcome"] == "unknown"
        fake.answers["gesture"] = {"done": True}
        done = executor.run("input.touch", {"x": 5, "y": 5})
        assert (done["payload"]["outcome"], done["payload"]["outcome_reason"]) == ("done", "sent")
    finally:
        droid.use(None)


def test_linux_stale_ref_is_not_sent_and_sends_nothing(monkeypatch):
    from musegadget import host
    from musegadget.platforms.linux import xinput, xsession
    monkeypatch.setattr(host, "WINDOWS", False)
    sent = []
    monkeypatch.setattr(xsession, "run_input", lambda fn: sent.append(fn) or fn(None))

    def stale(ref, stale_ok=False):
        raise xsession.XError(f"ref {ref} is stale (snapshot 2): name changed; run ui.find again")
    monkeypatch.setattr(xinput, "_ref_point", stale)
    result = Executor(windows=False, desktop=True).run("input.mouse", {"ref": 3})
    assert (result["outcome"], result["outcome_reason"]) == ("not_sent", "ref_stale")
    assert sent == []


# --- acceptance: every action command, every return path ------------------------------

def _platform_actions():
    from musegadget import executor as ex
    out = []
    for label, kwargs in (("windows", {"windows": True}),
                          ("linux", {"windows": False, "desktop": True}),
                          ("android", {"windows": False, "android": True})):
        specs = ex.command_specs(kwargs.get("windows", False), kwargs.get("desktop", False),
                                 kwargs.get("android", False))
        out += [(label, kwargs, name) for name in sorted(outcome.ACTION_COMMANDS) if name in specs]
    return out


ACTION_PARAMS = {"ui.act": {"action": "click"}, "browser.tabs": {"action": "close"},
                 "ui.alert": {"action": "accept"}}


@pytest.mark.parametrize("label,kwargs,command", _platform_actions())
def test_every_action_path_carries_an_outcome(label, kwargs, command, monkeypatch):
    from musegadget import executor as ex
    monkeypatch.setattr("musegadget.inputlock.needs_lock", lambda c, p: False)
    executor = Executor(**kwargs)
    params = dict(ACTION_PARAMS.get(command, {}))

    def handler(behaviour):
        def run(p):
            if behaviour == "sent_error":
                outcome.sending()
                raise uia.UiaError("blocked half way")
            if behaviour == "pre_error":
                raise uia.UiaError("give x and y")
            if behaviour == "crash":
                raise RuntimeError("bug")
            if behaviour == "big":
                outcome.sending()
                return {"blob": "x" * 400_000}
            outcome.sending()
            return {"fine": True}
        return run

    expected = {"ok": ("done", True), "sent_error": ("unknown", False), "pre_error": ("not_sent", False),
                "crash": ("not_sent", False), "big": ("done", False)}
    for behaviour, (state, ok) in expected.items():
        monkeypatch.setitem(executor._handlers, command, handler(behaviour))
        result = executor.run(command, params)
        where = result["payload"] if result["ok"] else result
        assert result["ok"] is ok, (command, behaviour, result)
        assert where["outcome"] == state, (label, command, behaviour, result)
        assert where["outcome_reason"]
    humaninput.note_human("mouse")
    monkeypatch.setitem(executor._handlers, command, handler("ok"))
    result = executor.run(command, params)
    where = result["payload"] if result["ok"] else result
    if outcome.human_checked(command):
        assert (where["outcome"], where["outcome_reason"]) == ("not_sent", "human_interference")
    else:
        assert where["outcome"] == "done"
    assert ex.command_specs(kwargs.get("windows", False), kwargs.get("desktop", False),
                            kwargs.get("android", False))[command]["optional"].get("force") \
        or not outcome.human_checked(command)


def test_unknown_or_unresolvable_ref_is_ref_stale():
    from musegadget import outcome as o
    for text in (
        "unknown ref 5; refs come from ui.find, ui.tree, ui.element_at or observe",
        "ref 7 no longer resolves (element gone); find it again with ui.find",
        "no node with ref 3; run ui.tree or ui.find again",
        "node 3 is gone from the screen; run ui.tree or ui.find again",
        "ref 2 is stale (snapshot 4): name changed; run ui.find again",
    ):
        assert o.reason_for(text) == o.REF_STALE, text
    assert o.reason_for("ref must be a number from ui.find, ui.tree or screen.ocr") == o.INVALID_PARAMS
