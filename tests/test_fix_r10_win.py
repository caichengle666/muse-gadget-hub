"""r10 Windows-side fixes: click release, posted clicks, Invoke apartments, OCR
deadline and memory, sequence limits, PostMessage errors, clipboard, GDI leak,
code.run release, browser, ShellExecute COM, picture sizes, routine names,
system.run process groups. Windows APIs are mocked (the suite runs on Linux)."""

import ctypes
import io
import json
import os
import subprocess
import threading
import time
import uuid

import pytest

from musegadget import (apps, browser, clipboard, coderun, executor, fileops, imagefind, ocr,
                        routines, sequence)
from musegadget.platforms.windows import background, uia, uia_actions
from musegadget.raw_input import InputError
from musegadget.sequence import Runner, parse_steps


# --- 1. paced clicks always let go ---------------------------------------------

def test_paced_click_sends_the_button_up_even_when_interrupted():
    sent = []

    def sleep(seconds):
        if seconds == uia.PRESS_S:
            raise KeyboardInterrupt
    with pytest.raises(KeyboardInterrupt):
        uia.paced_clicks(sent.append, ["DOWN"], ["UP"], 1, sleep=sleep)
    assert sent == [[["DOWN"]], [["UP"]]]


# --- 2. posted click for every Win32 button class --------------------------------

@pytest.mark.parametrize("class_name", ["Button", "WindowsForms10.BUTTON.app.0.141b42a_r9_ad1",
                                        "TButton", "ThunderRT6CommandButton"])
def test_win32_button_classes_get_a_posted_click(class_name):
    posted = []
    out = uia_actions._invoke("el", {"hwnd": 0x42, "class_name": class_name},
                              post=lambda h, m: posted.append((h, m)) or True)
    assert out == "invoke (posted)" and posted == [(0x42, uia_actions.BM_CLICK)]


def test_non_button_class_is_not_posted(monkeypatch):
    monkeypatch.setattr(uia_actions, "_need", lambda *a: type("P", (), {"Invoke": lambda s: None})())
    posted = []
    assert uia_actions._invoke("el", {"hwnd": 0x42, "class_name": "Edit"},
                               post=lambda h, m: posted.append(h) or True) == "invoke"
    assert not posted


# --- 3. Invoke on the helper uses the helper's own COM objects -------------------

def test_invoke_helper_finds_the_element_again_and_never_calls_the_callers_pattern(monkeypatch):
    main = threading.current_thread()
    calls = []

    class Pattern:
        def __init__(self, who):
            self.who = who

        def Invoke(self):
            calls.append((self.who, threading.current_thread() is main))

    def need(element, *a):
        return Pattern(element)
    found = []

    def refind(props, windows, timeout_s=None):
        found.append((threading.current_thread() is main, windows))
        return "fresh"
    monkeypatch.setattr(uia_actions, "_need", need)
    monkeypatch.setattr(uia, "refind", refind)
    monkeypatch.setattr(uia_actions.winmgr, "window_at", lambda x, y: 0x700)
    monkeypatch.setattr(uia, "com_thread_setup", lambda: None)
    props = {"runtime_id": (42, 1, 2), "hwnd": 0, "class_name": "",
             "rect": {"left": 0, "top": 0, "right": 10, "bottom": 10}, "control_type": 50000,
             "name": "OK", "automation_id": "", "enabled": True, "offscreen": False}
    assert uia_actions._invoke("stale-pointer", props, window=0x900) == "invoke"
    assert found == [(False, [0x700, 0x900])]
    assert calls == [("fresh", False)]          # on the helper, on its own element


def test_invoke_falls_back_to_the_callers_pattern_when_not_found(monkeypatch):
    calls = []

    class Pattern:
        def Invoke(self):
            calls.append("old")
    monkeypatch.setattr(uia_actions, "_need", lambda *a: Pattern())
    monkeypatch.setattr(uia, "refind", lambda props, windows, timeout_s=None: None)
    monkeypatch.setattr(uia, "com_thread_setup", lambda: None)
    monkeypatch.setattr(uia_actions.winmgr, "window_at", lambda x, y: 0x700)
    props = {"runtime_id": (1,), "hwnd": 0, "rect": {"left": 0, "top": 0, "right": 4, "bottom": 4},
             "control_type": 50000, "name": "", "automation_id": "", "class_name": "",
             "enabled": True, "offscreen": False}
    assert uia_actions._invoke("el", props) == "invoke" and calls == ["old"]


