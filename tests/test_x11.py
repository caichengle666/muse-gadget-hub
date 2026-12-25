"""Linux X11 desktop: finding the display, titles, keys, mouse helpers, window picking."""
import os

import pytest

from musegadget.platforms.linux import xinput, xsession, xwindows
from musegadget.platforms.linux.xsession import XError

pytest.importorskip("Xlib")


def _proc(tmp_path, pid, argv, env=None):
    d = tmp_path / "proc" / str(pid)
    d.mkdir(parents=True)
    (d / "cmdline").write_bytes(b"\0".join(a.encode() for a in argv) + b"\0")
    (d / "environ").write_bytes(b"\0".join(f"{k}={v}".encode() for k, v in (env or {}).items()))


def test_candidates_busiest_display_with_its_cookie(tmp_path):
    sockets = tmp_path / "x11"
    sockets.mkdir()
    for n in ("X0", "X10"):
        (sockets / n).touch()
    cookie = tmp_path / "xauth"
    cookie.write_text("c")
    _proc(tmp_path, 1, ["/usr/bin/Xvnc", ":10", "-auth", "/srv/vnc.auth"])
    _proc(tmp_path, 2, ["xfce4-panel"], {"DISPLAY": ":10.0", "XAUTHORITY": str(cookie)})
    _proc(tmp_path, 3, ["xterm"], {"DISPLAY": "unix:10"})
    _proc(tmp_path, 4, ["gdm-greeter"], {"DISPLAY": ":0"})
    _proc(tmp_path, 5, ["ssh-forwarded"], {"DISPLAY": "localhost:11.0"})
    found = xsession.candidates(str(tmp_path / "proc"), str(sockets))
    assert [e["display"] for e in found] == [":10", ":0"]
    assert found[0]["clients"] == 2 and found[0]["xauthority"] == "/srv/vnc.auth"
    assert found[1]["xauthority"] is None


def test_candidates_cookie_from_client_when_server_has_none(tmp_path):
    sockets = tmp_path / "x11"
    sockets.mkdir()
    (sockets / "X1").touch()
    cookie = tmp_path / ".Xauthority"
    cookie.write_text("c")
    _proc(tmp_path, 7, ["Xorg", ":1"])
    _proc(tmp_path, 8, ["xfwm4"], {"DISPLAY": ":1", "XAUTHORITY": str(cookie)})
    assert xsession.candidates(str(tmp_path / "proc"), str(sockets))[0]["xauthority"] == str(cookie)


def test_candidates_resolves_xrdp_relative_cookie(tmp_path):
    sockets = tmp_path / "x11"
    sockets.mkdir()
    (sockets / "X10").touch()
    home = tmp_path / "home"
    home.mkdir()
    _proc(tmp_path, 9, ["/usr/lib/xorg/Xorg", ":10", "-auth", ".Xauthority", "-config", "xrdp/xorg.conf"])
    os.symlink(home, tmp_path / "proc" / "9" / "cwd")
    found = xsession.candidates(str(tmp_path / "proc"), str(sockets))
    assert found[0]["xauthority"] == str(home / ".Xauthority")


def test_no_desktop_is_a_clear_error(monkeypatch):
    monkeypatch.delenv("MUSEGADGET_DISPLAY", raising=False)
    monkeypatch.setattr(xsession, "candidates", lambda: [])
    xsession.drop()
    with pytest.raises(XError, match="no X desktop"):
        xsession.connect()


def test_compound_text_titles():
    assert xwindows.decode_compound(b"\x1b$(A2bJTVU\x1b$(BC<") == "测试终端"
    assert xwindows.decode_compound(b"abc\x1b%G\xe4\xb8\x96\x1b%@x") == "abc世x"
    assert xwindows.decode_compound(b"caf\xe9") == "café"
    assert xwindows.decode_compound(b"a\x1b$)A\xb2\xe2b") == "a测b"


