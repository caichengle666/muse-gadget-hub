"""Linux on Wayland (platforms/linux/wayland) and input.post on X11 (xpost), with fakes:
no compositor, no /dev/uinput, no D-Bus is touched."""
import errno
import os
import subprocess
import types

import pytest

from musegadget.platforms.linux import xpost
from musegadget.platforms.linux import wayland
from musegadget.platforms.linux.wayland import capture, clip, compositor, keymap, seat, uinput
from musegadget.platforms.linux.wayland import session as wsession
from musegadget.platforms.linux.wayland.session import Session

pytestmark = pytest.mark.skipif(os.name == "nt", reason="Linux only")


# ---------------------------------------------------------------------------
# Session discovery: a fake /proc, fake loginctl, fake /run/user
# ---------------------------------------------------------------------------

def _proc(root, pid, uid, comm, env=None, sessionid=""):
    d = root / str(pid)
    d.mkdir(parents=True)
    (d / "status").write_text(f"Name:\t{comm}\nUid:\t{uid}\t{uid}\t{uid}\t{uid}\n")
    (d / "comm").write_text(comm + "\n")
    (d / "environ").write_bytes(b"\0".join(f"{k}={v}".encode() for k, v in (env or {}).items()))
    (d / "sessionid").write_text(sessionid)


def _loginctl(sessions):
    """A fake subprocess.run answering loginctl list-sessions / show-session."""
    def run(argv, **kw):
        if argv[1] == "list-sessions":
            out = "\n".join(f"{s['Id']} {s['User']} {s['Name']} seat0" for s in sessions)
        else:
            s = next(s for s in sessions if s["Id"] == argv[2])
            out = "\n".join(f"{k}={v}" for k, v in s.items())
        return subprocess.CompletedProcess(argv, 0, out, "")
    return run


@pytest.fixture
def fake_host(tmp_path, monkeypatch):
    proc = tmp_path / "proc"
    proc.mkdir()
    run_user = tmp_path / "run-user"
    run_user.mkdir()
    monkeypatch.setattr(wsession, "RUN_USER", str(run_user))
    monkeypatch.setattr(wsession.shutil, "which", lambda name, *a, **k: f"/usr/bin/{name}")
    monkeypatch.setattr(wsession, "_user", lambda uid: ("ann", "/home/ann", 1000) if uid else ("", "", None))
    return proc, run_user


def _session(sid="2", uid=1000, type_="wayland", active="yes", class_="user"):
    return {"Id": sid, "Name": "ann", "User": str(uid), "Type": type_, "Class": class_,
            "Active": active, "Seat": "seat0", "State": "active", "Remote": "no", "Leader": "900"}


def test_gnome_wayland_session_found_through_logind(fake_host):
    proc, run_user = fake_host
    _proc(proc, 900, 1000, "gnome-shell", {"XDG_CURRENT_DESKTOP": "ubuntu:GNOME"}, "2")
    _proc(proc, 901, 1000, "gnome-terminal-", {
        "WAYLAND_DISPLAY": "wayland-0", "DISPLAY": ":0", "XAUTHORITY": "/run/user/1000/.mutter-Xwaylandauth.X",
        "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/1000/bus", "XDG_CURRENT_DESKTOP": "ubuntu:GNOME"}, "2")
    _proc(proc, 1, 0, "systemd", {"PATH": "/bin"})
    s = wsession.discover(str(proc), run=_loginctl([_session()]), environ={})
    assert (s.kind, s.uid, s.user, s.desktop, s.compositor) == ("wayland", 1000, "ann", "gnome", "gnome-shell")
    assert (s.wayland_display, s.display, s.bus) == ("wayland-0", ":0", "unix:path=/run/user/1000/bus")
    assert s.source == "logind" and s.desktop_name == "ubuntu:GNOME" and not s.wlroots
    env = wsession.user_env(s, base={"PATH": "/bin", "DISPLAY": ":99", "NOTIFY_SOCKET": "x"})
    assert env["WAYLAND_DISPLAY"] == "wayland-0" and env["DISPLAY"] == ":0" and env["HOME"] == "/home/ann"
    assert env["XDG_SESSION_TYPE"] == "wayland" and "NOTIFY_SOCKET" not in env


def test_sway_started_from_a_tty_is_a_wayland_session(fake_host):
    """logind says tty; the user's processes say sway, and its clients carry the socket."""
    proc, run_user = fake_host
    rt = run_user / "1000"
    rt.mkdir()
    (rt / "wayland-1").write_text("")
    (rt / "sway-ipc.1000.950.sock").write_text("")
    _proc(proc, 950, 1000, "sway", {"XDG_SESSION_TYPE": "tty"}, "3")
    _proc(proc, 951, 1000, "foot", {"WAYLAND_DISPLAY": "wayland-1", "XDG_SESSION_TYPE": "tty"}, "3")
    s = wsession.discover(str(proc), run=_loginctl([_session("3", type_="tty")]), environ={})
    assert (s.kind, s.desktop, s.wayland_display) == ("wayland", "sway", "wayland-1")
    assert s.wlroots and s.env["SWAYSOCK"].endswith("sway-ipc.1000.950.sock")
    assert s.runtime_dir == str(rt)


