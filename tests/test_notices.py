"""Operation feedback (human_input_started) stays out of the owner's chat by default."""
import pytest

from musegadget import notices


@pytest.fixture(autouse=True)
def _clean(monkeypatch, tmp_path):
    monkeypatch.setattr("musegadget.config.state_dir", lambda: tmp_path)
    notices.reset_for_tests()
    notices._chat = None
    yield
    notices.reset_for_tests()


def test_default_is_replies_only():
    assert notices.chat() is False


def test_waits_and_rides_on_next_reply():
    notices.post({"event": "human_input_started", "source": "mouse"}, "a")
    r = notices.attach({"ok": True, "payload": {"x": 1}}, "a")
    assert r["payload"]["x"] == 1
    assert r["payload"]["notices"][0]["event"] == "human_input_started"
    assert "_t" not in r["payload"]["notices"][0]
    # taken once
    assert notices.attach({"ok": True, "payload": {}}, "a") == {"ok": True, "payload": {}}


def test_other_account_does_not_get_it():
    notices.post({"event": "human_input_started", "source": "mouse"}, "a")
    assert "notices" not in notices.attach({"ok": True, "payload": {}}, "b")["payload"]


def test_failure_carries_it_at_top_level():
    notices.post({"event": "human_input_started", "source": "touch"}, None)
    r = notices.attach({"ok": False, "error": "refused"}, None)
    assert r["notices"][0]["source"] == "touch"


def test_repeats_fold_into_one():
    for _ in range(3):
        notices.post({"event": "human_input_started", "source": "mouse"}, "a")
    q = notices.take("a")
    assert len(q) == 1 and q[0]["count"] == 3 and "last_at" in q[0]


def test_old_ones_drop(monkeypatch):
    t = [1000.0]
    monkeypatch.setattr(notices, "clock", lambda: t[0])
    notices.post({"event": "e", "source": "s"}, "a")
    t[0] += notices.MAX_AGE_S + 1
    assert notices.take("a") == []


def test_queue_is_bounded():
    for i in range(notices.KEEP + 5):
        notices.post({"event": "e", "source": str(i)}, "a")
    assert len(notices.take("a")) == notices.KEEP


def test_command_sets_and_keeps(tmp_path):
    assert notices.command({"chat": True})["chat"] is True
    notices._chat = None            # read back from options.json
    assert notices.chat() is True
    assert notices.command({})["chat"] is True
    with pytest.raises(notices.FeedbackError):
        notices.command({"chat": "yes"})


def test_humaninput_report_goes_to_notices_not_notify(monkeypatch):
    from musegadget import humaninput, notify
    sent = []
    monkeypatch.setattr(notify, "send", lambda *a, **k: sent.append(a) or True)
    monkeypatch.setattr(humaninput, "reporter", None)
    humaninput._send_report({"source": "mouse", "kind": "mouse", "repeat": False, "account": "a"})
    assert sent == []
    assert notices.take("a")[0]["event"] == humaninput.EVENT


def test_humaninput_report_goes_to_chat_when_on(monkeypatch):
    from musegadget import humaninput, notify
    sent = []
    monkeypatch.setattr(notify, "send", lambda *a, **k: sent.append(a) or True)
    monkeypatch.setattr(humaninput, "reporter", None)
    notices.set_chat(True)
    humaninput._send_report({"source": "mouse", "kind": "mouse", "repeat": False, "account": "a",
                             "session": "main"})
    assert len(sent) == 1
    assert notices.take("a") == []


def test_device_feedback_is_registered_everywhere():
    from musegadget import executor
    for specs in (executor.WINDOWS_SPECS, executor.LINUX_SPECS, executor.ANDROID_SPECS):
        assert "device.feedback" in specs
    for kw in ({"windows": True}, {"windows": False}, {"windows": False, "android": True}):
        assert "device.feedback" in executor.handlers(**kw)
