"""macOS pairing / startup fixes (review of afe96e7): CoreBluetooth with fake objects,
the update helper's launchd restart, the single-daemon lock, the app's log and
login item, and the Terminal menu's daemon detection."""

from __future__ import annotations

import os
import plistlib
import re
import signal
import subprocess
import sys
import time
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from musegadget.platforms.macos import mble, mpair  # noqa: E402


class _Central:
    def maximumUpdateValueLength(self):
        return 182


class _Manager:
    def __init__(self):
        self.calls = []

    def stopAdvertising(self):
        self.calls.append("stop")

    def startAdvertising_(self, data):
        self.calls.append("start")

    def removeAllServices(self):
        self.calls.append("remove")


class _TxChar:
    def __init__(self):
        self.centrals = []

    def subscribedCentrals(self):
        return list(self.centrals)


def _peripheral(**kw):
    gone = []
    p = mble.Peripheral("MuseGadget-X", "node", "1.0.0", on_setup_write=lambda d: None,
                        on_disconnect=lambda: gone.append(1), log_line=lambda m: None, **kw)
    p.manager = _Manager()
    p.cb = types.SimpleNamespace(CBAdvertisementDataLocalNameKey="name",
                                 CBAdvertisementDataServiceUUIDsKey="uuids",
                                 CBUUID=types.SimpleNamespace(UUIDWithString_=lambda u: u))
    p.state = mble.STATE_ON
    return p, gone


# --- 1. connected only on a setup TX subscribe; a phone that left is noticed ----------------------

def test_a_phone_that_only_reads_does_not_silence_the_mac():
    p, gone = _peripheral()
    p._seen(_Central())                      # connect + read, then leave: no subscribe
    assert not p.connected and p.mtu() == 185
    p.rotate()
    assert p.manager.calls[-1] == "start" and p.advertising


def test_subscribe_to_setup_tx_connects_and_stops_advertising():
    p, gone = _peripheral()
    p.subscribed(mble.MG_CONTROL, _Central())          # not the setup TX: still advertising
    assert not p.connected
    p.subscribed(mble.SETUP_TX, _Central())
    assert p.connected and p.manager.calls[-1] == "stop"
    before = len(p.manager.calls)
    p.rotate()                                          # a subscriber: stays quiet
    assert len(p.manager.calls) == before and p.connected


def test_rotate_resumes_advertising_after_a_silent_departure(monkeypatch):
    p, gone = _peripheral()
    tx = _TxChar()
    p.chars[mble.SETUP_TX] = tx
    tx.centrals = [_Central()]
    p.subscribed(mble.SETUP_TX, _Central())
    p.rotate()
    assert p.connected                                  # still subscribed
    tx.centrals = []                                    # the link dropped, no unsubscribe came
    p.rotate()
    assert p.connected                                  # within IDLE_S of the last request
    p.last_request -= mble.IDLE_S + 1
    p.rotate()
    assert not p.connected and gone == [1] and p.manager.calls[-1] == "start"


def test_rotate_falls_back_to_tracked_subscriptions():
    p, gone = _peripheral()
    p.subscribed(mble.SETUP_TX, _Central())             # no CoreBluetooth char: own tracking
    p.last_request -= mble.IDLE_S + 1
    p.rotate()
    assert p.connected                                  # still subscribed as far as we know
    p.subscribed_to.clear()
    p.rotate()
    assert not p.connected and gone == [1]


# --- 2. the Bluetooth permission prompt ------------------------------------------------------------

def _fake_cb(auth, states):
    made = []

    class Alloc:
        def initWithDelegate_queue_(self, delegate, queue):
            made.append(delegate)
            return object()

    class PM:
        auth_value = auth

        @classmethod
        def authorization(cls):
            return cls.auth_value

        @staticmethod
        def alloc():
            return Alloc()
    return types.SimpleNamespace(CBPeripheralManager=PM), made


def test_open_refuses_at_once_when_bluetooth_is_denied(monkeypatch):
    for auth in (mble.AUTH_RESTRICTED, mble.AUTH_DENIED):
        cb, made = _fake_cb(auth, [])
        p = mble.Peripheral("n", "node", "1.0.0", on_setup_write=lambda d: None, log_line=lambda m: None)
        monkeypatch.setattr(p, "_load", lambda: (cb, types.SimpleNamespace()))
        monkeypatch.setattr(mble, "_make_delegate", lambda owner, f: "delegate")
        with pytest.raises(mble.BleError, match="permission denied"):
            p.open(timeout=5, pump=lambda s: pytest.fail("waited"))
        assert made == []                                # no manager made: no prompt raised


