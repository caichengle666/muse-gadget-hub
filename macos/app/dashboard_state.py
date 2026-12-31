"""Everything the Mac control window (dashboard.py) shows and checks, without AppKit.

The window is the Mac's copy of windows/Muse-Gadget-Gui.cpp: it reads the same files
the daemon writes in the state dir (control-status.json, daemon-status.json,
ai-chat.json, muse.json, notes.json, primary.txt, options.json, device.json) and the
owner's proxy.txt / relay.txt in the program folder, and writes the same ones back,
with the same rules and the same Chinese texts as the Windows control center. This
module does the reading, formatting and validation so it runs (and is tested) on any
system; dashboard.py only draws it and calls these functions.
"""

from __future__ import annotations

import configparser
import datetime
import json
import os
import socket
import time
from dataclasses import dataclass, field
from pathlib import Path

from musegadget import config

# --- appearance (Muse-Gadget-Gui.cpp kAccents / ApplyThemePalette) ------------------------

# name, a, b, headA, headB
ACCENTS = (
    ("紫", (99, 102, 241), (168, 85, 247), (49, 46, 129), (88, 28, 135)),
    ("蓝", (59, 130, 246), (6, 182, 212), (30, 58, 138), (21, 94, 117)),
    ("粉", (236, 72, 153), (244, 63, 94), (131, 24, 67), (136, 19, 55)),
    ("红", (239, 68, 68), (249, 115, 22), (127, 29, 29), (124, 45, 18)),
    ("橙", (249, 115, 22), (245, 158, 11), (124, 45, 18), (120, 53, 15)),
    ("绿", (34, 197, 94), (20, 184, 166), (20, 83, 45), (19, 78, 74)),
    ("棕", (160, 120, 86), (196, 154, 108), (63, 46, 34), (92, 68, 51)),
    ("石墨", (100, 116, 139), (148, 163, 184), (30, 41, 59), (51, 65, 85)),
)
MODE_DARK, MODE_LIGHT, MODE_SYSTEM = 0, 1, 2
MODE_NAMES = ("深色", "浅色", "跟随系统")
DEFAULT_ACCENT = 1
DEFAULT_MODE = MODE_SYSTEM
WHITE = (255, 255, 255)
BLACK = (0, 0, 0)
# Avatar colours: an account always gets the same one (Chat.colors on Android, ChatColor on Windows).
CHAT_COLORS = ((99, 102, 241), (236, 72, 153), (34, 197, 94), (249, 115, 22),
               (6, 182, 212), (168, 85, 247), (234, 179, 8), (239, 68, 68))


def blend(fg: tuple, bg: tuple, alpha256: int) -> tuple:
    """fg over bg at alpha/256 (the Windows Blend)."""
    return tuple((f * alpha256 + b * (256 - alpha256)) // 256 for f, b in zip(fg, bg))


def palette(dark: bool, accent: int) -> dict:
    """The colours of one theme as RGB tuples: bg, card, card_alt, line, text, sub, hint,
    green, amber, red, accent, primary, and the accent's a, b, head_a, head_b."""
    _, a, b, head_a, head_b = ACCENTS[accent if 0 <= accent < len(ACCENTS) else DEFAULT_ACCENT]
    if dark:
        out = dict(bg=(15, 17, 22), card=(24, 27, 34), card_alt=(30, 34, 42), line=(44, 49, 60),
                   text=(238, 240, 244), sub=(160, 167, 180), hint=(128, 136, 150),
                   green=(52, 211, 120), amber=(245, 170, 40), red=(248, 96, 96),
                   accent=blend(a, WHITE, 210))
    else:
        out = dict(bg=(243, 245, 248), card=WHITE, card_alt=(248, 249, 251), line=(225, 229, 236),
                   text=(22, 25, 31), sub=(88, 96, 110), hint=(110, 118, 132),
                   green=(21, 128, 61), amber=(161, 98, 7), red=(185, 28, 28),
                   accent=blend(a, head_a, 150))
    out.update(primary=blend(a, head_a, 150), a=a, b=b, head_a=head_a, head_b=head_b, dark=dark)
    return out


def is_dark(mode: int, system_dark: bool) -> bool:
    return mode == MODE_DARK or (mode == MODE_SYSTEM and system_dark)


SETTINGS_FILE = "ui-theme.ini"      # same name and sections as the Windows control center


class UiSettings:
    """ui-theme.ini in the state dir: [appearance] accent / mode, [chat] seen:<key>."""

    def __init__(self, state: Path) -> None:
        self.path = Path(state) / SETTINGS_FILE
        self.parser = self._parser()
        try:
            self.parser.read(self.path, encoding="utf-8")
        except (OSError, configparser.Error):
            self.parser = self._parser()

    @staticmethod
    def _parser() -> configparser.ConfigParser:
        # Only "=" separates (keys hold ":" like "seen:main|work"), case kept, as GetPrivateProfileString.
        parser = configparser.ConfigParser(interpolation=None, delimiters=("=",))
        parser.optionxform = str
        return parser

    def _int(self, section: str, key: str, fallback: int) -> int:
        try:
            return int(self.parser.get(section, key, fallback=str(fallback)))
        except ValueError:
            return fallback

    def _set(self, section: str, key: str, value) -> None:
        if not self.parser.has_section(section):
            self.parser.add_section(section)
        self.parser.set(section, key, str(value))
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(self.path.name + ".tmp")
            with open(tmp, "w", encoding="utf-8") as stream:
                self.parser.write(stream)
            os.replace(tmp, self.path)
        except OSError:
            pass

    @property
    def accent(self) -> int:
        value = self._int("appearance", "accent", DEFAULT_ACCENT)
        return value if 0 <= value < len(ACCENTS) else DEFAULT_ACCENT

    @accent.setter
    def accent(self, value: int) -> None:
        self._set("appearance", "accent", int(value))

    @property
    def mode(self) -> int:
        value = self._int("appearance", "mode", DEFAULT_MODE)
        return value if value in (MODE_DARK, MODE_LIGHT, MODE_SYSTEM) else DEFAULT_MODE

    @mode.setter
    def mode(self, value: int) -> None:
        self._set("appearance", "mode", int(value))

    def seen(self, key: str) -> int:
        return self._int("chat", "seen:" + key, 0)

    def mark_seen(self, key: str, seq: int) -> None:
        if seq > self.seen(key):
            self._set("chat", "seen:" + key, int(seq))

    def seen_map(self) -> dict:
        if not self.parser.has_section("chat"):
            return {}
        out = {}
        for key, value in self.parser.items("chat"):
            if key.startswith("seen:"):
                try:
                    out[key[5:]] = int(value)
                except ValueError:
                    pass
        return out


# --- small formatting helpers --------------------------------------------------------------

def local_clock(unix_seconds: float) -> str:
    if not unix_seconds or unix_seconds <= 0:
        return "--:--:--"
    try:
        return datetime.datetime.fromtimestamp(unix_seconds).strftime("%H:%M:%S")
    except (OverflowError, OSError, ValueError):
        return "--:--:--"


def duration_text(seconds: float) -> str:
    """12:03:09, or 2 天 01:00:05 past a day; 未知 for a negative span."""
    if seconds < 0:
        return "未知"
    total = int(seconds)
    days, hours, minutes, secs = total // 86400, (total // 3600) % 24, (total // 60) % 60, total % 60
    if days:
        return f"{days} 天 {hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{total // 3600:02d}:{minutes:02d}:{secs:02d}"


def proxy_label(proxy: str) -> str:
    """The proxy as host:port, without scheme, user name or password."""
    if not proxy:
        return "未同步"
    if proxy == "direct":
        return "直连"
    if "://" in proxy:
        proxy = proxy.split("://", 1)[1]
    if "@" in proxy:
        proxy = proxy.rsplit("@", 1)[1]
    for ch in "/?#":
        if ch in proxy:
            proxy = proxy.split(ch, 1)[0]
    return proxy


def file_size_text(path: Path) -> str:
    try:
        size = Path(path).stat().st_size
    except OSError:
        return "不存在"
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size / 1024:.1f} KB"
    return f"{size / (1024 * 1024):.1f} MB"


