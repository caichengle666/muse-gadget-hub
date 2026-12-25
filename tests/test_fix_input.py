"""Input fixes: stuck buttons, stuck code.run, long sequences, hangs, floods,
interleaved input and OCR memory."""

import threading
import time

import pytest

from musegadget import coderun, deadline, executor, inputlock, ocr, raw_input, sequence, triggers
from musegadget.platforms.android import droidtrig
from musegadget.platforms.linux import xsteps
from musegadget.platforms.windows import background, uia, uia_actions
from musegadget.raw_input import InputError
from musegadget.sequence import Runner, parse_steps


# --- 1. a failed drag lets go of the button -------------------------------------

def test_windows_drag_releases_the_button_when_a_move_fails(monkeypatch):
    sent = []
    monkeypatch.setattr(raw_input, "_virtual_rect",
                        lambda: {"left": 0, "top": 0, "width": 1920, "height": 1080})
    monkeypatch.setattr(raw_input.time, "sleep", lambda s: None)

    def send(events):
        sent.append(events)
        if len(sent) == 4:
            raise InputError("SendInput was blocked")
    monkeypatch.setattr(raw_input, "_send", send)
    with pytest.raises(InputError, match="blocked"):
        raw_input.send_mouse("drag", 10, 10, button="left", end_x=500, end_y=300)
    assert sent[-1][0][1]["dwFlags"] == raw_input.LEFT_UP     # the release still went out


def test_windows_drag_release_failure_alone_is_reported(monkeypatch):
    monkeypatch.setattr(raw_input, "_virtual_rect",
                        lambda: {"left": 0, "top": 0, "width": 1920, "height": 1080})
    monkeypatch.setattr(raw_input.time, "sleep", lambda s: None)

    def send(events):
        if events[0][1].get("dwFlags") == raw_input.LEFT_UP:
            raise InputError("release blocked")
    monkeypatch.setattr(raw_input, "_send", send)
    with pytest.raises(InputError, match="release blocked"):
        raw_input.send_mouse("drag", 10, 10, button="left", end_x=50, end_y=30)


class Recorder:
    def __init__(self, fail_on=None):
        self.events, self.mouse, self.fail_on = [], [], fail_on

    def send(self, events):
        self.events.append(events)

    def send_mouse(self, action, x, y, **options):
        if action == self.fail_on:
            raise InputError("SendInput was blocked")
        self.mouse.append((action, x, y, options))


def test_sequence_releases_the_button_after_a_failed_drag():
    rec = Recorder(fail_on="drag")
    runner = Runner(send=rec.send, send_mouse=rec.send_mouse, sleep=lambda s: None)
    steps = parse_steps([{"do": "drag", "x": 1, "y": 1, "end_x": 50, "end_y": 50}])
    with pytest.raises(InputError):
        runner.run(steps)
    assert "left button" in runner.released
    assert rec.events[-1][0][1]["dwFlags"] == raw_input._BUTTONS["left"][1]


def test_sequence_drag_that_works_holds_nothing():
    rec = Recorder()
    runner = Runner(send=rec.send, send_mouse=rec.send_mouse, sleep=lambda s: None)
    runner.run(parse_steps([{"do": "drag", "x": 1, "y": 1, "dx": 5, "dy": 5}]))
    assert runner.released == [] and rec.events == []


# --- 2. code.run stays busy while a timed-out worker runs ----------------------

def test_code_run_refuses_new_runs_while_the_old_worker_is_stuck(monkeypatch):
    monkeypatch.setattr(coderun, "JOIN_GRACE_S", 0.05)
    gate = threading.Event()

    def call(command, params):
        if command == "input.sequence":
            gate.wait(10)
        return {"ok": True, "payload": {}}
    rt = coderun.Runtime(call)
    out = rt.run({"code": "call('input.sequence', steps=[])", "timeout_ms": 100})
    assert not out["completed"] and "input.sequence" in out["error"]
    with pytest.raises(coderun.CodeError, match=r"previous code.run still stuck in input.sequence, \d+ s"):
        rt.run({"code": "1"})
    gate.set()
    for _ in range(100):
        if rt.stuck() is None:
            break
        time.sleep(0.02)
    assert rt.run({"code": "1 + 1"})["value"] == 2


