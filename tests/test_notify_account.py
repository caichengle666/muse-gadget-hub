"""Trigger notify sent to another account paired on this device."""

import pytest

from musegadget import control, kept, notify, triggers
from musegadget.triggers import TriggerError

from tests.test_triggers import FakeRunner, Script


@pytest.fixture(autouse=True)
def accounts(monkeypatch, tmp_path):
    monkeypatch.setenv("MUSEGADGET_STATE_DIR", str(tmp_path))
    monkeypatch.delenv("MUSEGADGET_NOTIFY_BLOCK", raising=False)
    control.reset()
    control.register("main", primary=True, muse_name="龙王")
    control.register("dev1", muse_name="小马哥")
    control.set_connected("main", True)
    control.set_connected("dev1", True)
    notify._pair_sent.clear()
    notify._last_message.clear()
    yield
    control.reset()
    notify._pair_sent.clear()
    notify._last_message.clear()


def capture(monkeypatch, ok=True):
    sent = []
    monkeypatch.setattr(triggers.notify, "send",
                        lambda text, on_error=None, chat=None, account=None, on_ok=None:
                        sent.append((account, chat, text)) or ok)
    monkeypatch.setattr(triggers.notify, "send_wait",
                        lambda text, chat, account:
                        sent.append((account, chat, text)) or ("" if ok else "not connected"))
    return sent


def run(script, **params):
    params = {"when": "window", "interval_ms": 20, "duration_ms": 2000,
              "steps": [{"do": "click"}], **params}
    with control.acting_as("main"):
        trigger = triggers.build(params, condition=script)
    trigger.runner = FakeRunner()
    trigger.start()
    trigger.thread.join(5)
    return trigger


def test_goes_to_the_named_account_marked_with_its_sender(monkeypatch):
    sent = capture(monkeypatch)
    trigger = run(Script([True]), max_fires=1, notify="Altare 出现了", notify_account="小马哥")
    assert [s[0] for s in sent] == ["dev1"]
    text = sent[0][2]
    assert '"from_account":"main"' in text and '"from":"龙王"' in text and '"device":' in text
    assert '"fire":1' in text and f'"trigger":"{trigger.id}"' in text
    status = trigger.status()
    assert status["notify_account"] == "dev1" and status["notify_account_label"] == "小马哥"


def test_by_id_and_notify_chat_is_the_targets(monkeypatch):
    sent = capture(monkeypatch)
    run(Script([True]), max_fires=1, notify="x", notify_account="dev1", notify_chat="side-9")
    assert sent[0][:2] == ("dev1", "side-9")


def test_without_it_nothing_changes(monkeypatch):
    sent = capture(monkeypatch)
    trigger = run(Script([True]), max_fires=1, notify="x")
    assert sent[0][0] == "main" and "from_account" not in sent[0][2]
    assert "notify_account" not in trigger.status() and trigger.notify_gap_s == triggers.NOTIFY_GAP_S


def test_unknown_offline_blocked_and_alone_are_refused_now(monkeypatch):
    with control.acting_as("main"):
        with pytest.raises(TriggerError, match=r"no account '小弟'.*dev1 \(小马哥\)"):
            triggers.build({"when": "window", "window": "a", "notify": "x", "notify_account": "小弟"})
        with pytest.raises(TriggerError, match="needs notify"):
            triggers.build({"when": "window", "window": "a", "notify_account": "dev1"})
        control.set_connected("dev1", False)
        with pytest.raises(TriggerError, match="not connected"):
            triggers.build({"when": "window", "window": "a", "notify": "x", "notify_account": "dev1"})
        control.set_connected("dev1", True)
        monkeypatch.setenv("MUSEGADGET_NOTIFY_BLOCK", "dev1")
        with pytest.raises(TriggerError, match="takes no messages"):
            triggers.build({"when": "window", "window": "a", "notify": "x", "notify_account": "dev1"})
    control.reset()
    control.register("main", primary=True)
    with control.acting_as("main"):
        with pytest.raises(TriggerError, match="only one"):
            triggers.build({"when": "window", "window": "a", "notify": "x", "notify_account": "main"})


def test_same_name_shown_twice_needs_the_id():
    control.register("dev2", muse_name="小马哥")
    with control.acting_as("main"):
        with pytest.raises(TriggerError, match="several accounts"):
            triggers.build({"when": "window", "window": "a", "notify": "x",
                            "notify_account": "小马哥"})
        assert triggers.build({"when": "window", "window": "a", "notify": "x",
                               "notify_account": "小马哥1"}).notify_account == "dev1"


