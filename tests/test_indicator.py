"""The on-screen indicator: when it shows and hides, what it says, and the Windows backend's
pipe protocol. Win32 itself cannot run here; the child's window code is only checked to import,
its picture (compose/layout/place) is checked pixel by pixel."""

import io
import json

import pytest

from musegadget import device_guide, executor, indicator, options, outcome


class FakeTimer:
    made: list = []

    def __init__(self, delay, fn):
        self.delay, self.fn, self.cancelled, self.started = delay, fn, False, False
        FakeTimer.made.append(self)

    def start(self):
        self.started = True

    def cancel(self):
        self.cancelled = True

    def fire(self):
        if not self.cancelled:
            self.fn()


class FakeBackend:
    def __init__(self):
        self.calls = []

    def show(self, text):
        self.calls.append(("show", text))

    def hide(self):
        self.calls.append(("hide",))

    def set_enabled(self, on):
        self.calls.append(("set_enabled", on))

    def state(self):
        return indicator.ON

    def details(self):
        return {}

    def capture_guard(self):
        import contextlib
        self.calls.append(("capture_guard",))
        return contextlib.nullcontext()

    def close(self):
        self.calls.append(("close",))


@pytest.fixture
def ind(tmp_path, monkeypatch):
    monkeypatch.setenv("MUSEGADGET_STATE_DIR", str(tmp_path))
    options.reset_for_tests()
    FakeTimer.made = []
    backends = []

    def factory():
        backends.append(FakeBackend())
        return backends[-1]

    made = indicator.Indicator(backend_factory=factory, timer_factory=FakeTimer)
    made.backends = backends
    old = indicator.set_default(made)
    yield made
    indicator.set_default(old)
    options.reset_for_tests()


def act(ind, command="ui.act", params=None, send=True):
    token = ind.begin(command, params if params is not None else {"action": "click", "name": "确定"})
    with outcome.tracking():
        if send:
            outcome.sending()       # the action really sends input
    ind.end(token)
    return token


def shows(ind):
    return [c for b in ind.backends for c in b.calls if c[0] == "show"]


def hides(ind):
    return [c for b in ind.backends for c in b.calls if c[0] == "hide"]


def test_action_shows_its_text_on_first_send(ind):
    act(ind)
    assert shows(ind) == [("show", "点击「确定」")]
    assert ind.status()["visible"] is True


def test_hides_two_seconds_after_the_last_action(ind):
    act(ind)
    assert not hides(ind)
    timer = FakeTimer.made[-1]
    assert timer.delay == indicator.HIDE_DELAY_S == 15.0 and timer.started
    timer.fire()
    assert hides(ind) == [("hide",)]
    assert ind.status()["visible"] is False


def test_back_to_back_actions_do_not_flicker(ind):
    act(ind, params={"action": "click", "name": "A"})
    first_timer = FakeTimer.made[-1]
    act(ind, params={"action": "click", "name": "B"})     # within 2 s
    assert first_timer.cancelled
    first_timer.fire()                                      # a late fire does nothing
    assert not hides(ind)
    assert shows(ind) == [("show", "点击「A」"), ("show", "点击「B」")]
    FakeTimer.made[-1].fire()
    assert hides(ind) == [("hide",)]


def test_same_text_is_not_sent_again(ind):
    act(ind)
    act(ind)
    assert len(shows(ind)) == 1


def test_overlapping_actions_hide_only_after_the_last(ind):
    a = ind.begin("input.mouse", {"action": "click"})
    outcome.sending()
    b = ind.begin("input.keyboard", {"keys": "ctrl+s"})
    outcome.sending()
    ind.end(a)
    assert not FakeTimer.made                     # one still running
    ind.end(b)
    assert len(FakeTimer.made) == 1


def test_read_only_commands_never_show(ind):
    for command, params in [("screen.capture", {}), ("ui.tree", {}), ("ui.find", {"name": "x"}),
                            ("ui.act", {"action": "get_text", "ref": 3}),
                            ("browser.tabs", {"action": "list"}), ("device.health", {})]:
        assert act(ind, command, params) is False
    assert ind.backends == [] and not shows(ind)


