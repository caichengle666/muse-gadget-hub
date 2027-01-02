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

# The app's own launchd label. The Terminal script (muse-gadget-mac.sh) keeps
# com.musegadget.daemon: sharing it let an old script autostart (Terminal's python,
# whose permissions are not the app's) pass for the app's.
LABEL = "com.musegadget.hub.daemon"
LEGACY_LABEL = "com.musegadget.daemon"
PLIST = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"
LEGACY_PLIST = Path.home() / "Library" / "LaunchAgents" / f"{LEGACY_LABEL}.plist"
# launchctl exit codes that mean "already so": bootstrap of a loaded service (EEXIST 17,
# EALREADY 37, "Bootstrap failed: 5" on older systems is a real error), bootout of one
# not loaded (ESRCH 3, 113 "Could not find specified service").
ALREADY_LOADED = (17, 37)
NOT_LOADED = (3, 113)
START_WAIT_S = 8.0
STOP_WAIT_S = 8.0           # SIGTERM, then SIGKILL for what is still there
KILL_WAIT_S = 2.0
ALREADY_RUNNING = -17       # start_daemon: a daemon is running already (never two)
LAUNCHD_PATH = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
SETTINGS = {
    "accessibility": "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility",
    "screen": "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture",
    "bluetooth": "x-apple.systempreferences:com.apple.preference.security?Privacy_Bluetooth",
}
ICON_RUNNING = Path(__file__).resolve().parent / "menubar-running.png"
ICON_STOPPED = Path(__file__).resolve().parent / "menubar-stopped.png"
DASHBOARD_ITEM = "打开控制面板"          # the control window (dashboard.py), first in the menu
IPAIR_ITEM = "给 iPad/iPhone 配对…"     # the control window's page for the iOS app's pairing file (USB)


def _state() -> Path:
    from musegadget import config
    return config.state_dir()


def daemon_argv() -> list[str]:
    if getattr(sys, "frozen", False):
        return [sys.executable, "--daemon", "--no-token-prompt"]
    root = Path(__file__).resolve().parent.parent.parent
    return [sys.executable, str(root / "windaemon.py"), "--no-token-prompt"]


def is_daemon_cmdline(cmdline: list[str], app_executable: str | None = None) -> bool:
    """True for a Muse Gadget daemon's argv: ``python …/windaemon.py …`` or the app
    bundle's executable with ``--daemon``. Any other program that happens to take
    ``--daemon`` (gpg-agent, ssh-agent…) is not one."""
    if not cmdline:
        return False
    if any(os.path.basename(arg) == "windaemon.py" for arg in cmdline[:3]):
        return True
    if "--daemon" not in cmdline[1:]:
        return False
    exe = cmdline[0]
    if app_executable and os.path.realpath(exe) == os.path.realpath(app_executable):
        return True
    return exe.endswith(".app/Contents/MacOS/Muse Gadget")


def daemon_pids() -> list[int]:
    """Running daemons of this user (the app's child, launchd's, or a Terminal's)."""
    own = os.getpid()
    app_exe = sys.executable if getattr(sys, "frozen", False) else None
    try:
        import psutil
    except ImportError:
        psutil = None
    if psutil is not None:
        found = []
        uid = os.getuid()
        for proc in psutil.process_iter(["pid", "uids", "cmdline"]):
            try:
                info = proc.info
                if info["pid"] == own or (info.get("uids") and info["uids"].real != uid):
                    continue
                if is_daemon_cmdline(list(info.get("cmdline") or []), app_exe):
                    found.append(int(info["pid"]))
            except Exception:
                continue
        return found
    try:
        out = subprocess.run(["ps", "-x", "-o", "pid=,args="], capture_output=True, text=True,
                             timeout=5).stdout
    except (OSError, subprocess.TimeoutExpired):
        return []
    found = []
    for line in out.splitlines():
        pid, _, args = line.strip().partition(" ")
        if not pid.isdigit() or int(pid) == own:
            continue
        # ps joins argv with spaces, so the bundle path "Muse Gadget.app" is matched whole.
        if ("windaemon.py" in args or (".app/Contents/MacOS/Muse Gadget --daemon" in args)):
            found.append(int(pid))
    return found


