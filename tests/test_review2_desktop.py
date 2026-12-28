"""Review 2 desktop fixes: Linux smooth moves, HCI socket close, winpair.log in the
state dir, spawn_desktop without a passwd entry."""

import os
import socket
import time
import types

import pytest

from musegadget import options


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setenv("MUSEGADGET_STATE_DIR", str(tmp_path))
    options.reset_for_tests()
    yield tmp_path
    options.reset_for_tests()


class Seat:
    wayland = True

    def __init__(self, pos=None):
        self.pos = pos
        self.moves = []

    def move(self, x, y):
        self.moves.append((int(x), int(y)))
        self.pos = {"x": int(x), "y": int(y)}


def _no_sleep(monkeypatch):
    from musegadget import smoothmove
    monkeypatch.setattr(smoothmove.time, "sleep", lambda s: None)


def test_linux_move_glides_when_smooth_on(state, monkeypatch):
    from musegadget.platforms.linux import xinput
    _no_sleep(monkeypatch)
    options.set("mouse.smooth", True)
    seat = Seat({"x": 0, "y": 0})
    xinput._move(seat, 300, 200)
    assert len(seat.moves) > 2 and seat.moves[-1] == (300, 200)


def test_linux_move_jumps_when_smooth_off(state, monkeypatch):
    from musegadget.platforms.linux import xinput
    _no_sleep(monkeypatch)
    seat = Seat({"x": 0, "y": 0})
    xinput._move(seat, 300, 200)
    assert seat.moves == [(300, 200)]


def test_linux_move_first_wayland_move_jumps_and_drag_steps_do_not_glide(state, monkeypatch):
    from musegadget.platforms.linux import xinput
    _no_sleep(monkeypatch)
    options.set("mouse.smooth", True)
    seat = Seat(None)                    # Wayland: no known start before the first move
    xinput._move(seat, 300, 200)
    assert seat.moves == [(300, 200)]
    xinput._move(seat, 600, 400, smooth=False)
    assert seat.moves[-2:] == [(300, 200), (600, 400)]


def test_hci_socket_close_fails_reads_fast():
    import hci_linux
    from hci_transport import EP_ACL_IN, EP_EVENT_IN, HciBridgeClosed
    ours, kernel = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    logged = []
    dev = hci_linux.LinuxHciDevice(0, logged.append, sock=ours)
    try:
        kernel.close()                   # the adapter went away
        start = time.monotonic()
        with pytest.raises(HciBridgeClosed):
            dev.read(EP_EVENT_IN, 256, timeout=5000)
        assert time.monotonic() - start < 2
        with pytest.raises(HciBridgeClosed):     # every endpoint, every later read
            dev.read(EP_ACL_IN, 1024, timeout=5000)
        with pytest.raises(HciBridgeClosed):
            dev.read(EP_EVENT_IN, 256, timeout=10)
        with pytest.raises(HciBridgeClosed):
            dev.ctrl_transfer(0x20, 0, 0, 0, b"\x03\x0c\x00")
        assert dev.closed_reason and logged
    finally:
        dev.close()


def test_winpair_log_goes_to_state_dir(state, monkeypatch):
    import winpair
    monkeypatch.setattr(winpair, "LOG_FILE", None)
    monkeypatch.setattr(winpair, "_log_file_ok", True)
    winpair.log("hello")
    assert "hello" in (state / "winpair.log").read_text(encoding="utf-8")
    assert winpair.LOG_FILE == state / "winpair.log"


def test_spawn_desktop_without_passwd_drops_root_groups(monkeypatch):
    from musegadget.platforms.linux import xsession
    import pwd
    seen = {}
    monkeypatch.setattr(xsession, "_wayland", lambda: None)
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(xsession, "desktop_uid", lambda: 4321)
    monkeypatch.setattr(pwd, "getpwuid", lambda uid: (_ for _ in ()).throw(KeyError(uid)))
    monkeypatch.setattr(xsession, "desktop_env", lambda uid: {})
    import subprocess

    def fake_popen(argv, **kw):
        seen.update(kw)
        return types.SimpleNamespace(pid=1)
    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    xsession.spawn_desktop(["true"])
    assert seen["user"] == 4321 and seen["group"] == 4321 and seen["extra_groups"] == []