def test_refind_matches_the_runtime_id_under_each_window(monkeypatch):
    class Automation:
        def ElementFromHandle(self, hwnd):
            if hwnd == 1:
                raise OSError("gone")
            return ("root", hwnd)

    class El:
        def __init__(self, rid):
            self.rid = rid

        def GetCurrentPropertyValue(self, prop):
            return self.rid
    wanted = El((7, 8))
    monkeypatch.setattr(uia, "_load_uia", lambda: (Automation(), None))
    monkeypatch.setattr(uia, "_candidates",
                        lambda root, n, a, ct, e: [(El((1,)), False), (wanted, False)]
                        if root == ("root", 2) else [(El((3,)), False)])
    assert uia.refind({"runtime_id": (7, 8), "control_type": 50000}, [1, 3, 2]) is wanted
    assert uia.refind({"runtime_id": (9,)}, [2]) is None
    assert uia.refind({"runtime_id": ()}, [2]) is None


# --- 4. one OCR read fits in its command's time ----------------------------------

def test_ocr_budget_is_less_than_the_command_timeout():
    assert ocr.READ_BUDGET_S * 1000 < ocr._SPEC["timeout_ms"]


def test_ocr_model_load_waits_for_the_lock_only_within_the_read_budget(monkeypatch):
    monkeypatch.setattr(ocr, "_engine", None)
    monkeypatch.setattr(ocr, "READ_BUDGET_S", 0.2)
    held, done = threading.Event(), threading.Event()

    def hold():
        with ocr._engine_lock:
            held.set()
            done.wait(5)
    threading.Thread(target=hold, daemon=True).start()
    held.wait(2)
    started = time.monotonic()
    try:
        with pytest.raises(ocr.OcrError, match="busy"):
            ocr.engine()
    finally:
        done.set()
    assert time.monotonic() - started < 2


def test_ocr_model_load_that_hangs_ends_the_read(monkeypatch):
    """A load past the read's budget ends that read, but keeps running: it is not
    counted stuck, no second load starts beside it, and a later read uses it."""
    gate = threading.Event()
    built = []
    monkeypatch.setattr(ocr, "_engine", None)
    monkeypatch.setattr(ocr, "_stuck", [])
    monkeypatch.setattr(ocr, "_pending_load", {})
    monkeypatch.setattr(ocr, "_engine_info", {})
    monkeypatch.setattr(ocr, "READ_BUDGET_S", 0.2)
    monkeypatch.setattr(ocr, "missing", lambda: [])
    monkeypatch.setattr(ocr, "engine_order", lambda: ["onnxruntime"])
    monkeypatch.setattr(ocr, "rss_mb", lambda: None)
    engine = object()

    def build(name):
        built.append(name)
        gate.wait(5)
        return engine
    monkeypatch.setattr(ocr, "_build", build)
    try:
        for _ in range(3):          # three reads time out: still one load, none stuck
            with pytest.raises(ocr.OcrError, match="still loading"):
                ocr.engine()
        assert ocr._engine is None and ocr._stuck == [] and built == ["onnxruntime"]
        assert ocr._engine_lock.acquire(timeout=0.5)
        ocr._engine_lock.release()
        assert ocr.status()["loading"]["engine"] == "onnxruntime"
    finally:
        gate.set()
    assert ocr.engine() is engine and built == ["onnxruntime"]
    assert ocr._pending_load == {}


def test_ocr_model_load_failure_in_the_background_falls_back(monkeypatch):
    gate = threading.Event()
    monkeypatch.setattr(ocr, "_engine", None)
    monkeypatch.setattr(ocr, "_pending_load", {})
    monkeypatch.setattr(ocr, "_engine_info", {})
    monkeypatch.setattr(ocr, "READ_BUDGET_S", 0.2)
    monkeypatch.setattr(ocr, "missing", lambda: [])
    monkeypatch.setattr(ocr, "engine_order", lambda: ["openvino", "onnxruntime"])
    monkeypatch.setattr(ocr, "rss_mb", lambda: None)
    engine = object()

    def build(name):
        if name == "openvino":
            gate.wait(5)
            raise RuntimeError("no AVX2")
        return engine
    monkeypatch.setattr(ocr, "_build", build)
    with pytest.raises(ocr.OcrError, match="still loading"):
        ocr.engine()
    gate.set()
    time.sleep(0.05)
    assert ocr.engine() is engine and "AVX2" in ocr._engine_info["fallback"][0]