def short_time(when: str) -> str:
    """2026-12-22T14:30:05+08:00 (msglog.now_iso, already local) -> 12-22 14:30."""
    when = when or ""
    return when[5:10] + " " + when[11:16] if len(when) >= 16 else when


def one_line(text: str) -> str:
    return (text or "").replace("\r", "").replace("\n", " ")


def read_json(path: Path):
    """A JSON file as written by the daemon (BOM tolerated); None when missing or broken."""
    try:
        text = Path(path).read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError):
        return None
    if not text.strip():
        return None
    try:
        return json.loads(text)
    except ValueError:
        return None


def read_text(path: Path) -> str:
    try:
        return Path(path).read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError):
        return ""


def _str(value, fallback: str = "") -> str:
    return value if isinstance(value, str) else fallback


def _num(value, fallback: float = 0) -> float:
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else fallback


def project_version(program: Path) -> str:
    for line in read_text(Path(program) / "musegadget" / "__init__.py").splitlines():
        if line.startswith("__version__"):
            return line.split("=", 1)[1].strip().strip("\"'")
    return ""


def machine_name() -> str:
    try:
        return socket.gethostname() or "Mac"
    except OSError:
        return "Mac"


# --- state snapshot (ReadState) --------------------------------------------------------------

ROLE_PRIMARY = "主账号"
ROLE_EXTRA = "辅助账号"
FRESH_S = 10


@dataclass
class Account:
    name: str                         # the id: main or its folder under accounts/
    muse: str = ""
    note: str = ""
    shown: str = ""
    connected: bool = False
    primary: bool = False
    command: str = ""
    last_ok: bool = False
    duration_ms: int = 0
    last_error: str = ""
    msg_from: str = ""
    msg_to: str = ""
    msg_time: str = ""
    msg_ok: bool = False

    @property
    def label(self) -> str:
        return self.shown or self.name

    def choice(self) -> str:
        """For pickers: the shown name, its id when they differ, and the note."""
        base = self.name if self.label == self.name else f"{self.label}（{self.name}）"
        return base + (f" · {self.note}" if self.note else "")

    def outcome(self) -> str:
        text = f"{'成功' if self.last_ok else '失败'}  ·  {self.duration_ms} ms"
        if not self.last_ok and self.last_error:
            text += f"  ·  {self.last_error}"
        return text


@dataclass
class ChatMsg:
    from_id: str = ""
    to_id: str = ""
    sender: str = ""
    to: str = ""
    from_note: str = ""
    to_note: str = ""
    from_role: str = ""
    to_role: str = ""
    time: str = ""
    text: str = ""
    error: str = ""
    seq: int = 0
    ok: bool = False


@dataclass
class Snapshot:
    valid: bool = True
    snapshot_fresh: bool = False
    diagnostics_fresh: bool = False
    proxy_latency_ms: int | None = None
    proxy_probe_failed: bool = False
    daemon_alive: bool = False
    running: bool = False
    daemon_pid: int = 0
    daemon_pids: list = field(default_factory=list)
    snapshot_updated_at: float = 0
    daemon_started_at: float = 0
    version: str = ""
    hostname: str = ""
    proxy: str = ""
    relay: str = ""
    controller: str = ""
    control_left: int = 0
    launch_agent: bool = False
    accounts: list = field(default_factory=list)
    chat: list = field(default_factory=list)      # newest first, at most 200

    def online_count(self) -> int:
        return sum(1 for a in self.accounts if a.connected) if self.snapshot_fresh else 0

    def has_main(self) -> bool:
        return any(a.name == config.MAIN_ACCOUNT for a in self.accounts)

    def account(self, name: str) -> Account | None:
        return next((a for a in self.accounts if a.name == name), None)

    def digest(self, clock: bool = True) -> tuple:
        """What the window draws, to skip a redraw when nothing changed. ``clock=False``
        leaves out the heartbeat time, which the overview updates in place."""
        return (self.snapshot_fresh, self.diagnostics_fresh, self.running, self.daemon_pid,
                int(self.snapshot_updated_at) if clock else 0, self.daemon_started_at, self.version, self.hostname,
                self.proxy, self.relay, self.controller, self.control_left, self.launch_agent,
                self.proxy_latency_ms, self.proxy_probe_failed,
                tuple(tuple(vars(a).values()) for a in self.accounts),
                tuple((m.seq, m.ok, m.sender, m.to, m.from_role, m.to_role) for m in self.chat[:200]),
                len(self.chat))


def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def paired_names(state: Path) -> list:
    return [n for n, _ in config.accounts(Path(state))]