def translocated(path: str) -> str | None:
    """Why ``path`` cannot go into a login item: a path that is gone after a restart."""
    if "/AppTranslocation/" in path:
        return ("macOS 正从隔离的临时位置运行这个 App（直接从下载文件夹或 dmg 打开时会这样）。"
                "请先把 Muse Gadget 拖进「应用程序」文件夹，再从那里打开。")
    if path.startswith("/Volumes/"):
        return "App 还在 dmg 里运行。请先把 Muse Gadget 拖进「应用程序」文件夹，再从那里打开。"
    return None


def autostart_plist(argv: list[str], state: Path) -> bytes:
    return plistlib.dumps({
        "Label": LABEL,
        "ProgramArguments": argv,
        # launchd's own PATH is /usr/bin:/bin:/usr/sbin:/sbin: Homebrew tools for system.run
        "EnvironmentVariables": {"MUSEGADGET_STATE_DIR": str(state), "PATH": LAUNCHD_PATH,
                                 "LANG": "en_US.UTF-8"},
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


def _domain() -> str:
    return f"gui/{os.getuid()}"


def launchd_loaded(label: str = LABEL, run=None) -> bool:
    return (run or launchctl)("print", f"{_domain()}/{label}") == 0


def launchd_start(run=None, plist: Path | None = None) -> int:
    """Load the user agent when it is not loaded (a stop boots it out), then start it.
    0 on success, else launchctl's exit code."""
    run = run or launchctl
    plist = plist or PLIST
    if not launchd_loaded(run=run):
        code = run("bootstrap", _domain(), str(plist))
        if code and code not in ALREADY_LOADED:
            return code
        if not code:
            return 0                     # RunAtLoad starts it
    return run("kickstart", f"{_domain()}/{LABEL}")


def launchd_stop(run=None) -> int:
    """Unload the user agent (KeepAlive would restart a killed daemon). 0 when it is not loaded."""
    code = (run or launchctl)("bootout", f"{_domain()}/{LABEL}")
    return 0 if code in NOT_LOADED else code


def remove_legacy_autostart(run=None) -> bool:
    """Take out the Terminal script's login item (old label), so two daemons never run.
    True when one was removed."""
    if not LEGACY_PLIST.exists():
        return False
    (run or launchctl)("bootout", f"{_domain()}/{LEGACY_LABEL}")
    try:
        LEGACY_PLIST.unlink()
    except OSError:
        return False
    return True


def legacy_is_app(plist: Path = LEGACY_PLIST) -> bool:
    """The old-label login item was written by an earlier version of this app."""
    try:
        argv = plistlib.loads(plist.read_bytes()).get("ProgramArguments") or []
    except Exception:
        return False
    return bool(argv) and ".app/Contents/MacOS/" in str(argv[0])


def stop_daemons(pids=None, kill=os.kill, sleep=time.sleep, clock=time.monotonic,
                 reap=lambda: None, timeout: float = STOP_WAIT_S) -> list[int]:
    """SIGTERM every daemon of this user, wait until none is left (up to ``timeout``),
    then SIGKILL what is still there. The pids still running afterwards ([] when all went)."""
    pids = pids or daemon_pids

    def wait(seconds: float) -> list[int]:
        deadline = clock() + seconds
        while True:
            reap()
            left = pids()
            if not left or clock() >= deadline:
                return left
            sleep(0.2)
    for pid in pids():
        try:
            kill(pid, signal.SIGTERM)
        except OSError:
            pass
    left = wait(timeout)
    if not left:
        return []
    for pid in left:
        try:
            kill(pid, signal.SIGKILL)
        except OSError:
            pass
    return wait(KILL_WAIT_S)


INDICATOR_MODULE = "musegadget.platforms.macos.mindicator"


def indicator_pids() -> list[int]:
    """This user's on-screen indicator children (they exit with their daemon; a stray one
    left by a crash still holds the app bundle open)."""
    try:
        import psutil
    except ImportError:
        return []
    uid, found = os.getuid(), []
    for proc in psutil.process_iter(["pid", "uids", "cmdline"]):
        try:
            info = proc.info
            if info.get("uids") and info["uids"].real != uid:
                continue
            if INDICATOR_MODULE in (info.get("cmdline") or []):
                found.append(int(info["pid"]))
        except Exception:
            continue
    return found


def stop_everything(run=None, stop=None, kill=os.kill) -> list[int]:
    """「完全退出」: unload both login agents for this session (their plists stay, so the
    login item still starts at the next login), stop every daemon (SIGKILL after the wait)
    and any indicator left over, so the app can be replaced or deleted. The pids still
    running afterwards ([] when all went)."""
    run = run or launchctl
    for label in (LABEL, LEGACY_LABEL):
        run("bootout", f"{_domain()}/{label}")
    left = (stop or stop_daemons)()
    for pid in indicator_pids():
        try:
            kill(pid, signal.SIGKILL)
        except OSError:
            pass
    return left


def bootstrap_agent(plist: Path | None = None, run=None, sleep=time.sleep) -> int:
    """Load the login item: bootout, bootstrap (once more after a moment on 5, an
    I/O error launchd gives while the old instance is still going away). A non-zero
    bootstrap whose service is loaded anyway counts: it is kickstarted. 0 on success,
    else launchctl's exit code."""
    run = run or launchctl
    plist = plist or PLIST
    target = f"{_domain()}/{LABEL}"
    run("bootout", target)
    code = run("bootstrap", _domain(), str(plist))
    if code == 5:
        sleep(1.0)
        code = run("bootstrap", _domain(), str(plist))
    if code == 0:
        return 0
    if code in ALREADY_LOADED or launchd_loaded(run=run):
        kick = run("kickstart", target)
        return 0 if kick == 0 or code in ALREADY_LOADED else code
    return code


def wait_for_daemon(timeout: float = START_WAIT_S, sleep=time.sleep, clock=time.monotonic) -> bool:
    deadline = clock() + timeout
    while clock() < deadline:
        if daemon_pids():
            return True
        sleep(0.3)
    return bool(daemon_pids())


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
    from musegadget import config
    from musegadget.platforms.macos import macsession

    class App(rumps.App):
        def __init__(self) -> None:
            self.has_icons = ICON_RUNNING.exists() and ICON_STOPPED.exists()
            if self.has_icons:
                # template images: macOS tints them for a light or dark menu bar
                super().__init__("Muse Gadget", icon=str(ICON_STOPPED), template=True, quit_button=None)
            else:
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
                rumps.MenuItem("添加账号（导入配对）…", callback=self.import_pairing),
                rumps.MenuItem(IPAIR_ITEM, callback=lambda _: self.open_ipair()),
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
                rumps.MenuItem("完全退出（停止服务）", callback=self.quit_all),
            ]
            self.timer = rumps.Timer(self.refresh, 2)
            self.timer.start()
            self.first_open = rumps.Timer(self._open_at_launch, 0.5)
            if show_window:
                self.first_open.start()
            if LEGACY_PLIST.exists() and legacy_is_app() and not PLIST.exists():
                # an earlier version of the app installed its login item under the old label
                try:
                    data = plistlib.loads(LEGACY_PLIST.read_bytes())
                    remove_legacy_autostart()
                    if not translocated(daemon_argv()[0]):
                        PLIST.parent.mkdir(parents=True, exist_ok=True)
                        PLIST.write_bytes(autostart_plist(daemon_argv(), Path(
                            (data.get("EnvironmentVariables") or {}).get("MUSEGADGET_STATE_DIR") or _state())))
                except Exception:
                    pass
            self.refresh(None)
            if os.environ.pop("MUSEGADGET_PROGRAM_UPDATED", "") and daemon_pids():
                # a daemon of the previous version would import new files next to its old ones
                threading.Thread(target=self.restart_daemon, daemon=True).start()
            elif config.accounts(_state()) and not daemon_pids():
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

        def open_ipair(self) -> None:
            """给 iPad/iPhone 配对: the control window on its page for the iOS app's pairing file."""
            self.open_dashboard()
            if self.dashboard is not None and self.dashboard.window is not None:
                self.dashboard.nav("ios")

        def state_dir(self) -> Path:
            return _state()

        # -- status ------------------------------------------------------------
        def refresh(self, _sender) -> None:
            paired = bool(config.accounts(_state()))
            running = bool(daemon_pids())
            phase = self.pairing.phase if self.pairing is not None else ""
            if phase:
                text = {"starting": "配对中：正在打开蓝牙", "waiting": "配对中：在 Muse App 里点这台 Mac", "confirm": "配对中：请确认",
                        "provisioning": "配对中：正在登记", "paired": "配对成功"}.get(phase, f"配对：{phase}")
            else:
                text = ("已配对" if paired else "未配对") + " · " + ("守护进程运行中" if running else "守护进程未运行")
            self.status_item.title = text
            if self.has_icons:
                icon = str(ICON_RUNNING if running else ICON_STOPPED)
                if self.icon != icon:
                    self.icon = icon
            else:
                self.title = "●" if running else "◎"
            self.daemon_item.title = "停止守护进程" if running else "启动守护进程"
            self.login_item.state = PLIST.exists()
            if phase == "confirm" and not self.asked_confirm and not self.pair_ui:
                self.asked_confirm = True
                run_ = self.pairing
                answer = rumps.alert("确认配对", "Muse App 要求在设备上确认。确认把这台 Mac 配对到你的 Muse 账号吗？",
                                     ok="确认", cancel="取消")
                # the dialog is modal: the run may have failed or timed out meanwhile
                if self.pairing is run_ and run_ is not None:
                    if answer == 1:
                        if not run_.confirm():
                            rumps.notification("Muse Gadget", "配对没有完成", "确认时配对已经结束，请重新配对。")
                    else:
                        self.cancel_pairing()
                return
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
            made_here = bool(account) and not state.exists()
            replace = False
            if config.load_json(config.PAIRING_FILE, state):
                if rumps.alert("已经配对过", "要作为新设备重新配对吗？（新配对成功后旧配对作废，失败则保留旧配对）",
                               ok="重新配对", cancel="取消") != 1:
                    return
                replace = True
            token = self._token(state)
            if not token:
                return
            try:
                name = self.begin_pairing(state, token, replace=replace, made_here=made_here)
            except Exception as exc:
                rumps.alert("蓝牙", str(exc))
                return
            rumps.alert("开始配对", f"打开手机 Muse App → 添加设备，点「{name}」。\n10 分钟内有效。")

        def begin_pairing(self, state: Path, token: str, log_line=lambda m: None, ui: bool = False,
                          start_after: bool = True, replace: bool = False, made_here: bool = False) -> str:
            """Start one pairing on the main thread (CoreBluetooth answers on its run loop);
            the advertised name. ``ui``: the control window asks for the confirmation.
            ``replace``: pair again as a new device, the old pairing kept until it succeeds.
            The run is ``self.pairing`` (phase "starting") before start() pumps the run loop,
            so a second 开始配对 clicked meanwhile is refused; a failed start stops it.
            ``made_here``: the account folder was made for this pairing; a failed, timed-out
            or cancelled one removes it again (musegadget.transfer.discard_unfinished_dir)."""
            if self.pairing is not None:
                raise RuntimeError("上一次配对还没结束。")
            from musegadget.platforms.macos import mble, mpair
            from musegadget import transfer
            run_ = mpair.PairingRun(state, token, log_line=log_line, replace=replace)
            run_.made_here = made_here

            def discard() -> None:
                if made_here:
                    transfer.discard_unfinished_dir(state)
            self.pairing, self.asked_confirm, self.pair_ui = run_, False, ui
            self.pair_start_after, self.pair_result = start_after, ""
            try:
                name = run_.start(pump=mble.pump_run_loop)      # stops itself when it fails
                if run_.cancelled.is_set():
                    raise RuntimeError("已取消配对。")
            except BaseException:
                run_.stop()
                discard()
                if self.pairing is run_:
                    self.pairing = None
                raise

            def wait() -> None:
                try:
                    ok = run_.wait()
                finally:
                    run_.stop()
                if not ok:
                    discard()                       # failed, timed out or cancelled
                if not ok and self.pairing is run_:
                    self.pair_result = run_.failed or "超时，可以再试一次。"     # before pairing goes
                    self.pairing = None
                    rumps.notification("Muse Gadget", "配对没有完成", self.pair_result)
            threading.Thread(target=wait, daemon=True).start()
            return name

        def cancel_pairing(self) -> None:
            run_ = self.pairing
            if run_ is not None:
                run_.cancel()               # wait() returns False; the pairing is stopped there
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
            """Importing lives in the control window's 添加账号: it adds an account (never
            overwrites one) and clears a pasted credential from the clipboard."""
            self.open_dashboard()
            if self.dashboard is not None:
                has_main = any(n == config.MAIN_ACCOUNT for n, _ in config.accounts(_state()))
                self.dashboard.add_account(has_main)      # as its own 添加账号 / 配对主账号 button

        # -- daemon ------------------------------------------------------------
        def start_daemon(self) -> int:
            """Start the daemon; 0 when it started, ALREADY_RUNNING when one runs (never
            two with the same identity), else a launchctl / exit code."""
            if self.child is not None and self.child.poll() is not None:
                self.child = None           # reap one that exited by itself
            if daemon_pids():
                return ALREADY_RUNNING
            if PLIST.exists():
                return launchd_start()
            state = _state()
            state.mkdir(parents=True, exist_ok=True)
            with open(state / "app-daemon.log", "ab") as log:     # the child keeps its own copy
                self.child = subprocess.Popen(daemon_argv(), cwd=str(program), stdout=log, stderr=log,
                                              stdin=subprocess.DEVNULL, close_fds=True,
                                              env={**os.environ, "MUSEGADGET_STATE_DIR": str(state)})
            return 0

        def stop_daemon(self) -> int:
            """Stop every daemon of this user and wait until none is left (SIGKILL after
            STOP_WAIT_S); launchctl's code, or 1 when one could not be stopped."""
            code = launchd_stop() if PLIST.exists() else 0
            child = self.child

            def reap() -> None:
                if child is not None:
                    child.poll()
            left = stop_daemons(reap=reap)
            self.child = None
            return code or (1 if left else 0)

        def restart_daemon(self) -> int:
            self.stop_daemon()
            return self.start_daemon()

        def launch_daemon(self) -> int:
            """Start the daemon: through launchd when the login item is installed, else as a
            child. Raises RuntimeError when it did not come up."""
            code = self.start_daemon()
            if code == ALREADY_RUNNING:
                raise RuntimeError(f"守护进程已经在运行（PID {', '.join(map(str, daemon_pids()))}），"
                                   "先停止它再启动")
            if code:
                raise RuntimeError(f"launchctl 退出码 {code}（launchctl print {_domain()}/{LABEL} 可查原因）")
            if not wait_for_daemon():
                raise RuntimeError("守护进程没有起来，请看日志")
            return 0

        def toggle_daemon(self, _sender) -> None:
            if daemon_pids():
                code = self.stop_daemon()
                if code:
                    rumps.alert("停止失败", f"launchctl 退出码 {code}")
            else:
                if not config.accounts(_state()):
                    rumps.alert("还没配对", "先选「配对」。")
                    return
                try:
                    self.launch_daemon()
                except RuntimeError as exc:
                    rumps.alert("启动失败", str(exc))
            self.refresh(None)

        def toggle_login(self, _sender) -> None:
            try:
                if PLIST.exists():
                    self.remove_login()
                else:
                    code = self.install_login()
                    if code:
                        rumps.alert("登录自启没有打开",
                                    f"launchctl bootstrap 退出码 {code}（launchctl print {_domain()}/{LABEL} "
                                    "可查原因）。如果「系统设置 → 通用 → 登录项」里 Muse Gadget 的"
                                    "「允许在后台」是关着的，请打开后再试。")
            except RuntimeError as exc:
                rumps.alert("登录自启", str(exc))
            self.refresh(None)

        def install_login(self) -> int:
            """The launchd user agent (登录自启); launchctl's exit code."""
            argv = daemon_argv()
            why = translocated(argv[0])
            if why:
                raise RuntimeError(why)
            was_running = bool(daemon_pids())
            self.stop_daemon()
            remove_legacy_autostart()
            PLIST.parent.mkdir(parents=True, exist_ok=True)
            PLIST.write_bytes(autostart_plist(argv, _state()))
            code = bootstrap_agent(PLIST)
            if code:
                # not loaded: no login item (the checkmark stays off), and the daemon
                # that ran before comes back as a child
                launchctl("bootout", f"{_domain()}/{LABEL}")
                try:
                    PLIST.unlink()
                except FileNotFoundError:
                    pass
                if was_running:
                    self.start_daemon()
            return code

        def remove_login(self) -> int:
            code = launchd_stop()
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

        def quit_all(self, _sender) -> None:
            """Stop the daemon and the indicator too (to replace or delete the app); the
            login item, when on, starts the daemon again at the next login."""
            child = self.child

            def reap() -> None:
                if child is not None:
                    child.poll()
            left = stop_everything(stop=lambda: stop_daemons(reap=reap))
            self.child = None
            if left:
                rumps.alert("还有进程没停", f"PID {', '.join(map(str, left))}。可以在终端里 kill -9 它们。")
            rumps.quit_application()

    app = App()
    try:                                    # rumps' NSApplication delegate class
        from rumps import rumps as rumps_impl
        install_reopen(rumps_impl.NSApp, app.open_dashboard)
    except Exception:
        pass
    app.run()
