"""Pure logic of the Linux control window (linux/app/main.py) and its root helper.

No GTK and no musegadget imports here: the window runs as the desktop user (any
python3 with PyGObject), the helper (helper.py) as root in the program's .venv, and
both share these rules and texts. Wording follows the Mac control window
(macos/app/dashboard_state.py) and the Linux menu (muse-gadget.sh); the logic is
copied here, not imported, so the Linux GUI never depends on macos/.
"""

from __future__ import annotations

import glob
import os
import re
import shutil
from pathlib import Path

MAIN_ACCOUNT = "main"
DEFAULT_STATE_DIR = "/var/lib/muse-gadget"
STATE_DIR_ENV = "MUSEGADGET_STATE_DIR"
UNIT = "muse-gadget.service"
MAX_NOTE = 32
FRESH_S = 10

UNFINISHED_NOTE = "只有 SDK token，还没配对"
ROLE_PRIMARY = "主账号"


# --- where things are -------------------------------------------------------------------------

def program_dir() -> Path:
    """The program folder: linux/app/../.."""
    return Path(__file__).resolve().parent.parent.parent


def state_dir(env: dict | None = None) -> Path:
    env = os.environ if env is None else env
    return Path(env.get(STATE_DIR_ENV) or DEFAULT_STATE_DIR)


def helper_python(program: Path, fallback: str) -> str:
    """The helper runs in the program's .venv (the daemon's dependencies), else ``fallback``."""
    venv = Path(program) / ".venv" / "bin" / "python"
    return str(venv) if venv.exists() else fallback


def needs_root(state: Path, euid: int | None = None) -> bool:
    """Whether reading and changing the state dir needs root (pkexec): not when this
    process is root, or the state dir (or, before it exists, its parent) is writable."""
    euid = os.geteuid() if euid is None else euid
    if euid == 0:
        return False
    state = Path(state)
    if state.exists():
        return not (os.access(state, os.R_OK | os.W_OK | os.X_OK))
    return not os.access(state.parent, os.W_OK | os.X_OK)


def helper_command(program: Path, state: Path, python: str, as_root: bool,
                   pkexec: str | None = None) -> list:
    """The command that starts the helper's session (one pkexec prompt per window)."""
    helper = Path(program) / "linux" / "app" / "helper.py"
    cmd = [python, str(helper), "serve", "--state-dir", str(state)]
    if as_root:
        pkexec = pkexec or shutil.which("pkexec") or ""
        if not pkexec:
            raise FileNotFoundError("pkexec")
        cmd = [pkexec] + cmd
    return cmd


# pkexec's own exit codes: 126 = the authorization dialog was dismissed, 127 = not authorized.
def helper_exit_text(code: int | None) -> str:
    if code in (126, 127):
        return "没有授权：需要管理员授权才能读取和修改 Muse Gadget 的状态（/var/lib/muse-gadget 只有 root 能读）。"
    if code is None:
        return "后台助手已断开。"
    return f"后台助手已退出（{code}）。"


# --- accounts -----------------------------------------------------------------------------------

def format_account(ident: str, shown: str = "", note: str = "") -> str:
    """"小弟1（main） · 书房那台", as muse-gadget.sh's format_account."""
    text = ident if (not shown or shown == ident) else f"{shown}（{ident}）"
    return text + (f" · {note}" if note else "")


def account_line(acc: dict) -> str:
    """One row of the 账号 list: name, note, then what it is (主账号, unfinished, online)."""
    note = acc.get("note") or ""
    if acc.get("state") == "unfinished":
        note = f"{note} · {UNFINISHED_NOTE}" if note else UNFINISHED_NOTE
    return format_account(acc.get("name", ""), acc.get("label", ""), note)


def account_tags(acc: dict, running: bool) -> list:
    tags = []
    if acc.get("primary"):
        tags.append(ROLE_PRIMARY)
    if acc.get("state") == "paired" and running:
        tags.append("在线" if acc.get("connected") else "离线")
    return tags


def valid_account_name(name: str) -> bool:
    return bool(re.fullmatch(r"[A-Za-z0-9_-]{1,32}", name or "")) and name != MAIN_ACCOUNT


def valid_token(token: str) -> bool:
    return bool(re.fullmatch(r"mgst_[A-Za-z0-9_-]{43}", (token or "").strip()))


def check_pair_form(extra: bool, name: str, token: str, has_saved_token: bool, existing: list) -> str:
    """The pairing form's error, or "" (same rules and messages as the Mac window)."""
    if extra:
        name = name.strip()
        if not valid_account_name(name):
            return "账号名称只能用 1–32 个字母、数字、- 或 _，且不能叫 main。"
        if name in existing:
            return f"已经有叫 {name} 的账号了。要换它的配对，请用“替换配对”。"
    token = token.strip()
    if not token and not has_saved_token:
        return "请填写 SDK token。"
    if token and not valid_token(token):
        return "SDK token 格式不对：应以 mgst_ 开头，共 48 位。"
    return ""