def test_open_waits_for_the_prompt_answer(monkeypatch):
    cb, made = _fake_cb(mble.AUTH_NOT_DETERMINED, [])
    lines = []
    p = mble.Peripheral("n", "node", "1.0.0", on_setup_write=lambda d: None, log_line=lines.append)
    monkeypatch.setattr(p, "_load", lambda: (cb, types.SimpleNamespace()))
    monkeypatch.setattr(mble, "_make_delegate", lambda owner, f: "delegate")
    pumps = []

    def pump(s):
        pumps.append(s)
        if len(pumps) == 3:
            p.state_update(mble.STATE_UNAUTHORIZED)      # while the prompt is up
        if len(pumps) == 200:                            # 20 s of pumping: past the old 10 s
            cb.CBPeripheralManager.auth_value = mble.AUTH_ALLOWED
            p.state_update(mble.STATE_ON)
    p.open(timeout=1.0, pump=pump)
    assert p.opened and len(pumps) == 200
    assert any("allow the Bluetooth prompt" in line for line in lines)


def test_open_reports_a_denied_prompt(monkeypatch):
    cb, made = _fake_cb(mble.AUTH_NOT_DETERMINED, [])
    p = mble.Peripheral("n", "node", "1.0.0", on_setup_write=lambda d: None, log_line=lambda m: None)
    monkeypatch.setattr(p, "_load", lambda: (cb, types.SimpleNamespace()))
    monkeypatch.setattr(mble, "_make_delegate", lambda owner, f: "delegate")

    def pump(s):
        cb.CBPeripheralManager.auth_value = mble.AUTH_DENIED
        p.state_update(mble.STATE_UNAUTHORIZED)
    with pytest.raises(mble.BleError, match="permission denied"):
        p.open(timeout=1.0, pump=pump)


def test_authorization_unknown_counts_as_allowed():
    p = mble.Peripheral("n", "node", "1.0.0", on_setup_write=lambda d: None)
    p.cb = types.SimpleNamespace(CBPeripheralManager=object())     # before macOS 10.15
    assert p.authorization() == mble.AUTH_ALLOWED


# --- 3. Bluetooth turned off during a pairing ------------------------------------------------------

def test_bluetooth_off_mid_run_stops_the_pairing(tmp_path):
    p, gone = _peripheral()
    p.state_update(mble.STATE_OFF)                      # before open: no failure
    assert p.failure == ""
    p.state_update(mble.STATE_ON)
    p.opened = True
    p.state_update(mble.STATE_OFF)
    assert "蓝牙被关闭" in p.failure
    p.stop()
    assert "remove" not in p.manager.calls and "stop" not in p.manager.calls
    run_ = mpair.PairingRun(tmp_path, "t", log_line=lambda m: None)
    run_.peripheral = p
    started = time.monotonic()
    assert run_.wait(timeout=30, pump=lambda s: None) is False
    assert time.monotonic() - started < 5
    assert "蓝牙被关闭" in run_.failed and run_.phase == "failed"


def test_stop_still_cleans_up_while_on():
    p, gone = _peripheral()
    p.stop()
    assert p.manager.calls == ["stop", "remove"]


def test_docstring_names_the_manufacturer_data_gap():
    doc = mble.__doc__
    assert "0xFFFF" in doc and "0x02" in doc and "USB" in doc
    assert "manufacturer data" in doc


# --- 5. update helper restarts through launchd on a Mac ---------------------------------------------

def test_update_helper_restarts_the_launch_agent(monkeypatch):
    from musegadget import update_helper as uh
    calls = []

    def quiet(argv):
        calls.append(argv)
        if argv[:2] == ["launchctl", "print"]:
            return 0 if argv[2].endswith("/com.musegadget.hub.daemon") else 113
        return 0
    monkeypatch.setattr(uh, "_quiet", quiet)
    monkeypatch.setattr(uh.sys, "platform", "darwin")
    monkeypatch.setattr(uh, "_launch", {})
    target = f"gui/{os.getuid()}/com.musegadget.hub.daemon"
    assert uh.launchd_target() == target
    assert uh.task_exists() is False
    popen = []
    monkeypatch.setattr(uh.subprocess, "Popen", lambda *a, **k: popen.append(a))
    assert uh.start_process({"argv": ["x"], "program_dir": "."}) == "launchd"
    assert ["launchctl", "kickstart", "-k", target] in calls and popen == []
    calls.clear()
    uh.end_task()
    assert calls[-1] == ["launchctl", "kill", "TERM", target]


