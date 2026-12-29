"""Muse Gadget's menu bar app: the Mac's control center (what Muse-Gadget-Gui.exe
is on Windows and muse-gadget.sh on Linux).

Pairing runs here with the Mac's own Bluetooth; the daemon runs as a child of
the app (or from launchd when "Start at login" is on), so the macOS permissions
(Bluetooth, Accessibility, Screen Recording) belong to Muse Gadget.app.
"""

from __future__ import annotations

import os
import plistlib
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

LABEL = "com.musegadget.daemon"
PLIST = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"
SETTINGS = {
    "accessibility": "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility",
    "screen": "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture",
    "bluetooth": "x-apple.systempreferences:com.apple.preference.security?Privacy_Bluetooth",
}
DASHBOARD_ITEM = "打开控制面板"          # the control window (dashboard.py), first in the menu


def _state() -> Path:
    from musegadget import config
    return config.state_dir()


def daemon_argv() -> list[str]:
    if getattr(sys, "frozen", False):
        return [sys.executable, "--daemon", "--no-token-prompt"]
    root = Path(__file__).resolve().parent.parent.parent
    return [sys.executable, str(root / "windaemon.py"), "--no-token-prompt"]


def daemon_pids() -> list[int]:
    """Running daemons of this user (the app's child, launchd's, or a Terminal's)."""
    try:
        out = subprocess.run(["pgrep", "-u", str(os.getuid()), "-f", "windaemon.py|--daemon"],
                             capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.TimeoutExpired):
        return []
    return [int(p) for p in out.split() if p.isdigit() and int(p) != os.getpid()]


def autostart_plist(argv: list[str], state: Path) -> bytes:
    return plistlib.dumps({
        "Label": LABEL,
        "ProgramArguments": argv,
        "EnvironmentVariables": {"MUSEGADGET_STATE_DIR": str(state)},
        "RunAtLoad": True,
        "KeepAlive": {"SuccessfulExit": False},
        "ThrottleInterval": 60,
        "ProcessType": "Interactive",
        "StandardOutPath": str(state / "launchd.log"),
        "StandardErrorPath": str(state / "launchd.log"),
    })


def launchctl(*args: str) -> int:
    try:
        return subprocess.run(["launchctl", *args], capture_output=True, timeout=15).returncode
    except (OSError, subprocess.TimeoutExpired):
        return 1


def install_reopen(app_class, handler) -> bool:
    """Finder/Dock opening the app again while it runs: show the window
    (applicationShouldHandleReopen:hasVisibleWindows: on rumps' delegate class)."""
    try:
        import objc

        def reopen(self, _app, _visible):
            handler()
            return True
        objc.classAddMethods(app_class, [objc.selector(
            reopen, selector=b"applicationShouldHandleReopen:hasVisibleWindows:", signature=b"Z@:@Z")])
        return True
    except Exception:
        return False