# --- 3. long sequences: typing cap, typing time, deadline, stop ----------------

def test_typing_counts_against_the_budget_and_is_capped(monkeypatch):
    monkeypatch.setattr(sequence.host, "WINDOWS", True)
    with pytest.raises(InputError, match="type steps add up to 40000 characters"):
        parse_steps([{"do": "type", "text": "a" * 20_000, "repeat": 2}])
    # 590 s of waits plus 15 s of typing passes the 600 s budget.
    with pytest.raises(InputError, match="waits add up to .* typing time counted"):
        parse_steps([{"do": "wait", "ms": 590_000}, {"do": "type", "text": "a" * 15_000}])
    assert parse_steps([{"do": "type", "text": "a" * 15_000}])


def test_linux_typing_estimate_counts_remapped_characters():
    plain = sequence.typing_ms("abc", windows=False, android=False)
    cjk = sequence.typing_ms("你好吗", windows=False, android=False)
    assert plain == 3 * sequence.TYPE_MS_X and cjk == 3 * sequence.TYPE_MS_X_REMAP
    with pytest.raises(InputError, match="waits add up"):
        sequence.check_budget(10_000, sequence.typing_ms("你" * 10_000, windows=False, android=False))


def test_type_text_stops_between_chunks_when_asked(monkeypatch):
    sent = []
    stop = threading.Event()

    def send(events):
        sent.append(events)
        if len(sent) == 2:
            stop.set()
    with inputlock.stop_when(None, stop):
        with pytest.raises(uia.UiaError, match=r"typing stopped \(stopped\) after 32 of 1000"):
            uia._type_text("a" * 1000, sleep=lambda s: None, send=send)
    assert len(sent) == 2
    uia._type_text("a" * 100, sleep=lambda s: None, send=lambda e: None)   # outside: no checks


def test_type_text_stops_at_the_deadline():
    with inputlock.stop_when(time.monotonic() - 1):
        with pytest.raises(uia.UiaError, match="deadline"):
            uia._type_text("a" * 100, sleep=lambda s: None, send=lambda e: None)


def test_sequence_past_its_time_limit_stops(monkeypatch):
    monkeypatch.setattr(sequence, "RUN_LIMIT_S", 0.05)
    rec = Recorder()
    runner = Runner(send=rec.send, send_mouse=rec.send_mouse, sleep=lambda s: time.sleep(0.03))
    steps = parse_steps([{"do": "key", "keys": "a", "repeat": 20, "gap_ms": 10}])
    with pytest.raises(InputError, match="ran past"):
        runner.run(steps)
    assert 0 < runner.sent < 20 and runner.timeline[0]["failed"]


def test_trigger_stop_cuts_a_long_type_step(monkeypatch):
    stop = threading.Event()
    chunks = []

    def send_input(events):
        chunks.append(events)
        if len(chunks) == 3:
            stop.set()                      # trigger.stop while it types
    monkeypatch.setattr(uia, "_send_input", send_input)
    rec = Recorder()
    runner = Runner(send=rec.send, send_mouse=rec.send_mouse, sleep=lambda s: None)
    sent = runner.run(parse_steps([{"do": "type", "text": "x" * 5000},
                                   {"do": "key", "keys": "enter"}]), stop=stop)
    assert sent == 0 and len(chunks) == 3 and rec.events == []


def test_linux_type_checks_for_a_stop(monkeypatch):
    taps = []

    class Keyboard:
        def __init__(self, d):
            pass

        def tap(self, keysym):
            taps.append(keysym)

        def restore(self):
            pass
    monkeypatch.setattr(xsteps.xinput, "_Keyboard", Keyboard)
    with inputlock.stop_when(time.monotonic() - 1):
        with pytest.raises(InputError, match="typing stopped"):
            xsteps._type(None, "a" * 100)
    assert len(taps) == xsteps.TYPE_CHECK_EVERY


def test_android_steps_cap_typing_and_stop_at_the_limit(monkeypatch):
    with pytest.raises(triggers.TriggerError, match="type steps add up"):
        droidtrig.parse_steps([{"do": "type", "text": "a" * 15_000, "repeat": 2}])
    monkeypatch.setattr(sequence, "RUN_LIMIT_S", 0.0)
    runner = droidtrig.Runner(touch=lambda p: {}, keyboard=lambda p: {})
    with pytest.raises(triggers.TriggerError, match="ran past"):
        runner.run(droidtrig.parse_steps([{"do": "tap", "x": 1, "y": 1}]), None, threading.Event())


