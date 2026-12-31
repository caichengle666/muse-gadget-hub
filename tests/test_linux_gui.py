"""Linux control window (linux/app): the root helper's actions, its JSON-lines session,
pairing through a stand-in winpair, and the window's pure logic. No GTK needed; the
widget smoke test runs only where PyGObject and a display (or xvfb-run) are present."""
from __future__ import annotations

import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / "linux" / "app"
TOKEN = "mgst_" + "a" * 43
TOKEN2 = "mgst_" + "b" * 43
PAIRING = {"node_id": "gadget-abc123", "access_token": "x", "refresh_token": "y", "token_type": "device",
           "access_token_saved_at": 100}


def _load(name: str, file: str):
    if str(APP) not in sys.path:
        sys.path.insert(0, str(APP))
    spec = importlib.util.spec_from_file_location(name, APP / file)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


gs = _load("linux_gui_state", "gui_state.py")
helper = _load("linux_gui_helper", "helper.py")
client_mod = _load("linux_gui_client", "gui_client.py")


@pytest.fixture
def state(tmp_path, monkeypatch):
    root = tmp_path / "state"
    root.mkdir()
    monkeypatch.setenv("MUSEGADGET_STATE_DIR", str(root))
    monkeypatch.setenv("MUSEGADGET_UNIT_FILE", str(tmp_path / "muse-gadget.service"))
    monkeypatch.setattr(helper, "daemon_pids", lambda *a, **k: [])
    from musegadget import options
    options.reset_for_tests()
    return root


# --- layout and separation -------------------------------------------------------------------

def test_linux_gui_lives_in_its_own_folder_and_never_imports_macos():
    for path in APP.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert "macos" not in text.replace("macos/app/dashboard_state.py", "").replace("macos/", ""), path
        assert "import dashboard_state" not in text and "from macos" not in text, path
    # the window itself imports nothing from musegadget (it runs as the desktop user)
    main = (APP / "main.py").read_text(encoding="utf-8")
    assert "from musegadget" not in main and "import musegadget" not in main
    assert "from musegadget" not in (APP / "gui_state.py").read_text(encoding="utf-8")
    assert (ROOT / "linux" / "muse-gadget-gui.sh").is_file()
    assert (ROOT / "linux" / "muse-gadget.desktop").is_file()


def test_launcher_and_desktop_entry():
    sh = (ROOT / "linux" / "muse-gadget-gui.sh").read_text(encoding="utf-8")
    assert "--system-site-packages" in sh and "linux/app/main.py" in sh
    assert "python3-gi" in sh and "python3-gobject" in sh
    desktop = (ROOT / "linux" / "muse-gadget.desktop").read_text(encoding="utf-8")
    assert "[Desktop Entry]" in desktop and "Exec=" in desktop and "muse-gadget-gui.sh" in desktop
    if shutil.which("bash"):
        assert subprocess.run(["bash", "-n", str(ROOT / "linux" / "muse-gadget-gui.sh")]).returncode == 0


def test_release_zip_has_linux_gui_and_windows_zip_does_not(tmp_path):
    spec = importlib.util.spec_from_file_location("mr_linux_gui", ROOT / "tools" / "make_release.py")
    mr = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mr)
    if not (ROOT / ".git").exists() or "linux/app/main.py" not in mr.tracked():
        pytest.skip("linux/ not committed yet")
    import zipfile
    mr.build(tmp_path, None, None, require_extras=False)
    zips = {p.name: p for p in tmp_path.glob("*.zip")}
    lin = zipfile.ZipFile(zips["muse-gadget-linux.zip"]).namelist()
    win = zipfile.ZipFile(zips["muse-gadget-windows.zip"]).namelist()
    assert "linux/app/main.py" in lin and "linux/app/helper.py" in lin and "linux/muse-gadget-gui.sh" in lin
    assert not any(n.startswith("linux/") for n in win)


# --- pure logic ---------------------------------------------------------------------------------

def test_account_lines_and_tags():
    assert gs.format_account("main", "小弟1", "书房") == "小弟1（main） · 书房"
    assert gs.format_account("dev1", "dev1", "") == "dev1"
    line = gs.account_line({"name": "dev2", "label": "dev2", "note": "", "state": "unfinished"})
    assert line == "dev2 · 只有 SDK token，还没配对"
    line = gs.account_line({"name": "dev2", "label": "dev2", "note": "旧", "state": "unfinished"})
    assert line == "dev2 · 旧 · 只有 SDK token，还没配对"
    acc = {"name": "main", "state": "paired", "primary": True, "connected": True}
    assert gs.account_tags(acc, True) == ["主账号", "在线"]
    assert gs.account_tags(acc, False) == ["主账号"]


