"""AI 对话 (msglog): messages between accounts with their text, in ai-chat.json once
the daemon names its state dir; capped, clearable; the text never reaches the
account cards, device.health or an error."""

import asyncio
import json
import re
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from musegadget import control, executor, msglog, notify, triggers
from musegadget.triggers import TriggerError

from tests.test_triggers import FakeRunner, Script

SECRET = "这是正文 secret-body-42"
ISO = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:\d\d$")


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


def no_body_anywhere():
    """The text is only the log's own ``text`` field: never in the account cards,
    device.health or an error."""
    entries = msglog.recent()
    blob = (json.dumps(control.status(), ensure_ascii=False)
            + json.dumps(msglog.recent(text=False), ensure_ascii=False)
            + json.dumps([e.get("error", "") for e in entries], ensure_ascii=False))
    assert SECRET not in blob and "secret-body" not in blob


def send(text=SECRET, to="dev1", **extra):
    with control.acting_as("main"):
        return triggers.send_message({"to_account": to, "text": text, **extra})


# --- the ring itself ---------------------------------------------------------

def test_ring_keeps_only_the_newest_cap_entries():
    for i in range(msglog.CAP + 25):
        msglog.record("main", f"t{i}", True)
    entries = msglog.recent()
    assert len(entries) == msglog.CAP
    assert entries[0]["to_account"] == f"t{msglog.CAP + 24}"         # newest first
    assert entries[-1]["to_account"] == "t25"
    assert len(msglog.recent(msglog.HEALTH_COUNT)) == 10


def test_entry_fields_and_local_time_with_offset():
    entry = msglog.record("main", "dev1", False, "boom", from_label="龙王", to_label="小马哥")
    assert set(entry) == {"from_account", "from_label", "to_account", "to_label", "time",
                          "ok", "via", "error", "text", "seq"}
    assert ISO.match(entry["time"]) and entry["ok"] is False and entry["error"] == "boom"
    ok = msglog.record("main", "dev1", True, "ignored")
    assert "error" not in ok


def test_body_is_blanked_out_of_an_error():
    entry = msglog.record("main", "dev1", False, f"Muse said: {SECRET} rejected", body=SECRET)
    assert SECRET not in entry["error"] and "rejected" in entry["error"]


def test_concurrent_records_lose_nothing_and_never_pass_the_cap():
    msglog.clear()
    barrier = threading.Barrier(8)
    errors = []

    def worker(n):
        try:
            barrier.wait()
            for i in range(200):
                msglog.record(f"a{n}", "b", i % 2 == 0, "x")
                msglog.recent(5)
                msglog.latest_for(f"a{n}")
        except Exception as exc:        # pragma: no cover - the failure itself
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert not errors and len(msglog.recent()) == msglog.CAP


def test_reset_clears_and_a_new_process_starts_empty():
    msglog.record("main", "dev1", True)
    control.reset()
    assert msglog.recent() == []
    root = Path(__file__).resolve().parents[1]
    out = subprocess.run([sys.executable, "-c",
                          "from musegadget import msglog; print(len(msglog.recent()))"],
                         cwd=root, capture_output=True, text=True, timeout=60)
    assert out.stdout.strip() == "0"


def test_without_a_dir_nothing_is_written_to_disk(monkeypatch, tmp_path):
    monkeypatch.setattr(triggers.notify, "send_wait", lambda text, chat, account: "")
    send()
    assert not any(tmp_path.rglob("*"))        # the state dir stays empty


def test_kept_in_the_state_dir_across_restarts_capped_and_cleared(monkeypatch, tmp_path):
    monkeypatch.setattr(triggers.notify, "send_wait", lambda text, chat, account: "")
    msglog.use_dir(tmp_path)
    try:
        send()
        saved = json.loads((tmp_path / msglog.FILE).read_text(encoding="utf-8"))
        assert saved["messages"][0]["text"] == SECRET
        msglog.use_dir(tmp_path)                # a new daemon run reads it back
        assert msglog.recent()[0]["text"] == SECRET
        for i in range(msglog.CAP + 5):
            msglog.record("main", "dev1", True, body=f"m{i}")
        entries = msglog.recent()
        assert len(entries) == msglog.CAP and entries[0]["text"] == f"m{msglog.CAP + 4}"
        assert len(json.loads((tmp_path / msglog.FILE).read_text(encoding="utf-8"))["messages"]) == msglog.CAP
        assert msglog.clear() == {"cleared": msglog.CAP}
        assert not (tmp_path / msglog.FILE).exists() and msglog.recent() == []
        msglog.record("main", "dev1", True, body="again")
        (tmp_path / msglog.FILE).unlink()       # the Windows control center's 清空
        assert msglog.recent() == [] and control.status()["accounts"][0]["recent_message"] is None
        msglog.record("main", "dev1", True, body="new")
        assert [e["text"] for e in msglog.recent()] == ["new"]
        (tmp_path / msglog.FILE).write_text("not json", encoding="utf-8")
        assert msglog.recent() == []            # a broken file reads as empty...
        msglog.record("main", "dev1", True, body="fresh")
        assert [e["text"] for e in msglog.recent()] == ["fresh"]   # ...and is replaced
    finally:
        msglog.forget()