# --- 4. calls that can hang get a deadline --------------------------------------

def test_deadline_returns_raises_and_leaves_a_stuck_call_behind():
    assert deadline.call(lambda: 5, 1, "quick") == 5
    with pytest.raises(ValueError):
        deadline.call(lambda: (_ for _ in ()).throw(ValueError("bad")), 1, "bad")
    gate = threading.Event()
    started = time.monotonic()
    with pytest.raises(deadline.Stuck, match="PrintWindow did not return within 0.05 s"):
        deadline.call(lambda: gate.wait(5), 0.05, "PrintWindow")
    assert time.monotonic() - started < 2
    assert any(s["what"] == "PrintWindow" for s in deadline.stuck())
    gate.set()


class FakeEngine:
    def __init__(self, hang: threading.Event | None = None):
        self.hang = hang

    def __call__(self, image, return_word_box=True):
        if self.hang is not None:
            self.hang.wait(5)
        return None


def test_ocr_recognize_that_hangs_frees_the_lock_and_sets_the_engine_aside(monkeypatch):
    from PIL import Image
    gate = threading.Event()
    stuck_engine = FakeEngine(gate)
    monkeypatch.setattr(ocr, "_engine", stuck_engine)
    monkeypatch.setattr(ocr, "_engine_info", {"settings": {}})
    monkeypatch.setattr(ocr, "_stuck", [])
    monkeypatch.setattr(ocr, "RECOGNIZE_TIMEOUT_S", 0.05)
    monkeypatch.setattr(ocr, "touch", lambda: None)
    monkeypatch.setattr(ocr, "check_memory", lambda: None)
    image = Image.new("RGB", (40, 20), "white")
    with pytest.raises(ocr.OcrError, match="did not finish"):
        ocr.recognize(image, {"left": 0, "top": 0})
    assert ocr._engine is None and ocr._engine_info["stuck_reads"] == 1
    assert ocr._engine_lock.acquire(timeout=0.5)            # not held by the stuck read
    ocr._engine_lock.release()
    fresh = FakeEngine()
    monkeypatch.setattr(ocr, "engine", lambda: fresh)
    monkeypatch.setattr(ocr, "from_output", lambda out: [])
    assert ocr.recognize(image, {"left": 0, "top": 0}) == []
    monkeypatch.setattr(ocr, "MAX_STUCK_READS", 1)
    with pytest.raises(ocr.OcrError, match="OCR is stuck"):
        ocr.recognize(image, {"left": 0, "top": 0})
    gate.set()


def test_ocr_waits_for_the_engine_lock_only_so_long(monkeypatch):
    from PIL import Image
    monkeypatch.setattr(ocr, "_stuck", [])
    monkeypatch.setattr(ocr, "engine", lambda: FakeEngine())
    monkeypatch.setattr(ocr, "touch", lambda: None)
    monkeypatch.setattr(ocr, "ENGINE_WAIT_S", 0.05)
    held = threading.Event()
    done = threading.Event()

    def hold():
        with ocr._engine_lock:
            held.set()
            done.wait(5)
    threading.Thread(target=hold, daemon=True).start()
    held.wait(2)
    try:
        with pytest.raises(ocr.OcrError, match="busy"):
            ocr.recognize(Image.new("RGB", (10, 10)), {"left": 0, "top": 0})
    finally:
        done.set()


def test_invoke_that_blocks_on_a_modal_dialog_returns_an_error(monkeypatch):
    gate = threading.Event()

    class Pattern:
        def Invoke(self):
            gate.wait(5)
    monkeypatch.setattr(uia_actions, "_need", lambda *a: Pattern())
    monkeypatch.setattr(uia_actions, "INVOKE_TIMEOUT_S", 0.05)
    with pytest.raises(uia.UiaError, match="modal dialog"):
        uia_actions._invoke(object(), {"class_name": "Button"}, post=lambda h, m: False)
    gate.set()

    class Quick:
        def Invoke(self):
            pass
    monkeypatch.setattr(uia_actions, "_need", lambda *a: Quick())
    assert uia_actions._invoke(object(), {}) == "invoke"


