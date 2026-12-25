"""Batch 2: message.inbox (default landing chat) and window aliases (记事本 = Notepad)."""

import json

import pytest

from musegadget import config, control, executor, notify, triggers, winalias
from musegadget.platforms.linux import xwindows
from musegadget.platforms.windows import winmgr
from musegadget.triggers import TriggerError
from musegadget.platforms.linux.xsession import XError

from tests.test_notify_account import capture, run
from tests.test_triggers import Script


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


# --- 7a: message.inbox -----------------------------------------------------

def test_inbox_set_show_clear_for_self_and_stored_per_account(tmp_path):
    with control.acting_as("dev1"):
        out = triggers.message_inbox({"chat": " side-7 "})
        assert out == {"account": "dev1", "label": "小马哥", "chat": "side-7", "set": True}
        assert triggers.message_inbox({"account": "dev1"})["chat"] == "side-7"
    saved = json.loads((tmp_path / "accounts" / "dev1" / config.INBOX_FILE).read_text())
    assert saved == {"chat": "side-7"}
    assert config.inbox_chat("main") is None
    with control.acting_as("dev1"):
        out = triggers.message_inbox({"clear": True})
    assert out["chat"] == "main" and out["cleared"] and config.inbox_chat("dev1") is None


def test_each_account_sets_its_own_inbox_and_no_args_lists_all():
    with control.acting_as("dev1"):
        triggers.message_inbox({"chat": "side-3"})
    with control.acting_as("main"):
        with pytest.raises(TriggerError, match="only change its own inbox"):
            triggers.message_inbox({"account": "小马哥", "chat": "side-4"})
        listed = triggers.message_inbox({})
    assert listed == {"inboxes": [
        {"account": "main", "label": "龙王", "chat": "main"},
        {"account": "dev1", "label": "小马哥", "chat": "side-3"}]}


def test_inbox_works_for_an_offline_account_and_refuses_bad_input():
    control.set_connected("dev1", False)
    with control.acting_as("dev1"):
        assert triggers.message_inbox({"account": "dev1", "chat": "s"})["chat"] == "s"
    with control.acting_as("main"):
        assert triggers.message_inbox({"account": "dev1"})["chat"] == "s"
        with pytest.raises(TriggerError, match=r"no account '小弟'.*dev1"):
            triggers.message_inbox({"account": "小弟", "chat": "s"})
        with pytest.raises(TriggerError, match="not both"):
            triggers.message_inbox({"chat": "s", "clear": True})
        with pytest.raises(TriggerError, match="chat session id"):
            triggers.message_inbox({"chat": "  "})


def test_message_send_lands_in_the_targets_inbox_explicit_chat_wins(monkeypatch):
    sent = capture(monkeypatch)
    clock = [100.0]
    monkeypatch.setattr(notify, "clock", lambda: clock[0])
    with control.acting_as("dev1"):
        triggers.message_inbox({"chat": "side-inbox"})
    with control.acting_as("main"):
        out = triggers.send_message({"to_account": "dev1", "text": "hi"})
        assert out["chat"] == "side-inbox" and out["chat_from"] == "inbox"
        clock[0] += 6
        out = triggers.send_message({"to_account": "dev1", "text": "hi", "chat": "other"})
        assert out["chat"] == "other" and out["chat_from"] == "given"
    assert [s[1] for s in sent] == ["side-inbox", "other"]


def test_bad_inbox_file_means_main_chat(monkeypatch, tmp_path):
    sent = capture(monkeypatch)
    folder = tmp_path / "accounts" / "dev1"
    folder.mkdir(parents=True)
    (folder / config.INBOX_FILE).write_text("{not json")
    with control.acting_as("main"):
        out = triggers.send_message({"to_account": "dev1", "text": "hi"})
    assert out["chat"] == "main" and out["chat_from"] == "main" and sent[0][1] is None


def test_trigger_notify_account_uses_the_inbox_unless_notify_chat(monkeypatch):
    sent = capture(monkeypatch)
    config.set_inbox_chat("dev1", "side-inbox")
    trigger = run(Script([True]), max_fires=1, notify="x", notify_account="dev1")
    assert sent[0][:2] == ("dev1", "side-inbox")
    status = trigger.status()
    assert status["notify_to"] == "side-inbox" and status["notify_chat_from"] == "inbox"
    sent.clear()
    run(Script([True]), max_fires=1, notify="x", notify_account="dev1", notify_chat="given-1")
    assert sent[0][:2] == ("dev1", "given-1")


