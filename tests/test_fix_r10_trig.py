"""Regression tests: a trigger whose notify account was deleted really stops,
no inotify fd leaks, no half-pressed X chords, a closed window does not drop
the X link, one _end wins, no kept retry after shutdown, and a non-ending
stop by id keeps a waiting kept trigger."""

import os
import sys
import threading
import time

import pytest

from musegadget import control, events, kept, triggers

from tests.test_fix_triggers import setup, wait_for  # noqa: F401  (autouse fixture)
from tests.test_triggers import FakeRunner, Script


def _fds():
    return len(os.listdir("/proc/self/fd"))


# 1: _target_gone ends the loop too
def test_deleted_notify_account_stops_the_trigger(monkeypatch):
    control.reset()
    control.register("main", primary=True, muse_name="a")
    control.register("dev1", muse_name="b")
    control.set_connected("main", True)
    control.set_connected("dev1", True)
    monkeypatch.setattr(triggers.notify, "send", lambda *a, **k: True)
    runner = FakeRunner()
    with control.acting_as("main"):
        t = triggers.build({"when": "window", "interval_ms": 20, "duration_ms": 3000,
                            "notify": "x", "notify_account": "dev1", "fire": "level",
                            "cooldown_ms": 0, "steps": [{"do": "click"}]},
                           condition=Script([True] * 200))
    t.runner = runner
    monkeypatch.setattr(triggers, "_account_deleted", lambda name: True)
    control.reset()
    control.register("main", primary=True, muse_name="a")
    control.set_connected("main", True)
    triggers._launch(t)
    assert wait_for(lambda: not t.thread.is_alive(), 2)
    assert t.state == "failed" and t.reason == "account_gone"
    assert t.fires == 1 and t.stop_event.is_set()


def test_loop_exits_once_ended_even_without_stop_event():
    t = triggers.build({"when": "window", "interval_ms": 20}, condition=Script([]))
    t.state = "failed"          # ended by someone else; stop_event not set
    t._watch()                  # returns at once instead of looping
    assert t.checks == 0


# 2: InotifyWatch closes its fd when it cannot start
@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="inotify")
def test_inotify_missing_root_leaks_no_fd(tmp_path):
    before = _fds()
    for _ in range(5):
        with pytest.raises(events.EventError):
            events.InotifyWatch(str(tmp_path / "nope"), False)
    assert _fds() == before


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="inotify")
def test_inotify_too_many_dirs_leaks_no_fd(tmp_path, monkeypatch):
    for i in range(3):
        (tmp_path / f"d{i}").mkdir()
    monkeypatch.setattr(events, "MAX_DIRS", 2)
    before = _fds()
    with pytest.raises(events.EventError):
        events.InotifyWatch(str(tmp_path), True)
    assert _fds() == before


# 3: key_down with a key missing from the layout presses nothing
def test_key_down_partial_layout_presses_nothing(monkeypatch):
    pytest.importorskip("Xlib")
    from Xlib.ext import xtest

    from musegadget.platforms.linux import xsteps
    from musegadget.raw_input import InputError
    pressed = []

    class D:
        def keysym_to_keycode(self, keysym):
            return 0 if keysym == 2 else 10 + keysym

        def sync(self):
            pass
    monkeypatch.setattr(xtest, "fake_input", lambda d, ev, kc: pressed.append(kc))
    r = xsteps.XRunner(x=lambda fn: fn(D()))
    with pytest.raises(InputError):
        r._one({"do": "key_down", "vks": [1, 2]}, None, None)
    assert pressed == [] and r.held_keys == []
    r._one({"do": "key_down", "vks": [1, 3]}, None, None)
    assert pressed == [11, 13] and r.held_keys == [1, 3]