def test_forms_validation():
    assert gs.check_pair_form(True, "main", TOKEN, False, []) .startswith("账号名称")
    assert "已经有叫 dev1" in gs.check_pair_form(True, "dev1", TOKEN, False, ["dev1"])
    assert gs.check_pair_form(False, "", "", False, []) == "请填写 SDK token。"
    assert gs.check_pair_form(False, "", "", True, []) == ""
    assert "格式不对" in gs.check_pair_form(False, "", "mgst_short", False, [])
    assert gs.check_note("x" * 33)[1] and not gs.check_note(" 书房 ")[1] and gs.check_note(" 书房 ")[0] == "书房"
    assert gs.check_device("书房电脑", "my-pc", "Study PC") == ""
    assert gs.check_device("", "My_PC", "") and gs.check_device("", "", "中文")
    assert gs.check_relay("https://x.com")[1] and gs.check_relay("Relay.Example.com:8443") == ("relay.example.com:8443", "")
    assert gs.check_relay("api.muse.ai")[1]
    assert gs.check_proxy_text("ftp://a:1") and gs.check_proxy_text("socks5://u:p@h:1\n# c\nhttp://h:2") == ""


def test_paste_parts():
    j, t, e = gs.paste_parts(json.dumps(PAIRING) + "\n" + TOKEN)
    assert json.loads(j)["node_id"] == "gadget-abc123" and t == TOKEN and not e
    assert gs.paste_parts(TOKEN + " " + TOKEN2)[2].startswith("粘贴了不止一个")
    assert "格式不对" in gs.paste_parts("mgst_abc")[2]
    assert gs.paste_parts("hello")[2].startswith("没有找到")


def test_pair_phases_from_winpair_lines():
    p, name = gs.phase_from_line("Open the Muse app > Add Device and tap MG-1A2B. Setup window: 600s. Ctrl+C to stop.", "starting")
    assert (p, name) == ("waiting", "MG-1A2B")
    assert gs.phase_from_line("*** Pairing confirm required: press Enter on this PC to confirm (physical press).", "waiting")[0] == "confirm"
    assert gs.phase_from_line("*** press confirmed", "confirm")[0] == "confirming"
    assert gs.phase_from_line("PAIRED. node_id=gadget-abc123", "confirming")[0] == "paired"
    assert gs.phase_from_line("[12:00:00] x: heartbeat", "waiting")[0] == "waiting"
    assert gs.pair_status("confirm") == "手机已请求确认：点“确认配对”。"
    assert gs.pair_status("", "x") == "配对失败：x"
    assert "蓝牙适配器" in gs.pair_failure_text(["no Bluetooth adapter: pair through another machine's radio with --bridge"])
    assert "到时间" in gs.pair_failure_text(["Setup window closed without pairing. Check x", ""])


def test_status_lines():
    assert gs.status_line({"accounts": []})[0].startswith("未配对")
    acc = [{"name": "main", "state": "paired", "connected": True, "primary": True, "label": "小狗", "note": ""}]
    assert gs.status_line({"accounts": acc, "daemon": {"running": False}})[0] == "守护进程未运行"
    assert gs.status_line({"accounts": acc, "daemon": {"running": True, "fresh": True}}) == ("运行中 · 1/1 个账号在线", "success")
    assert gs.primary_text({"accounts": acc}) == "小狗（main）"
    assert gs.autostart_line({"daemon": {"unit_installed": True, "enabled": "enabled"}}) == "开机自启：已安装（enabled）"
    assert gs.proxy_label("socks5://u:secret@h:1") == "socks5://h:1"
    assert "secret" not in gs.network_text({"network": {"proxies": ["http://u:secret@h:1", "http://h:2"], "relay": ""}})