def read_snapshot(state: Path, program: Path, *, now: float | None = None, daemon_pids=None,
                  alive=pid_alive, launch_agent: bool = False, hostname: str | None = None) -> Snapshot:
    """One read of the state dir, as the Windows control center's ReadState."""
    state, program = Path(state), Path(program)
    now = time.time() if now is None else now
    snap = Snapshot(version=project_version(program), hostname=hostname or machine_name(),
                    launch_agent=launch_agent)
    snap.daemon_pids = list(daemon_pids() if callable(daemon_pids) else (daemon_pids or []))

    root = read_json(state / "control-status.json")
    if isinstance(root, dict):
        updated = _num(root.get("updated_at"))
        age = now - updated
        snap.snapshot_updated_at = updated
        snap.snapshot_fresh = updated > 0 and -5 <= age <= FRESH_S
        control = root.get("control")
        if isinstance(control, dict):
            snap.controller = _str(control.get("holder"))
            snap.control_left = int(_num(control.get("left_s")))
        for item in root.get("accounts") or []:
            if not isinstance(item, dict):
                continue
            a = Account(name=_str(item.get("name"), "Muse 账号"), muse=_str(item.get("muse_name")),
                        note=_str(item.get("note")), connected=item.get("connected") is True,
                        primary=item.get("primary") is True)
            recent = item.get("recent_commands")
            if isinstance(recent, list) and recent and isinstance(recent[0], dict):
                last = recent[0]
                a.command = _str(last.get("command"))
                a.last_ok = last.get("ok") is True
                a.duration_ms = int(_num(last.get("duration_ms")))
                a.last_error = _str(last.get("error"))
            message = item.get("recent_message")
            if snap.snapshot_fresh and isinstance(message, dict):      # a stopped daemon's is gone
                a.msg_from = _str(message.get("from_label")) or _str(message.get("from_account"))
                a.msg_to = _str(message.get("to_label")) or _str(message.get("to_account"))
                a.msg_ok = message.get("ok") is True
                when = _str(message.get("time"))
                a.msg_time = short_time(when) if when else "—"
            snap.accounts.append(a)

    chat = read_json(state / "ai-chat.json")
    entries = chat.get("messages") if isinstance(chat, dict) else chat
    for item in entries if isinstance(entries, list) else []:
        if not isinstance(item, dict):
            continue
        text = _str(item.get("text")).replace("\r", "").replace("\t", " ")
        snap.chat.append(ChatMsg(
            from_id=_str(item.get("from_account")), to_id=_str(item.get("to_account")),
            sender=_str(item.get("from_label")), to=_str(item.get("to_label")),
            from_note=_str(item.get("from_note")), to_note=_str(item.get("to_note")),
            from_role=_str(item.get("from_role")), to_role=_str(item.get("to_role")),
            seq=int(_num(item.get("seq"))), time=short_time(_str(item.get("time"))),
            text=text, error=_str(item.get("error")), ok=item.get("ok") is True))
        if len(snap.chat) >= 200:
            break

    diagnostics = read_json(state / "daemon-status.json")
    if isinstance(diagnostics, dict):
        updated = _num(diagnostics.get("updated_at"))
        age = now - updated
        snap.diagnostics_fresh = updated > 0 and -5 <= age <= FRESH_S
        pid = int(_num(diagnostics.get("pid")))
        snap.daemon_alive = alive(pid) and (not snap.daemon_pids or pid in snap.daemon_pids)
        if snap.diagnostics_fresh or snap.daemon_alive:
            snap.daemon_pid = pid
        if snap.diagnostics_fresh:
            snap.daemon_started_at = _num(diagnostics.get("started_at"))
            snap.version = _str(diagnostics.get("version")) or snap.version
            snap.hostname = _str(diagnostics.get("hostname")) or snap.hostname
            snap.proxy = _str(diagnostics.get("proxy"), "direct")
            snap.relay = _str(diagnostics.get("relay"))
            for entry in diagnostics.get("proxies") or []:
                if not isinstance(entry, dict) or entry.get("in_use") is not True:
                    continue
                latency = entry.get("latency_ms")
                if isinstance(latency, (int, float)) and not isinstance(latency, bool):
                    snap.proxy_latency_ms = int(latency)
                snap.proxy_probe_failed = bool(_str(entry.get("error")))
                break

    if not snap.accounts:              # daemon stopped: the paired accounts from disk
        snap.accounts = [Account(name=n) for n in paired_names(state)]
        primary = config.primary_account(state)
        for a in snap.accounts:
            a.primary = a.name == primary
        if not primary and snap.accounts:
            snap.accounts[0].primary = True
    # notes.json is read here too, so a note shows at once and while the daemon is stopped.
    notes = read_json(state / config.NOTES_FILE)
    if isinstance(notes, dict):
        for a in snap.accounts:
            a.note = _str(notes.get(a.name)).strip()
    # The Muse's name, else the id; duplicates get 1, 2, 3 (config.display_names).
    for a in snap.accounts:
        if not a.muse:
            try:
                a.muse = config.muse_name(config.account_dir(a.name, state))
            except ValueError:
                a.muse = ""
    shown = config.display_names([(a.name, a.muse) for a in snap.accounts])
    for a in snap.accounts:
        a.shown = shown.get(a.name, a.name)
    # 对话: names as the accounts are shown now (droidapp.chat_names / Windows resolve).
    by_id = {a.name: a for a in snap.accounts}
    for m in snap.chat:
        for side in ("from", "to"):
            ident = getattr(m, side + "_id")
            name_attr = "sender" if side == "from" else "to"
            a = by_id.get(ident)
            if a is not None:
                if a.label != ident or not getattr(m, name_attr):
                    setattr(m, name_attr, a.label)
                setattr(m, side + "_note", a.note)
                setattr(m, side + "_role", ROLE_PRIMARY if a.primary else ROLE_EXTRA)
            if not getattr(m, name_attr):
                setattr(m, name_attr, ident or "?")
    snap.running = snap.snapshot_fresh or snap.daemon_alive or bool(snap.daemon_pids)
    return snap


# --- status model (CurrentStatus / StatusTimeText) -------------------------------------------

@dataclass
class Pending:
    action: str                 # toggle | restart | autostart | remove_autostart
    start_target: bool = True
    since: float = 0.0          # time.monotonic()
    since_unix: float = 0.0


ACTION_NAMES = {"toggle": "启停守护进程", "restart": "重启守护进程",
                "autostart": "安装登录自启", "remove_autostart": "卸载登录自启"}
PENDING_TIMEOUT_S = 30


def find_pending(pending: list, action: str) -> Pending | None:
    return next((p for p in pending if p.action == action), None)


def status(snap: Snapshot | None, pending: list = ()) -> tuple:
    """(title, colour key) of the daemon, shared by the sidebar, the overview and the menu bar."""
    if snap is None or not snap.valid:
        return "正在读取状态…", "hint"
    p = find_pending(list(pending), "toggle")
    if p is not None:
        return ("正在启动守护进程…" if p.start_target else "正在停止守护进程…"), "amber"
    total, online = len(snap.accounts), snap.online_count()
    if snap.snapshot_fresh:
        if online > 0:
            return f"在线 · {online}/{total} 个账号已连接", "green"
        return "已启动 · 尚未连上 Muse", "amber"
    if snap.running:
        return "运行中 · 等待状态同步", "amber"
    if total == 0:
        return "未配对 · 请先配对账号", "hint"
    return ("已停止 · 已安装登录自启" if snap.launch_agent else "已停止"), "hint"


def status_time_text(snap: Snapshot | None) -> str:
    if snap is not None and snap.snapshot_fresh:
        return "状态更新于 " + local_clock(snap.snapshot_updated_at)
    return "状态未同步"


def resolve_pending(pending: list, snap: Snapshot, now: float | None = None) -> tuple:
    """Settle pending operations against the latest state: (still pending, [(notice, kind)])."""
    now = time.monotonic() if now is None else now
    left, notices = [], []
    for p in pending:
        if p.action == "toggle":
            done = snap.running if p.start_target else not snap.running
        elif p.action == "restart":
            done = snap.running and snap.diagnostics_fresh and snap.daemon_started_at >= p.since_unix - 1
        elif p.action == "autostart":
            done = snap.launch_agent
        elif p.action == "remove_autostart":
            done = not snap.launch_agent
        else:
            done = True
        if done:
            if p.action == "toggle":
                notices.append(("守护进程已在后台启动。" if p.start_target else "守护进程已停止。", "success"))
            elif p.action == "restart":
                notices.append(("守护进程已重启，新配置已生效。", "success"))
            elif p.action == "remove_autostart":
                notices.append(("登录自启已卸载。", "success"))
            else:
                notices.append(("登录自启已安装。", "success"))
            continue
        timeout = PENDING_TIMEOUT_S * (2 if p.action == "restart" else 1)
        if now - p.since > timeout:
            notices.append((f"{ACTION_NAMES.get(p.action, '操作')}没有按时生效，详情见设置 › 操作日志。", "warning"))
            continue
        left.append(p)
    return left, notices