def test_update_helper_without_an_agent_starts_the_process(monkeypatch):
    from musegadget import update_helper as uh
    monkeypatch.setattr(uh, "_quiet", lambda argv: 113)
    monkeypatch.setattr(uh.sys, "platform", "darwin")
    monkeypatch.setattr(uh, "_launch", {})
    popen = []
    monkeypatch.setattr(uh.subprocess, "Popen", lambda *a, **k: popen.append(a))
    assert uh.start_process({"argv": ["x"], "program_dir": "."}) == "process" and popen
    assert uh.launchd_target(platform="linux") == ""


# --- 6. one daemon per state dir -------------------------------------------------------------------

def test_daemon_lock_is_exclusive(tmp_path, monkeypatch):
    import windaemon
    monkeypatch.delenv(windaemon.NO_LOCK_ENV, raising=False)
    first = windaemon.acquire_daemon_lock(tmp_path)
    assert first is not None
    assert (tmp_path / windaemon.DAEMON_LOCK_FILE).read_text() == str(os.getpid())
    with pytest.raises(windaemon.AlreadyRunning):
        windaemon.acquire_daemon_lock(tmp_path, wait=0)
    windaemon.release_daemon_lock(first)
    again = windaemon.acquire_daemon_lock(tmp_path, wait=0)
    assert again is not None
    windaemon.release_daemon_lock(again)
    monkeypatch.setenv(windaemon.NO_LOCK_ENV, "1")
    assert windaemon.acquire_daemon_lock(tmp_path) is None


def test_second_daemon_exits_with_a_clear_message(state, monkeypatch, capsys):
    import logging
    import windaemon
    root = logging.getLogger()
    saved = root.handlers[:], root.level
    monkeypatch.delenv(windaemon.NO_LOCK_ENV, raising=False)
    monkeypatch.setattr(windaemon, "LOCK_WAIT_S", 0)
    held = windaemon.acquire_daemon_lock(state, wait=0)
    try:
        assert windaemon.main(["--no-token-prompt"]) == windaemon.EXIT_ALREADY_RUNNING
        assert "already running" in capsys.readouterr().err
        assert not (state / windaemon.LOG_FILE).exists()       # the other daemon's log untouched
    finally:
        windaemon.release_daemon_lock(held)
    try:
        # released: the next start gets past the lock (and stops at "not paired")
        assert windaemon.main(["--no-token-prompt"]) == 2
    finally:
        for handler in root.handlers:
            if handler not in saved[0]:
                handler.close()
        root.handlers[:], root.level = saved


def test_lock_problems_never_stop_the_daemon(tmp_path, monkeypatch):
    import windaemon
    monkeypatch.delenv(windaemon.NO_LOCK_ENV, raising=False)
    blocker = tmp_path / "file"
    blocker.write_text("x")
    assert windaemon.acquire_daemon_lock(blocker / "state") is None     # cannot make the dir


# --- 8. PATH for launchd and Finder ----------------------------------------------------------------

def test_mac_path_adds_homebrew_once():
    import windaemon
    assert windaemon.mac_path("/usr/bin:/bin") == "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
    assert windaemon.mac_path("/usr/local/bin:/usr/bin") == "/opt/homebrew/bin:/usr/local/bin:/usr/bin"


def test_app_plist_sets_path_and_lang():
    from macos.app import menubar
    data = plistlib.loads(menubar.autostart_plist(["/x/Muse Gadget", "--daemon"], Path("/tmp/s")))
    env = data["EnvironmentVariables"]
    assert env["PATH"].startswith("/opt/homebrew/bin:/usr/local/bin:") and env["LANG"] == "en_US.UTF-8"
    assert env["MUSEGADGET_STATE_DIR"] == "/tmp/s"


# --- 9. the app's own log ---------------------------------------------------------------------------