def test_cross_account_gap_is_30_s_and_held_fires_are_counted(monkeypatch):
    sent = capture(monkeypatch)
    trigger = run(Script([True] * 4), fire="level", cooldown_ms=0, max_fires=3,
                  notify="x", notify_account="dev1")
    assert trigger.notify_gap_s == 30 and len(sent) == 1 and trigger.notify_held == 2
    with control.acting_as("main"):
        with pytest.raises(TriggerError, match="notify_gap_ms must be 5000"):
            triggers.build({"when": "window", "window": "a", "notify": "x",
                            "notify_account": "dev1", "notify_gap_ms": 1000})
        assert triggers.build({"when": "window", "window": "a", "notify": "x",
                               "notify_account": "dev1", "notify_gap_ms": 5000}).notify_gap_s == 5


def test_hourly_cap_per_pair_over_every_trigger(monkeypatch):
    sent = capture(monkeypatch)
    monkeypatch.setenv("MUSEGADGET_NOTIFY_HOURLY", "2")
    for _ in range(3):
        trigger = run(Script([True]), max_fires=1, notify="x", notify_account="dev1")
    assert len(sent) == 2 and "hourly cap" in trigger.status()["last_error"]


def test_target_gone_at_fire_tells_the_creator_once(monkeypatch):
    sent = capture(monkeypatch, ok=False)
    trigger = run(Script([True] * 3), fire="level", cooldown_ms=0, max_fires=3,
                  notify="x", notify_account="dev1", notify_gap_ms=5000)
    accounts = [s[0] for s in sent]
    assert accounts[0] == "dev1" and accounts.count("main") == 1
    assert '"not_delivered_to":"dev1"' in [s[2] for s in sent if s[0] == "main"][0]
    assert "dev1 is not connected" in trigger.status()["last_error"]


def test_kept_saves_the_id_and_restores_while_the_target_is_offline(monkeypatch, tmp_path):
    capture(monkeypatch)
    monkeypatch.setattr(triggers, "make_condition", lambda params: Script([]))
    monkeypatch.setattr(triggers.sequence, "make_runner", lambda: FakeRunner())
    with control.acting_as("main"):
        status = triggers.start({"when": "window", "window": "a", "keep": True,
                                 "notify": "x", "notify_account": "小马哥"})
    entry = next(e for e in kept.load() if e["id"] == status["id"])
    assert entry["params"]["notify_account"] == "dev1" and entry["account"] == "main"
    triggers.stop({"id": status["id"]}, reason="shutdown")
    control.set_connected("dev1", False)
    restored = triggers.start_kept(entry)
    assert restored.state == "running" and restored.notify_account == "dev1"
    triggers.stop({"all": True})


def test_message_send_goes_now_marked_with_its_sender(monkeypatch):
    sent = capture(monkeypatch)
    with control.acting_as("main"):
        out = triggers.send_message({"to_account": "小马哥", "text": "你好"})
    assert out == {"sent": True, "to_account": "dev1", "to": "小马哥", "chat": "main",
                   "chat_from": "main"}
    account, chat, text = sent[0]
    assert account == "dev1" and chat is None and text.startswith("你好\n")
    assert '"from_account":"main"' in text and '"from":"龙王"' in text


def test_message_send_back_and_forth_with_limits(monkeypatch):
    sent = capture(monkeypatch)
    clock = [100.0]
    monkeypatch.setattr(notify, "clock", lambda: clock[0])
    with control.acting_as("main"):
        triggers.send_message({"to_account": "dev1", "text": "1", "chat": "side-2"})
        with pytest.raises(TriggerError, match="too soon"):
            triggers.send_message({"to_account": "dev1", "text": "2"})
    with control.acting_as("dev1"):            # the other way is its own pair
        triggers.send_message({"to_account": "main", "text": "收到"})
    assert [(s[0], s[1]) for s in sent] == [("dev1", "side-2"), ("main", None)]
    monkeypatch.setenv("MUSEGADGET_NOTIFY_HOURLY", "2")
    clock[0] += 6
    with control.acting_as("main"):
        triggers.send_message({"to_account": "dev1", "text": "3"})
        clock[0] += 6
        with pytest.raises(TriggerError, match="hourly cap"):
            triggers.send_message({"to_account": "dev1", "text": "4"})


def test_message_send_refusals(monkeypatch):
    capture(monkeypatch, ok=False)
    with control.acting_as("main"):
        with pytest.raises(TriggerError, match="this account itself"):
            triggers.send_message({"to_account": "main", "text": "x"})
        with pytest.raises(TriggerError, match="no account"):
            triggers.send_message({"to_account": "nobody", "text": "x"})
        with pytest.raises(TriggerError, match="text must"):
            triggers.send_message({"to_account": "dev1", "text": " "})
        with pytest.raises(TriggerError, match="not connected"):
            triggers.send_message({"to_account": "dev1", "text": "x"})
        monkeypatch.setenv("MUSEGADGET_NOTIFY_BLOCK", "*")
        with pytest.raises(TriggerError, match="takes no messages"):
            triggers.send_message({"to_account": "dev1", "text": "x"})