def test_sway_without_any_client_yet_uses_the_runtime_socket(fake_host):
    proc, run_user = fake_host
    rt = run_user / "1000"
    rt.mkdir()
    (rt / "wayland-1").write_text("")
    _proc(proc, 950, 1000, "sway", {}, "3")
    s = wsession.discover(str(proc), run=_loginctl([_session("3", type_="tty")]), environ={})
    assert (s.kind, s.wayland_display) == ("wayland", "wayland-1")


def test_x11_sessions_and_plain_tty_logins_are_not_wayland(fake_host):
    proc, run_user = fake_host
    _proc(proc, 900, 1000, "gnome-shell", {"DISPLAY": ":0", "XDG_SESSION_TYPE": "x11"}, "2")
    s = wsession.discover(str(proc), run=_loginctl([_session(type_="x11")]), environ={})
    assert s.kind == "x11" and not s.wayland
    # No logind at all: gnome-shell alone (it is also an X11 window manager) proves nothing.
    s = wsession.discover(str(proc), run=_loginctl([]), environ={})
    assert s.kind == "" and not s.wayland
    # An SSH/tty login with no graphical process.
    s = wsession.discover(str(proc), run=_loginctl([_session("5", uid=1001, type_="tty")]), environ={})
    assert not s.wayland


def test_overrides_and_the_daemons_own_environment(fake_host, tmp_path):
    proc, run_user = fake_host
    assert wsession.discover(str(proc), run=_loginctl([_session()]),
                             environ={"MUSEGADGET_SESSION": "x11"}).kind == "x11"
    s = wsession.discover(str(proc), run=_loginctl([]), environ={
        "WAYLAND_DISPLAY": "wayland-9", "XDG_RUNTIME_DIR": str(tmp_path), "XDG_CURRENT_DESKTOP": "sway"})
    assert (s.kind, s.wayland_display, s.source, s.desktop) == ("wayland", "wayland-9", "env", "sway")


def test_logind_state_files_when_loginctl_is_missing(fake_host, tmp_path, monkeypatch):
    proc, _ = fake_host
    monkeypatch.setattr(wsession.shutil, "which", lambda name, *a, **k: None)
    d = tmp_path / "sessions"
    d.mkdir()
    (d / "7").write_text("UID=1000\nUSER=ann\nACTIVE=1\nTYPE=wayland\nCLASS=user\nSEAT=seat0\nSTATE=active\n")
    (d / "8").write_text("UID=0\nUSER=root\nACTIVE=0\nTYPE=tty\nCLASS=user\n")
    found = wsession.logind_sessions(sessions_dir=str(d))
    best = wsession.rank(found)
    assert [s["id"] for s in best] == ["7"] and best[0]["type"] == "wayland"


def test_two_sessions_of_one_user_prefer_the_processes_of_the_session_asked_about(fake_host):
    proc, _ = fake_host
    _proc(proc, 10, 1000, "foot", {"WAYLAND_DISPLAY": "wayland-1"}, "3")
    _proc(proc, 11, 1000, "foot", {"WAYLAND_DISPLAY": "wayland-1"}, "3")
    _proc(proc, 12, 1000, "kgx", {"WAYLAND_DISPLAY": "wayland-0"}, "2")
    assert wsession.scan_user(1000, str(proc), "2")["env"]["WAYLAND_DISPLAY"] == "wayland-0"
    assert wsession.scan_user(1000, str(proc))["env"]["WAYLAND_DISPLAY"] == "wayland-1"


# ---------------------------------------------------------------------------
# Screenshots: route choice and fallback
# ---------------------------------------------------------------------------

def test_capture_route_order_per_desktop(monkeypatch):
    monkeypatch.delenv("MUSEGADGET_SCREENSHOT", raising=False)
    assert capture.order(Session(kind="wayland", desktop="gnome"))[0] == "gnome-shell"
    assert capture.order(Session(kind="wayland", desktop="kde")) == ["spectacle", "portal"]
    assert capture.order(Session(kind="wayland", desktop="hyprland")) == ["grim", "portal"]
    monkeypatch.setenv("MUSEGADGET_SCREENSHOT", "portal")
    assert capture.order(Session(kind="wayland", desktop="sway")) == ["portal"]


def test_capture_falls_back_and_remembers_the_route_that_worked(monkeypatch):
    from PIL import Image
    monkeypatch.delenv("MUSEGADGET_SCREENSHOT", raising=False)
    capture._working.clear()
    s = Session(kind="wayland", desktop="gnome", uid=1000, wayland_display="wayland-0")
    calls = []

    def broken(_s):
        calls.append("gnome-shell")
        raise compositor.CompositorError("AccessDenied")

    def works(_s):
        calls.append("gnome-screenshot")
        return Image.new("RGB", (4, 3))
    routes = {"gnome-shell": broken, "gnome-screenshot": works, "portal": broken}
    image, route = capture.grab_raw(s, routes=routes, installed_=lambda n: True)
    assert route == "gnome-screenshot" and calls == ["gnome-shell", "gnome-screenshot"]
    calls.clear()
    capture.grab_raw(s, routes=routes, installed_=lambda n: True)
    assert calls == ["gnome-screenshot"]            # the working route goes first now
    with pytest.raises(capture.CaptureError) as err:
        capture.grab_raw(Session(kind="wayland", desktop="kde"), routes=routes, installed_=lambda n: False)
    assert "spectacle: not installed" in str(err.value) and "kde-spectacle" in str(err.value)
    capture._working.clear()


