"""The Mac control window: dashboard_state (pure, any system) and dashboard.py drawn
against a fake AppKit, so every page and the main actions run on Linux too."""

from __future__ import annotations

import ast
import json
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from macos.app import dashboard_state as ds  # noqa: E402

TOKEN = "mgst_" + "A" * 43
NOW = 1_800_000_000.0


def _pairing(node: str = "pc-abcdef") -> dict:
    return {"node_id": node, "device_id": "dev-1", "access_token": "x", "refresh_token": "r-" + node,
            "access_token_saved_at": 1}


def _write(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data if isinstance(data, str) else json.dumps(data, ensure_ascii=False), encoding="utf-8")


@pytest.fixture
def home(tmp_path):
    """A state dir with two paired accounts (main, work), a running daemon's status
    files, an AI 对话 log and the program folder with proxy.txt."""
    state, program = tmp_path / "state", tmp_path / "program"
    _write(program / "musegadget" / "__init__.py", '__version__ = "9.8.7"\n')
    _write(state / "pairing.json", _pairing())
    _write(state / "accounts" / "work" / "pairing.json", _pairing("pc-123456"))
    _write(state / "accounts" / "work" / "muse.json", {"muse_name": "小弟"})
    _write(state / "notes.json", {"main": "书房那台"})
    _write(state / "control-status.json", {
        "updated_at": NOW - 2,
        "control": {"holder": "work", "left_s": 12},
        "accounts": [
            {"name": "main", "muse_name": "大哥", "connected": True, "primary": True,
             "recent_commands": [{"command": "screen.capture", "ok": True, "duration_ms": 42}],
             "recent_message": {"from_account": "main", "from_label": "大哥", "to_account": "work",
                                "to_label": "小弟", "time": "2026-12-22T14:30:05+08:00", "ok": True}},
            {"name": "work", "muse_name": "", "connected": False, "primary": False,
             "recent_commands": [{"command": "input.mouse", "ok": False, "duration_ms": 7,
                                  "error": "Accessibility denied"}]},
        ]})
    _write(state / "daemon-status.json", {
        "updated_at": NOW - 1, "pid": 4242, "started_at": NOW - 3725, "version": "9.8.7",
        "hostname": "studio.local", "proxy": "socks5://127.0.0.1:7890", "relay": "relay.example.com",
        "proxies": [{"in_use": True, "latency_ms": 85}]})
    _write(state / "ai-chat.json", {"messages": [
        {"from_account": "work", "to_account": "main", "from_label": "work", "to_label": "main",
         "time": "2026-12-22T14:31:00+08:00", "ok": False, "error": "offline", "text": "第二条", "seq": 20},
        {"from_account": "main", "to_account": "work", "from_label": "main", "to_label": "work",
         "time": "2026-12-22T14:30:05+08:00", "ok": True, "text": "你好\n第二行", "seq": 10},
    ]})
    _write(program / "proxy.txt", "# comment\nsocks5://user:pw@10.0.0.2:1080\nhttp://10.0.0.3:8080 # spare\n")
    return state, program


def _snap(home, **kw):
    state, program = home
    kw.setdefault("daemon_pids", [4242])
    return ds.read_snapshot(state, program, now=NOW, alive=lambda pid: pid == 4242, hostname="mac", **kw)


# --- dashboard_state --------------------------------------------------------------------------

def test_snapshot_reads_the_daemon_files(home):
    snap = _snap(home)
    assert snap.snapshot_fresh and snap.diagnostics_fresh and snap.running and snap.daemon_pid == 4242
    assert snap.version == "9.8.7" and snap.hostname == "studio.local" and snap.relay == "relay.example.com"
    main, work = snap.accounts
    assert (main.label, main.note, main.primary, main.connected) == ("大哥", "书房那台", True, True)
    assert (work.label, work.primary, work.connected) == ("小弟", False, False)   # muse.json of the folder
    assert main.choice() == "大哥（main） · 书房那台" and work.choice() == "小弟（work）"
    assert main.msg_time == "12-22 14:30" and main.msg_from == "大哥"
    assert work.outcome() == "失败  ·  7 ms  ·  Accessibility denied"
    assert snap.online_count() == 1 and snap.controller == "work"
    # 对话 names follow the accounts as shown now, with roles
    newest = snap.chat[0]
    assert (newest.sender, newest.to, newest.from_role, newest.to_role) == ("小弟", "大哥", "辅助账号", "主账号")
    assert newest.time == "12-22 14:31" and snap.chat[1].text == "你好\n第二行"


def test_status_titles_and_hero(home):
    snap = _snap(home)
    assert ds.status(snap) == ("在线 · 1/2 个账号已连接", "green")
    assert ds.status(snap, [ds.Pending("toggle", False)]) == ("正在停止守护进程…", "amber")
    cells = dict(ds.hero_cells(snap, now=NOW))
    assert cells["网络代理"] == "127.0.0.1:7890  ·  85 ms  ·  中转 relay.example.com"
    assert cells["守护进程"] == "PID 4242  ·  已运行 01:02:05"
    assert ds.hero_detail(snap) == "2 个已配对账号  ·  键鼠控制者 work（剩余 12 秒）"
    assert ds.status_time_text(snap).startswith("状态更新于 ")
    assert ds.status(None) == ("正在读取状态…", "hint")


def test_stopped_daemon_falls_back_to_disk(home):
    state, program = home
    stale = json.loads((state / "control-status.json").read_text())
    stale["updated_at"] = NOW - 600
    _write(state / "control-status.json", {"updated_at": NOW - 600, "accounts": []})
    _write(state / "daemon-status.json", {"updated_at": NOW - 600, "pid": 999})
    _write(state / "primary.txt", "work\n")
    snap = ds.read_snapshot(state, program, now=NOW, daemon_pids=[], alive=lambda pid: False,
                            launch_agent=True)
    assert not snap.running and [a.name for a in snap.accounts] == ["main", "work"]
    assert [a.primary for a in snap.accounts] == [False, True]
    assert ds.status(snap) == ("已停止 · 已安装登录自启", "hint")
    assert ds.connection(snap, snap.accounts[0]) == ("未知", "hint")
    assert dict(ds.hero_cells(snap, NOW)) == {"网络代理": "未同步", "守护进程": "未运行", "最近心跳": "未同步"}
    empty = ds.read_snapshot(state.parent / "nothing", program, now=NOW, daemon_pids=[])
    assert ds.status(empty) == ("未配对 · 请先配对账号", "hint")