def test_permission_rows(tmp_path):
    (tmp_path / "dev").mkdir()
    (tmp_path / "dev" / "video0").touch()
    (tmp_path / "snd").mkdir()
    (tmp_path / "snd" / "pcmC0D0c").touch()
    (tmp_path / "snd" / "pcmC0D0p").touch()
    (tmp_path / "bt").mkdir()
    (tmp_path / "bt" / "hci0").mkdir()
    cams = gs.camera_devices(str(tmp_path / "dev"))
    mics = gs.capture_devices(str(tmp_path / "snd"))
    bts = gs.bluetooth_adapters(str(tmp_path / "bt"))
    assert len(cams) == 1 and len(mics) == 1 and bts == ["hci0"]
    rows = gs.permission_rows(cams, mics, bts)
    assert [r[0] for r in rows] == ["camera", "microphone", "bluetooth"]
    assert all(r[4] == "green" for r in rows)
    rows = gs.permission_rows([], [], [])
    assert rows[2][4] == "red" and "没有蓝牙适配器" in rows[2][3]
    assert "Linux 没有系统的摄像头 / 麦克风授权弹窗" in gs.MEDIA_NOTE and gs.MEDIA_SWITCH_LABEL == "允许 Muse 使用"


def test_needs_root_and_helper_command(tmp_path):
    assert not gs.needs_root(tmp_path, euid=0)
    assert not gs.needs_root(tmp_path, euid=1000)            # writable here
    assert not gs.needs_root(tmp_path / "new", euid=1000)    # parent writable
    cmd = gs.helper_command(ROOT, tmp_path, "/venv/python", True, pkexec="/usr/bin/pkexec")
    assert cmd[:2] == ["/usr/bin/pkexec", "/venv/python"] and cmd[2].endswith("linux/app/helper.py")
    assert cmd[3:] == ["serve", "--state-dir", str(tmp_path)]
    assert gs.helper_command(ROOT, tmp_path, "py", False)[0] == "py"
    assert "没有授权" in gs.helper_exit_text(126)


def test_export_names_and_private_write(tmp_path):
    assert gs.export_names("main") == {"pairing": "pairing.json", "token": "sdk_token.txt"}
    assert gs.export_names("dev1")["token"] == "sdk_token-dev1.txt"
    p = tmp_path / "x.json"
    gs.write_private(p, "secret")
    assert p.read_text() == "secret" and (p.stat().st_mode & 0o777) == 0o600


# --- helper actions ------------------------------------------------------------------------------

def test_status_empty_and_with_accounts(state):
    st = helper.status()
    assert st["accounts"] == [] and st["daemon"]["running"] is False and st["options"]["camera.enabled"] is False
    assert st["state_dir"] == str(state)
    (state / "pairing.json").write_text(json.dumps(PAIRING))
    d = state / "accounts" / "dev1"
    d.mkdir(parents=True)
    (d / "sdk_token").write_text(TOKEN)
    st = helper.status()
    assert [(a["name"], a["state"], a["primary"]) for a in st["accounts"]] == [("main", "paired", True),
                                                                                ("dev1", "unfinished", False)]
    assert "access_token" not in json.dumps(st) and TOKEN not in json.dumps(st)


def test_add_paste_pairing_and_token(state):
    r = helper.add_account("main", json.dumps(PAIRING) + "\n" + TOKEN)
    assert r["pairing"] and r["token"] and not r["restarted"]
    assert (state / "pairing.json").is_file() and (state / "sdk_token").read_text().strip() == TOKEN
    # a second add never lands on a paired account
    assert "error" in helper.add_account("main", json.dumps(PAIRING))
    assert helper.add_account("dev1", TOKEN2) == {"account": "dev1", "pairing": False, "token": True, "restarted": False}
    assert helper.status()["accounts"][1]["state"] == "unfinished"
    assert helper.add_account("Bad Name", TOKEN)["error"].startswith("账号名称")
    assert "没有找到" in helper.add_account("dev3", "garbage")["error"]
    assert not (state / "accounts" / "dev3").exists()
    assert helper.suggest_name()["name"] == "dev2"


def test_manage_actions(state):
    helper.add_account("main", json.dumps(PAIRING))
    other = dict(PAIRING, node_id="gadget-def456", refresh_token="z", pairing_id="p2")
    helper.add_account("dev1", json.dumps(other))
    assert helper.set_primary("dev1") == {"ok": True}
    assert (state / "primary.txt").read_text().strip() == "dev1"
    assert "error" in helper.set_primary("nobody")
    assert helper.set_note("dev1", "书房")["note"] == "书房"
    assert "error" in helper.set_note("dev1", "x" * 40)
    assert helper.set_token("dev1", TOKEN) == {"ok": True}
    assert "error" in helper.set_token("dev1", "nope")
    exp = helper.export_account("dev1")
    assert json.loads(exp["pairing"])["node_id"] == "gadget-def456" and exp["token"].strip() == TOKEN
    # replace: only a pairing, confirmed in the window
    third = dict(PAIRING, node_id="gadget-aaa111", refresh_token="w", pairing_id="p3")
    assert helper.replace_pairing("dev1", json.dumps(third))["ok"]
    assert json.loads((state / "accounts" / "dev1" / "pairing.json").read_text())["node_id"] == "gadget-aaa111"
    assert "error" in helper.replace_pairing("dev1", TOKEN)
    assert helper.forget_account("dev1")["ok"]
    assert not (state / "accounts" / "dev1" / "pairing.json").exists()
    r = helper.delete_account("dev1")
    assert r["ok"] and not (state / "accounts" / "dev1").exists()
    assert "error" in helper.export_account("dev1")