def test_own_notify_ignores_the_inbox(monkeypatch):
    sent = capture(monkeypatch)
    config.set_inbox_chat("main", "side-inbox")
    run(Script([True]), max_fires=1, notify="x")
    assert sent[0][:2] == ("main", None)


def test_device_health_shows_each_accounts_inbox():
    config.set_inbox_chat("dev1", "side-9")
    accounts = {a["name"]: a["inbox"] for a in executor.device_health(windows=False)["accounts"]}
    assert accounts == {"main": "main", "dev1": "side-9"}


def test_message_inbox_is_registered_like_message_send_everywhere():
    for specs in (executor.command_specs(True), executor.command_specs(False),
                  executor.command_specs(False, desktop=True),
                  executor.command_specs(False, android=True)):
        assert "message.send" in specs and "message.inbox" in specs
    for kwargs in ({"windows": True}, {"windows": False}, {"windows": False, "android": True}):
        handlers = executor.handlers(**kwargs)
        assert handlers["message.inbox"] is triggers.message_inbox


# --- 7b: window aliases ------------------------------------------------------

def win(title, exe="", hwnd=1, foreground=False):
    return {"hwnd": hwnd, "title": title, "exe": exe, "foreground": foreground}


def test_matches_plain_alias_reverse_and_process():
    assert winalias.matches("notepad", "Untitled - Notepad")
    assert winalias.matches("记事本", "Untitled - Notepad")
    assert winalias.matches("记事本", "无标题 - 记事本")
    assert winalias.matches("Notepad", "无标题 - 记事本")
    assert winalias.matches("计算器", "Rechner", "CalculatorApp.exe")
    assert winalias.matches("浏览器", "News - Microsoft\u200b Edge", "msedge.exe")
    assert winalias.matches("终端", "user@host: ~", "gnome-terminal-server")
    assert not winalias.matches("记事本", "Calculator", "calc.exe")
    assert not winalias.matches("浏览器", "Knowledge base - Notepad", "notepad.exe")
    assert not winalias.matches("", "anything")


def test_winmgr_finds_notepad_by_chinese_name_both_languages():
    windows = [win("Calculator", "CalculatorApp.exe", 1), win("Untitled - Notepad", "notepad.exe", 2),
               win("无标题 - 记事本", "notepad.exe", 3)]
    assert [w["hwnd"] for w in winmgr.match_windows(windows, "记事本")] == [3]     # plain first
    assert [w["hwnd"] for w in winmgr.match_windows(windows[:2], "记事本")] == [2]
    assert [w["hwnd"] for w in winmgr.match_windows(windows[::2], "Notepad")] == [3]
    assert [w["hwnd"] for w in winmgr.match_windows(windows, "notepad")] == [2]     # as before
    assert [w["hwnd"] for w in winmgr.match_windows(windows, "calc")] == [1]


def test_winmgr_exe_filter_with_alias_title():
    windows = [win("Untitled - Notepad", "notepad.exe", 2), win("a.txt - Notepad", "notepad.exe", 4)]
    assert len(winmgr.match_windows(windows, "记事本", exe="notepad.exe")) == 2


def test_xwindows_pick_uses_aliases():
    items = [{"id": 5, "title": "Untitled Document 1 - gedit", "exe": "gedit", "foreground": False,
              "state": "normal"}]
    assert xwindows.pick(items, {"title": "文本编辑器"})["id"] == 5
    with pytest.raises(XError, match="no window titled"):
        xwindows.pick(items, {"title": "计算器"})


def test_user_aliases_file_lazy_and_bad_file_ignored(tmp_path):
    assert not winalias.matches("我的编辑器", "main.py - Visual Studio Code", "Code.exe")
    (tmp_path / winalias.USER_FILE).write_text(
        json.dumps({"我的编辑器": ["Visual Studio Code", "Code.exe"]}, ensure_ascii=False),
        encoding="utf-8")
    assert winalias.matches("我的编辑器", "main.py - Visual Studio Code")
    assert winalias.matches("我的编辑器", "whatever", "code.exe")
    (tmp_path / winalias.USER_FILE).write_text("[broken", encoding="utf-8")
    assert not winalias.matches("我的编辑器", "main.py - Visual Studio Code")
    assert winalias.matches("记事本", "Untitled - Notepad")     # built-ins still work