def test_message_send_is_a_command_everywhere():
    from musegadget import executor
    for kw in ({"windows": True}, {"windows": False}, {"windows": False, "android": True}):
        assert "message.send" in executor.command_specs(**kw)
        assert "message.send" in executor.handlers(**kw)


def test_message_send_failure_gives_its_place_back(monkeypatch):
    capture(monkeypatch, ok=False)
    with control.acting_as("main"):
        with pytest.raises(TriggerError, match="not connected"):
            triggers.send_message({"to_account": "dev1", "text": "x"})
    assert not notify._last_message and not notify._pair_sent[("main", "dev1")]
    with control.acting_as("main"):
        with pytest.raises(TriggerError, match="at most 3500"):
            triggers.send_message({"to_account": "dev1", "text": "x" * 3501})


def test_bad_hourly_setting_falls_back(monkeypatch):
    monkeypatch.setenv("MUSEGADGET_NOTIFY_HOURLY", "lots")
    assert notify.hourly_cap() == notify.HOURLY_CAP
    monkeypatch.setenv("MUSEGADGET_NOTIFY_HOURLY", "0")
    assert notify.hourly_cap() == notify.HOURLY_CAP


class Session:
    registered_at = 1.0

    def __init__(self, reply):
        self.reply, self.got = reply, []

    async def send_chat(self, message, chat=None):
        self.got.append((message, chat))
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


@pytest.fixture
def loop():
    import asyncio
    import threading
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    yield loop
    loop.call_soon_threadsafe(loop.stop)
    thread.join(2)
    loop.close()
    notify._targets.clear()


def test_send_wait_reports_what_muse_answered(loop):
    good = Session({"ok": True, "status": 200, "response": {}})
    notify.attach(loop, good, "dev1")
    assert notify.send_wait("hi", "side", "dev1") == "" and good.got == [("hi", "side")]
    notify.attach(loop, Session({"ok": False, "status": 404, "response": {}}), "dev1")
    assert "HTTP 404" in notify.send_wait("hi", None, "dev1")
    notify.attach(loop, Session(ConnectionError("gone")), "dev1")
    assert "ConnectionError" in notify.send_wait("hi", None, "dev1")
    assert notify.send_wait("hi", None, "nobody") == "not connected"


def test_queued_notify_reports_an_http_refusal(loop):
    import threading
    errors, done = [], threading.Event()
    notify.attach(loop, Session({"ok": False, "status": 500, "response": {}}), "dev1")
    assert notify.send("hi", lambda e: errors.append(e) or done.set(), None, "dev1")
    assert done.wait(2) and "HTTP 500" in errors[0]


def test_kept_trigger_whose_account_was_deleted_ends_at_restart(monkeypatch):
    sent = capture(monkeypatch)
    monkeypatch.setattr(triggers, "make_condition", lambda params: Script([]))
    monkeypatch.setattr(triggers.sequence, "make_runner", lambda: FakeRunner())
    entry = {"id": "k9", "account": "main", "params": {
        "when": "window", "window": "a", "notify": "x", "notify_account": "dev1"}}
    kept.remember(entry["id"], entry["params"], "main")
    control.unregister("dev1")
    monkeypatch.setattr(kept, "_closed", False)
    kept._attempt(entry)
    assert not any(e["id"] == "k9" for e in kept.load()) and not kept.waiting()
    listed = triggers.list_triggers({"id": "k9"})["ended_at_restart"][0]
    assert listed["ended_because"] == "notify_account deleted" and listed["told"] is True
    assert sent[-1][0] == "main" and "notify_account deleted" in sent[-1][2]
    kept._ended.clear()


def test_kept_trigger_whose_account_is_offline_at_fire_tells_its_creator(monkeypatch):
    sent = capture(monkeypatch, ok=False)
    monkeypatch.setattr(triggers, "make_condition", lambda params: Script([True]))
    monkeypatch.setattr(triggers.sequence, "make_runner", lambda: FakeRunner())
    control.set_connected("dev1", False)
    with control.acting_as("main"):
        trigger = triggers.start_kept({"id": "k8", "params": {
            "when": "window", "window": "a", "interval_ms": 20, "max_fires": 1,
            "notify": "x", "notify_account": "dev1"}})
    trigger.thread.join(5)
    assert "dev1 is not connected" in trigger.status()["last_error"]
    # offline is seen before sending: nothing goes to dev1, no hourly slot is spent
    assert [s[0] for s in sent] == ["main"]
    assert not notify._pair_sent.get(("main", "dev1"))
    kept.forget("k8")