def test_device_option_network(state, tmp_path, monkeypatch):
    assert helper.set_device("书房电脑", "my-pc", "Study PC")["ok"]
    assert json.loads((state / "device.json").read_text()) == {"display_name": "书房电脑", "model_id": "my-pc",
                                                                 "model_name": "Study PC"}
    assert helper.set_device("", "", "")["ok"]
    assert json.loads((state / "device.json").read_text()) == {}
    assert "error" in helper.set_device("", "BAD ID", "")
    assert helper.set_option("camera.enabled", True) == {"ok": True, "value": True}
    assert json.loads((state / "options.json").read_text())["camera.enabled"] is True
    assert "error" in helper.set_option("nope", True) and "error" in helper.set_option("mouse.smooth", "yes")
    prog = tmp_path / "prog"
    prog.mkdir()
    monkeypatch.setattr(helper, "PROGRAM", prog)
    assert helper.set_network("socks5://u:p@h:1080\n", "relay.example.com")["ok"]
    assert (prog / "proxy.txt").read_text() == "socks5://u:p@h:1080\n"
    assert (prog / "relay.txt").read_text() == "relay.example.com\n"
    assert helper.status()["network"] == {"proxies": ["socks5://u:p@h:1080"], "relay": "relay.example.com"}
    assert helper.set_network("", "")["ok"] and not (prog / "relay.txt").exists() and not (prog / "proxy.txt").exists()
    assert "error" in helper.set_network("", "https://x")


def test_logs(state):
    assert helper.log_tail()["missing"]
    (state / "windaemon.log").write_text("".join(f"line {i}\n" for i in range(500)))
    (state / "windaemon.log.1").write_text("old")
    r = helper.log_tail(10)
    assert r["text"].splitlines() == [f"line {i}" for i in range(490, 500)]
    assert helper.log_clear()["ok"]
    assert (state / "windaemon.log").read_text() == "" and not (state / "windaemon.log.1").exists()


def test_autostart_unit_file(state, monkeypatch):
    calls = []
    monkeypatch.setattr(helper, "_systemctl", lambda *a, **k: calls.append(a) or subprocess.CompletedProcess(a, 0, "", ""))
    r = helper.install_autostart()
    assert r["ok"], r
    text = helper.unit_file().read_text()
    assert "--no-token-prompt" in text and f"MUSEGADGET_STATE_DIR={state}" in text and "KillMode=process" in text
    assert ("enable", "--now", "muse-gadget.service") in calls
    assert helper.unit_state()["unit_installed"]
    assert helper.uninstall_autostart()["ok"] and not helper.unit_file().exists()
    assert ("disable", "--now", "muse-gadget.service") in calls


def test_unit_text_matches_the_menu():
    sh = (ROOT / "muse-gadget.sh").read_text(encoding="utf-8")
    block = sh.split("<<EOF\n", 1)[1].split("\nEOF", 1)[0]
    mine = helper.UNIT_TEXT.format(py="$PY", daemon="$DAEMON", here="$HERE", state="$STATE")
    assert mine.strip() == block.strip()


def test_daemon_pids_from_proc(tmp_path):
    proc = tmp_path / "proc"
    for pid, argv in ((101, ["/v/python", str(helper.DAEMON), "--no-token-prompt"]), (102, ["bash"]),
                      (103, ["python", "/other/windaemon.py"])):
        (proc / str(pid)).mkdir(parents=True)
        (proc / str(pid) / "cmdline").write_bytes(b"\0".join(a.encode() for a in argv) + b"\0")
    assert helper.daemon_pids(str(proc)) == [101]


# --- pairing ---------------------------------------------------------------------------------