def test_long_text_is_cut():
    entry = msglog.record("main", "dev1", True, body="x" * (msglog.TEXT_CHARS + 50))
    assert len(entry["text"]) == msglog.TEXT_CHARS and entry["text"].endswith("…")


# --- message.send --------------------------------------------------------------

def test_message_send_success_is_recorded_with_the_text(monkeypatch):
    seen = []
    monkeypatch.setattr(triggers.notify, "send_wait",
                        lambda text, chat, account: seen.append(text) or "")
    send()
    assert SECRET in seen[0]                    # it was really sent...
    entry = msglog.recent()[0]                  # ...and only who/whom/when/ok kept
    assert entry["from_account"] == "main" and entry["from_label"] == "龙王"
    assert entry["to_account"] == "dev1" and entry["to_label"] == "小马哥"
    assert entry["ok"] is True and entry["via"] == "message.send" and entry["text"] == SECRET
    no_body_anywhere()


def test_message_send_delivery_failure_is_recorded(monkeypatch):
    monkeypatch.setattr(triggers.notify, "send_wait",
                        lambda text, chat, account: "notify failed: Muse answered HTTP 403")
    with pytest.raises(TriggerError):
        send()
    entry = msglog.recent()[0]
    assert entry["ok"] is False and "HTTP 403" in entry["error"]
    no_body_anywhere()


def test_offline_unknown_blocked_and_rate_limited_are_recorded(monkeypatch):
    monkeypatch.setattr(triggers.notify, "send_wait", lambda text, chat, account: "")
    send()                                      # ok, then too soon
    with pytest.raises(TriggerError, match="too soon"):
        send()
    assert msglog.recent()[0]["ok"] is False and "too soon" in msglog.recent()[0]["error"]
    control.set_connected("dev1", False)
    with pytest.raises(TriggerError, match="not connected"):
        send()
    assert msglog.recent()[0]["to_account"] == "dev1" and not msglog.recent()[0]["ok"]
    with pytest.raises(TriggerError, match="no account"):
        send(to="nobody")
    assert msglog.recent()[0]["to_account"] == "nobody"
    control.set_connected("dev1", True)
    monkeypatch.setenv("MUSEGADGET_NOTIFY_BLOCK", "dev1")
    with pytest.raises(TriggerError, match="takes no messages"):
        send()
    assert "takes no messages" in msglog.recent()[0]["error"]
    no_body_anywhere()


def test_bad_text_and_self_are_not_messages():
    with pytest.raises(TriggerError):
        send(text="")
    with pytest.raises(TriggerError):
        send(to="main")
    assert msglog.recent() == []


# --- notify_account ----------------------------------------------------------------

def fire(monkeypatch, **params):
    params = {"when": "window", "interval_ms": 20, "duration_ms": 2000, "max_fires": 1,
              "steps": [{"do": "click"}], "notify": SECRET, "notify_account": "dev1", **params}
    with control.acting_as("main"):
        trigger = triggers.build(params, condition=Script([True]))
    trigger.runner = FakeRunner()
    trigger.start()
    trigger.thread.join(5)
    return trigger


def test_notify_account_delivered_and_failed_async(monkeypatch):
    calls = []
    monkeypatch.setattr(triggers.notify, "send",
                        lambda text, on_error=None, chat=None, account=None, on_ok=None:
                        calls.append((on_ok, on_error)) or True)
    fire(monkeypatch)
    assert msglog.recent() == []                # queued: nothing known yet
    on_ok, on_error = calls[0]
    on_ok()
    entry = msglog.recent()[0]
    assert entry["ok"] and entry["via"] == "notify_account" and entry["to_account"] == "dev1"
    on_error("notify failed: TimeoutError: ")
    assert msglog.recent()[0]["ok"] is False and "TimeoutError" in msglog.recent()[0]["error"]
    no_body_anywhere()


def test_notify_account_offline_target_is_recorded(monkeypatch):
    monkeypatch.setattr(triggers.notify, "send",
                        lambda text, on_error=None, chat=None, account=None, on_ok=None: True)
    with control.acting_as("main"):
        trigger = triggers.build({"when": "window", "interval_ms": 20, "max_fires": 1,
                                  "steps": [{"do": "click"}], "notify": SECRET,
                                  "notify_account": "dev1"}, condition=Script([True]))
    trigger.runner = FakeRunner()
    control.set_connected("dev1", False)
    trigger.start()
    trigger.thread.join(5)
    entry = msglog.recent()[0]
    assert not entry["ok"] and "is not connected" in entry["error"]
    no_body_anywhere()