def test_char_keysyms():
    assert xinput.char_keysym("a") == ord("a")
    assert xinput.char_keysym("é") == 0xE9
    assert xinput.char_keysym("世") == 0x01000000 + ord("世")
    assert xinput.char_keysym("\n") == 0xFF0D


def test_parse_combo():
    from Xlib import XK
    assert xinput.parse_combo("ctrl+shift+t") == [XK.string_to_keysym("Control_L"),
                                                  XK.string_to_keysym("Shift_L"), ord("t")]
    assert xinput.parse_combo("win+R")[-1] == ord("r")
    assert xinput.parse_combo("alt+F4")[-1] == XK.string_to_keysym("F4")
    assert xinput.parse_combo("ctrl++")[-1] == ord("+")
    assert xinput.parse_combo("XF86AudioMute") == [0x1008FF12]
    with pytest.raises(XError):
        xinput.parse_combo("ctrl+nosuchkey")


def test_scroll_buttons():
    assert xinput.scroll_buttons(0, 3) == [(4, 3)]
    assert xinput.scroll_buttons(-2, -1) == [(5, 1), (6, 2)]
    assert xinput.scroll_buttons(0, 10**6) == [(4, xinput.MAX_SCROLL_NOTCHES)]


def test_mouse_checks_params_before_touching_the_desktop(monkeypatch):
    monkeypatch.setattr(xsession, "run", lambda fn: pytest.fail("desktop touched"))
    with pytest.raises(XError, match="action"):
        xinput.mouse({"action": "wiggle"})
    with pytest.raises(XError, match="drag needs"):
        xinput.mouse({"action": "drag", "x": 1, "y": 1})
    with pytest.raises(XError, match="x and y"):
        xinput.mouse({"action": "click"})
    with pytest.raises(XError, match="button"):
        xinput.mouse({"x": 1, "y": 1, "button": "fourth"})
    with pytest.raises(XError):
        xinput.keyboard({})


def test_frame_rect_adds_decorations():
    assert xwindows.frame_rect(100, 130, 600, 400, [2, 2, 28, 2]) == \
        {"left": 98, "top": 102, "width": 604, "height": 430}
    assert xwindows.frame_rect(5, 5, 10, 10, None) == {"left": 5, "top": 5, "width": 10, "height": 10}


def test_pick_window():
    items = [{"id": 1, "title": "Terminal", "foreground": False, "state": "minimized"},
             {"id": 2, "title": "Firefox - 终端教程", "foreground": False, "state": "normal"},
             {"id": 3, "title": "终端", "foreground": True, "state": "normal"}]
    assert xwindows.pick(items, {"title": "终端"})["id"] == 3
    assert xwindows.pick(items, {"title": "terminal"})["id"] == 1
    assert xwindows.pick(items, {"id": 2})["id"] == 2
    assert xwindows.pick(items, {"title": "2"})["id"] == 2
    with pytest.raises(XError, match="no window"):
        xwindows.pick(items, {"title": "word"})
    with pytest.raises(XError, match="title or id"):
        xwindows.pick(items, {})


def test_window_rejects_unknown_action():
    with pytest.raises(XError, match="action must be"):
        xwindows.window({"action": "spin", "title": "x"})


@pytest.mark.skipif(not os.environ.get("MUSEGADGET_TEST_DISPLAY"),
                    reason="needs a real X display (MUSEGADGET_TEST_DISPLAY=:N)")
def test_live_display(monkeypatch):
    from musegadget.platforms.linux import xscreen
    monkeypatch.setenv("MUSEGADGET_DISPLAY", os.environ["MUSEGADGET_TEST_DISPLAY"])
    xsession.drop()
    shot = xscreen.capture({"max_width": 320})
    assert shot["width"] <= 320 and shot["data_b64"]
    moved = xinput.mouse({"action": "move", "x": 7, "y": 9})
    assert moved["cursor"] == {"x": 7, "y": 9}
    assert isinstance(xwindows.windows({})["windows"], list)
    xsession.drop()