def test_capture_availability_says_what_to_install():
    s = Session(kind="wayland", desktop="sway")
    assert capture.availability(s, which=lambda n: None)["available"] in (True, False)
    none = capture.availability(Session(kind="wayland", desktop="kde"), which=lambda n: None)
    if not none["available"]:
        assert "spectacle" in none["reason"]
    assert capture.availability(s, which=lambda n: "/usr/bin/grim" if n == "grim" else None) == \
        {"available": True, "route": "grim"}


def test_hidpi_pictures_are_scaled_to_logical_pixels_and_cropped():
    from PIL import Image
    big = Image.new("RGB", (3840, 2160))
    image, rect = capture.logical(big, {"left": 0, "top": 0, "width": 1920, "height": 1080})
    assert image.size == (1920, 1080) and rect["width"] == 1920
    odd, rect = capture.logical(Image.new("RGB", (100, 50)), {"left": 0, "top": 0, "width": 80, "height": 80})
    assert odd.size == (100, 50) and rect == {"left": 0, "top": 0, "width": 100, "height": 50}
    part = capture.crop(Image.new("RGB", (300, 200)), {"left": -100, "top": 0, "width": 300, "height": 200},
                        {"left": 0, "top": 10, "width": 50, "height": 20})
    assert part.size == (50, 20)
    assert compositor.bounds([{"left": -1920, "top": 0, "width": 1920, "height": 1080},
                              {"left": 0, "top": 0, "width": 2560, "height": 1440}]) == \
        {"left": -1920, "top": 0, "width": 4480, "height": 1440}


# ---------------------------------------------------------------------------
# uinput: ioctl numbers and the bytes written
# ---------------------------------------------------------------------------

def test_uinput_ioctl_numbers_and_struct_sizes_match_the_kernel_headers():
    assert uinput.UI_DEV_CREATE == 0x5501 and uinput.UI_DEV_DESTROY == 0x5502
    assert uinput.UI_SET_EVBIT == 0x40045564 and uinput.UI_SET_KEYBIT == 0x40045565
    assert uinput.UI_SET_RELBIT == 0x40045566 and uinput.UI_SET_ABSBIT == 0x40045567
    assert uinput.SETUP.size == 92 and uinput.UI_DEV_SETUP == 0x405C5503
    assert uinput.ABS_SETUP.size == 28 and uinput.UI_ABS_SETUP == 0x401C5504
    if uinput.EVENT.size == 24:                     # 64-bit timeval
        ev = uinput.pack(uinput.EV_KEY, 30, 1)
        assert ev[16:] == bytes([1, 0, 30, 0, 1, 0, 0, 0])
    assert len(uinput.legacy_struct("x", 1)) == 80 + 8 + 4 + 4 * 64 * 4


class FakeFd:
    def __init__(self, legacy=False):
        self.ioctls, self.writes, self.closed, self.legacy = [], [], False, legacy

    def opener(self, path, flags):
        return 7

    def ioctl(self, fd, request, arg):
        if self.legacy and request in (uinput.UI_DEV_SETUP, uinput.UI_ABS_SETUP):
            raise OSError(errno.EINVAL, "old kernel")
        self.ioctls.append((request, arg))

    def writer(self, fd, data):
        self.writes.append(bytes(data))
        return len(data)

    def closer(self, fd):
        self.closed = True


def _device(fake, maker=uinput.make_pointer):
    return maker(opener=fake.opener, ioctl=fake.ioctl, writer=fake.writer, closer=fake.closer,
                 sleep=lambda s: None)


def test_pointer_device_setup_and_reports(monkeypatch):
    monkeypatch.setattr(uinput, "device_path", lambda: "/dev/uinput")
    fake = FakeFd()
    dev = _device(fake)
    dev.emit([(uinput.EV_ABS, uinput.ABS_X, 100), (uinput.EV_ABS, uinput.ABS_Y, 200)])
    requests = [r for r, _ in fake.ioctls]
    assert (uinput.UI_SET_EVBIT, uinput.EV_ABS) in fake.ioctls
    assert (uinput.UI_SET_KEYBIT, keymap.BTN_LEFT) in fake.ioctls
    assert requests.index(uinput.UI_ABS_SETUP) < requests.index(uinput.UI_DEV_SETUP) < \
        requests.index(uinput.UI_DEV_CREATE)
    setup = next(a for r, a in fake.ioctls if r == uinput.UI_DEV_SETUP)
    assert b"Muse Gadget virtual pointer" in setup
    report = fake.writes[-1]
    size = uinput.EVENT.size
    assert len(report) == 3 * size                          # x, y, SYN_REPORT
    assert uinput.EVENT.unpack(report[size:2 * size])[2:] == (uinput.EV_ABS, uinput.ABS_Y, 200)
    assert uinput.EVENT.unpack(report[2 * size:])[2:] == (uinput.EV_SYN, uinput.SYN_REPORT, 0)
    dev.close()
    assert fake.closed and fake.ioctls[-1][0] == uinput.UI_DEV_DESTROY


def test_old_kernels_get_the_legacy_device_description(monkeypatch):
    monkeypatch.setattr(uinput, "device_path", lambda: "/dev/uinput")
    fake = FakeFd(legacy=True)
    dev = _device(fake, uinput.make_keyboard)
    dev.emit([(uinput.EV_KEY, 30, 1)])
    assert len(fake.writes[0]) == len(uinput.legacy_struct("k", 1))
    assert fake.ioctls[-1][0] == uinput.UI_DEV_CREATE


