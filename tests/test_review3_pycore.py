"""Review round 3 (Python core): X11 capture guard, download jobs, protected paths on
macOS, the wait indicator, wait_auth without an input watcher, daemon shutdown and
device.feedback."""

import contextlib
import os
import queue
import threading
import time

import pytest

from musegadget import control, download, fileops, humaninput, indicator, notices, waitauth


# --- 1. X11 screenshots hide the overlay -------------------------------------------------

class _Stop(Exception):
    pass


@pytest.fixture
def guard_log(monkeypatch):
    log = []

    @contextlib.contextmanager
    def guard():
        log.append("enter")
        try:
            yield
        finally:
            log.append("exit")
    monkeypatch.setattr(indicator, "capture_guard", guard)
    return log


def _run_inside(log):
    def run(_fn):
        log.append("grab")
        raise _Stop
    return run


def test_x11_grab_image_and_capture_take_the_capture_guard(monkeypatch, guard_log):
    from musegadget.platforms.linux import xscreen, xsession
    monkeypatch.setattr(xscreen, "_wayland", lambda: None)
    monkeypatch.setattr(xsession, "run", _run_inside(guard_log))
    with pytest.raises(_Stop):
        xscreen.grab_image({})
    assert guard_log == ["enter", "grab", "exit"]
    guard_log.clear()
    with pytest.raises(_Stop):
        xscreen.capture({"grid": "off"})
    assert guard_log == ["enter", "grab", "exit"]


def test_x11_template_cut_takes_the_guard_but_polls_do_not(monkeypatch, guard_log):
    from musegadget.platforms.linux import xsession, xwatch
    monkeypatch.setattr(xwatch, "_wayland", lambda: None)
    monkeypatch.setattr(xsession, "run", _run_inside(guard_log))
    with pytest.raises(_Stop):
        xwatch.grab_picture({"x": 0, "y": 0, "width": 4, "height": 4})
    assert guard_log == ["enter", "grab", "exit"]
    assert "capture_guard" not in xwatch.AreaReader.read.__code__.co_names


# --- 2. overlapping guards on X11 --------------------------------------------------------

class _Alive:
    def is_alive(self):
        return True


def test_x11_guards_nest_one_unmap_one_restore(monkeypatch):
    from musegadget.platforms.linux import xindicator
    monkeypatch.setattr(xindicator, "ACK_TIMEOUT_S", 0.01)
    monkeypatch.setattr(xindicator, "CAPTURE_SETTLE_S", 0)
    ind = xindicator.X11Indicator()
    ind._visible, ind._thread = True, _Alive()
    with ind.capture_guard():
        with ind.capture_guard():
            pass
        assert [m[0] for m in list(ind._q.queue)] == ["unmap"]      # still hidden
        ind._visible = False            # hidden meanwhile: the open guard still closes
        with ind.capture_guard():
            pass
    assert [m[0] for m in list(ind._q.queue)] == ["unmap", "restore"]
    assert ind._guards == 0


def _overlay(owner):
    from musegadget.platforms.linux import xindicator
    ov = object.__new__(xindicator._Overlay)
    ov.owner, ov.shown, ov.title, ov.text = owner, False, "", ""
    ov.last_raise = 0.0
    calls = []
    ov._build = lambda: calls.append(("build", ov.text))
    ov._map = lambda: calls.append(("map", ov.text))
    ov._unmap = lambda: calls.append(("unmap",))
    ov._raise = lambda: None
    ov._paint = lambda pill: None
    ov._destroy = lambda: None

    class D:
        def pending_events(self):
            return 0

        def close(self):
            pass
    ov.d = D()
    return ov, calls


def test_x11_show_during_a_shot_keeps_new_text_but_stays_hidden():
    owner = type("Owner", (), {})()
    owner._q = queue.Queue()
    ov, calls = _overlay(owner)
    hidden = threading.Event()
    for msg in [("show", "T", "a"), ("unmap", hidden), ("show", "T", "b"),
                ("restore",), ("quit",)]:
        owner._q.put(msg)
    ov.loop()
    assert hidden.is_set()
    assert calls == [("build", "a"), ("map", "a"), ("unmap",), ("build", "b"), ("map", "b")]


# --- 3-7. file.download jobs ------------------------------------------------------------

@pytest.fixture
def jobs(state, monkeypatch, tmp_path):
    download._jobs.clear()
    monkeypatch.setattr(control, "current", lambda: None)
    yield tmp_path
    download._jobs.clear()


def _spec(dest, **kw):
    return download.parse_params({"url": "https://example.org/f", "dest": str(dest), **kw})