def test_refused_action_shows_nothing(ind):
    act(ind, send=False)          # guard / a person at the PC: nothing was sent
    assert not shows(ind) and not FakeTimer.made


def test_sending_outside_an_action_shows_nothing(ind):
    outcome.sending()
    assert ind.backends == []


@pytest.mark.parametrize("command,params", [
    ("ui.act", {"action": "type", "text": "秘密密码hunter2"}),
    ("ui.act", {"action": "set_value", "value": "秘密密码hunter2"}),
    ("input.keyboard", {"text": "秘密密码hunter2"}),
    ("input.post", {"action": "type", "window": "Notepad", "text": "秘密密码hunter2"}),
    ("browser.input", {"action": "type", "selector": "#pw", "text": "秘密密码hunter2"}),
])
def test_typed_text_never_reaches_the_overlay(ind, command, params):
    act(ind, command, params)
    (_, text), = shows(ind)
    assert "hunter2" not in text and "秘密" not in text
    assert text == "输入文本（11 字）"


def test_letter_keys_are_counted_not_named():
    assert indicator.describe("input.keyboard", {"keys": "p, a, s, s"}) == "按键（4 次）"
    assert indicator.describe("input.keyboard", {"keys": ["shift+a", "b"]}) == "按键（2 次）"
    assert indicator.describe("input.keyboard", {"keys": "ctrl+s"}) == "按键 ctrl+s"
    assert indicator.describe("input.keyboard", {"keys": "ctrl+a, delete"}) == "按键 ctrl+a, delete"


def test_descriptions_name_command_and_target():
    d = indicator.describe
    assert d("ui.act", {"find_text": "保存"}) == "点击「保存」"
    assert d("ui.act", {"action": "click", "ref": 7, "double": True}) == "双击「#7」"
    assert d("input.mouse", {"action": "right", "window": "记事本"}) == "右键点击「记事本」"
    assert d("app.start", {"name": "C:\\Program Files\\Foo\\foo.exe"}) == "打开应用「foo.exe」"
    assert d("app.start", {"name": "https://example.com/a?token=s3cret"}) == "打开应用「example.com」"
    assert d("browser.navigate", {"url": "https://mail.example.com/inbox?q=x"}) == "打开网页「mail.example.com」"
    assert d("ui.window", {"action": "focus", "title": "Untitled - Notepad"}) == "切换到窗口「Untitled - Notepad」"
    assert d("input.sequence", {"steps": [{}, {}, {}]}) == "执行操作序列（3 步）"
    assert d("clipboard.set", {"text": "secret"}) == "设置剪贴板"
    long = d("ui.act", {"action": "click", "name": "x" * 100})
    assert len(long) < 45 and long.endswith("…」")


def test_disabled_never_creates_a_window(ind, tmp_path):
    options.set("indicator.enabled", False)
    act(ind)
    act(ind, "input.keyboard", {"keys": "enter"})
    assert ind.backends == []                 # factory never called: no process, no window
    assert ind.status() == {"enabled": False, "state": "off"}


def test_device_indicator_switches_at_run_time(ind, tmp_path):
    act(ind)
    assert len(ind.backends) == 1
    off = indicator.command({"enabled": False})
    assert off == {"enabled": False, "state": "off"}
    assert ("close",) in ind.backends[0].calls
    assert json.loads((tmp_path / options.FILE).read_text())["indicator.enabled"] is False
    act(ind)
    assert len(ind.backends) == 1             # still off: nothing new created
    on = indicator.command({"enabled": True})
    assert on["enabled"] is True and on["state"] in ("on", "off")
    act(ind)
    assert len(ind.backends) == 2
    assert indicator.command({})["enabled"] is True
    with pytest.raises(indicator.IndicatorError):
        indicator.command({"enabled": "yes"})


def test_turned_off_in_the_gui_closes_the_window(ind):
    act(ind)
    options.set("indicator.enabled", False)     # what the GUI's switch writes
    act(ind, params={"action": "click", "name": "other"})
    assert ("close",) in ind.backends[0].calls and len(ind.backends) == 1


