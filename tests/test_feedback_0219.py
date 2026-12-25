"""2026-12-19 field feedback: keys as a list, app.start's window, browser.start
reasons, rollback details, failed-command reasons in the status snapshot."""

import json
import socket
import subprocess
import sys

import pytest

from musegadget import apps, browser, control, focusguard, update_helper, updater


# --- input.keyboard keys ----------------------------------------------------

def test_keys_take_a_string_a_comma_list_or_a_list():
    kp = focusguard.key_presses
    assert kp("ctrl+s") == ["ctrl+s"]
    assert kp("ctrl+a, delete") == ["ctrl+a", "delete"]
    assert kp(["ctrl+a", "delete"]) == ["ctrl+a", "delete"]
    assert kp(["ctrl", "s"]) == ["ctrl+s"]                  # modifiers then a key: one combo
    assert kp(["ctrl", "shift", "esc"]) == ["ctrl+shift+esc"]
    assert kp(["enter", "enter"]) == ["enter", "enter"]
    assert kp(",") == [","] and kp("ctrl+,") == ["ctrl+,"]  # the comma key itself
    for bad in ("", [], [""], [1], 5, None):
        with pytest.raises(focusguard.KeysError, match='"ctrl\\+a, delete"'):
            kp(bad)
    assert focusguard.any_switches(["ctrl+a", "win+r"]) and not focusguard.any_switches(["ctrl+a"])


def test_windows_keyboard_presses_each_combo_and_errors_show_the_format(monkeypatch):
    from musegadget import raw_input
    from musegadget.platforms.windows import uia
    monkeypatch.setattr(raw_input, "_require_windows", lambda: None)
    pressed = []
    monkeypatch.setattr(uia, "_press_keys", pressed.append)
    monkeypatch.setattr(uia, "release_modifiers", lambda: [])
    monkeypatch.setattr(raw_input.time, "sleep", lambda s: None)
    monkeypatch.setattr(raw_input, "_add_foreground", lambda result: result.update(foreground={"title": "a.txt - 记事本"}))
    out = raw_input.keyboard({"keys": ["ctrl", "a"], "check_foreground": False})
    assert out["pressed"] == "ctrl+a" and pressed == [uia.parse_key_combo("ctrl+a")]
    out = raw_input.keyboard({"keys": "ctrl+a, delete", "check_foreground": False})
    assert out["pressed"] == ["ctrl+a", "delete"] and len(pressed) == 3
    assert out["foreground"]["title"] == "a.txt - 记事本"
    with pytest.raises(raw_input.InputError, match="unknown key name.*ctrl\\+a, delete"):
        raw_input.keyboard({"keys": ["ctrl+a", "nosuchkey"], "check_foreground": False})
    assert len(pressed) == 3                                # nothing pressed when one is wrong
    with pytest.raises(raw_input.InputError, match="list like"):
        raw_input.keyboard({"keys": {"k": 1}, "check_foreground": False})


# --- app.start ----------------------------------------------------------------

def test_app_start_helpers():
    assert apps.exe_stem("notepad") == "notepad"
    assert apps.exe_stem(r"C:\Windows\System32\notepad.exe") == "notepad"
    assert apps.exe_stem(r"C:\notes\todo.txt") == "" and apps.exe_stem("https://x.org") == ""
    assert apps.opened_file("notepad", r'"C:\a b\todo.txt"') == "todo.txt"
    assert apps.opened_file(r"C:\notes\todo.txt", "") == "todo.txt"
    assert apps.opened_file("notepad", "") == ""
    assert apps.title_note("todo.txt - 记事本", "todo.txt", True) == ""
    assert "not 'todo.txt'" in apps.title_note("uninstall-autostart.ps1 - 记事本", "todo.txt", True)
    assert apps.title_note("无标题 - 记事本", "", True) == ""
    assert "already loaded" in apps.title_note("uninstall-autostart.ps1 - 记事本", "", True)
    assert "existing window" in apps.title_note("uninstall-autostart.ps1 - 记事本", "", False)


def _win(hwnd, title, exe="Notepad.exe", pid=10):
    return {"hwnd": hwnd, "title": title, "exe": exe, "pid": pid, "state": "normal", "rect": None}


