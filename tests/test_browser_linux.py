"""browser.* on a Linux X11 desktop: finding the browser, the desktop user's
profiles, starting it on the desktop, and naming a port's owner from /proc."""

import os
from pathlib import Path

import pytest

from musegadget import browser, executor
from musegadget.platforms.linux import xsession
from musegadget.browser import BrowserError


@pytest.fixture
def linux(monkeypatch):
    monkeypatch.setattr(browser, "LINUX", True)


def test_finds_linux_browsers_on_path_then_common_paths(linux, monkeypatch):
    on_path = {"chromium-browser": "/usr/local/bin/chromium-browser"}
    which = on_path.get
    assert browser.find_browser_linux(None, exists=lambda p: False, which_fn=which) == \
        ("chromium", "/usr/local/bin/chromium-browser")
    present = {"/opt/google/chrome/chrome", "/opt/brave.com/brave/brave", "/usr/lib/chromium/chromium"}
    nothing = lambda name: None  # noqa: E731
    assert browser.find_browser_linux(None, exists=present.__contains__, which_fn=nothing) == \
        ("chrome", "/opt/google/chrome/chrome")
    assert browser.find_browser_linux("brave", exists=present.__contains__, which_fn=nothing) == \
        ("brave", "/opt/brave.com/brave/brave")
    assert browser.find_browser_linux("chromium", exists=present.__contains__, which_fn=nothing) == \
        ("chromium", "/usr/lib/chromium/chromium")
    assert browser.find_browser_linux("edge", exists=lambda p: False,
                                      which_fn={"microsoft-edge-stable": "/usr/bin/microsoft-edge-stable"}.get) == \
        ("edge", "/usr/bin/microsoft-edge-stable")
    with pytest.raises(BrowserError, match="not_installed: .*google-chrome") as caught:
        browser.find_browser_linux(None, exists=lambda p: False, which_fn=nothing)
    assert caught.value.reason == "not_installed"
    with pytest.raises(BrowserError, match="chrome, edge, chromium or brave"):
        browser.find_browser_linux("firefox", which_fn=nothing)
    # find_browser dispatches to the Linux finder (PATH looked up as shutil.which)
    monkeypatch.setattr(browser.shutil, "which", lambda name: "/usr/bin/google-chrome" if name == "google-chrome" else None)
    assert browser.find_browser("chrome") == ("chrome", "/usr/bin/google-chrome")


def test_windows_names_stay_chrome_and_edge(monkeypatch):
    monkeypatch.setattr(browser, "LINUX", False)
    assert browser.browser_names() == ("chrome", "edge")
    with pytest.raises(BrowserError, match="^browser must be chrome or edge$"):
        browser.user_data_dir("brave")
    assert browser.launch_args("C:/chrome.exe", 9222, Path("p"), None) == [
        "C:/chrome.exe", "--remote-debugging-port=9222", "--user-data-dir=p",
        "--no-first-run", "--no-default-browser-check"]
    assert browser.attach_hint("edge").startswith("open edge://inspect")


def test_attach_reads_the_desktop_users_profiles(linux, tmp_path, monkeypatch):
    home = tmp_path / "alice"
    monkeypatch.setattr(browser, "desktop_user", lambda: (1000, 1000, home))
    name, directory = browser.user_data_dir(None)
    assert (name, directory) == ("chrome", home / ".config" / "google-chrome")
    brave = home / ".config" / "BraveSoftware" / "Brave-Browser"
    brave.mkdir(parents=True)
    (brave / "DevToolsActivePort").write_text("41234\n/devtools/browser/abc\n")
    assert browser.user_data_dir(None) == ("brave", brave)
    assert browser.active_port("brave", brave) == "ws://127.0.0.1:41234/devtools/browser/abc"
    assert browser.user_data_dir("chromium") == ("chromium", home / ".config" / "chromium")
    assert browser.user_data_dir("edge") == ("edge", home / ".config" / "microsoft-edge")
    assert "brave://inspect" in browser.attach_hint("brave")
    with pytest.raises(BrowserError, match="Chromium remote debugging is not on"):
        browser.active_port("chromium", home / ".config" / "chromium")


def test_desktop_user_only_when_root_and_someone_else(linux, monkeypatch):
    monkeypatch.setattr(xsession, "desktop_uid", lambda: 0)
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    assert browser.desktop_user() is None
    assert browser.runs_as_root() is True
    monkeypatch.setattr(xsession, "desktop_uid", lambda: os.getuid() if os.getuid() else 65534)
    user = browser.desktop_user()
    assert user and user[0] in (os.getuid(), 65534)
    assert browser.runs_as_root() is False
    monkeypatch.setattr(os, "geteuid", lambda: 1000)        # not root: run as ourselves
    assert browser.desktop_user() is None and browser.runs_as_root() is False


def test_profile_lives_in_the_desktop_users_home_and_is_theirs(linux, tmp_path, monkeypatch):
    home = tmp_path / "alice"
    home.mkdir()
    monkeypatch.setattr(browser, "desktop_user", lambda: (1000, 1001, home))
    profile = browser.profile_dir("work")
    assert profile == home / ".local" / "share" / "muse-gadget" / "browser-profiles" / "work"
    owned = []
    browser.make_profile(profile, user=(1000, 1001, home), chown=lambda p, u, g: owned.append((p, u, g)))
    assert profile.is_dir()
    assert [p for p, _, _ in owned] == [home / ".local", home / ".local" / "share",
                                       home / ".local" / "share" / "muse-gadget",
                                       home / ".local" / "share" / "muse-gadget" / "browser-profiles",
                                       profile]
    assert {(u, g) for _, u, g in owned} == {(1000, 1001)}
    # not root: the daemon's own state dir, as on Windows
    monkeypatch.setattr(browser, "desktop_user", lambda: None)
    monkeypatch.setattr(browser.config, "state_dir", lambda: tmp_path / "state")
    assert browser.profile_dir(None) == tmp_path / "state" / "browser-profiles" / "muse"