# --- 设备总览 -------------------------------------------------------------------------------

def hero_detail(snap: Snapshot) -> str:
    detail = f"{len(snap.accounts)} 个已配对账号" if snap.accounts else "还没有配对的账号"
    if snap.controller:
        detail += f"  ·  键鼠控制者 {snap.controller}（剩余 {snap.control_left} 秒）"
    return detail


def hero_cells(snap: Snapshot, now: float | None = None) -> list:
    """网络代理 / 守护进程 / 最近心跳, as on the Windows hero."""
    now = time.time() if now is None else now
    if not snap.diagnostics_fresh:
        proxy = "未同步"
    else:
        proxy = proxy_label(snap.proxy)
        if snap.proxy_latency_ms is not None:
            proxy += f"  ·  {snap.proxy_latency_ms} ms"
        elif snap.proxy_probe_failed:
            proxy += "  ·  测速失败"
        if snap.relay:
            proxy += f"  ·  中转 {snap.relay}"
    if snap.diagnostics_fresh and snap.daemon_pid > 0:
        daemon = f"PID {snap.daemon_pid}  ·  已运行 {duration_text(now - snap.daemon_started_at)}"
    else:
        daemon = "运行中（诊断未同步）" if snap.running else "未运行"
    beat = local_clock(snap.snapshot_updated_at) if snap.snapshot_fresh else "未同步"
    return [("网络代理", proxy), ("守护进程", daemon), ("最近心跳", beat)]


def connection(snap: Snapshot, a: Account, long: bool = False) -> tuple:
    """(在线 / 离线 / 未知, colour key) of one account."""
    if not snap.snapshot_fresh:
        return ("状态未知" if long else "未知"), "hint"
    return ("在线", "green") if a.connected else ("离线", "red")


def home_role(snap: Snapshot, a: Account) -> str:
    role = ROLE_PRIMARY if a.primary else ROLE_EXTRA
    if snap.controller and snap.controller == a.name:
        role += "  ·  正在控制键鼠"
    if a.note:
        role += "  ·  " + a.note
    return role


def card_role(snap: Snapshot, a: Account) -> str:
    kind = ROLE_PRIMARY if a.primary else ROLE_EXTRA
    if snap.controller and snap.controller == a.name:
        return kind + " · 正在控制键鼠"
    return kind + " · 可随时取得键鼠控制权" if a.primary else kind


def recent_commands(snap: Snapshot) -> list:
    """[(command, "账号  ·  成功  ·  12 ms", ok)] for accounts that ran one."""
    return [(a.command, f"{a.label}  ·  {a.outcome()}", a.last_ok) for a in snap.accounts if a.command]


def card_command(a: Account) -> tuple:
    """(最近命令 text, result line, colour key) on an account card."""
    if not a.command:
        return "暂无", "收到命令后显示执行结果", "hint"
    result = f"{'执行成功' if a.last_ok else '执行失败'} · {a.duration_ms} ms"
    if not a.last_ok and a.last_error:
        result += f" · {a.last_error}"
    return a.command, result, "green" if a.last_ok else "red"


def card_message(a: Account) -> tuple:
    if not a.msg_time:
        return "暂无（发出或收到跨账号消息后显示）", "hint"
    return (f"{a.msg_from} → {a.msg_to} · {a.msg_time} · {'成功' if a.msg_ok else '失败'}",
            "green" if a.msg_ok else "red")


# --- 权限 (macOS only) --------------------------------------------------------------------------

PERMISSION_URLS = {
    "screen": "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture",
    "accessibility": "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility",
    "bluetooth": "x-apple.systempreferences:com.apple.preference.security?Privacy_Bluetooth",
    "camera": "x-apple.systempreferences:com.apple.preference.security?Privacy_Camera",
    "microphone": "x-apple.systempreferences:com.apple.preference.security?Privacy_Microphone",
}
# CBManagerAuthorization: notDetermined, restricted, denied, allowedAlways
BLUETOOTH_STATES = {0: ("未请求", "amber"), 1: ("受限制", "red"), 2: ("已拒绝", "red"), 3: ("已允许", "green")}
# AVAuthorizationStatus: notDetermined, restricted, denied, authorized
MEDIA_STATES = {0: ("未询问", "amber"), 1: ("受限制", "red"), 2: ("未允许", "red"), 3: ("已允许", "green")}
# The 摄像头 / 麦克风 rows: (key, title, what it is for, the option behind 「允许 Muse 使用」)
MEDIA_PERMISSIONS = (("camera", "摄像头", "拍照、录像", "camera.enabled"),
                     ("microphone", "麦克风", "录音、录像的声音", "microphone.enabled"))
MEDIA_OPTION_FOR = {key: option for key, _t, _w, option in MEDIA_PERMISSIONS}
MEDIA_SWITCH_LABEL = "允许 Muse 使用"


def permission_rows(facts: dict, bluetooth: int | None, media: dict | None = None) -> list:
    """[(key, title, what it is for, state, colour key, settings url)] for the 权限 card.

    media: AVAuthorizationStatus of "camera" / "microphone" (None or missing: 未知)."""
    def state(value):
        if value is True:
            return "已允许", "green"
        if value is False:
            return "未允许", "red"
        return "未知", "hint"
    rows = []
    s, c = state(facts.get("screen_recording"))
    rows.append(("screen", "录屏与系统录音", "截图、OCR、窗口标题", s, c, PERMISSION_URLS["screen"]))
    s, c = state(facts.get("accessibility"))
    rows.append(("accessibility", "辅助功能", "键鼠输入、窗口和控件操作", s, c, PERMISSION_URLS["accessibility"]))
    s, c = BLUETOOTH_STATES.get(bluetooth, ("未知", "hint")) if bluetooth is not None else ("未知", "hint")
    rows.append(("bluetooth", "蓝牙", "用 Mac 自带蓝牙配对", s, c, PERMISSION_URLS["bluetooth"]))
    for key, title, what, _option in MEDIA_PERMISSIONS:
        status = (media or {}).get(key)
        s, c = MEDIA_STATES.get(status, ("未知", "hint"))
        rows.append((key, title, what, s, c, PERMISSION_URLS[key]))
    return rows


def media_can_request(media: dict | None, key: str) -> bool:
    """macOS shows its camera / microphone prompt only once: while the status is 未询问."""
    return (media or {}).get(key) == 0


def permissions_missing(rows: list, options: dict) -> int:
    """Rows the 权限 card counts as 需要处理. 摄像头 / 麦克风 count only while 「允许 Muse 使用」 is on."""
    missing = 0
    for row in rows:
        option = MEDIA_OPTION_FOR.get(row[0])
        if row[4] != "green" and (option is None or options.get(option)):
            missing += 1
    return missing


PERMISSION_NOTE = ("权限属于下面这个程序；改完后退出并重新打开 Muse Gadget，再重启守护进程。"
                   "签名不同的新版本需要重新授权：在列表里用 - 删掉 Muse Gadget，再用 + 加回来。")