def test_pick_window_new_or_brought_forward():
    windows = [_win(1, "a - 记事本"), _win(2, "b - 记事本"), _win(3, "Chrome", "chrome.exe", 20)]
    w, new = apps.pick_window({1, 3}, windows, "notepad", 0, front=2, front_before=3)
    assert w["hwnd"] == 2 and new
    w, new = apps.pick_window({1, 2, 3}, windows, "notepad", 0, front=1, front_before=3)
    assert w["hwnd"] == 1 and not new                       # an existing one came forward
    assert apps.pick_window({1, 2, 3}, windows, "notepad", 0, front=3, front_before=3) == (None, False)


def test_app_start_reports_the_window_in_front(monkeypatch):
    listed = [[_win(1, "old - 记事本")], [_win(1, "old - 记事本"), _win(5, "uninstall-autostart.ps1 - 记事本")]]
    calls = {"n": 0}

    def list_windows():
        calls["n"] += 1
        return listed[0] if calls["n"] == 1 else listed[1]
    front = {"hwnd": 1}
    monkeypatch.setattr(apps.winmgr, "list_windows", list_windows)
    monkeypatch.setattr(apps.winmgr, "foreground_info",
                        lambda: next(w for w in listed[1] if w["hwnd"] == front["hwnd"]))
    monkeypatch.setattr(apps.winmgr, "describe", lambda h: next(w for w in listed[1] if w["hwnd"] == h))
    monkeypatch.setattr(apps.winmgr, "focus", lambda w: front.update(hwnd=w["hwnd"]) or w)
    remembered = []
    monkeypatch.setattr(apps.winmgr, "remember_target", remembered.append)

    def launch(name, args):
        return 42
    out = apps.app_start({"name": "notepad"}, launch=launch, sleep=lambda s: None)
    assert out["window"] == {"hwnd": 5, "title": "uninstall-autostart.ps1 - 记事本", "exe": "Notepad.exe",
                             "new_window": True}
    assert out["foreground"]["title"] == "uninstall-autostart.ps1 - 记事本" and remembered == [5]
    assert "already loaded" in out["note"]
    with pytest.raises(apps.AppError, match="name is required"):
        apps.app_start({"name": " "}, launch=launch)


# --- browser.start reasons ----------------------------------------------------

def test_browser_start_says_why(monkeypatch, tmp_path):
    monkeypatch.setattr(browser, "LINUX", False)    # Windows wording
    monkeypatch.setattr(browser.config, "state_dir", lambda: tmp_path)
    monkeypatch.setattr(browser.shutil, "which", lambda name: None)
    with pytest.raises(browser.BrowserError, match="^not_installed: chrome is not installed .*browser=edge"):
        browser.find_browser("chrome", exists=lambda p: False)
    monkeypatch.setattr(browser, "find_browser", lambda which: ("chrome", "C:/chrome.exe"))
    # Something that is not a browser holds the port.
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen()
    port = server.getsockname()[1]
    monkeypatch.setattr(browser, "port_owner", lambda p: "python.exe (pid 99)")
    try:
        with pytest.raises(browser.BrowserError, match=f"^port_in_use: port {port} is taken by python.exe"):
            browser.start({"port": port}, spawn=lambda a: pytest.fail("launched"), sleep=lambda s: None)
    finally:
        server.close()
    free = port
    # The profile is open in a browser without the port.
    monkeypatch.setattr(browser, "profile_in_use", lambda profile: True)
    with pytest.raises(browser.BrowserError, match="^profile_in_use: chrome is already running on profile 'muse'"):
        browser.start({"port": free}, spawn=lambda a: pytest.fail("launched"), sleep=lambda s: None)
    # The browser exits at once with an error.
    monkeypatch.setattr(browser, "profile_in_use", lambda profile: False)

    class Dead:
        def poll(self):
            return 3
    with pytest.raises(browser.BrowserError, match="^launch_failed: chrome exited with code 3"):
        browser.start({"port": free}, spawn=lambda a: Dead(), sleep=lambda s: None)

    def missing(args):
        raise FileNotFoundError(2, "not found")
    with pytest.raises(browser.BrowserError, match="^launch_failed: could not start"):
        browser.start({"port": free}, spawn=missing, sleep=lambda s: None)


@pytest.mark.skipif(sys.platform == "win32", reason="SingletonLock is the Linux/mac profile lock")
def test_profile_lock_on_linux(tmp_path):
    import os
    assert not browser.profile_in_use(tmp_path)
    os.symlink(f"host-{os.getpid()}", tmp_path / "SingletonLock")
    assert browser.profile_in_use(tmp_path)