def test_uia_timeouts_are_set_where_offered():
    class Second:
        ConnectionTimeout = TransactionTimeout = None

    second = Second()

    class Automation:
        def QueryInterface(self, interface):
            return second

    class Module:
        IUIAutomation2 = object()
    assert uia.set_timeouts(Automation(), Module())
    assert second.ConnectionTimeout == uia.CONNECTION_TIMEOUT_MS
    assert second.TransactionTimeout == uia.TRANSACTION_TIMEOUT_MS
    assert not uia.set_timeouts(Automation(), object())


# --- 5. background text in chunks --------------------------------------------

def test_background_text_posts_in_chunks_and_waits_for_the_queue():
    log = []
    messages = background.char_messages("a" * 450)
    background.post_text(1, messages, post=lambda m, w, l: log.append("p") or True,
                         drain=lambda: log.append("drain") or True, sleep=lambda s: None,
                         last_error=lambda: 0)
    assert log.count("p") == 450 and log.count("drain") == 2
    assert log.index("drain") == background.TEXT_CHUNK


def test_background_text_retries_a_full_queue_and_gives_up_on_other_errors():
    tries = {"n": 0}

    def post(m, w, l):
        tries["n"] += 1
        return tries["n"] != 2          # the second post hits the queue limit once
    background.post_text(1, background.char_messages("abc"), post=post, drain=lambda: True,
                         sleep=lambda s: None,
                         last_error=lambda: background.ERROR_NOT_ENOUGH_QUOTA)
    assert tries["n"] == 4
    with pytest.raises(background.BackgroundError, match="error 5"):
        background.post_text(1, background.char_messages("abc"), post=lambda *a: False,
                             drain=lambda: True, sleep=lambda s: None, last_error=lambda: 5)
    with pytest.raises(background.BackgroundError, match="stopped taking the text after 200"):
        background.post_text(1, background.char_messages("a" * 300), post=lambda *a: True,
                             drain=lambda: False, sleep=lambda s: None, last_error=lambda: 0)


# --- 6. one input at a time ---------------------------------------------------

def test_input_lock_is_reentrant_and_names_the_holder(monkeypatch):
    monkeypatch.setattr(inputlock, "WAIT_S", 0.05)
    inside = threading.Event()
    leave = threading.Event()

    def long_sequence():
        with inputlock.held("input.sequence"):
            with inputlock.held("input.keyboard"):      # same thread: no wait
                inside.set()
                leave.wait(5)
    worker = threading.Thread(target=long_sequence, daemon=True)
    worker.start()
    inside.wait(2)
    try:
        with pytest.raises(inputlock.InputBusy, match=r"input busy with input.sequence for [\d.]+ s"):
            with inputlock.held("input.mouse"):
                pass
    finally:
        leave.set()
        worker.join(2)
    with inputlock.held("input.mouse"):
        assert inputlock.holder()["command"] == "input.mouse"
    assert inputlock.holder() is None


def test_needs_lock_covers_input_routines_and_acting_ui_act():
    assert inputlock.needs_lock("input.keyboard", {})
    assert inputlock.needs_lock("input.sequence", {})
    assert inputlock.needs_lock("input.touch", {})
    assert inputlock.needs_lock("routine.run", {})
    assert inputlock.needs_lock("ui.act", {"action": "type"})
    assert not inputlock.needs_lock("ui.act", {"action": "get_text"})
    assert not inputlock.needs_lock("screen.ocr", {})


def test_executor_serializes_input_commands(monkeypatch):
    monkeypatch.setattr(inputlock, "WAIT_S", 0.05)
    ex = executor.Executor(windows=False, desktop=False, android=False)
    entered, leave = threading.Event(), threading.Event()
    order = []

    def slow(params):
        order.append(params["n"])
        entered.set()
        leave.wait(5)
        return {}
    ex._handlers["input.keyboard"] = slow
    first = threading.Thread(target=lambda: ex.run("input.keyboard", {"n": 1}), daemon=True)
    first.start()
    entered.wait(2)
    try:
        busy = ex.run("input.keyboard", {"n": 2})
        assert not busy["ok"] and "input busy with input.keyboard" in busy["error"]
    finally:
        leave.set()
        first.join(2)
    assert order == [1]
    assert ex.run("input.keyboard", {"n": 3})["ok"]