def test_account_roles(home):
    snap = _snap(home)
    main, work = snap.accounts
    assert ds.home_role(snap, main) == "主账号  ·  书房那台"
    assert ds.home_role(snap, work) == "辅助账号  ·  正在控制键鼠"
    assert ds.card_role(snap, main) == "主账号 · 可随时取得键鼠控制权"
    assert ds.card_role(snap, work) == "辅助账号 · 正在控制键鼠"
    assert ds.card_command(work) == ("input.mouse", "执行失败 · 7 ms · Accessibility denied", "red")
    assert ds.card_message(work) == ("暂无（发出或收到跨账号消息后显示）", "hint")
    assert ds.recent_commands(snap)[0] == ("screen.capture", "大哥  ·  成功  ·  42 ms", True)


def test_pending_resolves_and_times_out(home):
    snap = _snap(home)
    left, notices = ds.resolve_pending([ds.Pending("toggle", True, 0, 0)], snap, now=1)
    assert left == [] and notices == [("守护进程已在后台启动。", "success")]
    restart = ds.Pending("restart", True, 0, NOW)       # started before the daemon's start time? no
    left, notices = ds.resolve_pending([restart], snap, now=1)
    assert left == [restart] and notices == []
    left, notices = ds.resolve_pending([restart], snap, now=200)
    assert left == [] and "重启守护进程没有按时生效" in notices[0][0]
    left, notices = ds.resolve_pending([ds.Pending("autostart", True, 0, 0)], snap, now=1)
    assert left and not notices                          # no launch agent yet


def test_chat_threads_unread_and_filters(home, tmp_path):
    snap = _snap(home)
    settings = ds.UiSettings(tmp_path / "ui")
    threads = ds.chat_threads(snap.chat, settings.seen)
    assert [t.title for t in threads] == ["全部", "大哥 ⇄ 小弟"]          # the 主账号 first
    assert threads[0].unread == 2 and threads[1].unread == 2
    assert threads[0].preview() == "小弟 → 大哥：第二条" and threads[1].preview() == "小弟：第二条"
    assert ds.chat_filters(snap.accounts, snap.chat) == [("main", "大哥"), ("work", "小弟")]
    assert [m.seq for m in ds.chat_messages(snap.chat, ds.CHAT_ALL)] == [10, 20]   # oldest first
    assert [m.seq for m in ds.chat_messages(snap.chat, ds.CHAT_ALL, "nobody")] == []
    pair = ds.chat_pair("work", "main")
    assert pair == "main|work" and ds.chat_messages(snap.chat, pair)
    ds.mark_read(settings, ds.chat_messages(snap.chat, ds.CHAT_ALL), ds.CHAT_ALL, "")
    assert ds.unread_count(snap.chat, ds.UiSettings(tmp_path / "ui").seen) == 0   # kept in ui-theme.ini
    assert ds.new_since(snap.chat[0], {ds.CHAT_ALL: 10}) and not ds.new_since(snap.chat[1], {ds.CHAT_ALL: 10})
    preview = ds.chat_preview(snap.chat, settings.seen)
    assert preview["preview"] == "小弟 → 大哥：第二条" and preview["bad"] and preview["unread"] == 0
    assert ds.chat_preview([], settings.seen)["preview"].startswith("暂无消息。")
    assert ds.meta_line(snap.chat[0]) == "→ 大哥（主账号）  ·  12-22 14:31  ·  "
    assert ds.chat_color("main") == ds.chat_color("main") and ds.chat_initial(" bob") == "B"
    assert ds.chat_title(threads, pair) == "大哥 ⇄ 小弟"


def test_chat_color_matches_java_string_hash():
    def java_hash(s):          # String.hashCode over UTF-16 code units
        h = 0
        data = s.encode("utf-16-le")
        for i in range(0, len(data), 2):
            h = (31 * h + int.from_bytes(data[i:i + 2], "little")) & 0xFFFFFFFF
        return h
    for name in ("main", "work", "小弟", "a-b_c"):
        assert ds.chat_color(name) == ds.CHAT_COLORS[(java_hash(name) & 0x7FFFFFFF) % 8]


def test_relay_and_proxy_validation_messages(tmp_path):
    assert ds.check_relay("") == ("", "")
    assert ds.check_relay(" Relay.Example.com:8443 ") == ("relay.example.com:8443", "")
    assert ds.check_relay("https://relay.example.com")[1] == "中转只填域名（可带 :端口），不要 https://、路径或用户名。"
    assert ds.check_relay("relay.example.com/x")[1].startswith("中转只填域名")
    assert ds.check_relay("relay.example.com:0")[1] == "中转端口应为 1-65535。"
    assert ds.check_relay("relay.example.com:99999")[1] == "中转端口应为 1-65535。"
    assert ds.check_relay("localhost")[1] == "中转域名只能有字母、数字、- 和点，例如 relay.example.com。"
    assert ds.check_relay("bad_host.com")[1].startswith("中转域名只能有")
    assert ds.check_relay("api.muse.ai")[1] == "这是 Muse 官方地址，不是中转；不用中转就留空。"
    assert ds.check_proxy_text("# only a comment\n\nhttp://1.2.3.4:80\nsocks5://u:p@h:1 # x") == ""
    assert ds.check_proxy_text("ftp://1.2.3.4:21") == "不支持的代理类型：ftp://1.2.3.4:21"
    assert ds.check_proxy_text("http://1.2.3.4") == "缺少端口：http://1.2.3.4"
    program = tmp_path / "p"
    program.mkdir()
    assert ds.save_network(program, "http://x", "") == "缺少端口：http://x"
    assert not (program / "proxy.txt").exists()
    assert ds.save_network(program, "http://1.2.3.4:80", "relay.example.com") == ""
    assert (program / "proxy.txt").read_text() == "http://1.2.3.4:80\n"
    assert (program / "relay.txt").read_text() == "relay.example.com\n"
    net = ds.network_summary(program)
    assert net["in_use"] == "中转（经代理连接）" and net["proxy"] == "1.2.3.4:80"
    assert ds.save_network(program, "", "") == "" and not (program / "relay.txt").exists()
    assert ds.network_summary(program)["in_use"] == "直连（未设代理和中转）"