def test_read_until_caps_each_read(monkeypatch):
    monkeypatch.setattr(ocr, "READ_BUDGET_S", 70)
    with ocr.read_until(time.monotonic() + 5):
        assert 4 < ocr._remaining() <= 5
        with ocr._read_deadline():
            assert ocr._remaining() <= 5
    assert ocr._remaining() == 70


def test_ocr_recognize_shares_one_deadline_with_the_wait(monkeypatch):
    from PIL import Image
    monkeypatch.setattr(ocr, "_stuck", [])
    monkeypatch.setattr(ocr, "_engine_info", {"settings": {}})
    monkeypatch.setattr(ocr, "touch", lambda: None)
    monkeypatch.setattr(ocr, "check_memory", lambda: None)
    monkeypatch.setattr(ocr, "READ_BUDGET_S", 1.0)
    monkeypatch.setattr(ocr, "MIN_RECOGNIZE_S", 0.5)
    slow_engine = object()
    monkeypatch.setattr(ocr, "engine", lambda: time.sleep(0.7) or slow_engine)
    with pytest.raises(ocr.OcrError, match="too little time left"):
        ocr.recognize(Image.new("RGB", (10, 10)), {"left": 0, "top": 0})


# --- 5. sequence limits ----------------------------------------------------------

def test_drag_time_counts_in_the_budget():
    assert 700 < sequence.DRAG_MS < 1000
    drags = {"do": "drag", "x": 1, "y": 1, "end_x": 5, "end_y": 5, "repeat": 100}
    with pytest.raises(InputError, match="waits add up"):
        parse_steps([{"do": "wait", "ms": 599_000}, drags])
    parse_steps([{"do": "wait", "ms": 1000}, drags])


def test_one_wait_step_stops_at_the_run_limit(monkeypatch):
    monkeypatch.setattr(sequence, "RUN_LIMIT_S", 0.3)
    slept = []
    runner = Runner(send=lambda e: None, send_mouse=lambda *a, **k: None,
                    sleep=lambda s: slept.append(s) or time.sleep(s))
    started = time.monotonic()
    with pytest.raises(InputError, match="ran past 0.3 s"):
        runner.run(parse_steps([{"do": "wait", "ms": 1500}]))
    assert time.monotonic() - started < 0.8 and slept and slept[0] <= 0.31


# --- 6. a full message queue says so -----------------------------------------------

def test_post_errors_name_a_full_queue():
    assert "message queue is full" in str(background.post_failed(1816))
    assert "more privileged" in str(background.post_failed(5))
    with pytest.raises(background.BackgroundError, match="after 0 characters.*queue is full"):
        background.post_text(1, [(0x102, 65, 0)], post=lambda m, w, l: False,
                             drain=lambda: True, sleep=lambda s: None, last_error=lambda: 1816)
    with pytest.raises(background.BackgroundError, match="after 3 characters"):
        flaky = iter([True, True, True, False])
        background.post_text(1, [(0x102, 65, 0)] * 4, post=lambda m, w, l: next(flaky),
                             drain=lambda: True, sleep=lambda s: None, last_error=lambda: 5)


# --- 7. OCR memory: only growth across recognitions counts ---------------------------

def test_check_memory_counts_only_growth_during_recognition(monkeypatch):
    rss = {"mb": 1000.0}
    monkeypatch.setattr(ocr, "rss_mb", lambda: rss["mb"])
    monkeypatch.setattr(ocr, "_engine_info", {"engine": "onnxruntime"})
    monkeypatch.setattr(ocr, "_engine", object())
    rebuilt = []
    monkeypatch.setattr(ocr, "engine", lambda: rebuilt.append(True))
    for _ in range(ocr.WARMUP_READS):
        ocr.check_memory()
    # The rest of the daemon grows a lot between reads; each read itself only 10 MB.
    for _ in range(10):
        rss["mb"] += 300
        ocr._engine_info["rss_before_read_mb"] = rss["mb"]
        rss["mb"] += 10
        ocr.check_memory()
    assert not rebuilt and "rebuilds" not in ocr._engine_info
    ocr._engine_info["rss_before_read_mb"] = rss["mb"]
    rss["mb"] += ocr.RSS_GROWTH_MB
    ocr.check_memory()
    assert rebuilt and ocr._engine_info["rebuilds"] == 1


