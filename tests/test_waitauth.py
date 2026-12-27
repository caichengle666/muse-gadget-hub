"""device.wait_auth (功能四): the wait logic with fake probes and a fake clock."""

import pytest

from musegadget import humaninput, indicator, waitauth


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


@pytest.fixture
def clk(monkeypatch):
    c = Clock()
    monkeypatch.setattr(waitauth, "clock", c)
    monkeypatch.setattr(humaninput, "_last_human", None)
    shown = []

    class Fake:
        supported = True
        def show(self, text, title=None): shown.append((title, text))
        def hide(self): shown.append(("hide", ""))
        def set_enabled(self, on): pass
        def state(self): return "on"
        def details(self): return {}
        def capture_guard(self):
            import contextlib
            return contextlib.nullcontext()
        def close(self): pass
    old = indicator.set_default(indicator.Indicator(backend_factory=Fake, enabled=True))
    c.shown = shown
    yield c
    indicator.set_default(old)


def run(clk, params, secure=lambda t: None, window=lambda t: None, human=()):
    """secure/window: f(elapsed) -> bool|None; human: elapsed seconds of person input."""
    start = clk.t
    pending = sorted(human)

    def tick(s):
        clk.sleep(s)
        while pending and clk.t - start >= pending[0]:
            humaninput._last_human = start + pending.pop(0)
    return waitauth.wait(params, probe_secure=lambda: secure(clk.t - start),
                         probe_window=lambda title: window(clk.t - start), sleep=tick)


def test_uac_prompt_gone(clk):
    r = run(clk, {"reason": "点 UAC 的是"}, secure=lambda t: t < 5)
    assert r["resolved"] == "gone" and r["secure_desktop_seen"] and 5000 <= r["waited_ms"] < 7000
    assert ("Muse 在等你", "点 UAC 的是") in clk.shown


def test_person_types_then_stops(clk):
    r = run(clk, {"reason": "输入密码"}, human=(2, 2.5, 3, 4))
    assert r["resolved"] == "done" and r["human_seen"] and r["waited_ms"] >= 7000


def test_window_until_gone(clk):
    r = run(clk, {"window": "登录", "until": "gone"}, window=lambda t: 1 < t < 8, human=(3,))
    assert r["resolved"] == "gone" and r["window_seen"] is True


def test_never_appeared_and_timeout(clk):
    r = run(clk, {"window": "登录", "until": "gone", "appear_s": 5}, window=lambda t: False)
    assert r["resolved"] == "never_appeared"
    r = run(clk, {"timeout_s": 4})
    assert r["resolved"] == "timeout" and "hint" in r


def test_exempt_while_waiting_and_just_after(clk, monkeypatch):
    seen = []
    r = run(clk, {"timeout_s": 2}, secure=lambda t: seen.append(humaninput.exempt_now(clk.t)) or None)
    assert all(seen) and r["resolved"] == "timeout"


def test_bad_params():
    with pytest.raises(waitauth.WaitAuthError):
        waitauth.wait({"until": "maybe"})
    with pytest.raises(waitauth.WaitAuthError):
        waitauth.wait({"timeout_s": "x"})
    with pytest.raises(waitauth.WaitAuthError):
        waitauth.wait({"until": "gone"}, probe_secure=lambda: None)


def test_registered_on_every_platform():
    from musegadget import executor
    for specs in (executor.WINDOWS_SPECS, executor.LINUX_DESKTOP_SPECS, executor.ANDROID_SPECS):
        assert "device.wait_auth" in specs
    assert "device.wait_auth" in executor.handlers(windows=True)
    assert "device.wait_auth" in executor.handlers(windows=False, android=True)
    assert "device.wait_auth" in executor.handlers(windows=False, desktop=True)
    from musegadget import outcome
    assert not outcome.is_action("device.wait_auth", {})