def test_network_summary_reads_proxy_lines(home):
    _, program = home
    assert ds.proxy_lines(program) == ["socks5://user:pw@10.0.0.2:1080", "http://10.0.0.3:8080"]
    assert ds.network_summary(program)["proxy"] == "10.0.0.2:1080 等 2 条（自动选最快）"
    assert ds.proxy_label("socks5://user:pw@10.0.0.2:1080") == "10.0.0.2:1080"


def test_account_forms_validation(home):
    state, _ = home
    assert ds.check_pair_form(True, "main", "", True, []) == "账号名称只能用 1–32 个字母、数字、- 或 _，且不能叫 main。"
    assert ds.check_pair_form(True, "work", TOKEN, False, ["work"]) == "已经有叫 work 的账号了。"
    assert ds.check_pair_form(False, "", "", False, []) == "请填写 SDK token。"
    assert ds.check_pair_form(False, "", "", True, []) == ""
    assert ds.check_pair_form(False, "", "mgst_short", True, []) == "SDK token 格式不对：应以 mgst_ 开头，共 48 位。"
    assert ds.check_pair_form(True, "home-2", TOKEN, False, []) == ""
    assert ds.check_note("x" * 33)[1] == "备注最多 32 个字符。"
    assert ds.check_note("a\x01")[1] == "备注不能包含控制字符。"
    assert ds.save_note(state, "work", " 公司号 ") == ""
    assert json.loads((state / "notes.json").read_text())["work"] == "公司号"
    assert ds.check_device("x" * 65, "", "") == "显示名称最多 64 个字符。"
    assert ds.check_device("", "Mac_1", "") == "型号 ID 只能包含小写字母、数字和 -。"
    assert ds.check_device("", "", 'My "Mac"') == "型号名称只能用英文字符，且不能包含引号和反斜杠。"
    assert ds.save_device(state, "书房 Mac", "", "Mac mini") == ""
    assert ds.read_device(state) == {"display_name": "书房 Mac", "model_id": "", "model_name": "Mac mini"}
    assert ds.save_primary(state, "work") == "" and (state / "primary.txt").read_text() == "work\n"


def test_paste_import_parts():
    record = json.dumps(_pairing())
    assert ds.paste_parts(f"{record}\n{TOKEN}") == (record, TOKEN, "")
    assert ds.paste_parts(TOKEN)[1] == TOKEN
    assert ds.paste_parts("hello")[2].startswith("没有找到可以导入的内容。")
    assert ds.paste_parts("mgst_tooshort")[2].startswith("SDK token 格式不对")
    other = "mgst_" + "B" * 43
    assert ds.paste_parts(f"{TOKEN} {other}")[2].startswith("粘贴了不止一个 SDK token")
    assert ds.import_target_error("", "main", ["main"])[1].startswith("账号名称只能用")
    assert ds.import_target_error("", "work", ["work"])[1] == "已经有叫 work 的账号了。添加不会覆盖已有账号；要换它的配对，请用“替换配对”。"
    assert ds.import_target_error("work", "", ["work"]) == ("work", "")


def test_import_export_forget_delete(home, tmp_path):
    state, _ = home
    out = ds.import_texts(state, "phone", [("pairing.json", json.dumps(_pairing("pc-777777"))),
                                           ("sdk_token", TOKEN), ("junk.txt", "nope")])
    assert out["pairing"] and out["token"]
    assert out["problems"] == [("junk.txt", "不是 pairing.json 或 SDK token 文件。")]
    assert (state / "accounts" / "phone" / "pairing.json").is_file()
    again = ds.import_texts(state, "phone", [("other.json", json.dumps(_pairing("pc-888888")))])
    assert again["problems"][0][1].startswith("这个账号已经配对了另一台 Muse 设备记录")
    assert ds.export_check(state, "phone", False, False) == "至少选择一个要导出的文件。"
    assert ds.export_check(state, "work", True, True) == "这个账号没有保存 SDK token，请取消勾选。"
    names = ds.export_names("phone")
    assert names == {"pairing": "pairing-phone.json", "token": "sdk_token-phone.txt"}
    target = tmp_path / "export"
    target.mkdir()
    assert ds.export_account(state, "phone", "pairing", target / names["pairing"]) == ""
    assert json.loads((target / names["pairing"]).read_text())["node_id"] == "pc-777777"
    assert ds.export_account(state, "phone", "token", target / names["token"]) == ""
    assert (target / names["token"]).read_text().strip() == TOKEN
    assert ds.forget_account(state, "phone") == "" and not (state / "accounts" / "phone" / "pairing.json").exists()
    _write(state / "primary.txt", "work\n")
    heir, error = ds.delete_account(state, "work")
    assert error == "" and heir == "main" and not (state / "accounts" / "work").exists()
    assert (state / "primary.txt").read_text().strip() == "main"
    assert ds.transfer_error("this account has no saved SDK token") == "这个账号没有保存 SDK token。"


def test_options_logs_and_settings(home, tmp_path):
    state, _ = home
    assert ds.read_option(state, "indicator.enabled") is True and ds.read_option(state, "mouse.smooth") is False
    _write(state / "feedback.json", {"chat": 1})
    assert ds.read_option(state, "feedback.chat") is True          # older daemons' feedback.json
    assert ds.save_option(state, "mouse.smooth", True) == ""
    assert ds.save_option(state, "feedback.chat", False) == ""
    assert json.loads((state / "options.json").read_text()) == {"feedback.chat": False, "mouse.smooth": True}
    assert ds.read_option(state, "feedback.chat") is False
    assert ds.toggle_option_notice("平滑移动鼠标", True) == "平滑移动鼠标：已开启，立即生效。"
    log = state / "windaemon.log"
    log.write_text("line\n")
    (state / "windaemon.log.1").write_text("old\n")
    truncate, delete = ds.run_log_extras(state)
    assert ds.clear_log(log, truncate, delete)
    assert log.read_text() == "" and not (state / "windaemon.log.1").exists()
    ds.log_action(state, "启动守护进程", now=NOW)
    assert "启动守护进程" in (state / ds.ACTION_LOG).read_text()
    assert ds.file_size_text(state / ds.ACTION_LOG).endswith(" B") and ds.file_size_text(tmp_path / "x") == "不存在"
    assert ds.clear_chat(state) and not (state / "ai-chat.json").exists() and ds.clear_chat(state)
    ui = ds.UiSettings(state)
    assert (ui.accent, ui.mode) == (ds.DEFAULT_ACCENT, ds.MODE_SYSTEM)
    ui.accent, ui.mode = 7, ds.MODE_DARK
    again = ds.UiSettings(state)
    assert (again.accent, again.mode) == (7, ds.MODE_DARK)
    assert "[appearance]" in (state / "ui-theme.ini").read_text()