def test_missing_uinput_is_a_clear_error(monkeypatch):
    monkeypatch.setattr(uinput, "device_path", lambda: None)
    monkeypatch.setattr(uinput, "load_module", lambda run=None: None)
    with pytest.raises(uinput.UinputError, match="modprobe uinput"):
        _device(FakeFd()).emit([(uinput.EV_KEY, 30, 1)])


def test_absolute_coordinates_cover_the_whole_desktop():
    assert uinput.to_abs(0, 0, 1920) == 0
    assert uinput.to_abs(1919, 0, 1920) == uinput.ABS_MAX
    assert uinput.to_abs(-1920, -1920, 4480) == 0
    assert uinput.to_abs(5000, 0, 1920) == uinput.ABS_MAX


# ---------------------------------------------------------------------------
# Seat: keys, the typing plan, paste with clipboard restore
# ---------------------------------------------------------------------------

class RecDevice:
    def __init__(self, log):
        self.log = log

    def emit(self, events):
        self.log.extend(events)

    def close(self):
        pass


def _seat(session, front=None):
    log = []
    s = seat.Seat(keyboard=RecDevice(log), pointer=RecDevice(log), session_=lambda: session,
                  sleep=lambda t: None, front_window=lambda: front)
    return s, log


def _keys(log):
    return [(code, value) for type_, code, value in log if type_ == uinput.EV_KEY]


def test_text_is_split_into_typed_and_pasted_runs():
    assert keymap.split_runs("ab中文c\r\n") == [(True, "ab"), (False, "中文"), (True, "c\n")]
    assert keymap.lookup(ord("A")) == (keymap.KEY["A"], True)
    assert keymap.lookup(0xFF0D) == (keymap.KEY["ENTER"], False)
    assert keymap.lookup(0x01004E2D) is None            # 中


def test_chinese_is_pasted_and_the_clipboard_put_back(monkeypatch):
    monkeypatch.delenv("MUSEGADGET_WAYLAND_TYPE", raising=False)
    monkeypatch.delenv("MUSEGADGET_PASTE_KEYS", raising=False)
    monkeypatch.setattr(seat.shutil, "which", lambda n: None)
    steps = []
    monkeypatch.setattr(clip, "tools", lambda s: ["wl"])
    monkeypatch.setattr(clip, "save", lambda s: steps.append("save") or {"tool": "wl", "mime": "image/png", "data": b"P"})
    monkeypatch.setattr(clip, "set_text", lambda s, t: steps.append(("set", t)))
    monkeypatch.setattr(clip, "restore", lambda s, saved: steps.append(("restore", saved["data"])))
    s, log = _seat(Session(kind="wayland", desktop="gnome"))
    out = s.type_text("Hi你好!")
    assert out == {"typed": 5, "pasted": 2, "via": ["paste"], "clipboard_restored": True}
    assert steps == ["save", ("set", "你好"), ("restore", b"P")]
    K = keymap.KEY
    keys = _keys(log)
    assert keys[:6] == [(K["LEFTSHIFT"], 1), (K["H"], 1), (K["H"], 0), (K["LEFTSHIFT"], 0), (K["I"], 1), (K["I"], 0)]
    assert keys[6:10] == [(K["LEFTCTRL"], 1), (K["V"], 1), (K["V"], 0), (K["LEFTCTRL"], 0)]
    assert keys[10:] == [(K["LEFTSHIFT"], 1), (K["1"], 1), (K["1"], 0), (K["LEFTSHIFT"], 0)]
    assert s.held == []


def test_terminals_get_ctrl_shift_v_and_wlroots_uses_wtype(monkeypatch):
    monkeypatch.delenv("MUSEGADGET_WAYLAND_TYPE", raising=False)
    monkeypatch.delenv("MUSEGADGET_PASTE_KEYS", raising=False)
    s, _ = _seat(Session(kind="wayland", desktop="kde"), front={"exe": "konsole", "class_name": "org.kde.konsole"})
    K = keymap.KEY
    assert s.paste_keys() == [K["LEFTCTRL"], K["LEFTSHIFT"], K["V"]]
    monkeypatch.setattr(seat.shutil, "which", lambda n: "/usr/bin/wtype")
    ran = []
    monkeypatch.setattr(wsession, "run", lambda sess, argv, **kw: ran.append(argv) or
                        subprocess.CompletedProcess(argv, 0, b"", b""))
    monkeypatch.setattr(clip, "save", lambda s: pytest.fail("no paste on wlroots with wtype"))
    s, log = _seat(Session(kind="wayland", desktop="sway"))
    assert s.type_text("中文") == {"typed": 2, "pasted": 2, "via": ["wtype"]}
    assert ran == [["wtype", "--", "中文"]] and _keys(log) == []


def test_keys_only_mode_refuses_and_no_clipboard_tool_is_explained(monkeypatch):
    monkeypatch.setattr(seat.shutil, "which", lambda n: None)
    s, _ = _seat(Session(kind="wayland", desktop="gnome"))
    monkeypatch.setenv("MUSEGADGET_WAYLAND_TYPE", "keys")
    with pytest.raises(seat.SeatError, match="cannot be typed as keys"):
        s.type_text("é")
    monkeypatch.setenv("MUSEGADGET_WAYLAND_TYPE", "auto")
    monkeypatch.setattr(clip, "tools", lambda s: [])
    with pytest.raises(seat.SeatError, match="wl-clipboard"):
        s.type_text("é")