def test_recognize_records_rss_just_before_inference(monkeypatch):
    from PIL import Image

    class Engine:
        def __call__(self, image, return_word_box=True):
            readings.append("run")
    readings = []
    monkeypatch.setattr(ocr, "_stuck", [])
    monkeypatch.setattr(ocr, "_engine_info", {"settings": {}})
    monkeypatch.setattr(ocr, "engine", lambda: Engine())
    monkeypatch.setattr(ocr, "touch", lambda: None)
    monkeypatch.setattr(ocr, "from_output", lambda out: [])
    monkeypatch.setattr(ocr, "rss_mb", lambda: readings.append("rss") or 123.0)
    seen = {}
    monkeypatch.setattr(ocr, "check_memory", lambda: seen.update(ocr._engine_info))
    ocr.recognize(Image.new("RGB", (10, 10)), {"left": 0, "top": 0})
    assert readings == ["rss", "run"] and seen["rss_before_read_mb"] == 123.0


# --- 8. clipboard ----------------------------------------------------------------

def _xclip(monkeypatch, run):
    monkeypatch.setattr(clipboard.shutil, "which", lambda name: "/usr/bin/xclip" if name == "xclip" else None)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.setattr(clipboard.subprocess, "run", run)


def test_linux_clipboard_finds_the_desktop_first(monkeypatch):
    from musegadget.platforms.linux import xsession
    order = []
    monkeypatch.setattr(xsession, "connect", lambda: order.append("connect"))

    class R:
        returncode, stdout, stderr = 0, b"hi", b""
    _xclip(monkeypatch, lambda argv, **k: order.append("xclip") or R())
    assert clipboard.clipboard_get({}) == {"text": "hi"} and order == ["connect", "xclip"]


def test_linux_clipboard_timeout_and_picture_only(monkeypatch):
    from musegadget.platforms.linux import xsession
    monkeypatch.setattr(xsession, "connect", lambda: None)

    def hang(argv, **k):
        raise subprocess.TimeoutExpired(argv, 5)
    _xclip(monkeypatch, hang)
    with pytest.raises(clipboard.ClipboardError, match="did not answer"):
        clipboard.clipboard_get({})

    class Picture:
        returncode, stdout = 1, b""
        stderr = b"Error: target STRING not available\n"
    _xclip(monkeypatch, lambda argv, **k: Picture())
    assert clipboard.clipboard_get({}) == {"text": ""}

    class Other:
        returncode, stdout, stderr = 1, b"", b"Error: Can't open display: (null)\n"
    monkeypatch.setattr(xsession, "connect", lambda: (_ for _ in ()).throw(xsession.XError("no X")))
    _xclip(monkeypatch, lambda argv, **k: Other())
    with pytest.raises(clipboard.ClipboardError, match="open display.*desktop: no X"):
        clipboard.clipboard_get({})


class _Fn:
    def __init__(self, result, log, name):
        self.result, self.log, self.name = result, log, name

    def __call__(self, *args):
        self.log.append((self.name, args))
        return self.result(*args) if callable(self.result) else self.result


class _Dll:
    def __init__(self, log, **results):
        for name, result in results.items():
            setattr(self, name, _Fn(result, log, name))


def _win_clip(log, lock=True, empty=True, set_ok=True):
    from ctypes import wintypes
    buffer = ctypes.create_string_buffer(64)
    user32 = _Dll(log, OpenClipboard=1, EmptyClipboard=int(empty), SetClipboardData=int(set_ok),
                  CloseClipboard=1, CreateWindowExW=0x55, DestroyWindow=1)
    kernel32 = _Dll(log, GlobalAlloc=0x99, GlobalLock=ctypes.addressof(buffer) if lock else 0,
                    GlobalUnlock=1, GlobalFree=0)
    return lambda text: clipboard._set_with(ctypes, wintypes, user32, kernel32, text), buffer


def test_windows_clipboard_set_owns_the_clipboard_and_hands_over_the_memory():
    log = []
    set_text, buffer = _win_clip(log)
    assert set_text("hi") == {"set": 2}
    assert buffer.raw[:6] == "hi".encode("utf-16-le") + b"\0\0"
    names = [n for n, _a in log]
    assert ("OpenClipboard", (0x55,)) in log and "GlobalFree" not in names
    assert names.index("CloseClipboard") < names.index("DestroyWindow")