def test_palette_and_formatting():
    dark = ds.palette(True, 0)
    assert dark["bg"] == (15, 17, 22) and dark["head_a"] == (49, 46, 129) and dark["dark"]
    light = ds.palette(False, 99)                       # out of range: the default (蓝)
    assert light["a"] == (59, 130, 246) and light["card"] == (255, 255, 255)
    assert [a[0] for a in ds.ACCENTS] == ["紫", "蓝", "粉", "红", "橙", "绿", "棕", "石墨"]
    assert ds.MODE_NAMES == ("深色", "浅色", "跟随系统")
    assert ds.is_dark(ds.MODE_SYSTEM, True) and not ds.is_dark(ds.MODE_LIGHT, True)
    assert ds.duration_text(59) == "00:00:59" and ds.duration_text(90061) == "1 天 01:01:01"
    assert ds.duration_text(-1) == "未知" and ds.local_clock(0) == "--:--:--"
    assert ds.proxy_label("direct") == "直连" and ds.proxy_label("") == "未同步"
    assert ds.short_time("2026-12-22T14:30:05+08:00") == "12-22 14:30"


def test_permission_rows():
    rows = ds.permission_rows({"screen_recording": False, "accessibility": True}, 3)
    assert [(r[0], r[3], r[4]) for r in rows[:3]] == [("screen", "未允许", "red"), ("accessibility", "已允许", "green"),
                                                  ("bluetooth", "已允许", "green")]
    assert rows[0][5].endswith("Privacy_ScreenCapture") and rows[1][5].endswith("Privacy_Accessibility")
    assert rows[2][5].endswith("Privacy_Bluetooth")
    assert [r[3] for r in ds.permission_rows({}, None)] == ["未知"] * 5
    assert ds.permission_rows({}, 0)[2][3] == "未请求"


def test_permission_rows_camera_and_microphone():
    rows = ds.permission_rows({}, 3, {"camera": 0, "microphone": 3})
    assert [(r[0], r[1], r[2]) for r in rows[3:]] == [("camera", "摄像头", "拍照、录像"),
                                                      ("microphone", "麦克风", "录音、录像的声音")]
    assert [(r[3], r[4]) for r in rows[3:]] == [("未询问", "amber"), ("已允许", "green")]
    assert rows[3][5].endswith("Privacy_Camera") and rows[4][5].endswith("Privacy_Microphone")
    assert [r[3] for r in ds.permission_rows({}, 3, {"camera": 2, "microphone": 1})[3:]] == ["未允许", "受限制"]
    assert ds.media_can_request({"camera": 0}, "camera") and not ds.media_can_request({"camera": 2}, "camera")
    assert not ds.media_can_request(None, "microphone")
    assert ds.MEDIA_OPTION_FOR == {"camera": "camera.enabled", "microphone": "microphone.enabled"}
    rows = ds.permission_rows({"screen_recording": True, "accessibility": True}, 3, {"camera": 0, "microphone": 2})
    # camera / microphone not allowed count only while 「允许 Muse 使用」 is on
    assert ds.permissions_missing(rows, {"camera.enabled": False, "microphone.enabled": False}) == 0
    assert ds.permissions_missing(rows, {"camera.enabled": True, "microphone.enabled": False}) == 1
    assert ds.permissions_missing(rows, {"camera.enabled": True, "microphone.enabled": True}) == 2


def test_terminal_scripts_quote_paths(tmp_path):
    script = ds.foreground_script(["/Applications/Muse Gadget.app/Contents/MacOS/Muse Gadget", "--daemon"],
                                  tmp_path / "my program", tmp_path / "st")
    assert "exec '/Applications/Muse Gadget.app/Contents/MacOS/Muse Gadget' --daemon" in script
    assert f"cd '{tmp_path / 'my program'}'" in script and "MUSEGADGET_STATE_DIR=" in script
    assert "muse-gadget-mac.sh" in ds.menu_script(tmp_path)


def test_dashboard_state_is_appkit_free():
    tree = ast.parse((ROOT / "macos" / "app" / "dashboard_state.py").read_text(encoding="utf-8"))
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            names.add((node.module or "").split(".")[0])
    assert not names & {"AppKit", "Foundation", "objc", "Quartz", "rumps", "PyObjCTools", "CoreBluetooth"}


# --- menu bar -------------------------------------------------------------------------------------

def _fake_rumps():
    rumps = types.ModuleType("rumps")
    rumps.created = []

    class MenuItem:
        def __init__(self, title, callback=None):
            self.title, self.callback, self.state = title, callback, False

    class Timer:
        def __init__(self, callback, interval):
            self.callback, self.interval, self.started = callback, interval, False

        def start(self):
            self.started = True

        def stop(self):
            self.started = False

    class App:
        def __init__(self, name, title=None, icon=None, template=None, quit_button=None):
            self.name, self.title, self.icon, self.template = name, title, icon, template
            rumps.created.append(self)

        def run(self):
            rumps.ran = True

    rumps.MenuItem, rumps.Timer, rumps.App = MenuItem, Timer, App
    rumps.alert = lambda *a, **k: 0
    rumps.notification = lambda *a, **k: None
    rumps.quit_application = lambda: None
    return rumps