MEDIA_NOTE = ("摄像头和麦克风默认关闭：打开「允许 Muse 使用」后 Muse 才能拍照、录像、录音，"
              "macOS 还没询问过时会同时弹出系统授权；使用时提示浮层显示「正在拍照 / 正在录像 / 正在录音」。")


# --- 账号管理: validation and files (same rules and messages as Windows) -------------------------

MAX_NOTE = config.MAX_NOTE


def valid_account_name(name: str) -> bool:
    return (0 < len(name) <= 32 and name != config.MAIN_ACCOUNT
            and all((c.isascii() and c.isalnum()) or c in "-_" for c in name))


def valid_token(token: str) -> bool:
    return (len(token) == 48 and token.startswith("mgst_")
            and all((c.isascii() and c.isalnum()) or c in "-_" for c in token[5:]))


def check_pair_form(extra: bool, name: str, token: str, has_saved_token: bool, existing: list) -> str:
    """The pairing form's error, or ""."""
    if extra:
        name = name.strip()
        if not valid_account_name(name):
            return "账号名称只能用 1–32 个字母、数字、- 或 _，且不能叫 main。"
        if name in existing:
            return f"已经有叫 {name} 的账号了。"
    token = token.strip()
    if not token and not has_saved_token:
        return "请填写 SDK token。"
    if token and not valid_token(token):
        return "SDK token 格式不对：应以 mgst_ 开头，共 48 位。"
    return ""


def save_primary(state: Path, name: str) -> str:
    try:
        Path(state).mkdir(parents=True, exist_ok=True)
        _atomic(Path(state) / config.PRIMARY_FILE, name + "\n")
    except OSError:
        return "无法写入 primary.txt。"
    return ""


def check_note(note: str) -> tuple:
    """(note trimmed, error)."""
    text = (note or "").strip()
    if len(text) > MAX_NOTE:
        return text, "备注最多 32 个字符。"
    if any(ord(c) < 0x20 or ord(c) == 0x7F for c in text):
        return text, "备注不能包含控制字符。"
    return text, ""


def save_note(state: Path, name: str, note: str) -> str:
    text, error = check_note(note)
    if error:
        return error
    try:
        config.set_account_note(name, text, Path(state))
    except (OSError, ValueError):
        return "无法写入 notes.json。"
    return ""


DEFAULT_MODEL_ID = "muse-gadget-macos"
DEFAULT_MODEL_NAME = "Mac"


def read_device(state: Path) -> dict:
    data = read_json(Path(state) / config.DEVICE_FILE)
    return {k: _str(data.get(k)) for k in config.DEVICE_KEYS} if isinstance(data, dict) else \
        {k: "" for k in config.DEVICE_KEYS}


def check_device(display: str, model_id: str, model_name: str) -> str:
    display, model_id, model_name = display.strip(), model_id.strip(), model_name.strip()
    if len(display) > 64:
        return "显示名称最多 64 个字符。"
    if any(ord(c) < 0x20 for c in display):
        return "显示名称不能包含控制字符。"
    if len(model_id) > 64:
        return "型号 ID 最多 64 个字符。"
    if any(not ("a" <= c <= "z" or "0" <= c <= "9" or c == "-") for c in model_id):
        return "型号 ID 只能包含小写字母、数字和 -。"
    if len(model_name) > 128:
        return "型号名称最多 128 个字符。"
    if any(ord(c) < 0x20 or ord(c) > 0x7E or c in "\"\\" for c in model_name):
        return "型号名称只能用英文字符，且不能包含引号和反斜杠。"
    return ""


def save_device(state: Path, display: str, model_id: str, model_name: str) -> str:
    error = check_device(display, model_id, model_name)
    if error:
        return error
    data = {k: v.strip() for k, v in (("display_name", display), ("model_id", model_id),
                                      ("model_name", model_name)) if v.strip()}
    try:
        Path(state).mkdir(parents=True, exist_ok=True)
        _atomic(Path(state) / config.DEVICE_FILE, json.dumps(data, ensure_ascii=False))
    except OSError:
        return "无法写入 device.json。"
    return ""


TRANSFER_ERRORS = (
    ("already paired", "这个账号已经配对了另一台 Muse 设备记录。确实要换，请用“替换配对”。"),
    ("already exists", "已经有这个名字的账号了。添加不会覆盖已有账号；要换它的配对，请用“替换配对”。"),
    ("not an SDK token", "这是配对文件，不是 SDK token。"),
    ("not a pairing file", "这是 SDK token，不是配对文件。请粘贴 pairing.json 的全部内容。"),
    ("not a pairing.json or SDK token", "不是 pairing.json 或 SDK token 文件。"),
    ("newer tokens for this pairing", "这台设备上这份配对的令牌比要导入的文件更新（令牌会轮换），没有用旧文件覆盖。"),
    ("no valid pairing", "这个账号还没有有效的配对。"),
    ("no saved SDK token", "这个账号没有保存 SDK token。"),
)


def transfer_error(error: str) -> str:
    for needle, text in TRANSFER_ERRORS:
        if needle in (error or ""):
            return text
    return error


def paste_parts(text: str) -> tuple:
    """粘贴导入: (pairing json text, token, error). The first { … } is pairing.json;
    an mgst_ token outside it is the SDK token."""
    text = text or ""
    open_at, close_at = text.find("{"), text.rfind("}")
    has_json = open_at != -1 and close_at > open_at
    json_text = text[open_at:close_at + 1] if has_json else ""

    def token_char(c: str) -> bool:
        return (c.isascii() and c.isalnum()) or c in "_-"
    token, saw, many = "", False, False
    at = text.find("mgst_")
    while at != -1:
        if not (has_json and open_at < at < close_at) and not (at > 0 and token_char(text[at - 1])):
            end = at + 5
            while end < len(text) and token_char(text[end]):
                end += 1
            saw = True
            candidate = text[at:end]
            if valid_token(candidate):
                if not token:
                    token = candidate
                elif candidate != token:
                    many = True
        at = text.find("mgst_", at + 1)
    if many:
        return "", "", "粘贴了不止一个 SDK token。一次只导入一个账号，请只保留要导入的那个。"
    if saw and not token:
        return "", "", "SDK token 格式不对：应以 mgst_ 开头，共 48 位，请检查是否复制完整。"
    if not json_text and not token:
        return "", "", "没有找到可以导入的内容。请粘贴 pairing.json 的全部内容（从 { 到 }），或 SDK token（mgst_ 开头）。"
    return json_text, token, ""


def import_target_error(choice: str, new_name: str, existing: list, state: Path | None = None) -> tuple:
    """(account, error) for 添加账号 › 导入 ("" choice: a new account named new_name).
    Never over a paired account; an unfinished one (a token, no pairing.json) takes the files."""
    if choice:
        return choice, ""
    name = new_name.strip()
    if not valid_account_name(name):
        return name, "账号名称只能用 1–32 个字母、数字、- 或 _，且不能叫 main。"
    if name in existing or (state is not None and account_state(state, name) == "paired"):
        return name, f"已经有叫 {name} 的账号了。添加不会覆盖已有账号；要换它的配对，请用“替换配对”。"
    return name, ""


def account_exists(state: Path, name: str) -> bool:
    from musegadget import transfer
    try:
        return transfer.account_exists(name, Path(state))
    except ValueError:
        return False