def test_stopping_mid_text_restores_the_clipboard(monkeypatch):
    monkeypatch.delenv("MUSEGADGET_WAYLAND_TYPE", raising=False)
    monkeypatch.setattr(seat.shutil, "which", lambda n: None)
    restored = []
    monkeypatch.setattr(clip, "tools", lambda s: ["wl"])
    monkeypatch.setattr(clip, "save", lambda s: {"tool": "wl", "mime": None, "data": None})
    monkeypatch.setattr(clip, "set_text", lambda s, t: None)
    monkeypatch.setattr(clip, "restore", lambda s, saved: restored.append(saved))
    s, _ = _seat(Session(kind="wayland", desktop="gnome"))
    with pytest.raises(seat.SeatError, match="stopped"):
        s.type_text("中a", stop=lambda: "user moved the mouse")
    assert restored == [{"tool": "wl", "mime": None, "data": None}]


def test_pointer_moves_absolute_and_buttons_and_wheel(monkeypatch):
    monkeypatch.setattr(capture, "desktop_rect", lambda s: {"left": 0, "top": 0, "width": 1001, "height": 501})
    s, log = _seat(Session(kind="wayland", desktop="sway"))
    s.move(500, 250)
    assert log[:2] == [(uinput.EV_ABS, uinput.ABS_X, round(500 * uinput.ABS_MAX / 1000)),
                       (uinput.EV_ABS, uinput.ABS_Y, round(250 * uinput.ABS_MAX / 500))]
    assert s.cursor() == {"x": 500, "y": 250}
    s.button(1, True)
    s.button(1, False)
    s.button(5, True)
    s.button(5, False)
    assert log[2:] == [(uinput.EV_KEY, keymap.BTN_LEFT, 1), (uinput.EV_KEY, keymap.BTN_LEFT, 0),
                       (uinput.EV_REL, uinput.REL_WHEEL, -1)]
    s.combo([0xFFE3, ord("s")])
    s.keys([0xFFE1], True)
    assert s.release_modifiers() == ["Shift_L"] and s.held == []


def test_xinput_keyboard_and_mouse_run_on_the_seat(monkeypatch):
    """input.keyboard / input.mouse through xsession.run_input on a Wayland session."""
    from musegadget.platforms.linux import xinput, xsession, xwindows
    s, log = _seat(Session(kind="wayland", desktop="sway"))
    monkeypatch.setattr(xsession, "run_input", lambda fn: fn(s))
    monkeypatch.setattr(xwindows, "check_typing", lambda window=None: None)
    monkeypatch.setattr(xwindows, "check_click", lambda x, y, window=None: None)
    monkeypatch.setattr(xwindows, "remember_at", lambda x, y: None)
    monkeypatch.setattr(capture, "desktop_rect", lambda sess: {"left": 0, "top": 0, "width": 100, "height": 100})
    out = xinput.keyboard({"text": "ok", "keys": "ctrl+s"})
    assert out["typed"] == 2 and out["pressed"] == "ctrl+s"
    K = keymap.KEY
    assert _keys(log)[-4:] == [(K["LEFTCTRL"], 1), (K["S"], 1), (K["S"], 0), (K["LEFTCTRL"], 0)]
    out = xinput.mouse({"action": "click", "x": 10, "y": 20})
    assert out["screen"] == {"left": 0, "top": 0, "width": 100, "height": 100}
    assert (uinput.EV_KEY, keymap.BTN_LEFT, 0) in log


# ---------------------------------------------------------------------------
# Clipboard save / restore through the tools
# ---------------------------------------------------------------------------

def test_clipboard_tool_preference_and_save_restore(monkeypatch):
    which = lambda n: f"/usr/bin/{n}"
    gnome = Session(kind="wayland", desktop="gnome", wayland_display="wayland-0", display=":0")
    sway = Session(kind="wayland", desktop="sway", wayland_display="wayland-1")
    assert clip.tools(gnome, which)[0] == "xclip" and clip.tools(sway, which) == ["wl"]
    monkeypatch.setattr(clip, "tools", lambda s, which=None: ["wl"])
    answers = {("wl-paste", "--list-types"): b"image/png\ntext/html\n",
               ("wl-paste", "--no-newline", "--type", "image/png"): b"\x89PNG"}
    monkeypatch.setattr(wsession, "run", lambda s, argv, **kw: subprocess.CompletedProcess(
        argv, 0, answers[tuple(argv)], b""))
    saved = clip.save(sway)
    assert saved == {"tool": "wl", "mime": "image/png", "data": b"\x89PNG"}
    written = []

    class P:
        def __init__(self, argv):
            self.argv, self.stdin = argv, self

        def write(self, data):
            written.append((self.argv, data))

        def close(self):
            pass

        def wait(self, timeout=None):
            return 0
    monkeypatch.setattr(wsession, "popen", lambda s, argv, **kw: P(argv))
    assert clip.restore(sway, saved)
    assert written == [(["wl-copy", "--type", "image/png"], b"\x89PNG")]
    cleared = []
    monkeypatch.setattr(wsession, "run", lambda s, argv, **kw: cleared.append(argv) or
                        subprocess.CompletedProcess(argv, 0, b"", b""))
    assert clip.restore(sway, {"tool": "wl", "mime": None, "data": None}) and cleared == [["wl-copy", "--clear"]]