# --- failed command reasons ---------------------------------------------------

def test_failed_command_keeps_its_reason():
    control.register("main", primary=True)
    try:
        control.record_command("main", "browser.start", False, 0, "not_installed: chrome is not installed " + "x" * 400)
        control.record_command("main", "screen.ocr", True, 120, "ignored")
        recent = control._recent["main"]
        assert "error" not in recent[0]
        assert recent[1]["error"].startswith("not_installed:") and len(recent[1]["error"]) <= control.ERROR_CHARS
    finally:
        control._recent.clear()


# --- rollback details ---------------------------------------------------------

def test_rollback_keeps_exit_code_and_log_tail(tmp_path, monkeypatch):
    program, backup = tmp_path / "p", tmp_path / "b"
    program.mkdir()
    backup.mkdir()
    log = tmp_path / "windaemon.log"
    log.write_text("\n".join(f"[10:00:{i:02d}] windaemon: line {i}" for i in range(40))
                   + "\n[10:01:00] windaemon: ModuleNotFoundError: No module named 'rapidocr'\n",
                   encoding="utf-8")
    state_file = tmp_path / "update.json"
    update_helper.write(state_file, {"state": "pending", "old_pid": 0, "program_dir": str(program),
                                     "backup_dir": str(backup), "created": [], "argv": ["x"],
                                     "from": "0.2.6", "to": "0.2.7", "confirm_s": 600,
                                     "log_file": str(log)})

    class Exited:
        def poll(self):
            return 1

    def launch(state):
        update_helper._started = Exited()
        if state.get("state") == "pending":
            s = update_helper.read(state_file)
            s["started_pid"] = 1234
            update_helper.write(state_file, s)
        return "process"
    monkeypatch.setattr(update_helper, "launch", launch)
    monkeypatch.setattr(update_helper, "kill", lambda pid: None)
    monkeypatch.setattr(update_helper, "alive", lambda pid: False)
    monkeypatch.setattr(update_helper, "DEAD_GRACE_S", 0)
    assert update_helper.run(state_file, sleep=lambda s: None) == "rolled_back"
    rollback = update_helper.read(state_file)["rollback"]
    assert rollback["kind"] == "exited" and rollback["exit_code"] == 1
    assert rollback["from"] == "0.2.6" and rollback["to"] == "0.2.7"
    assert rollback["log_tail"][-1].endswith("No module named 'rapidocr'")
    assert len(rollback["log_tail"]) == update_helper.LOG_TAIL_LINES


def test_health_shows_last_rollback_even_after_a_retry_worked(tmp_path, monkeypatch):
    monkeypatch.setattr(updater.config, "state_dir", lambda: tmp_path)
    assert updater.health() == {"last_update": {}, "last_rollback": {}}
    updater._write_state({"state": "confirmed", "from": "0.2.6", "to": "0.2.7", "reported": True})
    assert updater.health()["last_rollback"] == {}
    failed = {"kind": "timeout", "reason": "the new version did not connect to Muse in time",
              "from": "0.2.6", "to": "0.2.7", "log_tail": ["[x] proxy probe failed"]}
    updater._write_state({"state": "rolled_back", "from": "0.2.6", "to": "0.2.7",
                          "reason": failed["reason"], "rollback": failed, "reported": True})
    assert updater.health()["last_rollback"]["kind"] == "timeout"
    # The next update carries it, so after a working retry health still says why the first failed.
    assert updater.last_rollback(updater.read_state()) == failed
    updater._write_state({"state": "confirmed", "from": "0.2.6", "to": "0.2.7",
                          "previous_rollback": updater.last_rollback(updater.read_state())})
    health = updater.health()
    assert health["last_update"]["state"] == "confirmed" and health["last_rollback"] == failed


def test_port_owner_names_the_listening_process_through_psutil():
    pytest.importorskip("psutil")
    import os
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen()
    try:
        owner = browser.port_owner(server.getsockname()[1])
    finally:
        server.close()
    assert owner.endswith(f"(pid {os.getpid()})") and owner.split(" ")[0].startswith("python")


def test_health_reports_the_daemon_process():
    pytest.importorskip("psutil")
    from musegadget import executor
    me = executor.daemon_process()
    assert me["pid"] > 0 and me["rss_mb"] > 0 and me["threads"] >= 1
