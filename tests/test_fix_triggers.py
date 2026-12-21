"""Regression tests: stopping retrying kept triggers, unique kept ids, no leaks
on bad parameters, no hourly slot spent on an unreachable account, and a
quick stop of event conditions."""

import threading
import time

import pytest

from musegadget import control, events, kept, notify, triggers
from musegadget.triggers import TriggerError

from tests.test_triggers import FakeRunner, Script


@pytest.fixture(autouse=True)
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv("MUSEGADGET_STATE_DIR", str(tmp_path))
    monkeypatch.delenv("MUSEGADGET_NOTIFY_BLOCK", raising=False)
    monkeypatch.setattr(triggers.sequence, "make_runner", lambda: FakeRunner())
    kept._closed = False
    kept._reserved.clear()
    notify._pair_sent.clear()
    notify._last_message.clear()
    yield
    triggers.stop_all()
    kept._failures.clear()
    kept._reserved.clear()
    triggers._triggers.clear()
    notify._pair_sent.clear()
    notify._last_message.clear()
    control.reset()


def wait_for(test, seconds=3.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if test():
            return True
        time.sleep(0.02)
    return False


class Closing:
    """A condition that counts its close()."""
    rebases = False

    def __init__(self):
        self.closed = 0

    def check(self):
        return False, None, {}

    def close(self):
        self.closed += 1

    def summary(self):
        return {}


# 1. trigger.stop on a kept trigger that failed and waits to retry --------------

def test_stop_forgets_a_failed_kept_trigger_waiting_to_retry(monkeypatch):
    monkeypatch.setattr(triggers, "MAX_CHECK_ERRORS", 1)
    monkeypatch.setattr(kept, "RETRY_S", 0.4)
    made = []

    def make(params):
        made.append(Script([], fail=100))
        return made[-1]
    monkeypatch.setattr(triggers, "make_condition", make)
    status = triggers.start({"when": "window", "keep": True, "interval_ms": 20})
    tid = status["id"]
    assert wait_for(lambda: tid in kept.waiting_ids())
    assert triggers._triggers[tid].state == "failed"        # still listed, not running
    out = triggers.stop({"id": tid})
    assert out["stopped"][0]["id"] == tid
    assert not kept.is_saved(tid) and tid not in kept.waiting_ids()
    time.sleep(0.8)                                         # past the retry it had
    assert len(made) == 1                                   # never started again
    assert triggers.list_triggers({})["running"] == 0


def test_stop_of_a_saved_kept_trigger_with_nothing_running(monkeypatch):
    kept.remember("k3", {"when": "window"}, None)
    out = triggers.stop({"id": "k3"})
    assert out["stopped"][0]["id"] == "k3" and not kept.is_saved("k3")
    with pytest.raises(TriggerError):
        triggers.stop({"id": "k3"})


def test_a_retry_already_starting_when_stopped_does_not_run_on(monkeypatch):
    monkeypatch.setattr(triggers, "make_condition", lambda params: Script([]))
    entry = {"id": "k5", "account": None, "params": {"when": "window", "interval_ms": 20}}
    kept.remember("k5", entry["params"], None)
    real = triggers.start_kept

    def start_then_stop_arrives(entry, quiet=False):
        trigger = real(entry, quiet)
        kept.forget(entry["id"])        # trigger.stop forgot it while it started
        return trigger
    monkeypatch.setattr(triggers, "start_kept", start_then_stop_arrives)
    kept._attempt(entry)
    assert triggers._triggers["k5"].state == "stopped"


def test_shutdown_keeps_kept_triggers_saved(monkeypatch):
    monkeypatch.setattr(triggers, "make_condition", lambda params: Script([]))
    status = triggers.start({"when": "window", "keep": True})
    triggers.stop({"id": status["id"]}, reason="shutdown")
    assert kept.is_saved(status["id"])
    kept.forget(status["id"])


# 2. concurrent keep=true starts get different ids ------------------------------

def test_reserved_ids_are_unique_across_threads():
    got, barrier = [], threading.Barrier(8)

    def take():
        barrier.wait()
        got.append(kept.reserve_id())
    threads = [threading.Thread(target=take) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(set(got)) == 8


def test_two_builds_before_saving_get_different_ids_and_failures_release(monkeypatch):
    monkeypatch.setattr(triggers, "make_condition", lambda params: Script([]))
    a = triggers.build({"when": "window", "keep": True})
    b = triggers.build({"when": "window", "keep": True})
    assert a.id != b.id
    triggers.discard(a)
    triggers.discard(b)

    def broken(params):
        raise TriggerError("window not found")
    monkeypatch.setattr(triggers, "make_condition", broken)
    with pytest.raises(TriggerError):
        triggers.build({"when": "window", "keep": True})
    assert kept._reserved == set() and kept.reserve_id() == "k1"


def test_remember_releases_the_reservation(monkeypatch):
    monkeypatch.setattr(triggers, "make_condition", lambda params: Script([]))
    status = triggers.start({"when": "window", "keep": True})
    assert status["id"] not in kept._reserved and kept.is_saved(status["id"])
    triggers.stop({"id": status["id"]})


# 3. no leak on a parameter error ----------------------------------------------

@pytest.mark.parametrize("bad", [
    {"fire": "sometimes"}, {"interval_ms": 0}, {"cooldown_ms": -1}, {"max_fires": 0},
    {"keep": True, "wait": True}, {"duration_ms": 5}, {"notify": "  "},
    {"notify_chat": "c"}, {"notify_account": "dev1"}, {"notify": "x", "notify_gap_ms": 1},
])
def test_bad_parameters_are_refused_before_anything_is_made(monkeypatch, bad):
    made = []
    monkeypatch.setattr(triggers, "make_condition", lambda params: made.append(1) or Closing())
    with pytest.raises(TriggerError):
        triggers.build({"when": "window", **bad})
    assert made == [] and kept._reserved == set()


def test_failure_after_the_condition_closes_it_and_the_steps(monkeypatch):
    condition = Closing()
    monkeypatch.setattr(triggers, "make_condition", lambda params: condition)
    monkeypatch.setattr(triggers, "_x_desktop", lambda: True)

    def bad_steps(*args, **kwargs):
        raise triggers.InputError("step 0: nonsense")
    monkeypatch.setattr(triggers.sequence, "parse_steps", bad_steps)
    with pytest.raises(TriggerError):
        triggers.build({"when": "window", "keep": True, "steps": [{"do": "nonsense"}]})
    assert condition.closed == 1 and kept._reserved == set()


def test_start_frees_the_trigger_when_it_cannot_be_saved(monkeypatch):
    condition = Closing()
    monkeypatch.setattr(triggers, "make_condition", lambda params: condition)
    closed = []
    monkeypatch.setattr(triggers.sequence, "close_steps", lambda steps: closed.append(steps))

    def no_disk(*args):
        raise OSError("disk full")
    monkeypatch.setattr(kept, "remember", no_disk)
    with pytest.raises(OSError):
        triggers.start({"when": "window", "keep": True})
    assert condition.closed == 1 and closed and kept._reserved == set()


def test_window_event_subscription_is_given_back_on_a_bad_parameter(monkeypatch):
    class Hub:
        def __init__(self):
            self.subscribers = set()

        def subscribe(self):
            queue = events.Queue()
            self.subscribers.add(queue)
            return queue

        def unsubscribe(self, queue):
            self.subscribers.discard(queue)
    hub = Hub()
    monkeypatch.setattr(triggers, "make_condition",
                        lambda params: triggers.WindowEvent(params, "foreground", hub=hub,
                                                            describe=lambda h: None))
    monkeypatch.setattr(triggers, "_x_desktop", lambda: True)
    monkeypatch.setattr(triggers.sequence, "parse_steps",
                        lambda *a, **k: (_ for _ in ()).throw(triggers.InputError("bad")))
    with pytest.raises(TriggerError):
        triggers.build({"when": "foreground", "steps": [{"do": "x"}]})
    assert hub.subscribers == set()


# 4. notify to another account: no hourly slot spent when it cannot go ---------

@pytest.fixture
def accounts():
    control.reset()
    control.register("main", primary=True, muse_name="a")
    control.register("dev1", muse_name="b")
    control.set_connected("main", True)
    control.set_connected("dev1", True)


def fire_once(**params):
    params = {"when": "window", "interval_ms": 20, "duration_ms": 2000, "max_fires": 1,
              "notify": "x", "notify_account": "dev1", **params}
    with control.acting_as("main"):
        trigger = triggers.build(params, condition=Script([True]))
    trigger.start()
    trigger.thread.join(5)
    return trigger


def test_offline_target_spends_no_slot_and_is_not_sent_to(monkeypatch, accounts):
    sent = []
    monkeypatch.setattr(triggers.notify, "send",
                        lambda text, on_error=None, chat=None, account=None, on_ok=None:
                        sent.append(account) or True)
    with control.acting_as("main"):
        trigger = triggers.build({"when": "window", "interval_ms": 20, "max_fires": 1,
                                  "notify": "x", "notify_account": "dev1"},
                                 condition=Script([True]))
    control.set_connected("dev1", False)        # went offline after the start
    trigger.start()
    trigger.thread.join(5)
    assert sent == ["main"] and "dev1 is not connected" in trigger.status()["last_error"]
    assert not notify._pair_sent.get(("main", "dev1"))


def test_send_refused_refunds_the_slot(monkeypatch, accounts):
    monkeypatch.setattr(triggers.notify, "send",
                        lambda text, on_error=None, chat=None, account=None, on_ok=None: account != "dev1")
    fire_once()
    assert not notify._pair_sent.get(("main", "dev1"))


def test_async_failure_refunds_only_the_slot(monkeypatch, accounts):
    errors = []
    monkeypatch.setattr(triggers.notify, "send",
                        lambda text, on_error=None, chat=None, account=None, on_ok=None:
                        errors.append(on_error) or True)
    notify._last_message[("main", "dev1")] = 123.0          # message.send's own gap
    trigger = fire_once()
    assert len(notify._pair_sent[("main", "dev1")]) == 1
    errors[0]("notify failed: timeout")
    assert not notify._pair_sent.get(("main", "dev1"))
    assert notify._last_message[("main", "dev1")] == 123.0  # untouched
    assert trigger.error == "notify failed: timeout"


def test_refund_pair_removes_that_slot(monkeypatch):
    times = iter([1.0, 2.0, 3.0])
    monkeypatch.setattr(notify, "clock", lambda: next(times))
    first = notify.pair_slot("a", "b")
    notify.pair_slot("a", "b")
    notify.pair_slot("a", "b")
    notify.refund_pair("a", "b", first)
    assert list(notify._pair_sent[("a", "b")]) == [2.0, 3.0]


# 5. stop does not wait a whole interval for an event condition ------------------

class SlowWatch:
    def __init__(self):
        self.waits, self.closed = [], False

    def drain(self, wait=0.0):
        self.waits.append(wait)
        time.sleep(wait)
        return []

    def close(self):
        self.closed = True


def started(condition, interval_ms=60_000):
    trigger = triggers.build({"when": "file", "interval_ms": interval_ms,
                              "duration_ms": 600_000}, condition=condition)
    triggers._launch(trigger)
    time.sleep(0.3)
    return trigger


def test_file_condition_stops_quickly_and_waits_in_slices():
    watch = SlowWatch()
    trigger = started(triggers.File({"path": "/tmp"}, watch=watch))
    began = time.monotonic()
    triggers.stop({"id": trigger.id})
    assert time.monotonic() - began < 1.0 and trigger.state == "stopped"
    assert max(watch.waits) <= triggers.WAIT_SLICE_S + 1e-9
    assert watch.closed


def test_file_condition_still_sees_a_change_within_its_interval():
    queue = events.Queue()

    class Watch:
        def drain(self, wait=0.0):
            return queue.drain(wait)

        def close(self):
            pass
    condition = triggers.File({"path": "/tmp"}, watch=Watch())
    condition.wait_s = 2.0
    threading.Timer(0.5, queue.put, (("added", "a.txt"),)).start()
    began = time.monotonic()
    hit, _point, detail = condition.check()
    assert hit and 0.4 < time.monotonic() - began < 1.5


def test_window_event_condition_stops_quickly():
    hub = events.WindowHub()
    hub.subscribe = lambda: (lambda q: (hub.subscribers.add(q), q)[1])(events.Queue())
    condition = triggers.WindowEvent({}, "foreground", hub=hub, describe=lambda h: None)
    trigger = started(condition)
    began = time.monotonic()
    triggers.stop({"id": trigger.id})
    assert time.monotonic() - began < 1.0
    assert hub.subscribers == set()         # unsubscribed when it ended


def test_linux_inotify_file_condition_stops_quickly(tmp_path):
    pytest.importorskip("ctypes")
    import os
    if os.name == "nt":
        pytest.skip("inotify is Linux")
    condition = triggers.File({"path": str(tmp_path)})
    trigger = started(condition)
    began = time.monotonic()
    triggers.stop({"id": trigger.id})
    assert time.monotonic() - began < 1.0
    assert condition.watch.fd == -1         # closed