def account_state(state: Path, name: str) -> str:
    """paired / unfinished / none: decided by pairing.json alone (musegadget.transfer)."""
    from musegadget import transfer
    return transfer.account_state(name, Path(state))


def unfinished_account(state: Path, name: str) -> bool:
    """A token saved by an earlier 添加账号 whose pairing never completed (no pairing.json)."""
    from musegadget import transfer
    return transfer.unfinished(name, Path(state))


def discard_unfinished(state: Path, name: str) -> bool:
    from musegadget import transfer
    return transfer.discard_unfinished(name, Path(state))


def existing_accounts(state: Path, paired: list) -> list:
    """What pickers of an existing account list (Windows ExistingAccounts): the paired
    accounts as the status shows them, then ones with only an SDK token, so an account
    whose pairing failed can still be paired again, exported or deleted."""
    from musegadget import transfer
    listed = {a.name for a in paired}
    extra = [Account(name=n, note="只有 SDK token，还没配对")
             for n in transfer.existing_names(Path(state)) if n not in listed]
    found = list(paired) + extra
    found.sort(key=lambda a: a.name != config.MAIN_ACCOUNT)          # main first, else as listed
    return found


def suggest_name(state: Path) -> str:
    from musegadget import transfer
    return transfer.suggest_name(Path(state))


def replace_pairing(state: Path, account: str, text: str, force: bool = False) -> dict:
    """替换配对 (confirmed): only a pairing.json, over the one ``account`` has."""
    from musegadget import transfer
    try:
        directory = config.account_dir(account, Path(state))
    except ValueError:
        return {"error": "账号名称无效"}
    return transfer.import_text(directory, text, force=force, expect="pairing", replace=True)


def import_texts(state: Path, account: str, texts: list, force: bool = False) -> dict:
    """Import (label, text) items into ``account`` with musegadget.transfer; returns
    {"pairing": bool, "token": bool, "older": [labels], "problems": [(label, message)]}."""
    from musegadget import transfer
    out = {"pairing": False, "token": False, "older": [], "problems": []}
    try:
        directory = config.account_dir(account, Path(state))
    except ValueError:
        out["problems"].append(("", "账号名称无效"))
        return out
    for label, text in texts:
        result = transfer.import_text(directory, text, force=force)
        kind = result.get("imported")
        if kind == "pairing":
            out["pairing"] = True
        elif kind == "token":
            out["token"] = True
        error = result.get("error")
        if error:
            if not force and "newer tokens for this pairing" in error:
                out["older"].append(label)
            else:
                out["problems"].append((label, transfer_error(error)))
    return out


def export_account(state: Path, account: str, kind: str, path: Path) -> str:
    """Write one credential file (pairing or token); "" or the error. Never logged."""
    from musegadget import transfer
    try:
        result = transfer.export_text(config.account_dir(account, Path(state)), kind)
    except ValueError as exc:
        return str(exc)
    if "error" in result:
        return transfer_error(result["error"])
    try:
        _atomic(Path(path), result["text"])
        os.chmod(path, 0o600)
    except OSError as exc:
        return str(exc)
    return ""


def export_names(account: str) -> dict:
    suffix = "" if account == config.MAIN_ACCOUNT else "-" + account
    return {"pairing": f"pairing{suffix}.json", "token": f"sdk_token{suffix}.txt"}


def export_check(state: Path, account: str, want_pairing: bool, want_token: bool) -> str:
    if not want_pairing and not want_token:
        return "至少选择一个要导出的文件。"
    directory = config.account_dir(account, Path(state))
    if want_pairing and not (directory / config.PAIRING_FILE).is_file():
        return "这个账号还没有配对文件。"
    if want_token and not (directory / config.SDK_TOKEN_FILE).is_file():
        return "这个账号没有保存 SDK token，请取消勾选。"
    return ""


def forget_account(state: Path, account: str) -> str:
    from musegadget import transfer
    result = transfer.forget(config.account_dir(account, Path(state)))
    return transfer_error(result.get("error", ""))


def delete_account(state: Path, account: str) -> tuple:
    """Remove an account from this Mac (musegadget.transfer.delete): (heir, error)."""
    from musegadget import transfer
    result = transfer.delete(account, Path(state))
    if "error" in result:
        return "", result["error"]
    return result.get("primary", ""), ""


# --- 设置 -----------------------------------------------------------------------------------

OPTION_DEFAULTS = {"indicator.enabled": True, "mouse.smooth": False, "feedback.chat": False,
                   "camera.enabled": False, "microphone.enabled": False}
OPTION_LABELS = (
    ("indicator.enabled", "Muse 操作时在屏幕底部显示提示浮层（截图里不会出现）", "操作提示浮层"),
    ("mouse.smooth", "平滑移动鼠标（约 0.2 秒移到目标，不再瞬间跳过去）", "平滑移动鼠标"),
    ("feedback.chat", "操作反馈发到发起操作的那个聊天（关闭时只随 Muse 下一条回复）", "操作反馈发到聊天"),
    # musegadget/media.py; shown as 「允许 Muse 使用」 in the 权限 card's 摄像头 / 麦克风 rows.
    ("camera.enabled", "允许 Muse 使用摄像头（拍照、录像；使用时显示提示）", "允许 Muse 使用摄像头"),
    ("microphone.enabled", "允许 Muse 使用麦克风（录音、录像的声音；使用时显示提示）", "允许 Muse 使用麦克风"),
)


MEDIA_OPTION_KEYS = ("camera.enabled", "microphone.enabled")     # in the 权限 card, not 操作提示


def legacy_feedback_chat(state: Path) -> bool:
    """feedback.json "chat" of daemons before 0.2.17 (notices.py moves it into options.json)."""
    data = read_json(Path(state) / "feedback.json")
    value = data.get("chat") if isinstance(data, dict) else None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    return False


def read_option(state: Path, key: str) -> bool:
    fallback = legacy_feedback_chat(state) if key == "feedback.chat" else OPTION_DEFAULTS.get(key, False)
    data = read_json(Path(state) / "options.json")
    value = data.get(key) if isinstance(data, dict) else None
    return value if isinstance(value, bool) else fallback


def save_option(state: Path, key: str, on: bool) -> str:
    data = read_json(Path(state) / "options.json")
    values = {k: v for k, v in data.items() if isinstance(v, bool)} if isinstance(data, dict) else {}
    values[key] = bool(on)
    try:
        Path(state).mkdir(parents=True, exist_ok=True)
        _atomic(Path(state) / "options.json", json.dumps(dict(sorted(values.items()))) + "\n")
    except OSError:
        return "无法写入 options.json。"
    return ""


def toggle_option_notice(name: str, on: bool) -> str:
    return f"{name}{'：已开启' if on else '：已关闭'}，立即生效。"


def proxy_lines(program: Path) -> list:
    lines = []
    for line in read_text(Path(program) / "proxy.txt").replace("\r", "").split("\n"):
        if " #" in line:
            line = line.split(" #", 1)[0]
        line = line.strip()
        if line and not line.startswith("#"):
            lines.append(line)
    return lines


