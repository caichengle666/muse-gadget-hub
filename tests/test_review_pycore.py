"""Fixes from the Python core review (2026-12-28): triggers per account, ui.act
find_text takes the input lock, code.run inner calls carry no notices, feedback
to the chat falls back to replies, save_json stays 0600, the indicator shows
again after being turned off and on."""

import os
import stat

import pytest

from musegadget import (config, control, executor, humaninput, indicator, inputlock, kept,
                        notices, notify, options, outcome, triggers)


class Script:
    rebases = False

    def check(self):
        return False, None, {}

    def summary(self):
        return {"script": True}


class Runner:
    released = []

    def run(self, steps, match=None, stop=None):
        return len(steps)

    def release(self):
        return []


@pytest.fixture
def accounts(tmp_path, monkeypatch):
    monkeypatch.setenv("MUSEGADGET_STATE_DIR", str(tmp_path))
    monkeypatch.setattr(triggers.sequence, "Runner", Runner)
    control.reset()
    control.register("main", primary=True)
    control.register("dev1")
    kept._closed = False
    kept._ended.clear()
    triggers._triggers.clear()      # finished ones other tests left
    yield
    triggers.stop_all()
    triggers._triggers.clear()
    kept._failures.clear()
    kept._ended.clear()
    control.reset()


def launch(account, **params):
    with control.acting_as(account):
        t = triggers.build({"when": "window", "interval_ms": 20, "duration_ms": 10_000, **params},
                           condition=Script())
    triggers._launch(t)
    return t


# 1 --------------------------------------------------------------------------

def test_list_and_stop_see_only_the_callers_triggers(accounts):
    a, b = launch("main"), launch("dev1")
    with control.acting_as("dev1"):
        assert [t["id"] for t in triggers.list_triggers({})["triggers"]] == [b.id]
        with pytest.raises(triggers.TriggerError):
            triggers.stop({"id": a.id})
        with pytest.raises(triggers.TriggerError, match="primary"):
            triggers.list_triggers({"all_accounts": True})
        stopped = triggers.stop({"all": True})["stopped"]
    assert [t["id"] for t in stopped] == [b.id]
    assert a.state == "running" and b.state == "stopped"
    with control.acting_as("main"):
        seen = {t["id"] for t in triggers.list_triggers({"all_accounts": True})["triggers"]}
    assert seen == {a.id, b.id}


def test_stop_all_keeps_another_accounts_kept_trigger(accounts):
    kept.remember("k1", {"when": "window"}, "main")
    kept.remember("k2", {"when": "window"}, "dev1")
    with control.acting_as("dev1"):
        triggers.stop({"all": True})
    assert [e["id"] for e in kept.load()] == ["k1"]


def test_deleted_account_stops_and_forgets_its_triggers(accounts):
    a, b = launch("main"), launch("dev1")
    kept.remember("k3", {"when": "window"}, "dev1")
    control.unregister("dev1")
    assert b.state == "stopped" and b.reason == "account_gone"
    assert a.state == "running"
    assert not kept.is_saved("k3")
    assert control.claim("dev1").startswith("refused")     # a deleted account takes no control
    control.register("dev1")                                # paired again: back to normal
    assert control.claim("dev1") == ""


def test_restore_drops_a_kept_trigger_whose_creator_is_gone(accounts):
    kept.remember("k4", {"when": "window", "interval_ms": 20}, "gone1")
    kept._attempt(kept.load()[0])
    assert not kept.is_saved("k4") and "k4" not in triggers._triggers
    ended = kept.ended_at_restore()
    assert ended[0]["id"] == "k4" and ended[0]["ended_because"] == "account deleted"
    with control.acting_as("dev1"):                         # not dev1's: not shown to it
        assert "ended_at_restart" not in triggers.list_triggers({})


# 2 --------------------------------------------------------------------------