# 4: describe() of a window that just closed keeps the X link
def test_describe_closed_window_keeps_the_link(monkeypatch):
    pytest.importorskip("Xlib")
    from Xlib import error as xerror

    from musegadget.platforms.linux import xwatch, xwindows

    class D:
        closed = False

        def create_resource_object(self, kind, wid):
            return object()

        def close(self):
            D.closed = True
    link = xwatch.XLink(opener=D)
    link.run(lambda d: None)
    we = xwatch.WindowEvents.__new__(xwatch.WindowEvents)
    we.link = link

    def bad(*a):
        raise xerror.BadWindow.__new__(xerror.BadWindow)   # as from a real reply
    monkeypatch.setattr(xwindows, "describe", bad)
    monkeypatch.setattr(xwindows, "_active", lambda d: 0)
    assert we.describe(5) is None
    assert link.d is not None and not D.closed


# 5: two _end at once: one wins, kept.ended once, no failure notice
def test_end_is_atomic(monkeypatch):
    sends, ended = [], []
    monkeypatch.setattr(triggers.notify, "send", lambda *a, **k: sends.append(a) or True)
    monkeypatch.setattr(kept, "ended", lambda t: ended.append(t.reason))
    t = triggers.build({"when": "window", "notify": "x"}, condition=Script([]))
    t.kept = True
    gate = threading.Barrier(2)
    sets = []

    class S(type(t)):
        @property
        def state(self):
            v = self.__dict__["_s"]
            if v == "running" and threading.current_thread().name.startswith("e"):
                try:
                    gate.wait(0.3)  # both reach the check together (if they can)
                except threading.BrokenBarrierError:
                    pass
            return v

        @state.setter
        def state(self, v):
            self.__dict__["_s"] = v
            sets.append(v)
    t.__dict__["_s"] = t.__dict__.pop("state")
    t.__class__ = S
    a = threading.Thread(target=t._end, args=("failed", "check errors", "e"), name="e1")
    b = threading.Thread(target=t._end, args=("stopped", "trigger.stop"), name="e2")
    a.start(); b.start(); a.join(); b.join()
    assert len(sets) == 1 and len(ended) == 1
    assert len(sends) == (1 if sets == ["failed"] else 0)


# 6: a kept retry starting as stop_all runs does not run on
def test_kept_retry_after_stop_all_does_not_run(monkeypatch):
    monkeypatch.setattr(triggers, "make_condition", lambda p: Script([]))
    entry = {"id": "k7", "account": None, "params": {"when": "window", "interval_ms": 20}}
    kept.remember("k7", entry["params"], None)
    real = triggers.start_kept

    def late(e, quiet=False):
        trigger = real(e, quiet)
        triggers.stop_all()        # shutdown lands just after it started, before
        return trigger             # the retry returns
    monkeypatch.setattr(triggers, "start_kept", late)
    # stop_all snapshotting before the launch is the race: make it miss k7.
    real_stop = triggers.stop

    def blind_stop(params, reason="trigger.stop"):
        if params.get("all"):
            return {"stopped": []}
        return real_stop(params, reason)
    monkeypatch.setattr(triggers, "stop", blind_stop)
    kept._attempt(entry)
    t = triggers._triggers.get("k7")
    assert t is not None and t.state == "stopped" and t.reason == "shutdown"
    assert kept.is_saved("k7")      # starts again next time


# 7: stop by id with a non-ending reason leaves a waiting kept trigger alone
def test_non_ending_stop_by_id_keeps_waiting_kept(monkeypatch):
    monkeypatch.setattr(kept, "RETRY_S", 30)
    monkeypatch.setattr(triggers, "MAX_CHECK_ERRORS", 1)
    monkeypatch.setattr(triggers, "make_condition", lambda p: Script([], fail=100))
    tid = triggers.start({"when": "window", "keep": True, "interval_ms": 20})["id"]
    assert wait_for(lambda: tid in kept.waiting_ids())
    triggers.stop({"id": tid}, reason="shutdown")
    assert tid in kept.waiting_ids() and kept.is_saved(tid)
    triggers.stop({"id": tid})
    assert tid not in kept.waiting_ids() and not kept.is_saved(tid)