def test_set_text_waits_until_the_session_reads_it_back(monkeypatch):
    monkeypatch.setattr(clip, "tools", lambda s, which=None: ["wl"])
    monkeypatch.setattr(clip, "set_bytes", lambda *a, **k: None)
    reads = iter([b"old", b"old", "新".encode()])
    monkeypatch.setattr(clip, "get_bytes", lambda s, mime=None, tool=None: next(reads))
    clip.set_text(Session(kind="wayland"), "新", sleep=lambda t: None)
    monkeypatch.setattr(clip, "get_bytes", lambda s, mime=None, tool=None: b"old")
    now = iter(range(100))
    with pytest.raises(clip.ClipError, match="did not take"):
        clip.set_text(Session(kind="wayland"), "新", sleep=lambda t: None, clock=lambda: next(now))


# ---------------------------------------------------------------------------
# Compositor answers -> xwindows' window shape
# ---------------------------------------------------------------------------

SWAY_TREE = {
    "id": 1, "type": "root", "focus": [3], "nodes": [
        {"id": 3, "type": "output", "name": "HEADLESS-1", "focus": [4], "nodes": [
            {"id": 4, "type": "workspace", "name": "1", "focus": [12, 11, 10],
             "nodes": [
                 {"id": 10, "type": "con", "name": "foot", "app_id": "foot", "pid": 51,
                  "rect": {"x": 0, "y": 0, "width": 640, "height": 720}, "focused": False,
                  "visible": True, "nodes": []},
                 {"id": 11, "type": "con", "name": "Firefox", "app_id": None, "pid": 52,
                  "window_properties": {"class": "firefox"}, "focused": True, "visible": True,
                  "rect": {"x": 640, "y": 0, "width": 640, "height": 720}, "nodes": []}],
             "floating_nodes": [
                 {"id": 12, "type": "floating_con", "name": "dialog", "app_id": "zenity", "pid": 53,
                  "rect": {"x": 100, "y": 100, "width": 200, "height": 100}, "visible": True,
                  "focused": False, "sticky": True, "nodes": []}]}]},
        {"id": 5, "type": "output", "name": "__i3", "nodes": [
            {"id": 6, "type": "workspace", "name": "__i3_scratch", "nodes": [], "floating_nodes": [
                {"id": 13, "type": "floating_con", "name": "hidden", "app_id": "gedit", "pid": 54,
                 "rect": {"x": 0, "y": 0, "width": 10, "height": 10}, "nodes": []}]}]}]}


def test_sway_tree_to_windows():
    items = compositor.Sway.walk(SWAY_TREE)
    assert [w["id"] for w in items][:3] == [11, 12, 10]       # focused first, then stacking
    ff = items[0]
    assert ff["foreground"] and ff["class_name"] == "firefox" and ff["rect"]["left"] == 640
    dialog = next(w for w in items if w["id"] == 12)
    assert dialog["topmost"] and dialog["workspace"] == "1"
    hidden = next(w for w in items if w["id"] == 13)
    assert hidden["state"] == "minimized" and hidden["rect"] is None


def test_sway_actions_are_swaymsg_commands(monkeypatch):
    sent = []
    monkeypatch.setattr(compositor, "_json", lambda s, argv, timeout=5: sent.append(argv) or [{"success": True}])
    b = compositor.Sway(Session(kind="wayland", desktop="sway"))
    b.act({"id": 11, "state": "normal", "rect": {"left": 0, "top": 0, "width": 9, "height": 9}},
          "move", {"x": 5, "y": 6})
    assert sent[-1] == ["swaymsg", "[con_id=11] floating enable; [con_id=11] resize set 9 9; "
                        "[con_id=11] move absolute position 5 6", "-r"]
    monkeypatch.setattr(compositor, "_json", lambda s, argv, timeout=5: [{"success": False, "error": "nope"}])
    with pytest.raises(compositor.CompositorError, match="nope"):
        b.act({"id": 11, "state": "normal"}, "focus", {})


def test_hyprland_clients_to_windows():
    clients = [
        {"address": "0x55aa10", "mapped": True, "hidden": False, "at": [10, 20], "size": [800, 600],
         "workspace": {"id": 1, "name": "1"}, "class": "kitty", "title": "zsh", "pid": 70,
         "pinned": False, "fullscreen": 0, "focusHistoryID": 1},
        {"address": "0x55aa20", "mapped": True, "hidden": False, "at": [0, 0], "size": [1920, 1080],
         "workspace": {"id": 1, "name": "1"}, "class": "firefox", "title": "Web", "pid": 71,
         "pinned": True, "fullscreen": 1, "focusHistoryID": 0},
        {"address": "0x55aa30", "mapped": True, "at": [0, 0], "size": [5, 5],
         "workspace": {"id": -99, "name": "special:minimized"}, "class": "x", "title": "min",
         "focusHistoryID": 2},
    ]
    monitors = [{"activeWorkspace": {"id": 1}, "specialWorkspace": {"id": 0}}]
    items = compositor.Hyprland.shape(clients, monitors)
    assert [w["title"] for w in items] == ["Web", "zsh", "min"]
    assert items[0]["foreground"] and items[0]["state"] == "maximized" and items[0]["topmost"]
    assert items[0]["id"] == 0x55AA20 and compositor.Hyprland.address(items[0]["id"]) == "address:0x55aa20"
    assert items[2]["state"] == "minimized" and items[2]["rect"] is None