def check_note(note: str) -> tuple:
    """(note trimmed, error)."""
    text = (note or "").strip()
    if len(text) > MAX_NOTE:
        return text, "备注最多 32 个字符。"
    if any(ord(c) < 0x20 or ord(c) == 0x7F for c in text):
        return text, "备注不能包含控制字符。"
    return text, ""


DEFAULT_MODEL_ID = "muse-gadget-linux"
DEFAULT_MODEL_NAME = "Linux PC"


def check_device(display: str, model_id: str, model_name: str) -> str:
    """Empty fields mean the default (the hostname, muse-gadget-linux, Linux PC)."""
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


def export_names(account: str) -> dict:
    suffix = "" if account == MAIN_ACCOUNT else "-" + account
    return {"pairing": f"pairing{suffix}.json", "token": f"sdk_token{suffix}.txt"}


def write_private(path: Path, text: str) -> None:
    """A credential file only its owner can read (exports)."""
    path = Path(path)
    tmp = path.with_name(f".{path.name}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
        stream.write(text)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


# --- pairing (winpair.py's output) ----------------------------------------------------------

PAIR_PHASES = {"starting": "正在准备…", "waiting": "蓝牙广播中，等待手机连接…",
               "confirm": "手机已请求确认：点“确认配对”。", "confirming": "已确认，正在完成配对…",
               "paired": "配对成功。"}

_TAP = re.compile(r"Add Device and tap (\S+?)\.\s")


def pair_status(phase: str, failed: str = "") -> str:
    if failed:
        return f"配对失败：{failed}"
    return PAIR_PHASES.get(phase, f"配对：{phase}")


def phase_from_line(line: str, phase: str) -> tuple:
    """(phase, advertised name or "") after one line winpair.py printed."""
    if "Add Device and tap" in line:
        m = _TAP.search(line + " ")
        return "waiting", (m.group(1) if m else "")
    if "Pairing confirm required" in line:
        return "confirm", ""
    if "press confirmed" in line:
        return "confirming", ""
    if line.startswith("PAIRED."):
        return "paired", ""
    return phase, ""


def pair_failure_text(lines: list) -> str:
    """Why a pairing ended without pairing, from winpair.py's last words."""
    for line in reversed(lines):
        s = line.strip()
        if not s:
            continue
        if "no Bluetooth adapter" in s:
            return "没有找到蓝牙适配器（可以用 --bridge 借另一台电脑的蓝牙配对，见 README）。"
        if "Setup window closed without pairing" in s:
            return "配对窗口已到时间，手机没有完成配对。"
        if "Bluetooth link lost" in s:
            return "蓝牙连接断了，请重新配对。"
        if "SDK token problem" in s:
            return "SDK token 有问题：" + s.split(":", 1)[-1].strip()
        if s.startswith("Traceback") or s.startswith("account folder"):
            continue
        return s[:200]
    return "配对程序没有输出就退出了。"


# --- daemon and autostart ---------------------------------------------------------------------

def status_line(st: dict) -> tuple:
    """(headline, colour key) for the 状态 card."""
    if not st:
        return "读取中…", "hint"
    if not st.get("accounts"):
        return "未配对：先在「账号」里添加账号", "warning"
    d = st.get("daemon") or {}
    if not d.get("running"):
        return "守护进程未运行", "warning"
    if not d.get("fresh"):
        return "守护进程运行中，正在连接…", "hint"
    online = sum(1 for a in st.get("accounts", []) if a.get("connected"))
    paired = sum(1 for a in st.get("accounts", []) if a.get("state") == "paired")
    if online == 0:
        return "运行中，账号离线（检查网络、代理或中转）", "warning"
    return f"运行中 · {online}/{paired} 个账号在线", "success"


def autostart_line(st: dict) -> str:
    d = (st or {}).get("daemon") or {}
    if not d.get("unit_installed"):
        return "开机自启：未安装"
    return f"开机自启：已安装（{d.get('enabled') or '未启用'}）"


def primary_text(st: dict) -> str:
    for a in (st or {}).get("accounts", []):
        if a.get("primary"):
            return format_account(a.get("name", ""), a.get("label", ""), a.get("note", ""))
    return "—"


def version_text(st: dict) -> str:
    v = (st or {}).get("version") or "?"
    build = (st or {}).get("build") or {}
    commit = build.get("commit") if isinstance(build, dict) else ""
    return f"{v}（{commit}）" if commit else v


def proxy_label(proxy: str) -> str:
    """A proxy URL without its password."""
    m = re.match(r"^([a-z0-9]+://)?(?:[^@/]*@)?(.*)$", proxy or "", re.I)
    return ((m.group(1) or "") + m.group(2)) if m else proxy


def network_text(st: dict) -> str:
    net = (st or {}).get("network") or {}
    proxies, relay = net.get("proxies") or [], net.get("relay") or ""
    text = "代理：" + ("（没设）" if not proxies else proxy_label(proxies[0])
                      + (f" 等 {len(proxies)} 条" if len(proxies) > 1 else ""))
    return text + "；中转：" + (relay or "（没设，直连官方）")


# --- 设置: proxy.txt / relay.txt (same checks as the Mac window and the menu) -------------------

OFFICIAL_HOSTS = ("api.muse.ai", "hatch-api.meta.ai", "hatch.metaaivm.com")
SUPPORTED_PROXY = ("http", "https", "socks5", "socks5h", "socks4")


def route_lines(text: str) -> list:
    out = []
    for line in (text or "").replace("\r", "").split("\n"):
        if " #" in line:
            line = line.split(" #", 1)[0]
        line = line.strip()
        if line and not line.startswith("#"):
            out.append(line)
    return out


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


def check_proxy_text(text: str) -> str:
    """proxy.txt as typed: the first bad line's error, or ""."""
    for line in route_lines(text):
        scheme = line.find("://")
        if scheme != -1 and line[:scheme].lower() not in SUPPORTED_PROXY:
            return "不支持的代理类型：" + line
        if ":" not in line[scheme + 3 if scheme != -1 else 0:]:
            return "缺少端口：" + line
    return ""


# --- 设置: options.json (musegadget/options.py keys and wording) ---------------------------------

OPTION_LABELS = (
    ("indicator.enabled", "Muse 操作时在屏幕底部显示提示浮层（截图里不会出现）"),
    ("mouse.smooth", "平滑移动鼠标（约 0.2 秒移到目标，不再瞬间跳过去）"),
    ("feedback.chat", "操作反馈发到发起操作的那个聊天（关闭时只随 Muse 下一条回复）"),
)
MEDIA_OPTION_KEYS = ("camera.enabled", "microphone.enabled")     # in the 权限 card
OPTION_KEYS = tuple(k for k, _ in OPTION_LABELS) + MEDIA_OPTION_KEYS


def toggle_option_notice(name: str, on: bool) -> str:
    return f"{name}{'：已开启' if on else '：已关闭'}，立即生效。"


# --- 权限: what this Linux computer has (cheap reads, no root needed) ---------------------------

MEDIA_SWITCH_LABEL = "允许 Muse 使用"
MEDIA_NOTE = ("摄像头和麦克风默认关闭：打开「允许 Muse 使用」后 Muse 才能拍照、录像、录音；"
              "使用时提示浮层显示「正在拍照 / 正在录像 / 正在录音」。Linux 没有系统的摄像头 / 麦克风授权弹窗："
              "守护进程以 root 运行，能直接用 /dev/video* 和声卡；以普通用户运行时，这个用户要在 video 和 audio 组里。")


def camera_devices(dev: str = "/dev") -> list:
    return sorted(glob.glob(os.path.join(dev, "video[0-9]*")))


def capture_devices(snd: str = "/dev/snd") -> list:
    """ALSA capture devices (pcmC0D0c …): a microphone or line-in is there."""
    return sorted(glob.glob(os.path.join(snd, "pcmC*D*c")))


def bluetooth_adapters(sys_class: str = "/sys/class/bluetooth") -> list:
    return sorted(os.path.basename(p) for p in glob.glob(os.path.join(sys_class, "hci[0-9]*")))


def permission_rows(cameras: list, mics: list, adapters: list) -> list:
    """[(key, title, what it is for, state text, colour key)] for the 权限 card."""
    rows = []
    if cameras:
        rows.append(("camera", "摄像头", "拍照、录像",
                     f"找到 {len(cameras)} 个：" + "、".join(cameras[:3]) + ("…" if len(cameras) > 3 else ""),
                     "green"))
    else:
        rows.append(("camera", "摄像头", "拍照、录像", "没有找到摄像头（/dev/video*）", "hint"))
    if mics:
        rows.append(("microphone", "麦克风", "录音、录像的声音", f"找到 {len(mics)} 个录音设备", "green"))
    else:
        rows.append(("microphone", "麦克风", "录音、录像的声音", "没有找到录音设备（/dev/snd/pcm*c）", "hint"))
    if adapters:
        rows.append(("bluetooth", "蓝牙", "配对（只在配对时用，配完还给系统）",
                     "蓝牙适配器：" + "、".join(adapters), "green"))
    else:
        rows.append(("bluetooth", "蓝牙", "配对（只在配对时用，配完还给系统）",
                     "没有蓝牙适配器（可用 --bridge 借别的电脑的蓝牙配对）", "red"))
    return rows


# --- 日志 -------------------------------------------------------------------------------------

def log_paths(state: Path) -> dict:
    state = Path(state)
    return {"run": state / "windaemon.log",
            "rotated": [state / "windaemon.log.1", state / "windaemon.log.2"]}


def tail_text(text: str, lines: int) -> str:
    parts = text.splitlines()
    return "\n".join(parts[-lines:]) if lines > 0 else ""