def test_launch_args_on_linux_carry_the_a11y_flag_and_no_sandbox_only_as_root():
    args = browser.launch_args("/usr/bin/chromium", 9222, Path("/p"), "https://a.b", linux=True)
    assert "--force-renderer-accessibility" in args and "--no-sandbox" not in args
    assert args[-1] == "https://a.b"
    root = browser.launch_args("/usr/bin/chromium", 9222, Path("/p"), None, linux=True, as_root=True)
    assert "--no-sandbox" in root


def test_start_spawns_on_the_desktop_with_the_a11y_flag(linux, tmp_path, monkeypatch):
    spawned = []

    class Proc:
        def poll(self):
            return None

    def spawn_desktop(argv, env_extra=None, cwd=None):
        spawned.append(argv)
        monkeypatch.setattr(browser, "version", lambda port: {"webSocketDebuggerUrl": "ws://x"})
        return Proc()

    def no_browser(port):
        raise BrowserError("none")

    monkeypatch.setattr(xsession, "spawn_desktop", spawn_desktop)
    monkeypatch.setattr(browser, "version", no_browser)
    monkeypatch.setattr(browser, "port_state", lambda port: "free")
    monkeypatch.setattr(browser, "find_browser", lambda which: ("chromium", "/usr/bin/chromium"))
    monkeypatch.setattr(browser, "desktop_user", lambda: None)
    monkeypatch.setattr(browser, "runs_as_root", lambda user=None: False)
    monkeypatch.setattr(browser.config, "state_dir", lambda: tmp_path)
    browser._launch({"browser": "chromium"}, 9333, "https://example.org", None, lambda s: None)
    argv = spawned[0]
    assert argv[0] == "/usr/bin/chromium" and "--force-renderer-accessibility" in argv
    assert "--remote-debugging-port=9333" in argv and "--no-sandbox" not in argv
    assert f"--user-data-dir={tmp_path / 'browser-profiles' / 'muse'}" in argv


def test_spawn_errors_become_launch_failed(linux, tmp_path, monkeypatch):
    def broken(argv, env_extra=None, cwd=None):
        raise xsession.XError("no X display")
    monkeypatch.setattr(xsession, "spawn_desktop", broken)
    monkeypatch.setattr(browser, "port_state", lambda port: "free")
    monkeypatch.setattr(browser, "find_browser", lambda which: ("chrome", "/opt/google/chrome/chrome"))
    monkeypatch.setattr(browser, "desktop_user", lambda: None)
    monkeypatch.setattr(browser.config, "state_dir", lambda: tmp_path)
    with pytest.raises(BrowserError, match="launch_failed: could not start .*no X display"):
        browser._launch({}, 9334, None, None, lambda s: None)


def _fake_proc(tmp_path, port, inode="777001", v6=False):
    proc = tmp_path / "proc"
    (proc / "net").mkdir(parents=True)
    header = "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"
    v4 = (header +
          f"   0: 0100007F:{port:04X} 00000000:0000 01 00000000:00000000 00:00000000 00000000  1000        0 555 1\n"
          f"   1: 0100007F:{port + 1:04X} 00000000:0000 0A 00000000:00000000 00:00000000 00000000  1000        0 556 1\n")
    if not v6:
        v4 += f"   2: 0100007F:{port:04X} 00000000:0000 0A 00000000:00000000 00:00000000 00000000  1000        0 {inode} 1\n"
    (proc / "net" / "tcp").write_text(v4)
    six = header
    if v6:
        six += (f"   0: 00000000000000000000000001000000:{port:04X} 00000000000000000000000000000000:0000 0A "
                f"00000000:00000000 00:00000000 00000000  1000        0 {inode} 1\n")
    (proc / "net" / "tcp6").write_text(six)
    for pid, name, links in (("12", "bash", ["socket:[555]", "/dev/null"]),
                             ("345", "chrome", ["/dev/null", f"socket:[{inode}]"])):
        (proc / pid / "fd").mkdir(parents=True)
        (proc / pid / "comm").write_text(name + "\n")
        for n, target in enumerate(links):
            os.symlink(target, proc / pid / "fd" / str(n))
    return str(proc)


def test_proc_port_owner_reads_tcp_and_tcp6(tmp_path):
    proc = _fake_proc(tmp_path, 9222)
    assert browser.proc_port_owner(9222, proc=proc) == "chrome (pid 345)"
    assert browser.proc_port_owner(9300, proc=proc) == ""
    proc6 = _fake_proc(tmp_path / "six", 9223, v6=True)
    assert browser.proc_port_owner(9223, proc=proc6) == "chrome (pid 345)"
    assert browser.proc_port_owner(9222, proc=str(tmp_path / "missing")) == ""


def test_linux_desktop_registers_the_same_browser_commands_as_windows():
    linux = executor.command_specs(False, desktop=True)
    windows = executor.command_specs(True)
    names = {n for n in windows if n.startswith("browser.")}
    assert names == {"browser.start", "browser.tabs", "browser.navigate", "browser.eval",
                     "browser.input", "browser.screenshot", "browser.dialog"}
    for name in names:
        assert linux[name] == windows[name]
    text = repr([linux[n] for n in names])
    assert "C:\\\\" not in text and "LOCALAPPDATA" not in text and "PC (" not in text
    handlers = executor.handlers(False, desktop=True)
    assert all(handlers[n] is browser.OPERATIONS[n] for n in names)
    assert not any(n.startswith("browser.") for n in executor.command_specs(False))
    assert not any(n.startswith("browser.") for n in executor.handlers(False))
