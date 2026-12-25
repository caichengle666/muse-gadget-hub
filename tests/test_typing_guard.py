"""Typing only into the window being worked on; windows found by exe name."""

import pytest

from musegadget import raw_input
from musegadget.platforms.windows import winmgr
from musegadget.platforms.windows.winmgr import WindowError

TG = {"hwnd": 40, "title": "龙王群", "exe": "Telegram.exe", "foreground": False}
NOTE = {"hwnd": 30, "title": "笔记.txt - 记事本", "exe": "notepad.exe", "foreground": True}
TG_DIALOG = {"hwnd": 41, "title": "Save file", "exe": "Telegram.exe", "foreground": False}


def test_windows_found_by_exe_name():
    wins = [NOTE, TG, TG_DIALOG]
    assert [w["hwnd"] for w in winmgr.match_windows(wins, "telegram")] == [40, 41]   # no title has it
    assert [w["hwnd"] for w in winmgr.match_windows(wins, "Telegram.EXE")] == [40, 41]
    assert [w["hwnd"] for w in winmgr.match_windows(wins, "save", exe="telegram")] == [41]
    assert [w["hwnd"] for w in winmgr.match_windows(wins, "记事本")] == [30]       # title still first
    assert winmgr.match_windows(wins, "tele") == []                                # exe: whole name


@pytest.fixture
def screen(monkeypatch):
    state = {"front": NOTE, "alive": {30, 40, 41}}
    monkeypatch.setattr(winmgr, "foreground_info", lambda: state["front"])
    monkeypatch.setattr(winmgr, "is_window", lambda h: h in state["alive"])
    monkeypatch.setattr(winmgr, "root_window", lambda h: h)
    monkeypatch.setattr(winmgr, "describe", lambda h: {w["hwnd"]: w for w in (NOTE, TG, TG_DIALOG)}.get(h))
    winmgr._last_target.clear()
    yield state
    winmgr._last_target.clear()


def test_typing_refused_when_another_program_took_focus(screen):
    assert winmgr.check_typing_target() == NOTE            # nothing worked on yet: no check
    winmgr.remember_target(40)                              # clicked into Telegram
    with pytest.raises(WindowError, match="龙王群"):
        winmgr.check_typing_target()                        # but Notepad is in front
    screen["front"] = TG_DIALOG                             # Telegram's own dialog is fine
    assert winmgr.check_typing_target() == TG_DIALOG
    screen["front"] = NOTE
    screen["alive"].discard(40)                             # the target closed: no check
    assert winmgr.check_typing_target() == NOTE


def test_keyboard_checks_by_default_and_can_be_told_not_to(monkeypatch, screen):
    typed = []
    monkeypatch.setattr(raw_input, "_require_windows", lambda: None)
    monkeypatch.setattr(raw_input.uia, "release_modifiers", lambda: [])
    monkeypatch.setattr(raw_input.uia, "_type_text", typed.append)
    monkeypatch.setattr(raw_input.uia, "_press_keys", lambda keys: typed.append(keys))
    monkeypatch.setattr(raw_input.uia, "parse_key_combo", lambda c: c)
    monkeypatch.setattr(raw_input.time, "sleep", lambda s: None)
    winmgr.remember_target(40)
    with pytest.raises(raw_input.InputError, match="nothing typed"):
        raw_input.keyboard({"text": "测试"})
    assert typed == []
    out = raw_input.keyboard({"text": "测试", "check_foreground": False})
    assert typed == ["测试"] and out["typed"] == 2
    out = raw_input.keyboard({"keys": "win+r"})              # opens a window on purpose
    assert out["pressed"] == "win+r" and winmgr._last_target["hwnd"] == 30
    out = raw_input.keyboard({"text": "ok"})                 # Notepad is now the target
    assert out["foreground"]["exe"] == "notepad.exe"


def test_not_found_says_whether_the_program_runs(monkeypatch):
    monkeypatch.setattr(winmgr, "list_windows", lambda: [NOTE])
    monkeypatch.setattr(winmgr, "exe_running", lambda name: False)
    with pytest.raises(WindowError, match="telegram.exe is not running"):
        winmgr.find_window({"title": "telegram"})
    monkeypatch.setattr(winmgr, "exe_running", lambda name: True)
    with pytest.raises(WindowError, match="running but shows no window"):
        winmgr.find_window({"title": "Telegram"})
    with pytest.raises(WindowError, match="no visible window with hwnd 99"):
        winmgr.find_window({"hwnd": 99})


def test_click_refused_off_the_window_being_worked_on(monkeypatch, screen):
    """Hark's window targeted, Notepad brought forward, (800,600) clicked a browser
    picture-in-picture (2026-12-18): refuse, like the keyboard does."""
    hark = {"hwnd": 40, "title": "Hark", "exe": "chrome.exe", "state": "normal", "foreground": False,
            "rect": {"left": 0, "top": 0, "right": 1200, "bottom": 900}}
    pip = {"hwnd": 50, "title": "画中画", "exe": "chrome.exe", "state": "normal", "foreground": False,
           "rect": {"left": 700, "top": 500, "right": 1000, "bottom": 700}}
    note = dict(NOTE, state="normal")
    menu = {"hwnd": 41, "title": "", "exe": "chrome.exe", "state": "normal", "rect": {}}
    by_hwnd = {40: hark, 50: pip, 30: note, 41: menu}
    monkeypatch.setattr(winmgr, "describe", lambda h: by_hwnd.get(h))
    monkeypatch.setattr(winmgr, "is_window", lambda h: h in by_hwnd)
    monkeypatch.setattr(winmgr, "owner_root", lambda h: {41: 40}.get(h, h))
    monkeypatch.setattr(winmgr, "foreground_info", lambda: note)
    under = {"hwnd": 40}
    monkeypatch.setattr(winmgr, "window_at", lambda x, y: under["hwnd"])
    winmgr.remember_target(40)
    assert winmgr.check_click_target(100, 100)["title"] == "Hark"
    under["hwnd"] = 41                                   # Hark's own menu: fine
    assert winmgr.check_click_target(100, 100)
    under["hwnd"] = 50                                   # same exe, another window
    with pytest.raises(WindowError, match="画中画.*not 'Hark'.*is in front"):
        winmgr.check_click_target(800, 600)
    under["hwnd"] = 30
    with pytest.raises(WindowError, match="not 'Hark'"):
        winmgr.check_click_target(800, 600)
    monkeypatch.setattr(winmgr, "list_windows", lambda: [hark, pip, note])
    assert winmgr.check_click_target(800, 600, window="记事本")["hwnd"] == 30
    with pytest.raises(WindowError, match="not 'Hark'"):
        winmgr.check_click_target(800, 600, window="Hark")