FAKE_WINPAIR = r'''
import sys, time, json, os
state = sys.argv[1]
mode = sys.argv[2]
print("[00:00:00] winpair: state dir: " + state, flush=True)
print("\nOpen the Muse app > Add Device and tap MG-1A2B. Setup window: 600s. Ctrl+C to stop.\n", flush=True)
if mode == "fail":
    print("\nSetup window closed without pairing. Check x; common causes", flush=True)
    sys.exit(1)
if mode == "hang":
    try:
        time.sleep(60)
    except KeyboardInterrupt:
        print("\nstopped by user", flush=True)
        sys.exit(130)
print("\n*** Pairing confirm required: press Enter on this PC to confirm (physical press).", flush=True)
sys.stdin.readline()
print("*** press confirmed", flush=True)
os.makedirs(state, exist_ok=True)
open(os.path.join(state, "pairing.json"), "w").write(json.dumps(%r))
print("\nPAIRED. node_id=gadget-abc123", flush=True)
''' % PAIRING


def _pair(state, tmp_path, account, mode, token=TOKEN, confirm=False, cancel=False):
    script = tmp_path / "fake_winpair.py"
    script.write_text(FAKE_WINPAIR)
    target = state if account == "main" else state / "accounts" / account
    events, done = [], threading.Event()

    def emit(e):
        events.append(e)
        if e.get("event") == "pair_done":
            done.set()
    p = helper.Pairing(emit)
    r = p.start(account, token, start_after=False, argv=[sys.executable, "-u", str(script), str(target), mode])
    if "error" in r:
        return r, events, p
    deadline = time.time() + 20
    while confirm and p.phase != "confirm" and time.time() < deadline:
        time.sleep(0.05)
    if confirm:
        assert p.confirm() == {"ok": True}
    if cancel:
        while p.phase != "waiting" and time.time() < deadline:
            time.sleep(0.05)
        p.cancel()
    assert done.wait(20)
    return r, events, p


def test_pairing_confirm_success(state, tmp_path):
    r, events, p = _pair(state, tmp_path, "dev1", "ok", confirm=True)
    assert r == {"ok": True, "account": "dev1"}
    phases = [e["phase"] for e in events if e["event"] == "pair"]
    assert "waiting" in phases and "confirm" in phases and phases[-1] == "paired"
    assert any(e.get("name") == "MG-1A2B" for e in events)
    final = events[-1]
    assert final["result"] == "paired" and not final["removed"]
    assert (state / "accounts" / "dev1" / "sdk_token").read_text().strip() == TOKEN
    assert "error" in p.start("dev1", TOKEN)                 # paired now: forget first


def test_failed_pairing_removes_the_folder_it_made(state, tmp_path):
    _r, events, _p = _pair(state, tmp_path, "dev2", "fail")
    final = events[-1]
    assert final["result"] == "failed" and final["removed"] and "到时间" in final["text"]
    assert not (state / "accounts" / "dev2").exists()


def test_cancelled_pairing_removes_the_folder_it_made(state, tmp_path):
    _r, events, _p = _pair(state, tmp_path, "dev3", "hang", cancel=True)
    final = events[-1]
    assert final["result"] == "cancelled" and final["removed"]
    assert not (state / "accounts" / "dev3").exists()


def test_failed_pairing_keeps_an_unfinished_account_and_main(state, tmp_path):
    helper.add_account("main", TOKEN)                         # main: token only
    _r, events, _p = _pair(state, tmp_path, "main", "fail", token="")
    assert events[-1]["result"] == "failed" and not events[-1]["removed"]
    assert (state / "sdk_token").is_file()
    d = state / "accounts" / "dev4"
    d.mkdir(parents=True)
    (d / "sdk_token").write_text(TOKEN)
    _r, events, _p = _pair(state, tmp_path, "dev4", "fail", token="")
    assert not events[-1]["removed"] and d.is_dir()


def test_pairing_needs_a_token(state, tmp_path):
    r, _e, _p = _pair(state, tmp_path, "dev5", "ok", token="")
    assert r == {"error": "请填写 SDK token。"} and not (state / "accounts" / "dev5").exists()
    r, _e, _p = _pair(state, tmp_path, "dev5", "ok", token="mgst_bad")
    assert "格式不对" in r["error"]
    assert helper.Pairing(lambda e: None).confirm()["error"]


# --- the JSON-lines session (what the window talks to) -------------------------------------