def test_backend_failure_degrades_never_raises(ind):
    class Broken(FakeBackend):
        def show(self, text):
            raise OSError("pipe gone")

    ind._factory = Broken
    act(ind)                                  # the command is unaffected
    status = ind.status()
    assert status["state"] == "degraded" and "show" in status["note"]

    def no_start():
        raise OSError("cannot spawn")

    other = indicator.Indicator(backend_factory=no_start, timer_factory=FakeTimer, enabled=True)
    token = other.begin("ui.act", {"action": "click"})
    other.on_sending()
    other.end(token)
    assert other.status()["state"] == "degraded"


def test_capture_guard_only_while_shown(ind):
    with ind.capture_guard():
        pass
    assert ind.backends == []
    act(ind)
    with ind.capture_guard():
        pass
    assert ("capture_guard",) in ind.backends[0].calls


def test_executor_wraps_actions_and_reports_health(ind, monkeypatch):
    ex = executor.Executor(windows=True)
    monkeypatch.setitem(ex._handlers, "clipboard.set", lambda p: (outcome.sending(), {"ok": 1})[1])
    monkeypatch.setitem(ex._handlers, "screen.capture", lambda p: {"image": "x"})
    ex.run("screen.capture", {})
    assert ind.backends == []
    result = ex.run("clipboard.set", {"text": "do-not-show"})
    assert result["ok"], result
    assert shows(ind) == [("show", "设置剪贴板")]
    assert ind._active == 0 and FakeTimer.made     # hide scheduled
    assert "device.indicator" in executor.WINDOWS_SPECS
    assert "device.indicator" not in executor.LINUX_SPECS


def test_executor_end_runs_even_when_the_handler_raises(ind, monkeypatch):
    ex = executor.Executor(windows=True)

    def boom(_p):
        outcome.sending()
        raise RuntimeError("x")

    monkeypatch.setitem(ex._handlers, "clipboard.set", boom)
    ex.run("clipboard.set", {"text": "a"})
    assert ind._active == 0


def test_windows_guide_names_the_command_and_fits():
    assert "`device.indicator`" in device_guide.WINDOWS_GUIDE
    assert len(device_guide.WINDOWS_GUIDE.encode("utf-8")) <= device_guide.MAX_BYTES - 512


# --- the Windows backend (pipe protocol, restarts, capture fallback) ------------------

class FakeProc:
    def __init__(self, lines=(), alive=True):
        self.stdin = io.BytesIO()
        self._lines = [json.dumps(x).encode() + b"\n" for x in lines]
        self.stdout = iter(self._lines)
        self.alive = alive
        self.killed = False

    def poll(self):
        return None if self.alive else 1

    def kill(self):
        self.killed = True
        self.alive = False

    def wait(self, timeout=None):
        return 0

    def sent(self):
        return [json.loads(x) for x in self.stdin.getvalue().decode().splitlines()]


def _backend(procs):
    from musegadget.platforms.windows import indicator_win
    queue = list(procs)
    spawned = []

    def spawn():
        spawned.append(queue.pop(0))
        return spawned[-1]

    backend = indicator_win.WindowsIndicator(spawn=spawn)
    backend.spawned = spawned
    return backend


def _wait_ready(backend):
    assert backend._ready.wait(2)


def test_win_backend_protocol_and_capture_excluded():
    proc = FakeProc([{"event": "ready", "capture_excluded": True, "build": 22631}])
    backend = _backend([proc])
    _wait_ready(backend)
    backend.show("点击「确定」")
    backend.hide()
    assert proc.sent() == [{"cmd": "show", "title": indicator.TITLE, "text": "点击「确定」"},
                           {"cmd": "hide"}]
    assert backend.state() == "on" and backend.details()["capture"] == "excluded"
    backend.show("x")
    with backend.capture_guard():          # excluded: nothing to do around a shot
        pass
    assert [m["cmd"] for m in proc.sent()] == ["show", "hide", "show"]


def test_win_backend_old_windows_hides_around_capture(monkeypatch):
    from musegadget.platforms.windows import indicator_win
    monkeypatch.setattr(indicator_win, "ACK_TIMEOUT_S", 0.01)
    monkeypatch.setattr(indicator_win, "CAPTURE_SETTLE_S", 0)
    proc = FakeProc([{"event": "ready", "capture_excluded": False, "build": 18363}])
    backend = _backend([proc])
    _wait_ready(backend)
    assert backend.state() == "degraded"
    assert "hidden" in backend.details()["capture"]
    backend.show("a")
    with backend.capture_guard():
        assert proc.sent()[-1]["cmd"] == "hide_now"
    assert proc.sent()[-1] == {"cmd": "restore"}