def relay_setting(program: Path) -> str:
    for line in read_text(Path(program) / "relay.txt").replace("\r", "").split("\n"):
        if " #" in line:
            line = line.split(" #", 1)[0]
        line = line.strip()
        if line and not line.startswith("#"):
            return line
    return ""


OFFICIAL_HOSTS = ("api.muse.ai", "hatch-api.meta.ai", "hatch.metaaivm.com")


def check_relay(raw: str) -> tuple:
    """A bare domain (host or host:port), lowercased: (value, error)."""
    v = (raw or "").strip().lower()
    if not v:
        return "", ""
    if "://" in v or any(c in v for c in "/\\?#@[] %"):
        return "", "中转只填域名（可带 :端口），不要 https://、路径或用户名。"
    host, colon, port = v.partition(":")
    if colon:
        if not (port.isdigit() and port.isascii() and len(port) <= 5 and 1 <= int(port) <= 65535):
            return "", "中转端口应为 1-65535。"
    ok = bool(host) and "." in host and not host.startswith(".") and ".." not in host
    ok = ok and all("a" <= c <= "z" or "0" <= c <= "9" or c in ".-" for c in host)
    if not ok:
        return "", "中转域名只能有字母、数字、- 和点，例如 relay.example.com。"
    if host in OFFICIAL_HOSTS:
        return "", "这是 Muse 官方地址，不是中转；不用中转就留空。"
    return v, ""


SUPPORTED_PROXY = ("http", "https", "socks5", "socks5h", "socks4")


def check_proxy_text(text: str) -> str:
    """proxy.txt as typed: the first bad line's error, or ""."""
    for line in (text or "").replace("\r", "").split("\n"):
        line = line.strip()
        if " #" in line:
            line = line.split(" #", 1)[0].strip()
        if not line or line.startswith("#"):
            continue
        scheme = line.find("://")
        if scheme != -1 and line[:scheme].lower() not in SUPPORTED_PROXY:
            return "不支持的代理类型：" + line
        if ":" not in line[scheme + 3 if scheme != -1 else 0:]:
            return "缺少端口：" + line
    return ""


def save_network(program: Path, proxy_text: str, relay_raw: str) -> str:
    """Validate and write proxy.txt and relay.txt (relay removed when empty); "" or the error."""
    relay, error = check_relay(relay_raw)
    if error:
        return error
    error = check_proxy_text(proxy_text)
    if error:
        return error
    content = (proxy_text or "").replace("\r", "")
    if content and not content.endswith("\n"):
        content += "\n"
    program = Path(program)
    try:
        _atomic(program / "proxy.txt", content)
    except OSError:
        return "无法写入 proxy.txt。"
    relay_path = program / "relay.txt"
    if not relay:
        try:
            relay_path.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            return "无法删除 relay.txt。"
    else:
        try:
            _atomic(relay_path, relay + "\n")
        except OSError:
            return "无法写入 relay.txt。"
    return ""


def network_summary(program: Path) -> dict:
    lines, relay = proxy_lines(program), relay_setting(program)
    summary = "未设置：直连，或使用系统环境变量里的代理" if not lines else proxy_label(lines[0])
    if len(lines) > 1:
        summary += f" 等 {len(lines)} 条（自动选最快）"
    if relay:
        in_use = "中转（经代理连接）" if lines else "中转"
    else:
        in_use = "代理" if lines else "直连（未设代理和中转）"
    return {"in_use": in_use, "proxy": summary, "relay": relay or "未设置：直连官方服务器",
            "proxy_set": bool(lines), "relay_set": bool(relay)}


PROXY_NOTE = ("每行一个代理，写多行会自动选最快的并在失败时切换。留空表示直连（或使用系统环境变量里的代理）。以 # 开头的行是注释。"
              "格式：http://地址:端口、socks5://地址:端口，或 socks5://用户名:密码@地址:端口")
RELAY_NOTE = ("填你自己部署的中转域名，只写域名（可带 :端口），留空直连官方。中转转发 API 和 Noise（Noise 端到端加密）；"
              "配对仍按官方地址校验；设了代理时经代理连中转。")
RELAY_GUIDE = (
    "1. 登录 Cloudflare 控制台 → Workers & Pages → 创建 Worker（名字随意）→ 部署。\n"
    "2. 点「编辑代码」，把本代码（下面「复制 Worker 代码」）粘贴进去全部替换，再点部署。\n"
    "3. Worker 的「设置 → 域和路由」→ 添加自定义域，例如 relay.你的域名（域名需托管在 Cloudflare；*.workers.dev 国内常连不上）。\n"
    "4. 把这个域名填到「中转域名」并保存。\n"
    "5. 状态显示「经中转」且账号在线，就成功了。\n\n"
    "注意：Worker 不记日志，别开日志（实时日志 / Logpush）查看请求头——API 那段含设备令牌。")
CLOUDFLARE_DASH = "https://dash.cloudflare.com/"


def log_paths(state: Path) -> dict:
    state = Path(state)
    return {"run": state / "windaemon.log", "action": state / ACTION_LOG}


def run_log_extras(state: Path) -> tuple:
    """(truncate, delete) beside windaemon.log when 清除运行日志: the app's and launchd's
    capture files stay open in the daemon, so they are emptied; rotated copies go."""
    state = Path(state)
    return ([state / "app-daemon.log", state / "launchd.log"],
            [state / "windaemon.log.1", state / "windaemon.log.2"])


def clear_log(path: Path, truncate: list = (), delete: list = ()) -> bool:
    """Empty a log in place (the daemon keeps appending to it) and remove rotated copies."""
    ok = True
    for target in [Path(path), *map(Path, truncate)]:
        try:
            with open(target, "r+b") as stream:
                stream.truncate(0)
        except FileNotFoundError:
            pass
        except OSError:
            ok = False
    for extra in map(Path, delete):
        try:
            extra.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            ok = False
    return ok


def clear_chat(state: Path) -> bool:
    try:
        (Path(state) / "ai-chat.json").unlink()
    except FileNotFoundError:
        pass
    except OSError:
        return False
    return True


ACTION_LOG = "gui-actions.log"
ACTION_LOG_MAX = 512 * 1024


def log_action(state: Path, text: str, now: float | None = None) -> None:
    """One line in 操作日志 (gui-actions.log), as the Windows control center keeps it."""
    path = Path(state) / ACTION_LOG
    stamp = datetime.datetime.fromtimestamp(time.time() if now is None else now).strftime("%Y-%m-%d %H:%M:%S")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size > ACTION_LOG_MAX:
            os.replace(path, path.with_name(path.name + ".old"))
        with open(path, "a", encoding="utf-8") as stream:
            stream.write(f"{stamp}  {text}\n")
    except OSError:
        pass


def startup_line(launch_agent: bool) -> tuple:
    return (("登录自启：已安装（launchd 用户代理）", "green") if launch_agent else ("登录自启：未安装", "sub"))


# --- 对话 ---------------------------------------------------------------------------------------

CHAT_ALL = "*"


def chat_pair(a: str, b: str) -> str:
    return f"{a}|{b}" if a <= b else f"{b}|{a}"