def test_kwin_and_gnome_answers_to_windows():
    k = compositor.KWin(Session(kind="wayland", desktop="kde"))
    items = k.shape({"windows": [
        {"id": "{0a1b2c3d-1111-2222-3333-444455556666}", "title": "Dolphin", "pid": 80, "cls": "dolphin",
         "minimized": False, "fullscreen": False, "above": False, "active": False,
         "geo": {"x": 1.0, "y": 2.0, "width": 300.0, "height": 200.0}},
        {"id": "{ffff0000-1111-2222-3333-444455556666}", "title": "Kate", "pid": 81, "cls": "kate",
         "minimized": True, "active": True, "geo": {}}]})
    assert [w["title"] for w in items] == ["Kate", "Dolphin"]
    assert items[1]["rect"] == {"left": 1, "top": 2, "width": 300, "height": 200}
    assert items[0]["state"] == "minimized" and items[0]["rect"] is None
    assert k._uuids[items[1]["id"]] == "{0a1b2c3d-1111-2222-3333-444455556666}"
    assert compositor.kde_int_id("{0a1b2c3d-1111-2222-3333-444455556666}") < 2 ** 53
    g = compositor.Gnome.shape([
        {"id": 111, "title": "Files", "pid": 90, "wm_class": "org.gnome.Nautilus", "x": 0, "y": 0,
         "width": 500, "height": 400, "focus": False, "in_current_workspace": True, "window_type": 0,
         "maximized": 0},
        {"id": 222, "title": "Text", "wm_class": "gedit", "focus": True, "x": 5, "y": 5,
         "width": 100, "height": 100, "maximized": 3, "window_type": 0},
        {"id": 333, "title": "panel", "window_type": 2},
        {"id": 444, "title": "elsewhere", "in_current_workspace": False, "width": 1, "window_type": 0}])
    assert [w["id"] for w in g] == [222, 111, 444]
    assert g[0]["state"] == "maximized" and g[0]["foreground"] and g[2]["rect"] is None


def test_gnome_without_the_extension_lists_no_windows_but_says_why(tmp_path, monkeypatch):
    s = Session(kind="wayland", desktop="gnome", home=str(tmp_path))
    b = compositor.backend(s)
    assert not b.available() and "Window Calls" in b.unavailable()
    ext = tmp_path / ".local/share/gnome-shell/extensions" / compositor.GNOME_EXTENSION
    ext.mkdir(parents=True)
    monkeypatch.setattr(compositor, "system_python", lambda: "/usr/bin/python3")
    assert compositor.backend(s).available()


def test_helper_answers_become_results_or_errors(monkeypatch):
    s = Session(kind="wayland")
    monkeypatch.setattr(compositor, "system_python", lambda: "/usr/bin/python3")
    monkeypatch.setattr(wsession, "run", lambda sess, argv, **kw: subprocess.CompletedProcess(
        argv, 0, b'noise\n{"ok": true, "monitors": []}', b""))
    assert compositor.helper(s, "gnome-monitors") == {"ok": True, "monitors": []}
    monkeypatch.setattr(wsession, "run", lambda sess, argv, **kw: subprocess.CompletedProcess(
        argv, 0, b'{"ok": false, "error": "python3-gi is missing"}', b""))
    with pytest.raises(compositor.CompositorError, match="python3-gi"):
        compositor.helper(s, "gnome-monitors")


# ---------------------------------------------------------------------------
# What is offered on a Wayland session
# ---------------------------------------------------------------------------

def _feats(**available):
    names = ("screen", "input", "windows", "clipboard", "accessibility")
    return {n: {"available": available.get(n, True)} for n in names}


def test_unsupported_commands_by_feature():
    assert wayland.unsupported(_feats()) == {"input.post"}
    gnome_bare = wayland.unsupported(_feats(windows=False, accessibility=False))
    assert {"ui.windows", "ui.window", "ui.find", "input.post"} <= gnome_bare
    assert "input.mouse" not in gnome_bare and "screen.capture" not in gnome_bare
    assert {"input.mouse", "input.keyboard", "routine.run"} <= wayland.unsupported(_feats(input=False))
    assert wayland.unsupported({}) == set()


def test_advertised_filters_specs_only_on_wayland(monkeypatch):
    from musegadget.executor import Executor
    ex = Executor(windows=False, desktop=True)
    assert "input.post" in ex.current_builtins()                  # X11 (or none): unchanged
    wsession.set_for_tests(Session(kind="wayland", desktop="sway", wayland_display="wayland-1"))
    monkeypatch.setattr(wayland, "features", lambda s=None: _feats(windows=False))
    shown = ex.current_builtins()
    assert "input.post" not in shown and "ui.windows" not in shown and "screen.capture" in shown
    specs = ex.specs(node_id="gadget-abcdef", display_name="box")
    assert "input.post" not in specs and "input.mouse" in specs
    assert "X desktop" not in specs["input.mouse"]["description"]
    assert set(Executor(windows=True).current_builtins()) == set(Executor(windows=True).builtins)