def test_win_backend_restarts_a_dead_child_then_gives_up():
    from musegadget.platforms.windows import indicator_win
    procs = [FakeProc(alive=False) for _ in range(indicator_win.MAX_RESTARTS + 1)]
    backend = _backend(procs)
    backend.show("a")
    backend.show("b")
    backend.show("c")
    assert len(backend.spawned) == indicator_win.MAX_RESTARTS + 1
    backend.show("d")                       # gave up: no more processes
    assert len(backend.spawned) == indicator_win.MAX_RESTARTS + 1
    assert backend.state() == "degraded" and "left off" in backend.details()["note"]


def test_win_backend_resends_the_text_after_a_restart():
    first = FakeProc()
    second = FakeProc()
    backend = _backend([first, second])
    backend.show("a")
    first.alive = False
    backend.hide()                          # child died meanwhile
    backend.show("b")
    assert [m.get("text") for m in second.sent() if m["cmd"] == "show"] == ["b"]


def test_win_backend_close_quits_the_child():
    proc = FakeProc()
    backend = _backend([proc])
    backend.close()
    assert proc.sent() == [{"cmd": "quit"}] and proc.killed
    backend.show("x")                       # closed: never respawned
    assert len(backend.spawned) == 1


def test_child_argv_has_parent_pid():
    from musegadget.platforms.windows import indicator_win
    argv = indicator_win.child_argv(4242)
    assert argv[1:] == ["-m", "musegadget.platforms.windows.indicator_win", "--parent", "4242"]


def test_window_marks_match_the_exclusions():
    from musegadget.platforms.windows import indicator_win, winmgr
    assert winmgr.INDICATOR_CLASS == indicator_win.CLASS_NAME
    flags = indicator_win.EX_STYLE
    for bit in (0x8, 0x20, 0x80, 0x80000, 0x08000000):   # TOPMOST TRANSPARENT TOOLWINDOW LAYERED NOACTIVATE
        assert flags & bit
    assert indicator_win.WDA_EXCLUDEFROMCAPTURE == 0x11
    assert indicator_win.MIN_CAPTURE_EXCLUDE_BUILD == 19041


# --- the picture -------------------------------------------------------------------------

def test_compose_premultiplied_rounded_plate():
    import numpy as np
    from musegadget.platforms.windows import indicator_win
    h, w = 40, 120
    cov = np.zeros((h, w), dtype=np.float32)
    cov[18:22, 60:70] = 1.0                 # a bit of text
    out = indicator_win.compose(cov, radius=10, dot=(14, 14, 4))
    assert out.shape == (h, w, 4) and out.dtype == np.uint8
    assert tuple(out[0, 0]) == (0, 0, 0, 0)            # rounded corner: transparent
    plate = out[20, 40]
    assert plate[3] == round(255 * indicator_win.BG_ALPHA)   # translucent dark
    assert tuple(plate[:3]) == tuple(round(c * indicator_win.BG_ALPHA) for c in (28, 24, 24))
    assert tuple(out[20, 65]) == (255, 255, 255, 255)  # text: opaque white
    dot = out[14, 14]
    assert dot[3] == 255 and dot[2] > dot[0]           # orange-red dot (R > B), as on Android
    assert (out[..., :3] <= out[..., 3:4]).all()       # premultiplied everywhere
    edge = out[0, 60]                                   # top edge: partly covered
    assert 0 < edge[3] < 255 or edge[3] == round(255 * indicator_win.BG_ALPHA * 0.5)