def test_menubar_has_the_control_window_item(tmp_path, monkeypatch):
    from macos.app import menubar
    rumps = _fake_rumps()
    monkeypatch.setitem(sys.modules, "rumps", rumps)
    monkeypatch.setenv("MUSEGADGET_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(menubar, "daemon_pids", lambda: [])
    monkeypatch.setattr(menubar, "PLIST", tmp_path / "agent.plist")
    menubar.run(tmp_path, show_window=True)
    app = rumps.created[0]
    titles = [getattr(item, "title", None) for item in app.menu]
    assert titles[1] == menubar.DASHBOARD_ITEM == "打开控制面板"
    assert app.first_open.started and rumps.ran
    opened = []
    app.dashboard = types.SimpleNamespace(show=lambda: opened.append(True))
    app.menu[1].callback(None)
    assert opened == [True]
    assert app.login_installed() is False and app.state_dir() == tmp_path / "state"
    rumps.created.clear()
    menubar.run(tmp_path, show_window=False)
    assert not rumps.created[0].first_open.started


def test_launcher_menubar_flag(monkeypatch, tmp_path):
    from macos.app import launcher, menubar
    calls = []
    monkeypatch.setattr(launcher, "ensure_program", lambda: tmp_path)
    monkeypatch.setattr(launcher, "_use", lambda program: None)
    monkeypatch.setattr(menubar, "run", lambda program, show_window=True: calls.append(show_window))
    launcher.main([])
    launcher.main(["--menubar"])
    assert calls == [True, False]


# --- dashboard.py against a fake AppKit -----------------------------------------------------------

class _Size:
    def __init__(self, w, h):
        self.width, self.height = float(w), float(h)


class _Point:
    def __init__(self, x, y):
        self.x, self.y = float(x), float(y)


class _Rect:
    def __init__(self, x, y, w, h):
        self.origin, self.size = _Point(x, y), _Size(w, h)


PY_ATTRS = {"paint", "click", "enabled", "pressed", "title_text", "fn", "owner"}


class _Any:
    """Any AppKit object or constant: every method answers with another _Any."""

    def __init__(self, *args, **kwargs):
        self._store = {}

    @classmethod
    def alloc(cls):
        return cls()

    def __getattr__(self, name):
        if name.startswith("__") or name in PY_ATTRS:
            raise AttributeError(name)
        if name.startswith("init"):
            return lambda *a, **k: self
        return lambda *a, **k: _Any()

    def __or__(self, other):
        return self

    def __call__(self, *a, **k):
        return _Any()


class _View(_Any):
    def __init__(self, *a, **k):
        super().__init__()
        self._frame = _Rect(0, 0, 0, 0)
        self._subs = []
        self._parent = None
        self.text = ""

    def initWithFrame_(self, rect):
        self._frame = rect
        return self

    def initWithFrame_pullsDown_(self, rect, _down):
        self._frame = rect
        return self

    def frame(self):
        return self._frame

    def setFrame_(self, rect):
        self._frame = rect

    def bounds(self):
        return _Rect(0, 0, self._frame.size.width, self._frame.size.height)

    def addSubview_(self, view):
        view._parent = self
        self._subs.append(view)

    def subviews(self):
        return list(self._subs)

    def removeFromSuperview(self):
        if self._parent is not None and self in self._parent._subs:
            self._parent._subs.remove(self)
        self._parent = None

    def textStorage(self):
        class Storage(_Any):
            def length(self):
                return 0
        return Storage()

    def setStringValue_(self, text):
        self.text = text

    def stringValue(self):
        return self.text

    def cell(self):
        view = self

        class Cell(_Any):
            def cellSizeForBounds_(self, rect):
                return _Size(rect.size.width, 17 * (1 + len(view.text) // 60 + view.text.count("\n")))
        return Cell()


class _ScrollView(_View):
    def contentSize(self):
        return _Size(max(0.0, self._frame.size.width - 15), self._frame.size.height)

    def contentView(self):
        scroll = self

        class Clip(_Any):
            def bounds(self):
                return _Rect(0, 0, scroll._frame.size.width, scroll._frame.size.height)
        return Clip()


class _TextField(_View):
    @classmethod
    def labelWithString_(cls, text):
        field = cls()
        field.text = text
        return field

    wrappingLabelWithString_ = labelWithString_


class _Attributed(_Any):
    def initWithString_attributes_(self, text, attrs):
        self.text = text
        return self

    def size(self):
        return _Size(7 * len(self.text), 16)


class _Alert(_Any):
    answer = 1000

    def runModal(self):
        return _Alert.answer


def _fake_appkit():
    ak = types.ModuleType("AppKit")
    ak.NSView = _View
    ak.NSScrollView = _ScrollView
    ak.NSTextField = _TextField
    ak.NSSecureTextField = _TextField
    ak.NSTextView = _View
    ak.NSPopUpButton = _View
    ak.NSButton = _View
    ak.NSWindow = _View
    ak.NSAttributedString = _Attributed
    ak.NSAlert = _Alert
    ak.NSAlertFirstButtonReturn, ak.NSAlertSecondButtonReturn = 1000, 1001
    ak.NSModalResponseOK = 1
    ak.NSMakeRect = lambda x, y, w, h: _Rect(x, y, w, h)
    ak.NSMakeSize = lambda w, h: _Size(w, h)
    ak.NSMakePoint = lambda x, y: _Point(x, y)
    ak.NSPointInRect = lambda p, r: True
    ak.__getattr__ = lambda name: _Any()
    foundation = types.ModuleType("Foundation")
    foundation.NSObject = _Any
    foundation.__getattr__ = lambda name: _Any()
    objc = types.ModuleType("objc")
    objc.super = super
    tools = types.ModuleType("PyObjCTools")
    helper = types.ModuleType("PyObjCTools.AppHelper")
    helper.callAfter = lambda fn, *args: fn(*args)
    tools.AppHelper = helper
    return {"AppKit": ak, "Foundation": foundation, "objc": objc, "PyObjCTools": tools,
            "PyObjCTools.AppHelper": helper}


class _Host:
    def __init__(self, program, state):
        self.program, self._state = program, state
        self.pairing, self.pair_ui, self.pair_result, self.pair_start_after = None, False, "", True
        self.calls = []

    def state_dir(self):
        return self._state

    def login_installed(self):
        return False

    def launch_daemon(self):
        self.calls.append("launch")

    def stop_daemon(self):
        self.calls.append("stop")

    def install_login(self):
        self.calls.append("install")
        return 0

    def remove_login(self):
        self.calls.append("remove")
        return 0

    def begin_pairing(self, state, token, log_line=None, ui=False, start_after=True, made_here=False):
        self.calls.append(("pair", Path(state).name, token, ui, start_after))
        self.pairing = types.SimpleNamespace(phase="waiting", confirm=lambda: True)
        log_line("advertising as MuseGadget-ABCDEF")
        return "MuseGadget-ABCDEF"

    def cancel_pairing(self):
        self.pairing, self.pair_result = None, "已取消配对。"


@pytest.fixture
def window(home, monkeypatch):
    for name, module in _fake_appkit().items():
        monkeypatch.setitem(sys.modules, name, module)
    from macos.app import dashboard
    monkeypatch.setattr(dashboard, "_K", {})
    from macos.app import menubar
    monkeypatch.setattr(menubar, "daemon_pids", lambda: [])
    monkeypatch.setattr(dashboard.Dashboard, "refresh_now", lambda self: None)
    monkeypatch.setattr(dashboard.Dashboard, "run_task",
                        lambda self, title, steps, after=None, tail=False: (steps(), after and after(),
                                                                            self.calls.append(title)))
    state, program = home
    board = dashboard.Dashboard(_Host(program, state))
    board.calls = []
    board.show()
    board.root.setFrame_(_Rect(0, 0, 1080, 760))
    board._layout_frame()
    board._apply(_snap(home), {"screen_recording": False, "accessibility": True, "process": "/Applications/Muse Gadget.app"}, 3)
    return board


def _walk(view):
    for sub in view.subviews():
        yield sub
        yield from _walk(sub)


def _texts(board):
    texts = [v.text for v in _walk(board.doc) if isinstance(v, _TextField)]
    assert not [t for t in texts if t.startswith("这一页没能画出来")], texts
    return texts


def _buttons(board):
    return {getattr(v, "title_text", None): v for v in _walk(board.doc) if getattr(v, "click", None)}


def _paint_all(board):
    painted = 0
    for view in [board.root, board.out_panel, board.doc, *_walk(board.root), *_walk(board.doc)]:
        paint = getattr(view, "paint", None)
        if paint is not None:
            paint(view, view.bounds())
            painted += 1
    return painted


def test_window_draws_every_page(window):
    texts = _texts(window)
    for expected in ("设备总览", "账号", "最近命令", "权限", "录屏与系统录音", "辅助功能", "蓝牙", "摄像头", "麦克风",
                     "拍照、录像", "录音、录像的声音", ds.MEDIA_NOTE, "网络代理", "守护进程", "最近心跳"):
        assert expected in texts, expected
    assert {"允许 Muse 使用摄像头（已关闭）", "允许 Muse 使用麦克风（已关闭）", "请求摄像头权限",
            "打开系统设置：摄像头", "打开系统设置：麦克风"} <= set(_buttons(window))
    assert "在线 · 1/2 个账号已连接" in texts and "PID 4242  ·  已运行 " in " ".join(texts)
    buttons = _buttons(window)
    assert {"停止守护进程", "重启守护进程", "刷新状态", "对话"} <= set(buttons)
    assert any(t.startswith("请求") for t in buttons) and any(t.startswith("打开系统设置") for t in buttons)
    assert _paint_all(window) > 20
    window.nav("accounts")
    texts = _texts(window)
    assert "账号管理" in texts and "大哥" in texts and "备注：书房那台" in texts
    assert {"添加账号", "设置主账号", "账号备注", "修改设备名称", "替换配对", "导出配对", "删除账号",
            "添加 Muse 账号：用另一个 Muse 账号控制这台电脑"} <= set(_buttons(window))
    assert _paint_all(window) > 20
    window.nav("settings")
    texts = _texts(window)
    for expected in ("外观", "启动方式", "网络代理与中转", "操作提示", "日志与文件", "高级", "登录自启：未安装",
                     "代理：10.0.0.2:1080 等 2 条（自动选最快）", "当前使用：代理"):
        assert expected in texts, expected
    assert "摄像头与麦克风" not in texts                                  # merged into 权限
    assert not [t for t in _buttons(window) if t.startswith("允许 Muse 使用")]
    assert {"安装登录自启（推荐）", "前台启动", "编辑代理和中转", "打开运行日志", "清除操作日志", "打开状态目录",
            "自定义命令文件夹", "打开菜单（数字管理菜单）", "退出（退出 Muse Gadget）", "完全退出（完全退出）", "背景 深色", "主题色 石墨"} <= set(_buttons(window))
    assert not _buttons(window)["前台启动"].enabled                    # the daemon runs already
    assert _paint_all(window) > 20
    window.nav("chat")
    assert [t for t in _buttons(window) if "⇄" in t] == ["大哥 ⇄ 小弟"]
    _buttons(window)["全部"].click()
    texts = _texts(window)
    assert "第二条" in texts and "原因：offline" in texts and "✗ 未送达" in texts and "全部" in texts
    assert {"只看 全部账号", "只看 大哥", "只看 小弟", "返回对话列表"} <= set(_buttons(window))
    assert _paint_all(window) > 10
    _buttons(window)["只看 小弟"].click()
    assert window.chat_filter == "work"
    _buttons(window)["返回对话列表"].click()
    assert window.chat_open == "" and window._unread() == 0              # read with the window open


def test_window_actions_write_the_same_files(window, monkeypatch):
    state = window.state
    window.set_accent(2)
    window.set_mode(0)
    assert ds.UiSettings(state).accent == 2 and ds.UiSettings(state).mode == 0
    window.toggle_option("mouse.smooth", "平滑移动鼠标")
    assert json.loads((state / "options.json").read_text())["mouse.smooth"] is True
    assert window.notice[0] == "平滑移动鼠标：已开启，立即生效。"
    answers = iter([[1]])
    monkeypatch.setattr(window, "form", lambda title, intro, fields, ok="确定", validate=None, width=440:
                        (lambda v: v if not validate or not validate(v) else None)(next(answers)))
    window.edit_primary()
    assert (state / "primary.txt").read_text() == "work\n" and window.notice[0].startswith("主账号已改为 小弟")
    answers = iter([["socks5://127.0.0.1:1080", None, "https://bad", None, None, True]])
    window.edit_network()                                    # the relay is refused: nothing saved
    assert not (window.program / "relay.txt").exists()
    answers = iter([["socks5://127.0.0.1:1080", None, "relay.example.com", None, None, True]])
    window.edit_network()
    assert (window.program / "relay.txt").read_text() == "relay.example.com\n"
    assert "重启守护进程" in window.calls and window.host.calls[-2:] == ["stop", "launch"]
    monkeypatch.setattr(window, "confirm", lambda *a, **k: True)
    window.clear_chat()
    assert not (state / "ai-chat.json").exists() and window.notice[0] == "AI 对话已清空。"
    window.pending = []
    window.toggle_daemon()                                   # running: stop after the confirmation
    assert window.host.calls[-1] == "stop" and ds.find_pending(window.pending, "toggle")
    answers = iter([[1, None]])
    window.host.calls.clear()
    window.delete_account()          # snap says running: stop first, delete, start again for main
    assert not (state / "accounts" / "work").exists() and window.notice[0].startswith("已删除账号 小弟（work）")
    assert window.host.calls == ["stop", "launch"] and "删除账号" in window.calls
    assert window.notice[0].endswith("守护进程已重启。别忘了在 Muse App 里移除这台设备。")
    answers = iter([[0, None]])
    window.host.calls.clear()
    window.delete_account()          # the last account: stopped, not started again
    assert window.host.calls == ["stop"] and not (state / "pairing.json").exists()
    assert window.notice[0].endswith("没有账号了，守护进程已停止。")


def test_window_pairing_streams_into_the_output_panel(window, monkeypatch):
    monkeypatch.setattr(window, "form", lambda *a, **k: ["home2", TOKEN, True])
    window.pair(True)
    assert window.host.calls[-1] == ("pair", "home2", TOKEN, True, True)
    assert (window.state / "accounts" / "home2" / "sdk_token").read_text().strip() == TOKEN
    assert window.output_open and window.pair_active
    window._flush_output()
    window.host.pairing.phase = "confirm"
    window._follow_pairing()
    assert window.output_status == "手机已请求确认：点“确认配对”。"
    labels = {v.title_text: v for v in window.out_buttons}
    assert labels["确认配对"].enabled and "取消配对" in labels
    window.confirm_pairing()
    assert window.output_status == "已发送确认…"
    window.host.pairing, window.host.pair_result = None, "paired"
    window._follow_pairing()
    assert not window.pair_active and window.output_status == "配对成功。"
    assert window.notice[0] == "账号已添加，正在后台启动守护进程。"
    assert {v.title_text for v in window.out_buttons} == {"清空", "收起"}
    window.close_output()
    assert not window.output_open


def test_dashboard_imports_without_appkit():
    from macos.app import dashboard
    assert hasattr(dashboard, "Dashboard") and callable(dashboard._classes)


def test_menubar_icons_are_template_images():
    from PIL import Image
    from macos.app import menubar
    for path in (menubar.ICON_RUNNING, menubar.ICON_STOPPED):
        img = Image.open(path).convert("RGBA")
        assert img.size == (36, 36)
        assert {px[:3] for px in img.getdata() if px[3]} == {(0, 0, 0)}     # black on clear: a template


def test_overview_digest_leaves_out_the_heartbeat_clock(tmp_path):
    snap = ds.Snapshot()
    snap.snapshot_updated_at = 1000.0
    a = snap.digest(clock=False)
    snap.snapshot_updated_at = 1004.0
    assert snap.digest(clock=False) == a and snap.digest() != a


def test_add_account_import_is_always_a_new_account(tmp_path):
    import json as _json
    from musegadget import config
    record = {"access_token": "a", "refresh_token": "r", "access_token_saved_at": 1, "node_id": "gadget-928b24"}
    config.save_json(config.PAIRING_FILE, record, config.account_dir("work", tmp_path))
    token_only = config.account_dir("spare", tmp_path); token_only.mkdir(parents=True)
    (token_only / config.SDK_TOKEN_FILE).write_text("mgst_" + "A" * 43, encoding="utf-8")
    assert "替换配对" in ds.import_target_error("", "work", ["work"], tmp_path)[1]
    # an unfinished account (a token, no pairing.json) takes the import: only pairing.json counts
    assert ds.import_target_error("", "spare", [], tmp_path) == ("spare", "")
    assert ds.import_target_error("", "dev1", [], tmp_path) == ("dev1", "")
    assert ds.suggest_name(tmp_path) == "dev1"
    other = {**record, "pairing_id": "p2", "node_id": "gadget-000001"}
    assert ds.replace_pairing(tmp_path, "work", _json.dumps(other))["node_id"] == "gadget-000001"
    assert "not a pairing file" in ds.replace_pairing(tmp_path, "work", "mgst_" + "A" * 43)["error"]


def test_dashboard_has_no_import_over_an_existing_account():
    src = (Path(__file__).resolve().parent.parent / "macos" / "app" / "dashboard.py").read_text(encoding="utf-8")
    assert '("导入配对", "normal"' not in src and '("粘贴导入", "normal"' not in src
    assert '("替换配对", "normal", self.replace_pairing, True)' in src
    assert "options.append(a.choice())" not in src.split("def _import_dialog")[1].split("def ")[0]


def _menubar_app(tmp_path, monkeypatch):
    from macos.app import menubar
    rumps = _fake_rumps()
    monkeypatch.setitem(sys.modules, "rumps", rumps)
    monkeypatch.setenv("MUSEGADGET_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(menubar, "daemon_pids", lambda: [])
    monkeypatch.setattr(menubar, "PLIST", tmp_path / "agent.plist")
    menubar.run(tmp_path, show_window=False)
    return rumps.created[0]


def test_menubar_import_goes_to_add_account(tmp_path, monkeypatch):
    from musegadget import transfer
    app = _menubar_app(tmp_path, monkeypatch)
    monkeypatch.setattr(transfer, "import_text", lambda *a, **k: pytest.fail("imported straight into main"))
    calls = []
    app.dashboard = types.SimpleNamespace(show=lambda: calls.append("show"),
                                          add_account=lambda extra: calls.append(("add", extra)))
    item = next(i for i in app.menu if getattr(i, "title", "") and "导入" in i.title)
    item.callback(None)
    assert calls == ["show", ("add", False)]          # no main account yet: 配对主账号 / import as main
    _write(tmp_path / "state" / "pairing.json", _pairing())
    calls.clear()
    item.callback(None)
    assert calls == ["show", ("add", True)]           # adds another account, never overwrites main


def test_menubar_pairing_start_is_guarded(tmp_path, monkeypatch):
    from musegadget.platforms.macos import mble, mpair
    app = _menubar_app(tmp_path, monkeypatch)
    seen = {}

    class Run:
        def __init__(self, state, token, log_line=None, replace=False):
            self.replace, self.stopped = replace, 0
            import threading
            self.cancelled = threading.Event()
            self.phase = "starting"

        def start(self, pump=None):
            seen["sentinel"] = app.pairing is self
            with pytest.raises(RuntimeError):                 # a second 开始配对 during the pump
                app.begin_pairing(tmp_path, "t")
            raise mble.BleError("Bluetooth is off")

        def stop(self):
            self.stopped += 1
    monkeypatch.setattr(mpair, "PairingRun", Run)
    with pytest.raises(mble.BleError):
        app.begin_pairing(tmp_path, "t", replace=True)
    assert seen["sentinel"] and app.pairing is None           # a failed start leaves nothing running


def test_window_media_switch_in_the_permissions_card(window, monkeypatch):
    asked = []
    monkeypatch.setattr(window, "_request_media", lambda key: asked.append(key) or True)
    window._apply(window.snap, window.facts, 3, {"camera": 0, "microphone": 2})
    buttons = _buttons(window)
    assert buttons["请求摄像头权限"].enabled and not buttons["请求麦克风权限"].enabled
    buttons["允许 Muse 使用摄像头（已关闭）"].click()           # on + never asked: macOS asks too
    assert json.loads((window.state / "options.json").read_text())["camera.enabled"] is True
    assert asked == ["camera"] and "弹窗" in window.notice[0]
    _buttons(window)["允许 Muse 使用麦克风（已关闭）"].click()   # on, but denied: points to 打开设置
    assert json.loads((window.state / "options.json").read_text())["microphone.enabled"] is True
    assert asked == ["camera"] and "打开设置" in window.notice[0]
    assert {"允许 Muse 使用摄像头（已开启）", "允许 Muse 使用麦克风（已开启）"} <= set(_buttons(window))
    _buttons(window)["允许 Muse 使用摄像头（已开启）"].click()
    assert json.loads((window.state / "options.json").read_text())["camera.enabled"] is False
    assert window.notice[0] == "允许 Muse 使用摄像头：已关闭，立即生效。"
    _buttons(window)["请求摄像头权限"].click()
    assert asked == ["camera", "camera"]


def test_ipad_pairing_page(window, monkeypatch):
    """给 iPad/iPhone 配对: device list, make a Remote pairing file, copy it, next steps."""
    fake = Path(__file__).resolve().parent / "fake_ipair.py"
    monkeypatch.setenv("MUSEGADGET_IPAIR", str(fake))
    monkeypatch.delenv("FAKE_IPAIR_MODE", raising=False)
    from macos.app import dashboard, menubar
    assert ("ios", "iPad/iPhone 配对") in dashboard.NAV and menubar.IPAIR_ITEM == "给 iPad/iPhone 配对…"
    window.ipair.refresh()
    window.nav("ios")
    texts = _texts(window)
    assert "给 iPad / iPhone 配对" in texts and "蔡总的 iPad · iPad13,4 · iPadOS 26.7.3（23H31）" in texts
    assert "UDID 00008103-000641111AD0801E" in texts and "已信任这台电脑" in texts
    assert any(t.startswith("开发者模式：未打开") for t in texts)
    buttons = _buttons(window)
    assert {"刷新设备列表", "打开配对文件夹", "生成配对文件（Remote pairing，推荐）", "生成 lockdown 文件（备用）"} <= set(buttons)
    assert _paint_all(window) > 10
    buttons["生成配对文件（Remote pairing，推荐）"].click()
    assert window.calls[-1] == "给 iPad/iPhone 配对：Remote pairing（推荐）"
    texts = _texts(window)
    assert "配对文件已生成：蔡总的 iPad · iPad13,4 · iPadOS 26.7.3（23H31）" in texts
    assert any(t.startswith("1. 在 iPad 上打开 Muse Gadget") for t in texts)
    assert any("「选择文件」" in t for t in texts)
    buttons = _buttons(window)
    assert {"拷贝到剪贴板", "隔空投送…", "在访达中显示", "另存为…", "删除这个文件"} <= set(buttons)
    board = {}

    class Pasteboard:
        @staticmethod
        def generalPasteboard():
            return Pasteboard

        @staticmethod
        def clearContents():
            board.clear()

        @staticmethod
        def setString_forType_(text, kind):
            board["text"] = text

        @staticmethod
        def stringForType_(kind):
            return board.get("text")

    monkeypatch.setattr(sys.modules["AppKit"], "NSPasteboard", Pasteboard, raising=False)
    buttons["拷贝到剪贴板"].click()
    assert board["text"].startswith("<?xml") and "private_key" in board["text"]
    texts = _texts(window)
    assert any("已把配对拷到剪贴板" in t for t in texts) and "已拷贝，可再拷贝一次" in _buttons(window)
    # nothing secret in the action log
    log = (window.state / "actions.log")
    if log.exists():
        assert "FAKE-PRIVATE-KEY" not in log.read_text(encoding="utf-8")
    monkeypatch.setattr(window, "confirm", lambda *a, **k: True)
    path = window.ipair.snapshot()["result"]["path"]
    _buttons(window)["删除这个文件"].click()
    assert not Path(path).exists() and board == {} and window.ipair.snapshot()["result"] is None


def test_ipad_pairing_page_failure_and_no_helper(window, monkeypatch, tmp_path):
    fake = Path(__file__).resolve().parent / "fake_ipair.py"
    monkeypatch.setenv("MUSEGADGET_IPAIR", str(fake))
    from macos.app import dashboard

    def run_task(self, title, steps, after=None, tail=False):     # as the real one: a failure is caught
        try:
            steps()
        except RuntimeError as exc:
            self.calls.append(f"{title} 失败：{exc}")
        if after:
            after()
    monkeypatch.setattr(dashboard.Dashboard, "run_task", run_task)
    window.ipair.refresh()
    window.nav("ios")
    monkeypatch.setenv("FAKE_IPAIR_MODE", "denied")
    _buttons(window)["生成配对文件（Remote pairing，推荐）"].click()
    texts = _texts(window)
    assert "没有生成配对文件" in texts and any("不信任" in t for t in texts)
    assert {"再试一次", "改生成 lockdown 文件（备用）", "关闭"} <= set(_buttons(window))
    monkeypatch.setenv("FAKE_IPAIR_MODE", "no_usbmuxd")
    window.ipair.clear_result()
    window.ipair.refresh()
    window.rebuild()
    assert "读不到 USB 设备" in _texts(window)
    monkeypatch.setenv("MUSEGADGET_IPAIR", str(tmp_path / "missing"))
    window.rebuild()
    assert "找不到配对助手" in _texts(window)