def test_serve_session_over_pipes(state, tmp_path):
    env = dict(os.environ, MUSEGADGET_STATE_DIR=str(state), MUSEGADGET_UNIT_FILE=str(tmp_path / "u.service"))
    proc = subprocess.Popen([sys.executable, str(APP / "helper.py"), "serve", "--state-dir", str(state)],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=env)
    got = {}
    ready = threading.Event()
    lock = threading.Lock()

    def dispatch(fn, *args):
        with lock:
            fn(*args)
    c = client_mod.HelperClient(["unused"], dispatch, on_event=lambda e: e.get("event") == "ready" and ready.set())
    c.proc = proc
    threading.Thread(target=c._read, daemon=True).start()
    assert ready.wait(20)
    events = {k: threading.Event() for k in ("status", "add", "bad", "status2")}

    def keep(key):
        def cb(r):
            got[key] = r
            events[key].set()
        return cb
    c.call("status", {}, keep("status"))
    c.call("add", {"name": "main", "text": json.dumps(PAIRING)}, keep("add"))
    c.call("nope", {}, keep("bad"))
    for k in ("status", "add", "bad"):
        assert events[k].wait(20), k
    assert got["add"]["pairing"] and got["bad"]["error"].startswith("unknown action")
    c.call("status", {}, keep("status2"))
    assert events["status2"].wait(20)
    assert got["status2"]["accounts"][0]["name"] == "main"
    c.close()
    assert proc.wait(10) == 0
    assert not c.call("status", {}, lambda r: got.setdefault("dead", r)) and "error" in got["dead"]


def test_call_mode_prints_one_json(state, tmp_path):
    env = dict(os.environ, MUSEGADGET_STATE_DIR=str(state), MUSEGADGET_UNIT_FILE=str(tmp_path / "u.service"))
    r = subprocess.run([sys.executable, str(APP / "helper.py"), "call", "option", "--state-dir", str(state)],
                       input=json.dumps({"key": "microphone.enabled", "value": True}), capture_output=True,
                       text=True, env=env, timeout=60)
    assert r.returncode == 0 and json.loads(r.stdout) == {"ok": True, "value": True}


def test_serve_ends_on_eof_and_handles_bad_lines(state):
    out = io.StringIO()
    inp = io.StringIO("not json\n" + json.dumps({"id": 1, "action": "suggest_name"}) + "\n")
    assert helper.serve(inp, out) == 0
    time.sleep(0.5)
    lines = [json.loads(x) for x in out.getvalue().splitlines()]
    assert lines[0]["event"] == "ready"
    assert any(x.get("event") == "error" for x in lines)


# --- GTK smoke test (only with PyGObject and a display or xvfb-run) -----------------------------

def _gtk_python():
    for py in (sys.executable, "/usr/bin/python3"):
        if py and os.path.exists(py) and subprocess.run(
                [py, "-c", "import gi; gi.require_version('Gtk', '3.0'); from gi.repository import Gtk"],
                capture_output=True).returncode == 0:
            return py
    return None


def test_gtk_window_draws_every_page(tmp_path):
    py = _gtk_python()
    if py is None:
        pytest.skip("PyGObject / GTK 3 not installed")
    prefix = []
    if not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
        if not shutil.which("xvfb-run"):
            pytest.skip("no display and no xvfb-run")
        prefix = ["xvfb-run", "-a"]
    fake = {"state_dir": "/var/lib/muse-gadget", "version": "0.2.21", "build": {"commit": "abc"},
            "hostname": "box", "main_has_token": True,
            "daemon": {"running": True, "pids": [42], "fresh": True, "unit_installed": True, "enabled": "enabled"},
            "accounts": [{"name": "main", "label": "小狗", "note": "书房", "state": "paired", "primary": True,
                          "connected": True},
                         {"name": "dev1", "label": "dev1", "note": "", "state": "unfinished", "primary": False,
                          "connected": False}],
            "options": {"indicator.enabled": True, "camera.enabled": True},
            "device": {}, "network": {"proxies": [], "relay": "relay.example.com"},
            "paths": {"state": "/var/lib/muse-gadget", "log": "/var/lib/muse-gadget/windaemon.log",
                      "program": str(ROOT)}, "log_size": 2048}
    data = tmp_path / "fake.json"
    data.write_text(json.dumps(fake, ensure_ascii=False))
    for page in ("status", "accounts", "run", "perm", "settings", "files"):
        shot = tmp_path / f"{page}.png"
        r = subprocess.run(prefix + [py, str(APP / "main.py"), "--fake-status", str(data), "--page", page,
                                     "--screenshot", str(shot)], capture_output=True, text=True, timeout=60)
        assert r.returncode == 0, r.stderr
        assert shot.is_file() and shot.stat().st_size > 1000
