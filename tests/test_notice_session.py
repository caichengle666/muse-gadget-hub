"""Operation feedback goes back to the Muse chat the action came from, when Muse names it."""
import asyncio

import pytest

from musegadget import control, humaninput, notices, notify


@pytest.fixture(autouse=True)
def _clean(monkeypatch, tmp_path):
    monkeypatch.setattr("musegadget.config.state_dir", lambda: tmp_path)
    notices.reset_for_tests()
    notices._chat = None
    humaninput.reset_for_tests()
    monkeypatch.setattr(humaninput, "reporter", None)
    yield
    notices.reset_for_tests()
    humaninput.reset_for_tests()


@pytest.mark.parametrize("message,params,want", [
    ({"session_id": "s-1"}, {}, "s-1"),
    ({"chat_session_id": "s-2"}, {}, "s-2"),
    ({"meta": {"session_id": "s-3"}}, {}, "s-3"),
    ({"context": {"chat_id": 42}}, {}, "42"),
    ({}, {"_session_id": "s-4", "x": 1}, "s-4"),
    ({}, {"_chat": "s-5", "x": 1}, "s-5"),
    ({}, {"_chat_id": "s-6", "x": 1}, "s-6"),
    ({"chat": "s-7"}, {}, "s-7"),
    ({}, {"x": 1}, None),
    ({"session_id": ""}, {}, None),
    ({"session_id": "has space"}, {}, None),
    ({"session_id": "x" * 201}, {}, None),
    ({"session_id": True}, {}, None),
    ({"session_id": {"a": 1}}, {}, None),
    ({"session_id": "bad\nline"}, {}, None),
    ({"meta": "junk"}, {}, None),
])
def test_invoke_session_read_safely(message, params, want):
    session, out = control.invoke_session(message, params)
    assert session == want
    assert not any(k in out for k in ("_session_id", "_chat", "_chat_id"))
    if "x" in params:
        assert out["x"] == 1


def test_invoke_session_never_raises():
    assert control.invoke_session(None, None) == (None, None)
    assert control.invoke_session("junk", {"_session_id": None}) == (None, {})


def test_frame_wins_over_params():
    assert control.invoke_session({"session_id": "a"}, {"_session_id": "b"})[0] == "a"


def test_notice_goes_back_to_its_chat_only():
    notices.post({"event": "human_input_started", "source": "mouse"}, "acc", "side-1")
    assert notices.take("acc", "main-x") == []          # another chat of the account
    assert notices.take("other", "side-1") == []        # another account
    got = notices.take("acc", "side-1")
    assert len(got) == 1 and got[0]["source"] == "mouse"
    assert notices.take("acc", "side-1") == []


def test_unnamed_reply_takes_everything_for_the_account():
    notices.post({"event": "e", "source": "a"}, "acc", "side-1")
    notices.post({"event": "e", "source": "b"}, "acc", None)
    notices.post({"event": "e", "source": "c"}, "zzz", "side-1")
    got = notices.take("acc")
    assert [n["source"] for n in got] == ["a", "b"]
    assert notices.take("zzz", "side-1")[0]["source"] == "c"


def test_named_reply_also_takes_unnamed_notices():
    notices.post({"event": "e", "source": "b"}, "acc", None)
    assert [n["source"] for n in notices.take("acc", "side-9")] == ["b"]


def test_report_carries_the_acting_chat(monkeypatch):
    humaninput.engaged("acc", now=humaninput.clock(), session="side-7")
    humaninput._send_report({"source": "mouse", "kind": "mouse", "repeat": False,
                             "account": humaninput._last_account, "session": humaninput._last_session})
    assert notices.take("acc", "main") == []
    assert notices.take("acc", "side-7")[0]["event"] == humaninput.EVENT


def test_chat_mode_posts_only_to_the_named_chat(monkeypatch):
    sent = []
    monkeypatch.setattr(notify, "send", lambda *a, **k: sent.append(k) or True)
    notices.set_chat(True)
    for session in ("side-2", "main", "MAIN", None, ""):
        humaninput._send_report({"source": "mouse", "kind": "mouse", "repeat": False,
                                 "account": "acc", "session": session})
    # side chat -> that chat; "main" -> the main chat (None); unnamed -> never posted
    assert [k["chat"] for k in sent] == ["side-2", None, None]
    assert all(k["account"] == "acc" for k in sent)
    kept = notices.take("acc")
    assert len(kept) == 1 and kept[0]["count"] == 2        # the two unnamed ones, in replies