@pytest.mark.parametrize("failure,match", [({"lock": False}, "lock"), ({"empty": False}, "empty"),
                                           ({"set_ok": False}, "set the clipboard")])
def test_windows_clipboard_set_frees_the_memory_it_kept(failure, match, monkeypatch):
    monkeypatch.setattr(ctypes, "get_last_error", lambda: 5, raising=False)
    log = []
    set_text, _buffer = _win_clip(log, **failure)
    with pytest.raises(clipboard.ClipboardError, match=match):
        set_text("hi")
    names = [n for n, _a in log]
    assert ("GlobalFree", (0x99,)) in log
    assert ("DestroyWindow" in names) == ("CreateWindowExW" in names)


# --- 9. PrintWindow handles are freed once a stuck call returns ------------------

def test_abandoned_call_frees_its_handles_when_it_returns():
    gate, freed = threading.Event(), []
    call = background.Abandonable(lambda: gate.wait(5), lambda: freed.append(True))
    worker = threading.Thread(target=call)
    worker.start()
    call.abandon()
    assert not freed
    gate.set()
    worker.join(2)
    assert freed == [True]
    late = background.Abandonable(lambda: 1, lambda: freed.append("late"))
    assert late() == 1 and freed == [True]       # not abandoned: the caller frees
    late.abandon()
    assert freed == [True, "late"]               # already returned: freed at once


# --- 10. code.run: a stuck worker releases keys itself ----------------------------

def test_stuck_code_run_releases_keys_only_when_its_worker_returns(monkeypatch):
    monkeypatch.setattr(coderun, "JOIN_GRACE_S", 0.05)
    gate, released = threading.Event(), []

    def call(command, params):
        gate.wait(10)
        return {"ok": True, "payload": {}}
    rt = coderun.Runtime(call, lambda: released.append(threading.current_thread().name) or ["ctrl"])
    out = rt.run({"code": "call('input.sequence', steps=[])", "timeout_ms": 100})
    assert not out["completed"] and "released" not in out and not released
    gate.set()
    for _ in range(100):
        if released:
            break
        time.sleep(0.02)
    assert released == ["code.run"]


# --- 11. browser -------------------------------------------------------------------

class _Page:
    def __init__(self, fail_on=None):
        self.sent, self.fail_on = [], fail_on

    def call(self, method, params=None, timeout=1, dialog_ok=False):
        self.sent.append((params.get("type"), dialog_ok))
        if params.get("type") == self.fail_on:
            raise browser.DialogOpen({"type": "alert", "message": "hi"})
        return {}


def test_browser_click_releases_when_the_press_opens_a_dialog():
    page = _Page(fail_on="mousePressed")
    with pytest.raises(browser.DialogOpen):
        browser._press(page, 1, 2, 1, "left", 1)
    assert page.sent == [("mousePressed", False), ("mouseReleased", True)]


def test_browser_keys_send_the_owed_key_ups():
    events = browser.key_events("ctrl+a")
    page = _Page(fail_on="rawKeyDown")
    with pytest.raises(browser.DialogOpen):
        browser._keys(page, events, 1)
    ups = [e for e in events if e["type"] == "keyUp"]
    assert page.sent[1:] == [("keyUp", True)] * len(ups)


def test_cdp_reader_survives_a_bad_message_and_closes_the_socket():
    answered = json.dumps({"id": 1, "result": {"ok": 1}})

    class Ws:
        closed = False

        def __iter__(self):
            yield "not json"
            yield answered

        def close(self):
            Ws.closed = True
    conn = browser.Connection.__new__(browser.Connection)
    conn.ws, conn.label, conn.alive = Ws(), "test", True
    conn.cond, conn.answers, conn.waiting = threading.Condition(), {}, {1}
    conn.sessions = {}
    conn._read()
    assert conn.answers[1]["result"] == {"ok": 1} and not conn.alive and Ws.closed


def test_full_page_screenshot_scale_caps_width_and_pixels():
    assert browser.shot_scale({"width": 1280, "height": 900}, 1280) == 1.0
    assert browser.shot_scale({"width": 2560, "height": 900}, 1280, 1.0) == 0.5
    scale = browser.shot_scale({"width": 1280, "height": 16384}, 3840, 2.0)
    assert (1280 * scale * 2) * (16384 * scale * 2) <= browser.SHOT_MAX_PIXELS


