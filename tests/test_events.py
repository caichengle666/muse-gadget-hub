"""Event triggers (process, file, clipboard, window) and background input."""

import os
import struct
import sys
import threading
import time

import pytest
from PIL import Image

from musegadget import events, triggers
from musegadget.platforms.windows import background
from musegadget.platforms.windows.background import BackgroundError


# --- background window input ---------------------------------------------------

def test_lparams_pack_signed_coordinates():
    assert background.make_lparam(10, 20) == (20 << 16) | 10
    assert background.make_lparam(-1, 5) == (5 << 16) | 0xFFFF
    up = background.key_lparam(0x1C, extended=True, up=True)
    assert up & 0xFF == 1 and (up >> 16) & 0xFF == 0x1C and up >> 24 & 1 and up >> 30 & 3 == 3


def test_mouse_messages_hover_then_buttons():
    click = background.mouse_messages("click", (5, 6), (105, 206))
    assert [m for m, _w, _l in click] == [background.WM_MOUSEMOVE, background.WM_LBUTTONDOWN,
                                          background.WM_LBUTTONUP]
    double = [m for m, _w, _l in background.mouse_messages("double", (5, 6), (0, 0))]
    assert double[-2:] == [background.WM_LBUTTONDBLCLK, background.WM_LBUTTONUP]
    wheel = background.mouse_messages("scroll", (5, 6), (105, 206), notches=-2)
    assert len(wheel) == 3 and wheel[1][1] >> 16 == (-120 & 0xFFFF)
    assert wheel[1][2] == background.make_lparam(105, 206)     # wheel takes screen coordinates
    with pytest.raises(BackgroundError):
        background.mouse_messages("scroll", (0, 0), (0, 0), notches=0)


def test_text_and_key_messages():
    chars = background.char_messages("a😀\n")
    assert [w for _m, w, _l in chars] == [ord("a"), 0xD83D, 0xDE00, 0x0D]
    keys = background.key_messages("ctrl+s")
    assert [(m, w) for m, w, _l in keys] == [(background.WM_KEYDOWN, 0x11), (background.WM_KEYDOWN, ord("S")),
                                             (background.WM_KEYUP, ord("S")), (background.WM_KEYUP, 0x11)]
    alt = background.key_messages("alt+f4")
    assert alt[0][0] == background.WM_SYSKEYDOWN and alt[1][2] >> 29 & 1
    with pytest.raises(BackgroundError):
        background.key_messages("ctrl+nokey")


def test_mean_change_sees_a_difference():
    a = Image.new("RGB", (20, 20), (0, 0, 0))
    b = a.copy()
    b.paste((255, 255, 255), (0, 0, 10, 20))
    assert background.mean_change(a, a.copy()) == 0
    assert background.mean_change(a, b) > 100
    assert background.mean_change(a, Image.new("RGB", (5, 5))) == 255


# --- event sources ---------------------------------------------------------------

def test_process_diff_and_names():
    started, exited = events.process_diff({1: "a.exe", 2: "b.exe"}, {2: "b.exe", 3: "WeChat.exe", 1: "c.exe"})
    assert {p["pid"] for p in started} == {1, 3} and {p["name"] for p in exited} == {"a.exe"}
    assert events.name_matches("WeChat.exe", "wechat")
    assert events.name_matches("WeChat.exe", "we*.exe") and not events.name_matches("x.exe", "we*")


def notify_record(action, name, last=False):
    data = name.encode("utf-16-le")
    size = 12 + len(data)
    size += (-size) % 4
    body = struct.pack("<III", 0 if last else size, action, len(data)) + data
    return body + b"\0" * (size - len(body))


def test_parse_notify_and_filter_and_merge():
    raw = (notify_record(1, "new.pdf") + notify_record(3, "new.pdf") + notify_record(3, "new.pdf")
           + notify_record(4, "old.txt") + notify_record(5, "sub\\b.txt", last=True))
    parsed = events.parse_notify(raw)
    assert parsed == [("added", "new.pdf"), ("modified", "new.pdf"), ("modified", "new.pdf"),
                      ("renamed_from", "old.txt"), ("renamed_to", "sub\\b.txt")]
    wanted = events.file_filter("C:\\d", "*.PDF", {"added"}, None)
    assert [rel for a, rel in parsed if wanted(a, rel)] == ["new.pdf"]
    renamed = events.file_filter("C:\\d", None, {"renamed"}, None)
    assert sum(renamed(a, rel) for a, rel in parsed) == 2
    merged = events.merge_file_events(parsed[:3], "D")
    assert [m["action"] for m in merged] == ["added", "modified"]


def test_queue_keeps_order_and_counts_drops(monkeypatch):
    monkeypatch.setattr(events, "MAX_QUEUE", 3)
    queue = events.Queue()
    for i in range(5):
        queue.put(i)
    assert queue.drain() == [2, 3, 4] and queue.dropped == 2
    threading.Timer(0.05, queue.put, args=("late",)).start()
    started = time.monotonic()
    assert queue.drain(wait=2) == ["late"] and time.monotonic() - started < 1


# --- event conditions --------------------------------------------------------------

class FakeProcesses:
    def __init__(self):
        self.now = {1: "explorer.exe"}

    def __call__(self):
        return dict(self.now)


def test_process_condition_fires_on_start_and_exit():
    snap = FakeProcesses()
    start = triggers.Process({"exe": "notepad"}, watch=events.ProcessWatch(snap))
    assert start.check()[0] is False
    snap.now[9] = "notepad.exe"
    hit, point, detail = start.check()
    assert hit and point is None and detail["started"] == [{"pid": 9, "name": "notepad.exe"}]
    end = triggers.Process({"exe": "notepad", "gone": True}, watch=events.ProcessWatch(snap))
    del snap.now[9]
    assert end.check()[2]["exited"][0]["pid"] == 9
    with pytest.raises(triggers.TriggerError, match="exe"):
        triggers.Process({}, watch=events.ProcessWatch(snap))