def test_engaged_without_session_clears_the_old_one():
    humaninput.engaged("acc", session="side-1")
    humaninput.engaged("acc")
    assert humaninput._last_session is None


def test_link_runs_the_command_inside_its_chat():
    from tests.test_robustness import _session
    from musegadget.link_client import InvokeCache
    seen = []

    def runner(name, params, timeout_ms):
        seen.append((control.chat_session(), dict(params)))
        return {"ok": True, "payload": {}}

    async def body():
        s, sent = _session(runner, InvokeCache())
        await s._invoke({"id": "c1", "command": "device.health", "params": {"_session_id": "side-3"}})
        await s._invoke({"id": "c2", "command": "device.health", "params": {}, "session_id": "side-4"})
        await s._invoke({"id": "c3", "command": "device.health", "params": {}})
        for _ in range(50):
            if len(sent) >= 3:
                break
            await asyncio.sleep(0.02)
        return sent

    asyncio.run(body())
    assert seen == [("side-3", {}), ("side-4", {}), (None, {})]
    assert control.chat_session() is None


def test_options_json_is_the_setting(tmp_path):
    import json
    from musegadget import options
    (tmp_path / "options.json").write_text(json.dumps({"feedback.chat": True}))
    options.reset_for_tests()
    assert notices.chat() is True
    (tmp_path / "options.json").write_text(json.dumps({"feedback.chat": "junk"}))
    options.reset_for_tests()
    assert notices.chat() is False          # a bad value is the default


def test_old_feedback_json_moves_into_options(tmp_path):
    """device.feedback chat=true before 0.2.17 left feedback.json: the switch must show it."""
    import json
    from musegadget import options
    (tmp_path / "feedback.json").write_text('{"chat": true}')
    (tmp_path / "options.json").write_text(json.dumps({"indicator.enabled": False}))
    options.reset_for_tests()
    assert notices.chat() is True
    data = json.loads((tmp_path / "options.json").read_text())
    assert data == {"indicator.enabled": False, "feedback.chat": True}
    assert not (tmp_path / "feedback.json").exists()
    (tmp_path / "options.json").write_text(json.dumps({**data, "feedback.chat": False}))
    options.reset_for_tests()
    assert notices.chat() is False          # the switch turned off wins from then on


def test_no_setting_anywhere_is_off(tmp_path):
    assert notices.chat() is False
    assert not (tmp_path / "options.json").exists()


def test_set_chat_writes_options(tmp_path):
    import json
    notices.set_chat(True)
    assert json.loads((tmp_path / "options.json").read_text())["feedback.chat"] is True


def test_reply_asks_for_the_chat_when_chat_is_on_and_unnamed():
    notices.set_chat(True)
    notices.post({"event": "e", "source": "a"}, "acc", None)
    r = notices.attach({"ok": True, "payload": {}}, "acc")
    assert r["payload"]["notices"] and "_chat=" in r["payload"]["session_id_needed"]
    notices.post({"event": "e", "source": "a"}, "acc", None)
    r = notices.attach({"ok": False, "error": "x"}, "acc", "side-1")
    assert r["notices"] and "session_id_needed" not in r          # named: nothing to ask


def test_no_ask_when_chat_is_off():
    notices.post({"event": "e", "source": "a"}, "acc", None)
    r = notices.attach({"ok": True, "payload": {}}, "acc")
    assert "session_id_needed" not in r["payload"]


def test_a_plain_chat_param_is_the_commands_own():
    """message.send / message.inbox / device.feedback take chat=: never taken as the origin."""
    session, out = control.invoke_session({}, {"chat": "their-chat", "text": "hi"})
    assert session is None and out == {"chat": "their-chat", "text": "hi"}


def test_ask_for_chat_on_every_unnamed_reply_even_with_nothing_waiting():
    """The switch is on and the command names no chat: the reply asks for _chat even when no
    feedback waits, and the command's own result is kept (not refused)."""
    notices.set_chat(True)
    r = notices.attach({"ok": True, "payload": {"x": 1}}, "acc")
    assert r["payload"]["x"] == 1 and "notices" not in r["payload"]
    assert "_chat=" in r["payload"]["session_id_needed"]
    r = notices.attach({"ok": False, "error": "x"}, "acc")
    assert r["error"] == "x" and "session_id_needed" in r
    r = notices.attach({"ok": True, "payload": {"x": 1}}, "acc", "side-1")
    assert r == {"ok": True, "payload": {"x": 1}}                 # named: nothing to ask
    r = notices.attach({"ok": True, "payload": {}}, "acc", "main")
    assert "session_id_needed" not in r["payload"]