def run(program: Path, show_window: bool = True) -> None:
    """The menu bar app; ``show_window``: open the control window once it is up
    (started from Finder / the Dock, not with --menubar)."""
    import rumps
    from musegadget import config, transfer
    from musegadget.platforms.macos import macsession

    class App(rumps.App):
        def __init__(self) -> None:
            super().__init__("Muse Gadget", title="◎", quit_button=None)
            self.program = program
            self.child: subprocess.Popen | None = None
            self.pairing = None
            self.asked_confirm = False
            self.pair_start_after = True      # restart the daemon once a pairing succeeds
            self.pair_ui = False              # the control window shows the pairing (its own 确认配对)
            self.pair_result = ""             # "paired", or why the last pairing stopped
            self.dashboard = None
            self.status_item = rumps.MenuItem("…")
            self.daemon_item = rumps.MenuItem("启动守护进程", callback=self.toggle_daemon)
            self.login_item = rumps.MenuItem("登录时自动运行", callback=self.toggle_login)
            self.menu = [
                self.status_item,
                rumps.MenuItem(DASHBOARD_ITEM, callback=lambda _: self.open_dashboard()),
                None,
                rumps.MenuItem("配对（Mac 自带蓝牙）…", callback=self.pair),
                rumps.MenuItem("再配对一个 Muse 账号…", callback=self.pair_account),
                rumps.MenuItem("设置 SDK token…", callback=self.set_token),
                rumps.MenuItem("导入配对…", callback=self.import_pairing),
                None,
                self.daemon_item, self.login_item,
                rumps.MenuItem("查看日志", callback=self.show_log),
                rumps.MenuItem("打开状态文件夹", callback=lambda _: subprocess.run(["open", str(_state())])),
                None,
                rumps.MenuItem("权限：辅助功能…", callback=lambda _: self.open_settings("accessibility")),
                rumps.MenuItem("权限：录屏…", callback=lambda _: self.open_settings("screen")),
                rumps.MenuItem("权限：蓝牙…", callback=lambda _: self.open_settings("bluetooth")),
                rumps.MenuItem("网络：代理 / 中转域名…", callback=self.set_network),
                rumps.MenuItem("设备名称…", callback=self.set_name),
                None,
                rumps.MenuItem("退出（守护进程照常运行）", callback=self.quit),
            ]
            self.timer = rumps.Timer(self.refresh, 2)
            self.timer.start()
            self.first_open = rumps.Timer(self._open_at_launch, 0.5)
            if show_window:
                self.first_open.start()
            self.refresh(None)
            if config.accounts(_state()) and not daemon_pids():
                self.start_daemon()

        # -- control window ----------------------------------------------------
        def _open_at_launch(self, sender) -> None:
            sender.stop()
            self.open_dashboard()

        def open_dashboard(self) -> None:
            try:
                if self.dashboard is None:
                    from macos.app import dashboard
                    self.dashboard = dashboard.Dashboard(self)
                self.dashboard.show()
            except Exception as exc:            # never take the menu bar app down with it
                rumps.alert("控制面板打不开", f"{type(exc).__name__}: {exc}")

        def state_dir(self) -> Path:
            return _state()

        # -- status ------------------------------------------------------------
        def refresh(self, _sender) -> None:
            paired = bool(config.accounts(_state()))
            running = bool(daemon_pids())
            phase = self.pairing.phase if self.pairing is not None else ""
            if phase:
                text = {"waiting": "配对中：在 Muse App 里点这台 Mac", "confirm": "配对中：请确认",
                        "provisioning": "配对中：正在登记", "paired": "配对成功"}.get(phase, f"配对：{phase}")
            else:
                text = ("已配对" if paired else "未配对") + " · " + ("守护进程运行中" if running else "守护进程未运行")
            self.status_item.title = text
            self.title = "●" if running else "◎"
            self.daemon_item.title = "停止守护进程" if running else "启动守护进程"
            self.login_item.state = PLIST.exists()
            if phase == "confirm" and not self.asked_confirm and not self.pair_ui:
                self.asked_confirm = True
                if rumps.alert("确认配对", "Muse App 要求在设备上确认。确认把这台 Mac 配对到你的 Muse 账号吗？",
                               ok="确认", cancel="取消") == 1:
                    self.pairing.confirm()
            if phase == "paired":
                self.pairing = None
                self.pair_result = "paired"
                if self.pair_start_after:
                    rumps.notification("Muse Gadget", "配对成功", "守护进程正在启动，几秒后上线。")
                    threading.Thread(target=self.restart_daemon, daemon=True).start()
                else:
                    rumps.notification("Muse Gadget", "配对成功", "启动守护进程后账号即可上线。")

        # -- pairing -----------------------------------------------------------
        def _token(self, state: Path) -> str | None:
            token = config.sdk_token(state, use_env=False)
            if token:
                return token
            self.set_token(None, state)
            return config.sdk_token(state, use_env=False)

        def pair(self, _sender, account: str = "") -> None:
            if self.pairing is not None:
                rumps.alert("正在配对", "上一次配对还没结束。")
                return
            state = config.account_dir(account, _state()) if account else _state()
            if config.load_json(config.PAIRING_FILE, state):
                if rumps.alert("已经配对过", "要作为新设备重新配对吗？（旧配对作废）", ok="重新配对",
                               cancel="取消") != 1:
                    return
                transfer.forget(state)
            token = self._token(state)
            if not token:
                return
            try:
                name = self.begin_pairing(state, token)
            except Exception as exc:
                rumps.alert("蓝牙", str(exc))
                return
            rumps.alert("开始配对", f"打开手机 Muse App → 添加设备，点「{name}」。\n10 分钟内有效。")

        def begin_pairing(self, state: Path, token: str, log_line=lambda m: None, ui: bool = False,
                          start_after: bool = True) -> str:
            """Start one pairing on the main thread (CoreBluetooth answers on its run loop);
            the advertised name. ``ui``: the control window asks for the confirmation."""
            if self.pairing is not None:
                raise RuntimeError("上一次配对还没结束。")
            from musegadget.platforms.macos import mble, mpair
            run_ = mpair.PairingRun(state, token, log_line=log_line)
            name = run_.start(pump=mble.pump_run_loop)
            self.pairing, self.asked_confirm, self.pair_ui = run_, False, ui
            self.pair_start_after, self.pair_result = start_after, ""

            def wait() -> None:
                ok = run_.wait()
                run_.stop()
                if not ok and self.pairing is run_:
                    self.pair_result = run_.failed or "超时，可以再试一次。"     # before pairing goes
                    self.pairing = None
                    rumps.notification("Muse Gadget", "配对没有完成", self.pair_result)
            threading.Thread(target=wait, daemon=True).start()
            return name

        def cancel_pairing(self) -> None:
            run_ = self.pairing
            if run_ is not None:
                run_.phase = "cancelled"
                run_.done.set()             # wait() returns; the pairing is stopped there
                self.pair_result = "已取消配对。"
                self.pairing = None

        def pair_account(self, _sender) -> None:
            reply = rumps.Window("给这个账号起个名字（字母、数字、- 或 _，如 work）", "再配对一个 Muse 账号",
                                 ok="下一步", cancel="取消", dimensions=(260, 22)).run()
            name = reply.text.strip()
            if not reply.clicked or not name:
                return
            try:
                config.account_dir(name, _state())
            except ValueError as exc:
                rumps.alert("名字不合规", str(exc))
                return
            self.pair(None, name)

        def set_token(self, _sender, state: Path | None = None) -> None:
            state = state or _state()
            reply = rumps.Window("粘贴 Muse SDK token（mgst_ 开头，48 位）。\n在 Muse App → 设置 → 设备 → 开发者模式，"
                                 "或 gadgets.muse.ai 获取。", "SDK token", ok="保存", cancel="取消",
                                 dimensions=(320, 22), secure=True).run()
            if not reply.clicked:
                return
            from token_wizard import save_token, valid_token
            if not valid_token(reply.text):
                rumps.alert("SDK token 不对", "应为 mgst_ 开头的 48 位字符。")
                return
            save_token(state, reply.text)

        def import_pairing(self, _sender) -> None:
            reply = rumps.Window("粘贴从别的设备导出的 pairing.json 或 SDK token", "导入配对", ok="导入",
                                 cancel="取消", dimensions=(360, 160)).run()
            if reply.clicked and reply.text.strip():
                result = transfer.import_text(_state(), reply.text)
                rumps.alert("导入配对", f"已导入：{result['imported']}" if "imported" in result
                            else f"没有导入：{result.get('error')}")
                if "imported" in result:
                    self.restart_daemon()

        # -- daemon ------------------------------------------------------------
        def start_daemon(self) -> None:
            if PLIST.exists():
                launchctl("kickstart", f"gui/{os.getuid()}/{LABEL}")
                return
            state = _state()
            state.mkdir(parents=True, exist_ok=True)
            log = open(state / "app-daemon.log", "ab")
            self.child = subprocess.Popen(daemon_argv(), cwd=str(program), stdout=log, stderr=log,
                                          stdin=subprocess.DEVNULL, env={**os.environ, "MUSEGADGET_STATE_DIR": str(state)})

        def stop_daemon(self) -> None:
            if PLIST.exists():
                launchctl("bootout", f"gui/{os.getuid()}/{LABEL}")
            for pid in daemon_pids():
                try:
                    os.kill(pid, signal.SIGTERM)
                except OSError:
                    pass
            self.child = None

        def restart_daemon(self) -> None:
            self.stop_daemon()
            time.sleep(1)
            if PLIST.exists():
                launchctl("bootstrap", f"gui/{os.getuid()}", str(PLIST))
            else:
                self.start_daemon()

        def launch_daemon(self) -> None:
            """Start the daemon: through launchd when the login item is installed, else as a child."""
            if PLIST.exists():
                launchctl("bootstrap", f"gui/{os.getuid()}", str(PLIST))
                launchctl("kickstart", f"gui/{os.getuid()}/{LABEL}")
            else:
                self.start_daemon()

        def toggle_daemon(self, _sender) -> None:
            if daemon_pids():
                self.stop_daemon()
            else:
                if not config.accounts(_state()):
                    rumps.alert("还没配对", "先选「配对」。")
                    return
                if PLIST.exists():
                    launchctl("bootstrap", f"gui/{os.getuid()}", str(PLIST))
                else:
                    self.start_daemon()
            self.refresh(None)

        def toggle_login(self, _sender) -> None:
            if PLIST.exists():
                self.remove_login()
            else:
                self.install_login()
            self.refresh(None)

        def install_login(self) -> int:
            """The launchd user agent (登录自启); launchctl's exit code."""
            self.stop_daemon()
            PLIST.parent.mkdir(parents=True, exist_ok=True)
            PLIST.write_bytes(autostart_plist(daemon_argv(), _state()))
            return launchctl("bootstrap", f"gui/{os.getuid()}", str(PLIST))

        def remove_login(self) -> int:
            code = launchctl("bootout", f"gui/{os.getuid()}/{LABEL}")
            try:
                PLIST.unlink()
            except FileNotFoundError:
                pass
            return code

        def login_installed(self) -> bool:
            return PLIST.exists()

        def show_log(self, _sender) -> None:
            log = _state() / "windaemon.log"
            if log.exists():
                subprocess.run(["open", "-a", "Console", str(log)])
            else:
                rumps.alert("还没有日志", "守护进程运行后才有。")

        # -- settings ----------------------------------------------------------
        def open_settings(self, which: str) -> None:
            if which == "accessibility":
                macsession.prompt_accessibility()
            elif which == "screen":
                macsession.prompt_screen_recording()
            subprocess.run(["open", SETTINGS[which]])

        def set_network(self, _sender) -> None:
            now = (program / "relay.txt").read_text(encoding="utf-8").strip() if (program / "relay.txt").exists() else ""
            reply = rumps.Window("中转域名（自备 relay，如 relay.example.com），留空 = 不用", "网络", default_text=now,
                                 ok="下一步", cancel="取消", dimensions=(320, 22)).run()
            if not reply.clicked:
                return
            self._save(program / "relay.txt", reply.text.strip())
            now = (program / "proxy.txt").read_text(encoding="utf-8").strip() if (program / "proxy.txt").exists() else ""
            reply = rumps.Window("代理（http://HOST:PORT 或 socks5://HOST:PORT，几个用逗号隔开），留空 = 直连",
                                 "网络", default_text=now, ok="保存", cancel="取消", dimensions=(320, 22)).run()
            if reply.clicked:
                self._save(program / "proxy.txt", reply.text.strip())
                if daemon_pids():
                    self.restart_daemon()

        @staticmethod
        def _save(path: Path, text: str) -> None:
            if text:
                path.write_text(text + "\n", encoding="utf-8")
            elif path.exists():
                path.unlink()

        def set_name(self, _sender) -> None:
            names = config.device_names(_state())
            reply = rumps.Window("在 Muse 里显示的名字（不改系统名）", "设备名称",
                                 default_text=names.get("display_name", ""), ok="保存", cancel="取消",
                                 dimensions=(260, 22)).run()
            if reply.clicked:
                text = reply.text.strip()
                if text:
                    names["display_name"] = text[:64]
                else:
                    names.pop("display_name", None)
                config.save_json(config.DEVICE_FILE, names, _state())
                if daemon_pids():
                    self.restart_daemon()

        def quit(self, _sender) -> None:
            rumps.quit_application()

    app = App()
    try:                                    # rumps' NSApplication delegate class
        from rumps import rumps as rumps_impl
        install_reopen(rumps_impl.NSApp, app.open_dashboard)
    except Exception:
        pass
    app.run()