def test_control_actions_cover_every_action_command():
    assert outcome.ACTION_COMMANDS <= control.ACTIONS
    assert {"input.touch", "clipboard.set", "ui.scroll_to", "location.clear"} <= control.ACTIONS


def test_read_only_action_takes_no_control(accounts):
    control.claim("main")
    with control.acting_as("dev1"):
        assert control.check("ui.act", {"action": "get_text"}) == ""
        assert "has control" in control.check("ui.act", {"find_text": "OK"})


# 3 --------------------------------------------------------------------------

def test_ui_act_find_text_without_action_takes_the_input_lock():
    assert inputlock.needs_lock("ui.act", {"find_text": "确定"})
    assert not inputlock.needs_lock("ui.act", {"find_text": "确定", "action": "get_text"})
    assert not inputlock.needs_lock("ui.act", {"find_text": ""})
    assert inputlock.needs_lock("ui.act", {"action": "click", "ref": 1})


# 4 --------------------------------------------------------------------------

@pytest.fixture
def clean_notices(tmp_path, monkeypatch):
    monkeypatch.setattr("musegadget.config.state_dir", lambda: tmp_path)
    notices.reset_for_tests()
    notices._chat = None
    humaninput.reset_for_tests()
    monkeypatch.setattr(humaninput, "reporter", None)
    yield
    notices.reset_for_tests()
    humaninput.reset_for_tests()
    options.reset_for_tests()


def test_code_run_inner_calls_leave_notices_for_the_outer_reply(clean_notices, tmp_path):
    notices.post({"event": humaninput.EVENT, "source": "mouse"}, "acc", None)
    notices.set_chat(True)      # chat on, this chat unnamed: session_id_needed on the reply
    ex = executor.Executor(home=str(tmp_path))
    code = "r = call('device.health')\n('notices' in r, 'session_id_needed' in r)"
    with control.acting_as("acc"):
        out = ex.run("code.run", {"code": code})
    assert out["ok"], out
    assert out["payload"]["value"] == [False, False] or out["payload"]["value"] == (False, False)
    assert out["payload"]["notices"][0]["event"] == humaninput.EVENT
    assert "session_id_needed" in out["payload"]


# 5 --------------------------------------------------------------------------

def report(session="side-2"):
    humaninput._send_report({"source": "mouse", "kind": "mouse", "repeat": False,
                             "account": "acc", "session": session})


def test_chat_feedback_not_sent_is_kept_for_the_reply(clean_notices, monkeypatch):
    notices.set_chat(True)
    monkeypatch.setattr(notify, "send", lambda *a, **k: False)     # link down
    report()
    got = notices.take("acc", "side-2")
    assert len(got) == 1 and got[0]["event"] == humaninput.EVENT


def test_chat_feedback_refused_later_is_kept_for_the_reply(clean_notices, monkeypatch):
    notices.set_chat(True)

    def send(message, on_error=None, **kw):
        on_error("muse said no")
        return True
    monkeypatch.setattr(notify, "send", send)
    report()
    assert len(notices.take("acc", "side-2")) == 1


def test_chat_feedback_sent_is_not_kept_twice(clean_notices, monkeypatch):
    notices.set_chat(True)
    monkeypatch.setattr(notify, "send", lambda *a, **k: True)
    report()
    assert notices.take("acc", "side-2") == []


# 7 --------------------------------------------------------------------------

@pytest.mark.skipif(os.name == "nt", reason="POSIX modes")
def test_save_json_stays_private_on_every_save(tmp_path):
    old = os.umask(0o022)
    try:
        for n in range(3):
            config.save_json("pairing.json", {"n": n}, tmp_path)
            assert stat.S_IMODE(os.stat(tmp_path / "pairing.json").st_mode) == 0o600
        os.chmod(tmp_path / "pairing.json", 0o644)      # widened by someone else
        config.save_json("pairing.json", {"n": 9}, tmp_path)
        assert stat.S_IMODE(os.stat(tmp_path / "pairing.json").st_mode) == 0o600
    finally:
        os.umask(old)
    assert not [p for p in os.listdir(tmp_path) if p.endswith(".tmp")]