def test_screenshot_too_big_to_decode_is_a_browser_error(monkeypatch):
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (100, 100)).save(buf, "PNG")
    data = __import__("base64").b64encode(buf.getvalue()).decode()

    class Page:
        def call(self, method, params=None, timeout=1, dialog_ok=False):
            if method == "Page.getLayoutMetrics":
                return {"cssContentSize": {"width": 100, "height": 100}}
            return {"data": data}

        def evaluate(self, expression, timeout):
            return 1
    monkeypatch.setattr(browser, "open_page", lambda params: (Page(), {"id": "t"}))
    monkeypatch.setattr(browser, "SHOT_MAX_PIXELS", 5000)
    with pytest.raises(browser.BrowserError, match="too large to decode"):
        browser.screenshot({"full_page": True})


# --- 12. ShellExecuteEx gets an STA with OLE1 DDE off, undone after -----------------

@pytest.mark.parametrize("result,undone", [(0, True), (1, True), (-2147417850, False)])
def test_shell_execute_com_apartment_is_balanced(result, undone):
    calls = []

    class Ole:
        def CoInitializeEx(self, reserved, flags):
            calls.append(("init", flags))
            return result

        def CoUninitialize(self):
            calls.append("uninit")
    with apps.com_apartment(Ole()):
        pass
    assert calls[0] == ("init", apps.COINIT_APARTMENTTHREADED | apps.COINIT_DISABLE_OLE1DDE)
    assert ("uninit" in calls) is undone


def test_shell_execute_reads_the_error_through_use_last_error():
    import inspect
    src = inspect.getsource(apps.shell_execute)
    assert 'WinDLL("shell32", use_last_error=True)' in src and "ctypes.get_last_error()" in src
    assert "GetLastError()" not in src.replace("get_last_error()", "")


# --- 13. picture sizes checked before decoding ---------------------------------------

def test_template_size_is_checked_before_decoding(tmp_path, monkeypatch):
    from PIL import Image
    path = tmp_path / "big.png"
    Image.new("RGB", (600, 600)).save(path)
    converted = []
    real = Image.Image.convert
    monkeypatch.setattr(Image.Image, "convert", lambda self, *a, **k: converted.append(1) or real(self, *a, **k))
    with pytest.raises(imagefind.ImageError, match="too large"):
        imagefind.load_template(str(path), tmp_path)
    assert not converted
    small = tmp_path / "small.png"
    Image.new("RGB", (40, 30)).save(small)
    assert imagefind.load_template(str(small), tmp_path)[0].size == (40, 30)


def test_read_image_maps_a_decompression_bomb(tmp_path, monkeypatch):
    from PIL import Image
    path = tmp_path / "bomb.png"
    Image.new("RGB", (300, 300)).save(path)
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 1000)
    with pytest.raises(fileops.FileOpError, match="too large"):
        fileops.read_image(str(path))


# --- 14. routine names and writes -----------------------------------------------------

@pytest.mark.parametrize("name", ["CON", "nul", "Com1", "lpt9", "aux.backup", "PRN "])
def test_windows_device_names_are_refused(name):
    with pytest.raises(InputError, match="reserved"):
        routines._name(name)


def test_ordinary_names_still_work():
    assert routines._name("console") == "console" and routines._name("com10") == "com10"


def test_concurrent_writes_use_their_own_temp_files(tmp_path):
    errors = []

    def write(i):
        try:
            for _ in range(20):
                routines._write("same", {"i": i}, tmp_path)
        except Exception as exc:
            errors.append(exc)
    threads = [threading.Thread(target=write, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors and [p.name for p in tmp_path.iterdir()] == ["same.json"]
    assert json.loads((tmp_path / "same.json").read_text())["i"] in range(4)


# --- 15. system.run timeout on Linux kills the whole group ----------------------------

@pytest.mark.skipif(os.name == "nt", reason="process groups: Linux")
def test_run_child_timeout_kills_background_children():
    mark = f"{uuid.uuid4().int % 1000}.{uuid.uuid4().int % 1000}"
    started = time.monotonic()
    _out, _err, _code, timed_out = executor.run_child(
        ["bash", "-c", f"sleep 3{mark} & sleep 3{mark}; echo done"], "/tmp", 1)
    assert timed_out and time.monotonic() - started < 6
    time.sleep(0.2)
    left = subprocess.run(["pgrep", "-f", f"sleep 3{mark}"], capture_output=True, text=True).stdout
    assert not left.strip()
