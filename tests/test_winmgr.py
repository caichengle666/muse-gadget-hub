import pytest

from musegadget.platforms.windows import winmgr
from musegadget.platforms.windows.winmgr import WindowError

WINDOWS = [
    {"hwnd": 10, "title": "报表.xlsx - Excel", "foreground": False, "state": "normal",
     "rect": {"left": 0, "top": 0, "right": 800, "bottom": 600}},
    {"hwnd": 20, "title": "无标题 - 记事本", "foreground": False},
    {"hwnd": 30, "title": "笔记.txt - 记事本", "foreground": True},
]


def test_match_windows_title_and_hwnd():
    assert [w["hwnd"] for w in winmgr.match_windows(WINDOWS, "记事本")] == [30, 20]
    assert [w["hwnd"] for w in winmgr.match_windows(WINDOWS, " EXCEL ")] == [10]
    assert [w["hwnd"] for w in winmgr.match_windows(WINDOWS, hwnd="20")] == [20]
    assert winmgr.match_windows(WINDOWS, "nothing") == []
    with pytest.raises(WindowError):
        winmgr.match_windows(WINDOWS, "")


def test_move_args():
    rect = WINDOWS[0]["rect"]
    x, y, w, h, flags = winmgr.move_args(rect, {"x": -1920, "y": 40})
    assert (x, y, w, h) == (-1920, 40, 800, 600)
    assert flags & winmgr._SWP_NOSIZE and not flags & winmgr._SWP_NOMOVE
    x, y, w, h, flags = winmgr.move_args(rect, {"width": 1024, "height": 768})
    assert (x, y, w, h) == (0, 0, 1024, 768) and flags & winmgr._SWP_NOMOVE
    for bad in ({}, {"width": 0}, {"height": -5}):
        with pytest.raises(WindowError):
            winmgr.move_args(rect, bad)


def test_ui_window_validates_action_first():
    with pytest.raises(WindowError, match="action must be"):
        winmgr.ui_window({"action": "explode", "title": "x"})


def test_off_windows_errors_are_clear():
    with pytest.raises(WindowError, match="needs Windows"):
        winmgr.list_windows()


def test_hwnd_anywhere_a_title_goes(monkeypatch):
    assert winmgr.as_hwnd(" 591622 ") == 591622 and winmgr.as_hwnd("记事本") is None
    assert winmgr.as_hwnd(True) is None
    monkeypatch.setattr(winmgr, "list_windows", lambda: WINDOWS)
    assert winmgr.find_window({"window": "20"})["hwnd"] == 20
    with pytest.raises(WindowError, match="no visible window"):
        winmgr.find_window({"title": "Notepad++"})


def test_move_targets_the_visible_frame():
    # outer rect carries 7 px invisible borders left/right/bottom
    outer = {"left": 93, "top": 100, "right": 907, "bottom": 607}
    visible = {"left": 100, "top": 100, "right": 900, "bottom": 600}
    assert winmgr.visible_to_outer(100, 100, 800, 500, outer, visible) == (93, 100, 814, 507)


def test_focus_tries_harder_and_reports_whether_it_worked(monkeypatch):
    front = {"hwnd": 1}

    class User32:
        class SetForegroundWindow:
            argtypes = None

        def IsIconic(self, hwnd):
            return False

        def GetForegroundWindow(self):
            return front["hwnd"]
    from ctypes import wintypes
    monkeypatch.setattr(winmgr, "_user32", lambda: (None, wintypes, User32()))
    monkeypatch.setattr(winmgr, "root_window", lambda hwnd: hwnd)
    monkeypatch.setattr(winmgr, "describe", lambda hwnd: {"hwnd": hwnd, "title": "B站"})
    monkeypatch.setattr(winmgr.time, "sleep", lambda s: None)
    tried = []

    def works_third(ctypes, user32, hwnd):
        tried.append(hwnd)
        if len(tried) == 3:
            front["hwnd"] = hwnd
    monkeypatch.setattr(winmgr, "FOCUS_ATTEMPTS", (works_third,) * 3)
    assert winmgr.focus({"hwnd": 7})["foreground"] is True and len(tried) == 3
    front["hwnd"], tried[:] = 1, []
    monkeypatch.setattr(winmgr, "FOCUS_ATTEMPTS", (lambda c, u, h: None,) * 3)
    out = winmgr.focus({"hwnd": 7})
    assert out["foreground"] is False and "foreground lock" in out["note"]