def test_options_set_keeps_both_of_two_changes(tmp_path, monkeypatch):
    import threading
    monkeypatch.setenv("MUSEGADGET_STATE_DIR", str(tmp_path))
    options.reset_for_tests()
    keys = ["indicator.enabled", "mouse.smooth", "feedback.chat"]
    threads = [threading.Thread(target=options.set, args=(k, k != "indicator.enabled"))
               for k in keys * 5]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    saved = config.load_json(options.FILE, tmp_path)
    assert set(keys) <= set(saved)
    options.reset_for_tests()


# 10 -------------------------------------------------------------------------

class FakeBackend:
    def __init__(self):
        self.calls = []

    def show(self, text):
        self.calls.append(("show", text))

    def hide(self):
        self.calls.append(("hide",))

    def set_enabled(self, on):
        pass

    def state(self):
        return indicator.ON

    def details(self):
        return {}

    def close(self):
        self.calls.append(("close",))


class FakeTimer:
    def __init__(self, delay, fn):
        pass

    def start(self):
        pass

    def cancel(self):
        pass


def test_indicator_shows_again_after_off_and_on(tmp_path, monkeypatch):
    monkeypatch.setenv("MUSEGADGET_STATE_DIR", str(tmp_path))
    options.reset_for_tests()
    backends = []

    def factory():
        backends.append(FakeBackend())
        return backends[-1]
    ind = indicator.Indicator(backend_factory=factory, timer_factory=FakeTimer)

    def act(name):
        token = ind.begin("ui.act", {"action": "click", "name": name})
        with outcome.tracking():
            ind.on_sending()
        ind.end(token)

    act("确定")
    options.set("indicator.enabled", False)
    act("取消")                 # off: the overlay is closed
    options.set("indicator.enabled", True)
    act("确定")                 # the same text as the last one shown
    shows = [c for b in backends for c in b.calls if c[0] == "show"]
    assert shows == [("show", "点击「确定」"), ("show", "点击「确定」")]
    options.reset_for_tests()


# 8 --------------------------------------------------------------------------

def test_wait_auth_cancel_at_shutdown_is_not_wiped_by_a_new_wait(monkeypatch):
    from musegadget import waitauth
    monkeypatch.setattr(humaninput, "_last_human", None)
    waitauth.cancel()           # the daemon is shutting down
    out = waitauth.wait({"window": "x", "timeout_s": 5}, probe_secure=lambda: None,
                        probe_window=lambda t: True, probe_text=lambda t: None)
    assert out["resolved"] == "cancelled"
    waitauth.reopen()
    assert not waitauth._waits


# 6 --------------------------------------------------------------------------

@pytest.mark.skipif(os.name == "nt", reason="POSIX symlinks")
def test_file_write_never_follows_a_symlinked_partial(tmp_path):
    from musegadget import fileops
    victim = tmp_path / "victim"
    victim.write_text("keep")
    target = tmp_path / "out.txt"
    os.symlink(victim, fileops._partial_path(str(target)))
    with pytest.raises(fileops.FileOpError, match="symlink"):
        fileops.write({"path": str(target), "offset": 0, "text": "hi", "final": True})
    assert victim.read_text() == "keep"


def test_kill_children_ends_a_running_system_run_at_shutdown():
    import sys, threading, time
    from musegadget import executor
    out = {}
    t = threading.Thread(target=lambda: out.update(r=executor.run_child(
        [sys.executable, "-c", "import time; time.sleep(60)"], ".", 60)))
    t.start()
    for _ in range(100):
        if executor._children:
            break
        time.sleep(0.05)
    executor.kill_children()
    t.join(15)
    assert not t.is_alive() and not executor._children