def test_launcher_logs_a_crash_and_alerts(tmp_path, monkeypatch):
    from macos.app import launcher
    log = tmp_path / "state" / "app.log"
    log.parent.mkdir()
    log.write_bytes(b"x" * 300)
    alerts, enabled = [], []
    monkeypatch.setattr(launcher.faulthandler, "enable", lambda file=None: enabled.append(file))
    real = launcher.redirect_output
    monkeypatch.setattr(launcher, "redirect_output",
                        lambda path: real(path, max_bytes=100, keep=10, dup_fds=False))
    monkeypatch.setattr(launcher, "_isatty", lambda s: False)
    monkeypatch.setattr(sys, "stdout", sys.stdout)
    monkeypatch.setattr(sys, "stderr", sys.stderr)

    def boom(argv):
        raise ValueError("no program copy")
    monkeypatch.setattr(launcher, "main", boom)
    code = launcher.run([], log_path=log, alert=lambda t, x: alerts.append((t, x)))
    sys.stdout.flush()
    assert code == 1 and enabled and alerts and "no program copy" in alerts[0][1]
    text = log.read_text()
    assert text.startswith("x" * 10) and "Traceback" in text and "ValueError: no program copy" in text


def test_launcher_child_modes_keep_their_output(tmp_path, monkeypatch):
    from macos.app import launcher
    monkeypatch.setattr(launcher, "redirect_output", lambda path: pytest.fail("redirected"))
    monkeypatch.setattr(launcher, "main", lambda argv: 0)
    assert launcher.run(["-c", "print(1)"], log_path=tmp_path / "a.log") == 0
    assert launcher.run(["--daemon"], log_path=tmp_path / "a.log") == 0
    assert launcher.is_gui([]) and launcher.is_gui(["--menubar"]) and not launcher.is_gui(["--pair"])


def test_trim_log(tmp_path):
    from macos.app import launcher
    log = tmp_path / "app.log"
    log.write_bytes(b"a" * 50 + b"TAIL")
    launcher.trim_log(log, max_bytes=100, keep=4)
    assert log.read_bytes() == b"a" * 50 + b"TAIL"      # under the limit: kept
    launcher.trim_log(log, max_bytes=10, keep=4)
    assert log.read_bytes() == b"TAIL"


# --- 10. stopping, starting and the login item ------------------------------------------------------

def test_stop_daemons_waits_and_escalates():
    from macos.app import menubar
    alive = {11, 22}
    stubborn = {22}
    sent = []
    now = [0.0]

    def kill(pid, sig):
        sent.append((pid, sig))
        if sig == signal.SIGKILL or pid not in stubborn:
            alive.discard(pid)

    def sleep(s):
        now[0] += s
    left = menubar.stop_daemons(pids=lambda: sorted(alive), kill=kill, sleep=sleep, clock=lambda: now[0])
    assert left == [] and (22, signal.SIGKILL) in sent and (11, signal.SIGKILL) not in sent
    assert now[0] >= menubar.STOP_WAIT_S


def test_stop_daemons_returns_at_once_when_all_exit():
    from macos.app import menubar
    alive = {11}
    now = [0.0]
    left = menubar.stop_daemons(pids=lambda: sorted(alive), kill=lambda p, s: alive.discard(p),
                                sleep=lambda s: now.__setitem__(0, now[0] + s), clock=lambda: now[0])
    assert left == [] and now[0] == 0.0


def test_bootstrap_agent_codes(tmp_path):
    from macos.app import menubar

    def runner(bootstrap_codes, loaded):
        calls = []
        codes = iter(bootstrap_codes)

        def run(*args):
            calls.append(args[0])
            if args[0] == "bootstrap":
                return next(codes)
            if args[0] == "print":
                return 0 if loaded else 113
            return 0
        return run, calls
    run, calls = runner([0], False)
    assert menubar.bootstrap_agent(tmp_path / "p", run=run, sleep=lambda s: None) == 0
    run, calls = runner([5, 5], True)                        # error 5 but loaded: kickstarted
    assert menubar.bootstrap_agent(tmp_path / "p", run=run, sleep=lambda s: None) == 0
    assert calls.count("bootstrap") == 2 and calls[-1] == "kickstart"
    run, calls = runner([5, 5], False)
    assert menubar.bootstrap_agent(tmp_path / "p", run=run, sleep=lambda s: None) == 5
    assert "kickstart" not in calls


def test_menubar_refuses_a_second_daemon_and_checks_the_login_item():
    src = (ROOT / "macos" / "app" / "menubar.py").read_text(encoding="utf-8")
    start = src[src.index("def start_daemon(self)"):src.index("def stop_daemon(self)")]
    assert "if daemon_pids():" in start and "return ALREADY_RUNNING" in start
    toggle = src[src.index("def toggle_login(self"):src.index("def install_login(self)")]
    assert "code = self.install_login()" in toggle and "rumps.alert" in toggle