def test_cancel_of_an_old_failed_job_keeps_a_running_jobs_part(jobs):
    dest = jobs / "big.bin"
    old, new = download.Job(_spec(dest)), download.Job(_spec(dest))
    old.state = download.FAILED
    download._jobs.update({old.id: old, new.id: new})
    part = download.part_path(str(dest))
    with open(part, "wb") as f:
        f.write(b"half")
    assert download.cancel({"job_id": old.id})["state"] == download.CANCELLED
    assert os.path.exists(part)
    new.state = download.DONE           # nothing running now: the kept part goes
    other = download.Job(_spec(dest))
    other.state = download.FAILED
    download._jobs[other.id] = other
    download.cancel({"job_id": other.id})
    assert not os.path.exists(part)


def test_concurrent_same_calls_make_one_job_and_say_existing(jobs, monkeypatch):
    release = threading.Event()
    monkeypatch.setattr(download, "_run_job", lambda job: release.wait(5))
    real = os.path.lexists

    def slow(path):
        time.sleep(0.05)            # widen the old gap between lookup and register
        return real(path)
    monkeypatch.setattr(download.os.path, "lexists", slow)
    dest = str(jobs / "same.bin")
    results = []
    calls = [threading.Thread(target=lambda: results.append(
        download.download({"url": "https://example.org/f", "dest": dest}))) for _ in range(2)]
    for t in calls:
        t.start()
    for t in calls:
        t.join(5)
    release.set()
    assert len(download._jobs) == 1 and len(results) == 2
    assert sorted(bool(r.get("existing")) for r in results) == [False, True]
    assert results[0]["job_id"] == results[1]["job_id"]


def test_jobs_belong_to_their_account(jobs, monkeypatch):
    who = {"a": "alice"}
    monkeypatch.setattr(control, "current", lambda: who["a"])
    release = threading.Event()
    monkeypatch.setattr(download, "_run_job", lambda job: release.wait(5))
    dest = str(jobs / "mine.bin")
    started = download.download({"url": "https://example.org/f", "dest": dest})
    try:
        assert download._jobs[started["job_id"]].account == "alice"
        who["a"] = "bob"
        assert download.status({}) == {"jobs": []}
        with pytest.raises(download.DownloadError, match="no download job"):
            download.cancel({"job_id": started["job_id"]})
        with pytest.raises(download.DownloadError) as err:
            download.download({"url": "https://example.org/f", "dest": dest})
        assert started["job_id"] not in str(err.value)
        who["a"] = None                 # a local caller sees every job
        assert [j["job_id"] for j in download.status({})["jobs"]] == [started["job_id"]]
    finally:
        release.set()


@pytest.mark.parametrize("name", ["size", "max_bytes", "wait_ms"])
@pytest.mark.parametrize("value", [float("inf"), float("-inf"), float("nan")])
def test_infinite_numbers_are_refused_plainly(jobs, name, value):
    with pytest.raises(download.DownloadError, match="whole number"):
        _spec(jobs / "x.bin", **{name: value})


def test_dest_in_the_state_dir_says_why(jobs, monkeypatch):
    monkeypatch.setattr("musegadget.config.state_dir", lambda: jobs)
    with pytest.raises(download.DownloadError, match="refused"):
        _spec(jobs / "guard.json")
    with pytest.raises(download.DownloadError, match="dest must be an absolute path"):
        download.parse_params({"url": "https://example.org/f", "dest": "rel/x"})


# --- 8. macOS: case-insensitive protected folders ----------------------------------------

def test_darwin_protected_folders_ignore_case(monkeypatch, tmp_path):
    root = tmp_path / "Library" / "Application Support" / "MuseGadget"
    monkeypatch.setattr("musegadget.config.state_dir", lambda: root)
    monkeypatch.setattr(fileops.sys, "platform", "darwin")
    sneaky = str(tmp_path / "library" / "application support" / "musegadget" / "guard.json")
    with pytest.raises(fileops.FileOpError, match="refused"):
        fileops.require_writable(sneaky)
    fine = str(tmp_path / "elsewhere.txt")
    assert fileops.require_writable(fine) == fine


# --- 9. the wait text goes when the wait ends; polls don't keep the overlay ----------------

class _Timer:
    made = []

    def __init__(self, delay, fn):
        self.fn, self.cancelled, self.started = fn, False, False
        _Timer.made.append(self)

    def start(self):
        self.started = True

    def cancel(self):
        self.cancelled = True


class _Backend:
    def __init__(self):
        self.calls = []

    def show(self, text, title=None):
        self.calls.append(("show", title, text))

    def hide(self):
        self.calls.append(("hide",))

    def set_enabled(self, on):
        pass

    def state(self):
        return "on"

    def details(self):
        return {}

    def capture_guard(self):
        return contextlib.nullcontext()

    def close(self):
        pass


@pytest.fixture
def ind():
    _Timer.made = []
    backend = _Backend()
    made = indicator.Indicator(backend_factory=lambda: backend, timer_factory=_Timer, enabled=True)
    made.backend = backend
    return made