def test_notify_account_hourly_cap_is_recorded(monkeypatch):
    monkeypatch.setenv("MUSEGADGET_NOTIFY_HOURLY", "1")
    notify.pair_slot("main", "dev1")            # the one slot is gone
    monkeypatch.setattr(triggers.notify, "send",
                        lambda text, on_error=None, chat=None, account=None, on_ok=None: True)
    fire(monkeypatch)
    assert "hourly cap" in msglog.recent()[0]["error"]


def test_real_post_calls_on_ok(monkeypatch):
    class Session:
        registered_at = 1

        async def send_chat(self, message, chat):
            return {"ok": True}

    done = []
    assert asyncio.run(notify._post(Session(), "m", None, None, lambda: done.append(1))) == ""
    assert done == [1]


# --- where it shows -------------------------------------------------------------------

def test_account_cards_get_their_latest_message(monkeypatch):
    msglog.record("main", "dev1", True, from_label="龙王", to_label="小马哥")
    msglog.record("dev1", "main", False, "x", from_label="小马哥", to_label="龙王")
    accounts = {a["name"]: a for a in control.status()["accounts"]}
    main, dev1 = accounts["main"]["recent_message"], accounts["dev1"]["recent_message"]
    assert main["direction"] == "received" and main["ok"] is False and "error" not in main
    assert dev1["direction"] == "sent" and dev1["to_label"] == "龙王"
    msglog.clear()
    assert control.status()["accounts"][0]["recent_message"] is None


def test_device_health_has_recent_messages():
    for i in range(15):
        msglog.record("main", "dev1", i % 2 == 0, "e")
    health = executor.device_health(windows=False)
    assert len(health["recent_messages"]) == msglog.HEALTH_COUNT
    assert all("time" in e and "ok" in e and "text" not in e for e in health["recent_messages"])
    msglog.clear()
    assert executor.device_health(windows=False)["recent_messages"] == []


def test_android_ai_chat_reads_and_clears_the_state_dir_file(tmp_path):
    from musegadget.platforms.android import droidapp
    msglog.forget()
    try:
        assert droidapp.ai_chat() == {"messages": [], "cap": msglog.CAP, "accounts": []}  # uses MUSEGADGET_STATE_DIR
        msglog.record("main", "dev1", True, from_label="龙王", to_label="小马哥", body="你好")
        assert (tmp_path / msglog.FILE).exists()
        out = droidapp.ai_chat(3)["messages"]
        assert out[0]["text"] == "你好" and out[0]["from_label"] == "龙王"
        assert droidapp.clear_ai_chat() == {"cleared": 1}
        assert droidapp.ai_chat()["messages"] == [] and not (tmp_path / msglog.FILE).exists()
    finally:
        msglog.forget()


# --- the 对话 page: names, roles, seq ----------------------------------------

def test_send_keeps_names_notes_and_roles_at_write_time(monkeypatch):
    monkeypatch.setattr(triggers.notify, "send_wait", lambda text, chat, account: "")
    control.set_notes({"dev1": "小弟"})
    send("早上好")
    entry = msglog.recent(1)[0]
    assert entry["from_label"] == "龙王" and entry["from_role"] == "主账号"
    assert entry["to_label"] == "小马哥" and entry["to_note"] == "小弟" and entry["to_role"] == "辅助账号"
    assert "from_note" not in entry          # empty values are not stored


def test_describe_roles():
    assert control.describe("main") == {"label": "龙王", "note": "", "role": "主账号"}
    assert control.describe("dev1")["role"] == "辅助账号"
    assert control.describe("gone") == {"label": "gone", "note": "", "role": ""}
    assert control.describe(None)["label"] == ""


def test_seq_only_grows_even_after_clear(monkeypatch):
    monkeypatch.setattr(msglog.time, "time_ns", lambda: 1_000_000_000)   # a frozen clock
    first = msglog.record("main", "dev1", True)["seq"]
    msglog.record("main", "dev1", True)
    seqs = [e["seq"] for e in msglog.recent()]
    assert seqs[0] > seqs[1] == first
    top = seqs[0]
    msglog.clear()
    msglog.record("main", "dev1", True)
    assert msglog.recent()[0]["seq"] > top


def test_chat_names_prefer_the_account_as_it_is_now():
    from musegadget.platforms.android import droidapp
    entry = {"from_account": "main", "from_label": "旧名", "to_account": "dev9", "to_label": "已删除",
             "to_role": "辅助账号", "text": "x"}
    people = {"main": {"name": "main", "label": "龙王", "note": "老大", "role": "主账号"}}
    out = droidapp.chat_names(entry, people)
    assert (out["from_name"], out["from_note"], out["from_role"]) == ("龙王", "老大", "主账号")
    assert (out["to_name"], out["to_role"], out["to_note"]) == ("已删除", "辅助账号", "")
    # an account with no Muse name yet (label == id) keeps the name it was sent under
    people = {"main": {"name": "main", "label": "main", "note": "", "role": "主账号"}}
    assert droidapp.chat_names(entry, people)["from_name"] == "旧名"
    assert droidapp.chat_names({"from_account": "a", "to_account": ""}, {})["to_name"] == "?"