class FakeFileWatch:
    def __init__(self):
        self.queue, self.error, self.closed = events.Queue(), None, False

    def drain(self, wait=0.0):
        return self.queue.drain(wait)

    def close(self):
        self.closed = True


def test_file_condition_reports_matching_changes():
    watch = FakeFileWatch()
    cond = triggers.File({"path": "C:\\inbox", "pattern": "*.pdf", "events": "added,renamed"}, watch=watch)
    for item in [("added", "a.pdf"), ("added", "a.txt"), ("modified", "a.pdf"), ("renamed_to", "b.pdf")]:
        watch.queue.put(item)
    hit, _point, detail = cond.check()
    assert hit and [c["action"] for c in detail["changes"]] == ["added", "renamed_to"]
    assert cond.check()[0] is False
    watch.queue.put(("overflow", ""))
    assert "overflow" in cond.check()[2]
    watch.error = "watching stopped"
    with pytest.raises(triggers.TriggerError, match="stopped"):
        cond.check()
    with pytest.raises(triggers.TriggerError, match="events must be"):
        triggers.File({"path": "C:\\x", "events": "eaten"}, watch=watch)
    with pytest.raises(triggers.TriggerError, match="gone"):
        triggers.File({"path": "C:\\x", "gone": True}, watch=watch)


def test_clipboard_condition_filters_on_text():
    state = {"seq": 1, "content": {"text": "hello"}}
    watch = events.ClipboardWatch(sequence=lambda: state["seq"], read=lambda: dict(state["content"]))
    cond = triggers.Clipboard({"text": "订单"}, watch=watch)
    assert cond.check()[0] is False
    state.update(seq=2, content={"text": "订单号 123"})
    assert cond.check()[2]["clipboard"]["text"] == "订单号 123"
    state.update(seq=3, content={"files": ["C:\\a.txt"]})
    assert cond.check()[0] is False                     # no text: no match


class FakeHub:
    def __init__(self):
        self.queue, self.gone = events.Queue(), False

    def subscribe(self):
        return self.queue

    def unsubscribe(self, queue):
        self.gone = True


def test_window_events_match_title_exe_and_class():
    hub = FakeHub()
    windows = {5: {"hwnd": 5, "title": "保存", "exe": "WINWORD.EXE", "class_name": "#32770",
                   "rect": {"left": 0, "top": 0, "right": 100, "bottom": 50}},
               6: {"hwnd": 6, "title": "Other", "exe": "x.exe", "class_name": "C", "rect": None}}
    cond = triggers.WindowEvent({"exe": "winword", "class_name": "32770"}, "shown", hub=hub,
                                describe=windows.get)
    for item in [("shown", 6, 0), ("foreground", 5, 0), ("shown", 5, 0), ("shown", 5, 0), ("shown", 99, 0)]:
        hub.queue.put(item)
    hit, point, detail = cond.check()
    assert hit and point == (50, 25) and [w["hwnd"] for w in detail["windows"]] == [5]
    cond.close()
    assert hub.gone


def test_event_triggers_fire_on_every_event_and_wait_for_them():
    watch = FakeFileWatch()
    cond = triggers.File({"path": "C:\\d"}, watch=watch)
    trigger = triggers.build({"when": "file", "path": "C:\\d", "interval_ms": 200, "duration_ms": 3000},
                             condition=cond)
    assert cond.wait_s == 0.2
    trigger.start()
    for name in ("1.txt", "2.txt", "3.txt"):
        time.sleep(0.25)
        watch.queue.put(("added", name))
    deadline = time.monotonic() + 2
    while trigger.fires < 3 and time.monotonic() < deadline:
        time.sleep(0.02)
    trigger.stop_event.set()
    trigger.thread.join(2)
    assert trigger.fires == 3 and watch.closed       # edge does not swallow back-to-back events
    assert trigger.last_fires[-1]["changes"][0]["path"].endswith("3.txt")


# --- Linux: /proc and inotify ----------------------------------------------

linux_only = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux only")


def _settle(watch, rounds=5):
    out = []
    for _ in range(rounds):
        out += watch.drain(0.1)
    return out


@linux_only
def test_proc_snapshot_sees_this_process():
    assert os.getpid() in events.proc_snapshot()


@linux_only
def test_inotify_rename_and_new_folders(tmp_path):
    w = events.InotifyWatch(str(tmp_path), True)
    try:
        (tmp_path / "sub").mkdir()
        _settle(w)
        (tmp_path / "sub" / "a.txt").write_text("x")
        os.rename(tmp_path / "sub", tmp_path / "moved")
        (tmp_path / "moved" / "b.txt").write_text("y")
        got = _settle(w)
        assert ("renamed_from", "sub") in got and ("renamed_to", "moved") in got
        assert ("added", os.path.join("moved", "b.txt")) in got
        # a renamed folder does not re-report what was already in it
        assert ("added", os.path.join("moved", "a.txt")) not in got
    finally:
        w.close()


@linux_only
def test_inotify_folder_moved_out_is_forgotten(tmp_path):
    root, outside = tmp_path / "root", tmp_path / "outside"
    root.mkdir(); outside.mkdir()
    w = events.InotifyWatch(str(root), True)
    try:
        (root / "sub").mkdir()
        _settle(w)
        os.rename(root / "sub", outside / "sub")
        assert ("removed", "sub") in _settle(w)
        (outside / "sub" / "c.txt").write_text("z")
        assert _settle(w) == []
    finally:
        w.close()