# --- 11. minimum macOS ------------------------------------------------------------------------------

def test_minimum_macos_is_14():
    spec = (ROOT / "macos" / "app" / "MuseGadget.spec").read_text(encoding="utf-8")
    assert '"LSMinimumSystemVersion": "13.0"' in spec
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "macOS 13+" in readme and "Open Anyway" in readme and "仍要打开" in readme
    assert readme.count("com.apple.quarantine") >= 2


# --- 7. the Terminal menu: the app's daemon counts, no CLT dialog ----------------------------------

def _script_functions(*names):
    script = (ROOT / "macos" / "muse-gadget-mac.sh").read_text(encoding="utf-8")
    out = []
    for name in names:
        m = re.search(rf"^{name}\(\) \{{.*?^\}}$|^{name}\(\) \{{.*?\}}$", script, re.S | re.M)
        assert m, name
        out.append(m.group(0))
    return "\n".join(out)


def _bin(tmp_path, **tools):
    b = tmp_path / "bin"
    b.mkdir(exist_ok=True)
    for name, body in tools.items():
        (b / name).write_text("#!/bin/sh\n" + body + "\n")
        (b / name).chmod(0o755)
    return b


def test_menu_script_sees_the_apps_daemon(tmp_path):
    funcs = _script_functions("script_running", "app_running", "running")
    b = _bin(tmp_path,
             pgrep='case "$*" in *"Muse Gadget --daemon"*) exit 0;; esac; exit 1',
             launchctl="exit 1")
    probe = f'DOMAIN=gui/501; DAEMON_RE=/x/windaemon.py\n{funcs}\nrunning && echo RUN || echo NO\n'
    out = subprocess.run(["bash", "-c", probe], capture_output=True, text=True,
                         env={"PATH": f"{b}:/usr/bin:/bin"})
    assert out.stdout.strip() == "RUN", out.stderr
    b = _bin(tmp_path, pgrep="exit 1",
             launchctl='echo "	state = running"')
    out = subprocess.run(["bash", "-c", probe], capture_output=True, text=True,
                         env={"PATH": f"{b}:/usr/bin:/bin"})
    assert out.stdout.strip() == "RUN"
    b = _bin(tmp_path, pgrep="exit 1", launchctl='echo "	state = not running"')
    out = subprocess.run(["bash", "-c", probe], capture_output=True, text=True,
                         env={"PATH": f"{b}:/usr/bin:/bin"})
    assert out.stdout.strip() == "NO"


@pytest.mark.skipif(not Path("/usr/bin/python3").exists(), reason="needs /usr/bin/python3")
def test_menu_script_never_runs_the_clt_stub(tmp_path):
    funcs = _script_functions("has_python3", "python310")
    b = _bin(tmp_path, **{"xcode-select": "exit 2"})
    probe = f"{funcs}\nhas_python3 && echo YES || echo NO\n"
    out = subprocess.run(["bash", "-c", probe], capture_output=True, text=True,
                         env={"PATH": f"{b}:/usr/bin:/bin"})
    assert out.stdout.strip() == "NO"                          # /usr/bin/python3 without the CLT
    b = _bin(tmp_path, **{"xcode-select": "echo /Library/Developer/CommandLineTools"})
    out = subprocess.run(["bash", "-c", probe], capture_output=True, text=True,
                         env={"PATH": f"{b}:/usr/bin:/bin"})
    assert out.stdout.strip() == "YES"
    script = (ROOT / "macos" / "muse-gadget-mac.sh").read_text(encoding="utf-8")
    assert not re.search(r"!\s*python3 -c", script)            # every probe goes through python310


def test_stop_everything_unloads_both_agents_and_stops_all(monkeypatch):
    from macos.app import menubar
    calls, killed = [], []
    monkeypatch.setattr(menubar, "indicator_pids", lambda: [77])
    left = menubar.stop_everything(run=lambda *a: calls.append(a) or 0, stop=lambda: [],
                                   kill=lambda pid, sig: killed.append(pid))
    assert left == []
    assert [c[0] for c in calls] == ["bootout", "bootout"]
    assert calls[0][1].endswith("/" + menubar.LABEL) and calls[1][1].endswith("/" + menubar.LEGACY_LABEL)
    assert killed == [77]