def test_platform_handlers_hold_the_input_lock():
    from musegadget.platforms.android import droidcmds
    from musegadget.platforms.linux import xinput
    for handler in (raw_input.mouse, raw_input.keyboard, xinput.mouse, xinput.keyboard,
                    droidcmds.touch, droidcmds.keyboard):
        assert getattr(handler, "input_command", "").startswith("input.")


def test_a_trigger_fire_waits_for_the_input_and_skips_when_busy(monkeypatch):
    monkeypatch.setattr(inputlock, "WAIT_S", 0.05)
    monkeypatch.setattr(triggers.control, "claim", lambda account: "")

    class StepRunner:
        def run(self, steps, point, stop):
            return 1

        def release(self):
            return []

    trigger = triggers.Trigger("t1", "pixel", object(), [{"do": "wait"}], interval_s=1,
                               fire="edge", cooldown_s=0, max_fires=None, duration_s=0,
                               runner=StepRunner())
    inside, leave = threading.Event(), threading.Event()

    def typing():
        with inputlock.held("input.keyboard"):
            inside.set()
            leave.wait(5)
    worker = threading.Thread(target=typing, daemon=True)
    worker.start()
    inside.wait(2)
    try:
        assert trigger._fire(None, {}, 0.0, 0.0)
        assert "input busy with input.keyboard" in trigger.last_fires[-1]["skipped"]
    finally:
        leave.set()
        worker.join(2)
    trigger._fire(None, {}, 0.0, 0.0)
    assert trigger.last_fires[-1]["actions"] == 1


# --- 7. OCR forgets old reads -------------------------------------------------

def test_ocr_reads_expire_and_go_with_the_models(monkeypatch):
    import numpy
    monkeypatch.setattr(ocr, "_cache", None)
    monkeypatch.setattr(ocr, "_previous", None)
    ocr.remember_read("old", numpy.zeros((4, 4, 3), numpy.uint8), [])
    ocr._cached_read("k", lambda: ([], {}))
    later = time.monotonic() + ocr.KEEP_READS_S + 1
    ocr.remember_read("new", numpy.zeros((4, 4, 3), numpy.uint8), [])
    ocr._previous["new"] = (later, *ocr._previous["new"][1:])
    ocr.expire_reads(now=later)
    assert list(ocr._previous) == ["new"] and not ocr._cache
    ocr.forget_reads()
    assert ocr._previous is None and ocr._cache is None


def test_idle_unload_also_drops_remembered_reads(monkeypatch):
    import numpy
    monkeypatch.setattr(ocr, "_engine", object())
    monkeypatch.setattr(ocr, "_engine_info", {"engine": "openvino"})
    monkeypatch.setattr(ocr, "_last_used", 0.0)
    monkeypatch.setattr(ocr, "rss_mb", lambda: 100.0)
    monkeypatch.setattr(ocr, "_previous", None)
    monkeypatch.setattr(ocr, "_cache", None)
    ocr.remember_read("area", numpy.zeros((4, 4, 3), numpy.uint8), [])
    monkeypatch.setenv(ocr.IDLE_ENV, "1")
    calls = {"n": 0}

    def fake_sleep(_s):
        calls["n"] += 1
        if calls["n"] > 1:
            raise SystemExit
    monkeypatch.setattr(ocr.time, "sleep", fake_sleep)
    with pytest.raises(SystemExit):
        ocr._watch_idle()
    assert ocr._engine is None and ocr._previous is None


def test_an_expired_previous_read_is_not_used_for_a_partial_read(monkeypatch):
    from PIL import Image
    monkeypatch.setattr(ocr, "_previous", None)
    calls = []
    monkeypatch.setattr(ocr, "recognize", lambda image, origin, zoom=None: calls.append(1) or [])
    image = Image.new("RGB", (20, 20), "white")
    rect = {"left": 0, "top": 0, "width": 20, "height": 20}
    ocr._partial_read(image, rect, None, {})
    key = next(iter(ocr._previous))
    ocr._previous[key] = (time.monotonic() - ocr.KEEP_READS_S - 1, *ocr._previous[key][1:])
    timing = {}
    ocr._partial_read(image, rect, None, timing)
    assert len(calls) == 2 and not timing.get("cached")