def test_layout_and_place_scale_with_dpi():
    from musegadget.platforms.windows import indicator_win
    small = indicator_win.layout((200, 20), 1.0)
    big = indicator_win.layout((400, 40), 2.0)
    assert big["width"] == 2 * small["width"] and big["pad"] == 2 * small["pad"]
    assert small["width"] >= indicator_win.MIN_W
    assert small["radius"] == small["height"] / 2              # a pill
    huge = indicator_win.layout((5000, 20), 1.0)
    assert huge["width"] == indicator_win.MAX_W
    assert indicator_win.label("Muse 正在操作", "点击") == "Muse 正在操作 · 点击"
    assert indicator_win.label("Muse 正在操作", "") == "Muse 正在操作"
    # bottom centre of the work area (taskbar excluded), margin up
    x, y = indicator_win.place((200, 40), (0, 0, 1920, 1040), 1.0)
    assert (x, y) == ((1920 - 200) // 2, 1040 - 40 - 64)
    x, y = indicator_win.place((400, 80), (-2560, 0, 0, 1400), 2.0)   # a monitor left of primary
    assert (x, y) == (-2560 + (2560 - 400) // 2, 1400 - 80 - 128)


def test_child_refuses_off_windows():
    from musegadget.platforms.windows import indicator_win
    if indicator_win.os.name == "nt":
        pytest.skip("Windows")
    assert indicator_win.main(["--parent", "1"]) == 2


def test_gui_has_the_indicator_switch():
    from pathlib import Path
    gui = (Path(__file__).resolve().parents[1] / "windows" / "Muse-Gadget-Gui.cpp").read_text(encoding="utf-8")
    assert 'ReadOption(L"indicator.enabled", true)' in gui and "ACT_OPT_INDICATOR" in gui
    assert 'L"\\\\options.json"' in gui and options.FILE == "options.json"
    assert options.DEFAULTS["indicator.enabled"] is True


def test_edge_strips_cover_the_border_once_and_flow_as_a_rainbow():
    import numpy as np
    from musegadget.platforms.windows import indicator_win
    strips = indicator_win.edge_strips(200, 120, 1.0)
    assert len(strips) == 4
    cover = np.zeros((120, 200), dtype=int)
    for st in strips:
        assert st["alpha"].shape == st["u"].shape == (st["h"], st["w"])
        cover[st["y"]:st["y"] + st["h"], st["x"]:st["x"] + st["w"]] += 1
    assert cover.max() == 1 and cover[60, 100] == 0           # no overlap, middle untouched
    top = strips[0]
    peak = round(255 * indicator_win.FRAME_ALPHA)
    assert indicator_win.rainbow_pixels(top["alpha"], top["u"], 0)[0, 100, 3] == peak
    assert top["alpha"][-1, 100] < top["alpha"][0, 100]         # fades inwards
    for st in strips:                                           # u runs 0..1 around the screen
        assert 0 <= st["u"].min() and st["u"].max() < 1
    red = indicator_win.rainbow_pixels(np.ones((1, 1)), np.zeros((1, 1)), 0)[0, 0]
    assert tuple(red) == (0, 0, 255, 255)                       # BGRA
    green = indicator_win.rainbow_pixels(np.ones((1, 1)), np.full((1, 1), 1 / 3), 0)[0, 0]
    assert tuple(green) == (0, 255, 0, 255)
    moved = indicator_win.rainbow_pixels(np.ones((1, 1)), np.zeros((1, 1)), 1 / 3)[0, 0]
    assert tuple(moved) == tuple(green)                         # the phase moves the colours
    half = indicator_win.rainbow_pixels(np.full((1, 1), 0.5), np.zeros((1, 1)), 0)[0, 0]
    assert half[2] <= half[3]                                   # premultiplied
    for st in strips:
        fast = indicator_win.rainbow_strip(st, 0.25)
        slow = indicator_win.rainbow_pixels(st["alpha"], st["u"], 0.25)
        assert np.abs(fast.astype(int) - slow).max() <= 1
    big = indicator_win.edge_strips(400, 240, 2.0)
    assert big[0]["h"] > top["h"]                               # scales with DPI


def test_a_screenshot_between_steps_restarts_the_hide_wait(ind):
    act(ind)
    first = FakeTimer.made[-1]
    ind.touch("screen.capture")         # the AI looks between steps
    assert first.cancelled
    second = FakeTimer.made[-1]
    assert second is not first and second.started and not hides(ind)
    second.fire()
    assert hides(ind) == [("hide",)]


def test_touch_does_nothing_when_nothing_is_shown(ind):
    made = len(FakeTimer.made)
    ind.touch("screen.capture")
    assert len(FakeTimer.made) == made