def test_features_report_typing_routes(monkeypatch):
    s = Session(kind="wayland", desktop="sway", wayland_display="wayland-1")
    monkeypatch.setattr(uinput, "availability", lambda: {"available": True})
    monkeypatch.setattr(capture, "availability", lambda s: {"available": True, "route": "grim"})
    monkeypatch.setattr(clip, "tools", lambda s: ["wl"])
    monkeypatch.setattr(wayland.shutil, "which", lambda n: "/usr/bin/wtype" if n == "wtype" else None)
    f = wayland.features(s)
    assert f["typing"]["route"] == "keys + wtype" and f["clipboard"]["route"] == "wl"
    assert f["screen"]["route"] == "grim"
    assert not f["background_input"]["available"]


def test_xsession_hands_input_to_the_seat_and_refuses_x_triggers(monkeypatch):
    from musegadget.platforms.linux import xsession
    wsession.set_for_tests(Session(kind="wayland", desktop="sway", wayland_display="wayland-1"))
    fake = types.SimpleNamespace(wayland=True, lock=__import__("threading").RLock())
    monkeypatch.setattr(wayland, "input_seat", lambda: fake)
    assert xsession.run_input(lambda d: d is fake)
    assert xsession.is_seat(fake) and not xsession.is_seat(object())
    with pytest.raises(xsession.XError, match="Wayland"):
        xsession.open_private()
    with pytest.raises(xsession.XError, match="not available on Wayland"):
        xpost.post({"action": "click", "x": 1, "y": 1})


# ---------------------------------------------------------------------------
# xpost: event plans and the deepest child under a point
# ---------------------------------------------------------------------------

def test_xpost_mouse_plans():
    assert xpost.mouse_plan("click") == [("motion", 0), ("press", 1), ("release", 1)]
    assert xpost.mouse_plan("double")[1:] == [("press", 1), ("release", 1)] * 2
    assert xpost.mouse_plan("right")[1:] == [("press", 3), ("release", 3)]
    assert xpost.mouse_plan("scroll", 2)[1:] == [("press", 4), ("release", 4)] * 2
    assert xpost.mouse_plan("scroll", -1)[1:] == [("press", 5), ("release", 5)]
    assert len(xpost.mouse_plan("scroll", -999)) == 1 + 2 * xpost.MAX_SCROLL
    assert xpost.mouse_plan("down") == [("motion", 0), ("press", 1)]
    assert xpost.mouse_plan("move") == [("motion", 0)]
    assert xpost.state_for("press", 1) == 0
    assert xpost.state_for("release", 1) == xpost.BUTTON_MASKS[1]
    assert xpost.state_for("motion", 0, xpost.BUTTON_MASKS[3]) == xpost.BUTTON_MASKS[3]


def test_xpost_combo_plan():
    assert xpost.combo_plan([0xFFE3, 0xFFE1, ord("s")]) == (xpost.CONTROL | xpost.SHIFT, [ord("s")])
    assert xpost.combo_plan([0xFF0D]) == (0, [0xFF0D])


class FakeWin:
    def __init__(self, wid, x, y, w, h, kids=()):
        self.id, self.x, self.y, self.w, self.h, self.kids = wid, x, y, w, h, list(kids)

    def translate_coords(self, src, x, y):
        lx, ly = x - self.x, y - self.y           # root -> this window
        child = next((k for k in self.kids if k.x <= x < k.x + k.w and k.y <= y < k.y + k.h), None)
        return types.SimpleNamespace(child=child if child else 0, x=lx, y=ly)


def test_xpost_deepest_child_and_local_point():
    button = FakeWin(3, 120, 130, 50, 20)
    panel = FakeWin(2, 100, 100, 200, 200, [button])
    top = FakeWin(1, 100, 100, 400, 300, [panel])
    d = types.SimpleNamespace(screen=lambda: types.SimpleNamespace(root=FakeWin(0, 0, 0, 9999, 9999)))
    target, local = xpost.deepest_child(d, top, 125, 135)
    assert target is button and local == (5, 5)
    target, local = xpost.deepest_child(d, top, 450, 350)
    assert target is top and local == (350, 250)
    # A child given as a bare id (python-xlib can answer either way).
    ids = {7: FakeWin(7, 0, 0, 10, 10)}
    bare = FakeWin(6, 0, 0, 100, 100)
    bare.translate_coords = lambda src, x, y: types.SimpleNamespace(child=7, x=x, y=y)
    d.create_resource_object = lambda kind, wid: ids[wid]
    target, _ = xpost.deepest_child(d, bare, 1, 1)
    assert target is ids[7]


def test_input_post_is_registered_on_linux_desktops():
    from musegadget import executor
    assert "input.post" in executor.command_specs(False, desktop=True)
    assert executor.handlers(False, desktop=True)["input.post"] is xpost.post


def test_xpost_enter_and_focus_events_come_before_input():
    """Tk and Xt act on a click only over a widget the pointer entered, and drop keys
    while they think they have no focus: those events are sent first (real input untouched)."""
    pytest.importorskip("Xlib")
    from Xlib import X
    d = types.SimpleNamespace(screen=lambda: types.SimpleNamespace(root=1))
    enter = xpost._crossing_event(d, 2, (5, 6), (105, 106))
    assert enter.type == X.EnterNotify and (enter.event_x, enter.root_x) == (5, 105)
    focus = xpost._focus_event(2)
    assert focus.type == X.FocusIn and focus.detail == X.NotifyNonlinear