def test_wait_text_is_hidden_at_once_when_the_wait_ends(ind):
    with ind.waiting("登录"):
        assert ind.backend.calls == [("show", indicator.WAIT_TITLE, "登录")]
    assert ind.backend.calls[-1] == ("hide",) and ind._shown == ""
    made = len(_Timer.made)
    ind.touch("screen.capture")
    ind.touch("device.health")
    assert len(_Timer.made) == made and ind.backend.calls[-1] == ("hide",)


def test_wait_ending_during_an_action_shows_the_action_again(ind):
    token = ind.begin("input.mouse", {"action": "click", "x": 1, "y": 1})
    ind.on_sending()
    action_text = ind._shown
    with ind.waiting("登录"):
        pass
    assert ind._shown == action_text and ind.backend.calls[-1] == ("show", None, action_text)
    ind.end(token)
    assert _Timer.made and _Timer.made[-1].started


def test_status_polls_do_not_extend_the_lingering_overlay(ind):
    token = ind.begin("input.mouse", {"action": "click", "x": 1, "y": 1})
    ind.on_sending()
    ind.end(token)
    first = _Timer.made[-1]
    for poll in ("device.health", "file.download_status", "trigger.list", "message.inbox"):
        ind.touch(poll)
    assert _Timer.made[-1] is first and not first.cancelled
    ind.touch("ui.tree")
    assert _Timer.made[-1] is not first and first.cancelled


# --- 10. wait_auth without an input watcher --------------------------------------------

def test_wait_auth_refuses_what_could_only_time_out(monkeypatch):
    monkeypatch.setattr(humaninput, "_available", False)
    none = dict(probe_secure=lambda: None, probe_window=lambda t: None, sleep=lambda s: None)
    with pytest.raises(waitauth.WaitAuthError, match="until=done"):
        waitauth.wait({"until": "done", "window": "登录"}, **none)
    with pytest.raises(waitauth.WaitAuthError, match="nothing to watch"):
        waitauth.wait({"until": "auto"}, **none)
    with pytest.raises(waitauth.WaitAuthError, match="until=gone needs"):
        waitauth.wait({"until": "gone"}, **none)


# --- 11. daemon shutdown ------------------------------------------------------------------

def test_shutdown_kills_children(state, monkeypatch):
    import windaemon
    from musegadget import config, executor
    config.save_json(config.PAIRING_FILE, {"access_token": "a", "refresh_token": "r",
                                           "access_token_saved_at": 1, "node_id": "gadget-abc123"})
    for name in ("https_proxy", "http_proxy", "HTTPS_PROXY", "HTTP_PROXY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(windaemon, "HERE", windaemon.HERE / "no-such-dir")
    killed = []
    monkeypatch.setattr(executor, "kill_children", lambda: killed.append(1))

    class Interrupted:
        def __init__(self, **_kw):
            pass

        async def run(self):
            raise KeyboardInterrupt
    monkeypatch.setattr(windaemon, "Service", Interrupted)
    import logging
    import signal
    before = signal.getsignal(signal.SIGTERM)
    root = logging.getLogger()
    saved = root.handlers[:], root.level
    try:
        assert windaemon.main(["--no-token-prompt"]) == 0
    finally:
        for handler in root.handlers:
            if handler not in saved[0]:
                handler.close()
        root.handlers[:], root.level = saved
    assert killed == [1]
    assert signal.getsignal(signal.SIGTERM) == before


@pytest.mark.skipif(os.name == "nt", reason="POSIX signals")
def test_sigterm_ends_the_run_like_ctrl_c():
    import signal
    import windaemon
    before = signal.getsignal(signal.SIGTERM)
    restore = windaemon._sigterm_as_interrupt()
    try:
        with pytest.raises(KeyboardInterrupt):
            os.kill(os.getpid(), signal.SIGTERM)
            time.sleep(1)
    finally:
        restore()
    assert signal.getsignal(signal.SIGTERM) == before
    box = []
    t = threading.Thread(target=lambda: box.append(windaemon._sigterm_as_interrupt()))
    t.start()
    t.join()
    box[0]()                            # off the main thread: nothing set, nothing to undo
    assert signal.getsignal(signal.SIGTERM) == before


# --- 12. device.feedback reports a failed save --------------------------------------------

def test_feedback_chat_save_failure_is_an_error(monkeypatch, tmp_path):
    from musegadget import options
    monkeypatch.setattr("musegadget.config.state_dir", lambda: tmp_path)
    notices.reset_for_tests()
    notices._chat = None

    def broken(*_a, **_k):
        raise OSError("read-only")
    monkeypatch.setattr(options, "set", broken)
    with pytest.raises(notices.FeedbackError, match="not saved"):
        notices.command({"chat": True})
    assert notices.chat() is False