def chat_color(account: str) -> tuple:
    """Same hash as Android's Chat.colors and the Windows ChatColor (UTF-16 code units)."""
    h = 0
    data = (account or "").encode("utf-16-le")
    for i in range(0, len(data), 2):
        h = (h * 31 + (data[i] | data[i + 1] << 8)) & 0xFFFFFFFF
    return CHAT_COLORS[(h & 0x7FFFFFFF) % 8]


def chat_initial(name: str) -> str:
    name = (name or "").strip()
    return name[0].upper() if name else "?"


def chat_unread(m: ChatMsg, seen) -> bool:
    """Unread: above the seq last seen for 全部 or for its own pair (seen: key -> seq)."""
    return m.seq > 0 and m.seq > max(seen(CHAT_ALL), seen(chat_pair(m.from_id, m.to_id)))


def unread_count(chat: list, seen) -> int:
    return sum(1 for m in chat if chat_unread(m, seen))


@dataclass
class ChatThread:
    key: str
    title: str
    last: ChatMsg
    a: str = ""
    b: str = ""
    a_name: str = ""
    b_name: str = ""
    unread: int = 0

    @property
    def is_all(self) -> bool:
        return self.key == CHAT_ALL

    def preview(self) -> str:
        body = one_line(self.last.text) if self.last.text else "（无正文）"
        who = f"{self.last.sender} → {self.last.to}" if self.is_all else self.last.sender
        return f"{who}：{body}"


MAX_THREADS = 250


def chat_threads(chat: list, seen) -> list:
    """全部 first, then one per account pair, newest conversation first (chat is newest first)."""
    if not chat:
        return []
    out = [ChatThread(CHAT_ALL, "全部", chat[0], unread=unread_count(chat, seen))]
    index, names, roles = {}, {}, {}
    for m in chat:
        names.setdefault(m.from_id, m.sender)
        names.setdefault(m.to_id, m.to)
        roles.setdefault(m.from_id, m.from_role)
        roles.setdefault(m.to_id, m.to_role)
        key = chat_pair(m.from_id, m.to_id)
        if key not in index:
            index[key] = len(out)
            out.append(ChatThread(key, "", m, a=min(m.from_id, m.to_id), b=max(m.from_id, m.to_id)))
        if chat_unread(m, seen):
            out[index[key]].unread += 1
    for t in out[1:]:
        if roles.get(t.b) == ROLE_PRIMARY and roles.get(t.a) != ROLE_PRIMARY:   # the 主账号 first
            t.a, t.b = t.b, t.a
        t.a_name = names.get(t.a) or t.a
        t.b_name = names.get(t.b) or t.b
        t.title = f"{t.a_name} ⇄ {t.b_name}"
    return out[:MAX_THREADS]


def chat_preview(chat: list, seen) -> dict:
    """The home page's 对话 row."""
    row = {"title": "对话", "unread": unread_count(chat, seen), "time": "", "bad": False}
    if not chat:
        row["preview"] = "暂无消息。账号之间用 message.send 或 notify_account 发消息后显示在这里。"
    else:
        m = chat[0]
        row["preview"] = f"{m.sender} → {m.to}：{one_line(m.text) if m.text else '（无正文）'}"
        row["time"], row["bad"] = m.time, not m.ok
    return row


def chat_filters(accounts: list, chat: list) -> list:
    """全部's account filter: [(id, name)], accounts here now first, then any in the log;
    empty when there are fewer than two."""
    ids: list = []

    def add(ident, name):
        if ident and all(i != ident for i, _ in ids):
            ids.append((ident, name or ident))
    for a in accounts:
        add(a.name, a.label)
    for m in chat:
        add(m.from_id, m.sender)
        add(m.to_id, m.to)
    return ids if len(ids) >= 2 else []


def chat_messages(chat: list, key: str, account_filter: str = "") -> list:
    """One conversation oldest first (newest at the bottom)."""
    out = []
    for m in reversed(chat):
        if key != CHAT_ALL and chat_pair(m.from_id, m.to_id) != key:
            continue
        if key == CHAT_ALL and account_filter and account_filter not in (m.from_id, m.to_id):
            continue
        out.append(m)
    return out


def chat_title(threads: list, key: str) -> str:
    if key == CHAT_ALL:
        return "全部"
    return next((t.title for t in threads if t.key == key), "全部")


def sender_line(m: ChatMsg) -> str:
    return f"{m.sender} · {m.from_note}" if m.from_note and m.from_note != m.sender else m.sender


def meta_line(m: ChatMsg) -> str:
    role = f"（{m.to_role}）" if m.to_role else ""
    return f"→ {m.to}{role}  ·  {m.time}  ·  "


def new_since(m: ChatMsg, seen_at_open: dict) -> bool:
    if m.seq <= 0:
        return False
    return m.seq > max(seen_at_open.get(CHAT_ALL, 0), seen_at_open.get(chat_pair(m.from_id, m.to_id), 0))


def mark_read(settings: UiSettings, messages: list, key: str, account_filter: str) -> None:
    """Shown with the window open: read now (per pair, and 全部 when not narrowed)."""
    if not messages:
        return
    newest: dict = {}
    for m in messages:
        pair = chat_pair(m.from_id, m.to_id)
        newest[pair] = max(newest.get(pair, 0), m.seq)
    for pair, seq in newest.items():
        settings.mark_seen(pair, seq)
    if key == CHAT_ALL and not account_filter:
        settings.mark_seen(CHAT_ALL, messages[-1].seq)


# --- pairing output (the link steps winpair / mble log) -----------------------------------------

PAIR_PHASES = {"starting": "正在准备…", "waiting": "蓝牙广播中，等待手机连接…",
               "confirm": "手机已请求确认：点“确认配对”。", "confirming": "已确认，正在通知手机…", "provisioning": "已确认，正在完成配对…",
               "paired": "配对成功。"}


def pair_status(phase: str, failed: str = "") -> str:
    if failed:
        return f"配对失败：{failed}"
    return PAIR_PHASES.get(phase, f"配对：{phase}")


# --- helpers ---------------------------------------------------------------------------------------

def _atomic(path: Path, text: str) -> None:
    path = Path(path)
    tmp = path.with_name(f".{path.name}.tmp")
    with open(tmp, "w", encoding="utf-8", newline="\n") as stream:
        stream.write(text)
    os.replace(tmp, path)


def foreground_script(argv: list, program: Path, state: Path) -> str:
    """A Terminal .command that runs the daemon in the foreground (前台诊断)."""
    import shlex
    return ("#!/bin/bash\n"
            "# Muse Gadget: daemon in the foreground (close this window to stop it)\n"
            f"cd {shlex.quote(str(program))} || exit 1\n"
            f"export MUSEGADGET_STATE_DIR={shlex.quote(str(state))}\n"
            f"exec {' '.join(shlex.quote(a) for a in argv)}\n")


def menu_script(program: Path, app: str = "") -> str:
    """A Terminal .command that opens the numbered menu (muse-gadget-mac.sh)."""
    import shlex
    script = Path(program) / "macos" / "muse-gadget-mac.sh"
    env = f"export MUSEGADGET_APP={shlex.quote(app)}\n" if app else ""
    return ("#!/bin/bash\n"
            f"cd {shlex.quote(str(program))} || exit 1\n{env}"
            f"exec bash {shlex.quote(str(script))}\n")
