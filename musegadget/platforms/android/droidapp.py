"""What the Android app calls in Python: pairing and the daemon.

The app (Kotlin) owns Bluetooth and the screen; Python owns the Muse
protocols. Pairing: ``pair_start`` makes the identity and the setup
controller and returns the name to advertise; the app's GATT server
feeds ``pair_write`` / ``pair_mg_control`` / ``pair_disconnect`` and
sends what Python asks through the bridge (``ble_notify``,
``ble_disconnect``). The daemon: ``run`` blocks on the app's service
thread until ``stop``; every paired account connects at once, as on a PC.

Everything here takes and returns plain str/int/bool/list/dict values,
so Chaquopy passes them across unchanged.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import logging.handlers
import os
import re
import socket
import threading
import time
from pathlib import Path

from musegadget import (__version__, capabilities, config, control, identity, msglog, network,
                        provision, server_hosts, transfer)
from musegadget.platforms.android import droid
from musegadget.ble_setup import SetupController
from musegadget.pairing import POLICY_BUTTON, PairingSession

log = logging.getLogger(__name__)

LOG_FILE = "muse-gadget.log"
FIRMWARE = "1.0.0"          # what ESP32 gadgets report (winpair's gadget profile)
BLE_MTU_DEFAULT = 23

_lock = threading.Lock()
_pair: dict = {}            # the one pairing in progress
_run: dict = {}             # the daemon: loop and services
_stops = 0                  # stop() calls so far: a run started before one never goes online


class _LogcatHandler(logging.Handler):
    """Python's log in logcat under the app's own tag (MuseGadget)."""

    TAG = "MuseGadget"

    def __init__(self, log_class) -> None:
        super().__init__()
        self._log = log_class

    @classmethod
    def make(cls):
        try:
            from java import jclass     # Chaquopy; absent off the phone
            return cls(jclass("android.util.Log"))
        except Exception:
            return None

    def emit(self, record: logging.LogRecord) -> None:
        try:
            text = f"{record.name}: {record.getMessage()}"
            if record.exc_info:
                text += "\n" + logging.Formatter().formatException(record.exc_info)
            level = record.levelno
            write = (self._log.e if level >= logging.ERROR else self._log.w if level >= logging.WARNING
                     else self._log.i)
            write(self.TAG, text[:3500])
        except Exception:
            pass


def pick_proxy() -> dict:
    """App start, on a background thread: time the proxy pool and pick the fastest
    (setup on the main thread only loads it)."""
    try:
        if len(network.pool()) > 1:
            network.choose()
    except Exception as exc:     # network trouble: the first proxy stays in use
        return {"error": str(exc)}
    return {"ok": True}


def setup(state_dir: str, proxy: str = "", relay: str | None = None, probe: bool = True) -> dict:
    """Once at app start (and when the owner saves the network card): state dir, log
    file, proxy pool, and the owner's relay (``relay``: the app's setting, "" for none;
    None keeps relay.txt in the state dir). ``probe``: time several proxies now and
    pick the fastest (up to seconds on the network); False at app start, which runs on
    Android's main thread: the daemon's ``run`` picks one before connecting."""
    os.environ[config.STATE_DIR_ENV] = state_dir
    state = Path(state_dir)
    state.mkdir(parents=True, exist_ok=True)
    handlers: list[logging.Handler] = [logging.StreamHandler()]
    logcat = _LogcatHandler.make()
    if logcat is not None:
        handlers.append(logcat)     # `adb logcat -s MuseGadget` shows the daemon's log too
    try:
        handlers.append(logging.handlers.RotatingFileHandler(
            state / LOG_FILE, maxBytes=1 << 20, backupCount=2, encoding="utf-8"))
    except OSError:
        pass
    logging.basicConfig(level=logging.INFO, format="[%(asctime)s] %(name)s: %(message)s",
                        datefmt="%H:%M:%S", handlers=handlers, force=True)
    from musegadget.service import log_uncaught
    log_uncaught()      # thread crashes go to the log file, not only logcat
    if not (proxy or "").strip():
        _use_android_proxy()
    try:
        network.apply_proxy(proxy, state, probe=bool(probe))
    except network.ProxyError as exc:
        return {"error": str(exc)}
    try:
        used = server_hosts.apply_relay(relay, state)
    except server_hosts.RelayError as exc:
        return {"error": str(exc)}
    result = {"version": __version__, "state_dir": state_dir, "log": str(state / LOG_FILE)}
    if used:
        result["relay"] = used
    return result


def _chat_people() -> dict:
    """{account: {name, label, note, role}} for the accounts on this phone now, as the
    账号 card shows them (Muse name or id, the owner's note, 主账号/辅助账号)."""
    listed = accounts()
    names = [a["name"] for a in listed]
    primary = config.effective_primary(names, config.state_dir())
    return {a["name"]: {"name": a["name"], "label": a["label"], "note": a["note"],
                        "role": "主账号" if a["name"] == primary else "辅助账号"} for a in listed}


def chat_names(entry: dict, people: dict) -> dict:
    """``entry`` with who sent it and to whom as shown now: an account still on this
    device takes its current name, note and role; one deleted since keeps what was
    saved when it was sent. Adds from_name / to_name (label, else the id)."""
    out = dict(entry)
    for side in ("from", "to"):
        account = out.get(f"{side}_account") or ""
        now = people.get(account)
        if now:
            if now["label"] and (now["label"] != account or not out.get(f"{side}_label")):
                out[f"{side}_label"] = now["label"]
            out[f"{side}_note"] = now["note"]
            out[f"{side}_role"] = now["role"]
        out[f"{side}_name"] = out.get(f"{side}_label") or account or "?"
        out.setdefault(f"{side}_note", "")
        out.setdefault(f"{side}_role", "")
    return out


def ai_chat(count: int = 50) -> dict:
    """AI 对话 (home preview and the 对话 screen): the newest messages between accounts,
    newest first, with text and who sent it to whom as shown now; plus the accounts on
    this phone (for the filter). Read from the file, so it shows while the daemon is
    stopped too. Each entry's ``seq`` only grows: the screen counts unread above it."""
    if msglog.path() is None:
        msglog.use_dir(config.state_dir())
    try:
        people = _chat_people()
    except Exception:       # a broken account folder never hides the log
        people = {}
    messages = [chat_names(e, people) for e in msglog.recent(count)]
    return {"messages": messages, "cap": msglog.CAP, "accounts": list(people.values())}


def clear_ai_chat() -> dict:
    """Empty AI 对话 (the file too)."""
    if msglog.path() is None:
        msglog.use_dir(config.state_dir())
    out = msglog.clear()
    control.publish()
    return out


def _use_android_proxy(get_property=None) -> str | None:
    """No proxy set in the app: use the one set in Android (Wi-Fi or global proxy),
    which Android hands every app as the http(s).proxyHost/Port system properties.
    Only through $https_proxy, so proxy.txt and an explicit setting still win.
    Returns the proxy used, or None."""
    if os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY"):
        return None
    if get_property is None:
        try:
            from java.lang import System     # Chaquopy
            get_property = System.getProperty
        except Exception:
            return None
    for scheme in ("https", "http"):
        try:
            host_name = str(get_property(f"{scheme}.proxyHost") or "").strip()
            port = str(get_property(f"{scheme}.proxyPort") or "").strip()
        except Exception:
            continue
        if host_name and re.fullmatch(r"[A-Za-z0-9._:\[\]-]{1,253}", host_name):
            port = port if port.isdigit() and 0 < int(port) < 65536 else "8080"
            shown = f"[{host_name}]" if ":" in host_name and not host_name.startswith("[") else host_name
            os.environ["https_proxy"] = f"http://{shown}:{port}"
            log.info("using the proxy set in Android")
            return os.environ["https_proxy"]
    return None


def clear_log() -> dict:
    """Empty the log file and drop its rotated copies (the handler keeps appending to the same file)."""
    state = config.state_dir()
    freed = 0
    for name in (LOG_FILE, LOG_FILE + ".1", LOG_FILE + ".2"):
        path = state / name
        try:
            freed += path.stat().st_size
            if name == LOG_FILE:
                with open(path, "w", encoding="utf-8"):
                    pass
            else:
                path.unlink()
        except FileNotFoundError:
            continue
        except OSError as exc:
            return {"error": str(exc)}
    log.info("log cleared by the owner")
    return {"cleared": True, "freed_bytes": freed}


# ---------------------------------------------------------------------------
# Log export and self check (the app's 导出日志 / 一键自检 / 导出诊断)
# ---------------------------------------------------------------------------

_SECRET_KEYS = (r"access_token|refresh_token|id_token|sdk_token|token|api_key|apikey|secret|"
                r"password|passwd|authorization|session_key|private_key|psk")
_REDACTIONS = (
    # user:pass@ in any URL (proxies, sockets): keep the scheme and host only
    (re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)[^\s/@:'\"]+:[^\s/@'\"]*@"), r"\1***:***@"),
    # Bearer / Basic header values
    (re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}"), r"\1 ***"),
    # key=value, "key": "value", key: value for secret-looking keys; a quoted value goes whole
    # (a password with a space in it must not leave its second half behind)
    (re.compile(r"(?i)(\b(?:" + _SECRET_KEYS + r")\b[\"']?\s*[:=]\s*)"
                r"(\"[^\"\n]*\"|'[^'\n]*'|[^\s\"',;&}]+)"),
     lambda m: m.group(1) + (m.group(2)[0] + "***" + m.group(2)[0] if m.group(2)[:1] in ("'", '"')
                             else "***")),
    # Muse SDK tokens wherever they appear
    (re.compile(r"mgst_[A-Za-z0-9_-]{6,}"), "mgst_***"),
    # JWTs
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]*"), "***"),
)
# Anything else that looks like a long secret: 32+ token characters mixing letters and digits.
_LONG = re.compile(r"(?<![A-Za-z0-9_+/=-])[A-Za-z0-9_+/=-]{32,}(?![A-Za-z0-9_+/=-])")


def _random_part(part: str) -> bool:
    """A piece that reads as random (base64): long, mixing upper, lower case and digits."""
    return (len(part) >= 12 and sum(c.isupper() for c in part) >= 2
            and sum(c.islower() for c in part) >= 2 and sum(c.isdigit() for c in part) >= 2)


def _looks_like_path(word: str) -> bool:
    """/storage/emulated/0/Download/... but not base64 that happens to start with "/"."""
    if not word.startswith("/") or "+" in word or "=" in word or "//" in word:
        return False
    return not any(_random_part(part) for part in word.split("/"))


def redact(text: str) -> str:
    """Text safe to share: tokens, Bearer values, secret key=values, proxy passwords and
    long secret-looking strings replaced by ***."""
    text = str(text or "")
    for pattern, repl in _REDACTIONS:
        text = pattern.sub(repl, text)

    def long(match: re.Match) -> str:
        word = match.group(0)
        if _looks_like_path(word):      # a file path, not a secret
            return word
        if sum(c.isdigit() for c in word) >= 4 and sum(c.isalpha() for c in word) >= 4:
            return "***"
        return word
    return _LONG.sub(long, text)


def _log_text() -> str:
    state = config.state_dir()
    parts = []
    for name in (LOG_FILE + ".2", LOG_FILE + ".1", LOG_FILE):     # oldest first
        try:
            parts.append((state / name).read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
    return "".join(p if p.endswith("\n") or not p else p + "\n" for p in parts)


def export_log(folder: str, summary: str = "") -> dict:
    """Write the log (rotated copies first) to ``folder`` as muse-gadget-log-<time>.txt, redacted.
    ``summary``: extra text (the self check's JSON) appended, also redacted."""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    body = (f"Muse Gadget {__version__} 日志导出 {time.strftime('%Y-%m-%d %H:%M:%S')}\n"
            "（令牌、密码和代理凭据已去除）\n\n" + _log_text())
    if summary:
        body += "\n===== 自检 =====\n" + str(summary) + "\n"
    body = redact(body)
    try:
        directory = Path(folder)
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"muse-gadget-log-{stamp}.txt"
        path.write_text(body, encoding="utf-8")
    except OSError as exc:
        return {"error": str(exc)}
    log.info("log exported (%d bytes)", len(body.encode("utf-8")))
    return {"path": str(path), "bytes": len(body.encode("utf-8"))}


PROXY_TIMEOUT_S = 3.0


def _proxy_reach(proxy: str = "") -> dict:
    """{level, detail} for the proxy setting: none, unusable, or a quick TCP connect to each."""
    try:
        lines = network.read_lines(proxy or "", config.state_dir())
    except Exception:
        lines = []
    if not lines:
        return {"level": "ok", "detail": "未设置代理（直连）"}
    reached, failed = [], []
    for line in lines:
        try:
            url = network.normalize(line)
        except network.ProxyError as exc:
            failed.append(f"{network.shown(line)}：格式不对（{exc}）")
            continue
        if url == network.DIRECT:
            reached.append("direct")
            continue
        import urllib.parse
        parsed = urllib.parse.urlsplit(url)
        host, port = parsed.hostname, parsed.port
        try:
            sock = socket.create_connection((host, port), timeout=PROXY_TIMEOUT_S)
            try:
                sock.close()
            except Exception:
                pass
            reached.append(f"{host}:{port}")
        except OSError as exc:
            failed.append(f"{host}:{port} 连不上（{exc.__class__.__name__}）")
    if not failed:
        return {"level": "ok", "detail": "代理可连通：" + "，".join(reached)}
    return {"level": "warn" if reached else "bad",
            "detail": "；".join(failed) + (("；可用：" + "，".join(reached)) if reached else "")}


def self_check(phone: str | dict = "", proxy: str = "") -> dict:
    """The app's 一键自检: rows {key, name, level ok/warn/bad, detail, hint, fix}.
    ``phone``: what only the app can see (JSON): accessibility_connected, accessibility_enabled,
    battery_unrestricted, all_files, notifications, sdk, screenshot_available,
    projection_granted, projection_alive. Never contacts Muse; the proxy gets one TCP connect."""
    if isinstance(phone, str):
        try:
            phone = json.loads(phone) if phone.strip() else {}
        except ValueError:
            phone = {}
    phone = phone or {}
    rows = []

    def row(key, name, level, detail, hint="", fix=""):
        rows.append({"key": key, "name": name, "level": level, "detail": detail,
                     "hint": "" if level == "ok" else hint, "fix": "" if level == "ok" else fix})

    if phone.get("accessibility_connected"):
        row("accessibility", "无障碍服务", "ok", "已连接")
    elif phone.get("accessibility_enabled"):
        row("accessibility", "无障碍服务", "bad", "已开启但未连接", "关掉再重新打开无障碍服务", "accessibility")
    else:
        row("accessibility", "无障碍服务", "bad", "未开启", "去无障碍设置开启 Muse Gadget", "accessibility")
    if phone.get("battery_unrestricted", True):
        row("battery", "电池不受限制", "ok", "已允许")
    else:
        row("battery", "电池不受限制", "warn", "受电池优化限制", "允许后台运行，防止被系统杀掉", "battery")
    if "all_files" in phone:
        if phone.get("all_files"):
            row("storage", "存储权限", "ok", "已允许")
        else:
            row("storage", "存储权限", "warn", "未允许（可选）", "要让 Muse 读写文件时再开", "storage")
    if int(phone.get("sdk") or 0) >= 33:
        if phone.get("notifications"):
            row("notifications", "通知", "ok", "已允许")
        else:
            row("notifications", "通知", "warn", "已关闭", "打开通知，才能看到掉线等提醒", "notifications")
    reach = _proxy_reach(proxy)
    row("proxy", "代理", reach["level"], reach["detail"], "检查代理地址或换一个代理", "proxy")
    try:
        st = status()
    except Exception as exc:
        st = {"error": str(exc)}
    listed = st.get("accounts") or []
    online = len(st.get("online") or [])
    if not listed:
        row("accounts", "账号在线", "bad", "还没有账号", "先保存令牌再配对", "accounts")
    elif not st.get("running"):
        row("accounts", "账号在线", "warn", f"0/{len(listed)} 在线（守护未运行）", "点顶部启动上线", "run")
    elif online == 0:
        row("accounts", "账号在线", "warn", f"0/{len(listed)} 在线（连接中）", "稍等，或点重新连接", "run")
    else:
        row("accounts", "账号在线", "ok" if online >= len(listed) else "warn",
            f"{online}/{len(listed)} 在线", "有账号未连上，看日志或重新连接", "run")
    if phone.get("screenshot_available"):
        row("screenshots", "截图", "ok", "可用")
    elif phone.get("projection_granted") and not phone.get("projection_alive"):
        row("screenshots", "截图", "warn", "截图授权已失效（重启后需重新授权）", "点这里重新授权截图", "screenshots")
    else:
        row("screenshots", "截图", "warn", "不可用", "授权截图备用（Android 11+ 无障碍可直接截图）", "screenshots")
    worst = "bad" if any(r["level"] == "bad" for r in rows) else (
        "warn" if any(r["level"] == "warn" for r in rows) else "ok")
    return {"level": worst, "rows": rows, "version": __version__,
            "time": time.strftime("%Y-%m-%d %H:%M:%S")}


def device_report(phone: str = "") -> dict:
    """报告此设备: {text, url}. The text holds no token, device id, IP or account;
    the app shows it whole before it opens the GitHub form with it."""
    from musegadget import devicereport
    try:
        return devicereport.report(phone)
    except Exception as exc:
        return {"error": f"{type(exc).__name__}: {exc}"}


def _account_dir(account: str) -> Path:
    return config.account_dir(account or config.MAIN_ACCOUNT, config.state_dir())


def accounts() -> list:
    """Every account folder: name, paired, node id, whether it has an SDK token."""
    root = config.state_dir()
    names = [config.MAIN_ACCOUNT]
    folder = root / config.ACCOUNTS_DIR
    if folder.is_dir():
        names += sorted(p.name for p in folder.iterdir() if p.is_dir())
    view = {a["name"]: a for a in config.account_view(names, root)}
    out = []
    for name in names:
        directory = config.account_dir(name, root)
        pairing = config.load_json(config.PAIRING_FILE, directory)
        try:
            token = bool(config.sdk_token(directory, use_env=False))
        except ValueError:
            token = False
        out.append({"name": name, "label": view[name]["label"], "note": view[name]["note"], "paired": bool(pairing) and config.pairing_problem(pairing) is None,
                    "node_id": (pairing or {}).get("node_id", ""), "sdk_token": token})
    # A folder is not an account (main's folder is the whole state dir): list only accounts that
    # can run, i.e. hold a pairing or an SDK token (an empty list shows "no account yet").
    out = [a for a in out if a["paired"] or a["sdk_token"] or config.load_json(
        config.PAIRING_FILE, config.account_dir(a["name"], root))]
    return out


def save_token(account: str, token: str) -> dict:
    """Save the Muse SDK token (mgst_...) for an account."""
    from token_wizard import save_token as save, valid_token
    token = (token or "").strip()
    if not valid_token(token):
        return {"error": "not a 48-character mgst_ SDK token"}
    try:
        save(_account_dir(account), token)
    except (OSError, ValueError) as exc:
        return {"error": str(exc)}
    return {"saved": True}


def change_token(account: str, token: str) -> dict:
    """更换 SDK 令牌 of an account already here (a pairing or a saved token, the test
    添加账号 uses): a new account is made only by 添加账号, never by saving a token
    under a name that is not here."""
    name = account or config.MAIN_ACCOUNT
    try:
        exists = transfer.account_exists(name, config.state_dir())
    except ValueError as exc:
        return {"error": str(exc)}
    if not exists:
        return {"error": f"no account {name} here"}
    return save_token(account, token)


def import_file(account: str, text: str, force: bool = False) -> dict:
    """Take one file copied from another device: an SDK token or a pairing.json.
    A pairing moves with its owner, so it stops working where it came from.
    ``force``: take a pairing even when this device holds newer tokens for it
    (the owner chose to overwrite them with the older file)."""
    result = transfer.import_text(_account_dir(account), text, force=bool(force))
    # Never the contents: which account, what kind, or why it was refused.
    log.info("import into %s: %s", account or config.MAIN_ACCOUNT,
             result.get("imported") or ("error: " + str(result.get("error"))))
    return result


def suggest_account() -> dict:
    """The name "添加账号" offers: main for the first account here, else dev1, dev2, …"""
    root = config.state_dir()
    if not config.accounts(root) and not transfer.account_exists(config.MAIN_ACCOUNT, root):
        return {"name": ""}
    return {"name": transfer.suggest_name(root)}


def add_account(account: str, texts_json: str, force: bool = False) -> dict:
    """添加账号 › 导入: a new account from the files picked or the text pasted (a JSON list
    of texts, null for a file that could not be read). Never lands on an account already
    here; the results come back one per text."""
    import json as _json
    texts = _json.loads(texts_json or "[]")
    results = transfer.add_many(account or config.MAIN_ACCOUNT, texts, config.state_dir(), bool(force))
    log.info("add account %s: %s", account or config.MAIN_ACCOUNT,
             [r.get("imported") or ("error: " + str(r.get("error"))) for r in results])
    return {"results": results}


def replace_pairing(account: str, text: str, force: bool = False) -> dict:
    """替换配对 (the owner confirmed): only a pairing.json is taken, over the one here."""
    result = transfer.import_text(_account_dir(account), text, force=bool(force), expect="pairing", replace=True)
    log.info("replace pairing of %s: %s", account or config.MAIN_ACCOUNT,
             result.get("imported") or ("error: " + str(result.get("error"))))
    return result


def export_file(account: str, kind: str) -> dict:
    """Export one credential file for the current account; never log its contents."""
    return transfer.export_text(_account_dir(account), kind)


def set_note(account: str, text: str) -> dict:
    """Set the owner's note on an account (empty removes it)."""
    from musegadget import transfer
    return transfer.note(account or config.MAIN_ACCOUNT, text, config.state_dir())


def set_primary(account: str) -> dict:
    """Make a paired account the primary one (primary.txt); a running daemon follows the file."""
    root = config.state_dir()
    name = account or config.MAIN_ACCOUNT
    listed = {a["name"]: a for a in accounts()}
    if name not in listed:
        return {"error": f"no account {name}"}
    if not listed[name]["paired"]:
        return {"error": "not paired"}
    try:
        (root / config.PRIMARY_FILE).write_text(name + "\n", encoding="utf-8")
    except OSError as exc:
        return {"error": str(exc)}
    log.info("primary account set to %s", name)
    return {"primary": name}


def delete_account(account: str) -> dict:
    """Remove an account from this device (main: pairing and token; others: the whole folder).
    A running daemon drops it within seconds; the next account takes over as primary."""
    name = account or config.MAIN_ACCOUNT
    result = transfer.delete(name, config.state_dir())
    if "error" not in result:
        from musegadget import linkstatus
        linkstatus.forget(name)
        log.info("account %s deleted", name)
    return result


def forget(account: str) -> dict:
    """Remove an account's pairing (it pairs again as a new device); when it was
    the primary, the next account takes over."""
    root = config.state_dir()
    name = account or config.MAIN_ACCOUNT
    order = [n for n, _ in config.accounts(root)]
    was_primary = config.effective_primary(order, root) == name
    result = transfer.forget(_account_dir(account))
    if "error" not in result:
        from musegadget import linkstatus
        linkstatus.forget(name)         # its old connection line must not stay on the screen
        heir = transfer.hand_over_primary(name, order, was_primary, root)
        if heir:
            result["primary"] = heir
    return result


# ---------------------------------------------------------------------------
# Pairing
# ---------------------------------------------------------------------------

class _Transport:
    """ble_setup's transport, over the app's GATT server."""

    def __init__(self) -> None:
        self.mtu_value = BLE_MTU_DEFAULT

    def send_packets(self, packets: list[bytes]) -> None:
        droid.call("ble_notify", packets=[base64.b64encode(p).decode("ascii") for p in packets])

    def mtu(self) -> int:
        return self.mtu_value

    def disconnect(self, delay: float) -> None:
        droid.call("ble_disconnect", delay_ms=int(delay * 1000))


def pair_start(account: str = "", force: bool = False) -> dict:
    """Get a pairing ready: {name, node_id, serial, firmware} for the app to advertise."""
    with _lock:
        if _pair:
            _pair["controller"].stop()
            _pair.clear()
        try:
            directory = _account_dir(account)
        except ValueError as exc:
            return {"error": str(exc)}
        # A folder made for this pairing goes again when it does not complete (the same
        # rule as the computers: musegadget.transfer.discard_unfinished_dir).
        made_here = bool(account) and account != config.MAIN_ACCOUNT and not directory.exists()
        directory.mkdir(parents=True, exist_ok=True)
        if config.load_json(config.PAIRING_FILE, directory) and not force:
            return {"error": "already paired"}
        try:
            sdk_token = config.sdk_token(directory, use_env=False)
        except ValueError as exc:
            if made_here:
                transfer.discard_unfinished_dir(directory)
            return {"error": f"SDK token: {exc}"}
        if not sdk_token:
            if made_here:
                transfer.discard_unfinished_dir(directory)
            return {"error": "no SDK token: save the mgst_ token first"}
        if force:
            forget(account)
        ident = (identity.load_or_create(directory)
                 if config.load_json(config.IDENTITY_FILE, directory)
                 else provision.random_identity(directory))
        transport = _Transport()
        state = {"phase": "waiting", "message": ""}
        session = PairingSession(node_id=ident.setup_node_id, device_id=ident.device_id,
                                 mac=ident.mac, firmware_version=FIRMWARE,
                                 sdk_token=sdk_token, policy=POLICY_BUTTON)

        def done() -> None:
            state["phase"] = "paired"

        def confirm() -> None:
            state["phase"] = "confirm"

        controller = SetupController(
            pairing=session, identity=ident, version=FIRMWARE, transport=transport,
            network=provision.Network(),
            provision=lambda creds, commit: _provision(creds, commit, ident, sdk_token,
                                                       directory, state),
            on_complete=done, gadget=True, on_confirm_required=confirm)
        controller.start()
        _pair.update(controller=controller, transport=transport, state=state,
                     account=account or config.MAIN_ACCOUNT, directory=directory, made_here=made_here)
        log.info("pairing ready: %s (%s)", ident.advertised_name, ident.setup_node_id)
        return {"name": ident.advertised_name, "node_id": ident.setup_node_id,
                "serial": ident.suffix.upper(), "firmware": FIRMWARE}


def _provision(creds, commit, ident, sdk_token, directory, state) -> None:
    state["phase"] = "provisioning"
    try:
        provision.verify_and_save(creds, commit, ident.setup_node_id, sdk_token, directory)
    except Exception as exc:
        state.update(phase="failed", message=str(getattr(exc, "status", exc)))
        raise


def _current():
    with _lock:
        return _pair.get("controller"), _pair.get("transport")


def pair_write(data: bytes) -> None:
    controller, _ = _current()
    if controller is not None:
        controller.on_write(bytes(data))


def pair_mtu(mtu: int) -> None:
    _, transport = _current()
    if transport is not None:
        transport.mtu_value = int(mtu)


def pair_disconnect() -> None:
    controller, _ = _current()
    if controller is not None:
        controller.on_disconnect()


def pair_confirm() -> bool:
    """The owner tapped Confirm in the app (the gadget's physical press)."""
    controller, _ = _current()
    return bool(controller and controller.confirm_press())


def pair_mg_control(data: bytes) -> list:
    """Answers to a musegadgets control write (base64 notifications), as winpair does."""
    data = bytes(data)
    if data[:1] != bytes([10]):         # mg_command_request_status
        return []
    answers = [bytes([8, 0]),                                  # change_data_type: unknown
               bytes([16, 1, 2, 9, 10, 63, 65, 30]),           # supported_features
               bytes([16, 0xFE, 30, 8, 9, 11, 18, 19, 20])]    # device_action sub-features
    return [base64.b64encode(a).decode("ascii") for a in answers]


def pair_status() -> dict:
    with _lock:
        if not _pair:
            return {"phase": "idle"}
        return dict(_pair["state"], account=_pair["account"])


def pair_stop() -> None:
    with _lock:
        if _pair:
            _pair["controller"].stop()
            if _pair.get("made_here") and _pair["state"].get("phase") != "paired":
                transfer.discard_unfinished_dir(_pair["directory"])
            _pair.clear()


# ---------------------------------------------------------------------------
# The daemon
# ---------------------------------------------------------------------------

def _clean_downloads() -> None:
    """file.download's partial files untouched for a day (its own registry only)."""
    try:
        from musegadget import download
        download.cleanup_stale()
    except Exception:
        log.exception("could not clean old partial downloads")


def run(display_name: str) -> dict:
    """Connect every paired account until ``stop``; blocks (the app's service thread)."""
    from musegadget import commands, guard, kept, triggers, waitauth
    from musegadget.executor import Executor
    from musegadget.platforms.android import droidcustom, droidguard
    from musegadget.service import Service

    with _lock:
        stops_at_start = _stops
    state = config.state_dir()
    msglog.use_dir(state)       # AI 对话 (ai-chat.json), kept across restarts
    _clean_downloads()
    paired = [(name, d) for name, d in config.accounts(state)
              if config.pairing_problem(config.load_json(config.PAIRING_FILE, d)) is None]
    if not paired:
        return {"error": "not paired"}
    accounts_on = [name for name, _ in paired]
    if len(network.pool()) > 1:
        try:        # the app's setup left the pool untimed (main thread): pick the fastest here
            network.choose()
        except Exception:
            log.exception("proxy timing failed; keeping the first proxy")
    primary = config.primary_account(state)
    primary = primary if primary in accounts_on else accounts_on[0]
    # The owner's 自定义命令 (exec or steps) and 拦截规则 (the app's rules, then guard.json's program).
    executor = Executor(drop_ins=droidcustom.load(commands.commands_dir(state)),
                        guard=droidguard.RuleGuard(state, exec_guard=guard.load(state)),
                        windows=False, android=True)
    try:        # 「Muse 正在操作」 on screen while Muse acts (indicator.enabled, default on)
        from musegadget.platforms.android import droidindicator
        droidindicator.install()
    except Exception:
        log.exception("the indicator did not start")
    try:        # a person touching the phone: Muse's actions wait (own thread)
        from musegadget import humaninput
        humaninput.start(android=True)
    except Exception:
        log.exception("human input watching did not start")
    names = config.device_names(state)
    names.setdefault("display_name", display_name)
    notes = config.account_notes(state)
    services = []
    for name, directory in paired:
        control.register(name, primary=name == primary, note=notes.get(name, ""),
                         muse_name=config.muse_name(directory))
        try:
            token = config.sdk_token(directory, use_env=False)
        except ValueError:
            token = None
        services.append(Service(identity=identity.load_or_create(directory), executor=executor,
                                sdk_token=token, **names,
                                guide_capabilities=capabilities.read, account=name,
                                directory=directory))
    log.info("musegadget (android) %s: %s", __version__, ", ".join(accounts_on))
    with _lock:
        # stop() came while this run was starting (it had no loop to reach yet): end here,
        # or the app's restart would leave this run online beside the next one.
        if _stops != stops_at_start:
            log.info("daemon stopped before it went online")
            return {"stopped": True}
        loop = asyncio.new_event_loop()
        _run.update(loop=loop, services=services)
    waitauth.reopen()
    kept.restore()              # trigger.start keep=true ones from last time
    from musegadget import crashreport
    try:
        # Only a real fault counts (an exception here, or the app's JVM crash
        # file): Android ends app processes by itself, and an update is never one.
        with crashreport.watch_run(crashreport.run_version(), state):
            loop.run_until_complete(_run_all(services, state, accounts_on))
    finally:
        waitauth.cancel()       # a wait_auth still running must not outlive this run
        triggers.stop_all()
        from musegadget import executor as executor_mod
        executor_mod.kill_children()    # nor a system.run (its pool thread would wait up to 600 s)
        with _lock:
            if _run.get("loop") is loop:    # never the entry of a run started after this one
                _run.clear()
        loop.close()
    return {"stopped": True}


async def _run_all(services: list, state: Path | None = None, names: list | None = None) -> None:
    # gather() must be created inside the loop: the service thread has no current loop.
    # Each account apart: one that crashes is logged and started again.
    from musegadget.service import log_loop_exceptions, supervise
    log_loop_exceptions()
    # Notes, primary.txt and deleted accounts apply while running, as on a PC.
    watcher = (asyncio.ensure_future(control.watch_accounts(state, names))
               if state is not None and names else None)
    try:
        await asyncio.gather(*(supervise(s) for s in services))
    finally:
        if watcher is not None:
            watcher.cancel()
            await asyncio.gather(watcher, return_exceptions=True)


def stop() -> None:
    global _stops
    with _lock:
        _stops += 1
        loop, services = _run.get("loop"), list(_run.get("services") or ())
    if loop is not None:
        for service in services:
            loop.call_soon_threadsafe(service.stop)


def network_up() -> None:
    """The phone's network came back: every account retries at once."""
    with _lock:
        loop, services = _run.get("loop"), list(_run.get("services") or ())
    if loop is not None:
        for service in services:
            loop.call_soon_threadsafe(service.poke)


def running() -> bool:
    with _lock:
        return bool(_run)


def device() -> dict:
    """The names Muse shows for this phone: the owner's, and the defaults."""
    from musegadget.link_client import DEFAULT_MODEL_ID, DEFAULT_MODEL_NAME
    return {"saved": config.device_names(), "model_id": DEFAULT_MODEL_ID, "model_name": DEFAULT_MODEL_NAME}


def save_device(display_name: str = "", model_id: str = "", model_name: str = "") -> dict:
    """Save the owner's names (empty = default); they apply the next time it goes online."""
    try:
        names = config.check_device({"display_name": display_name, "model_id": model_id,
                                     "model_name": model_name})
        config.save_json(config.DEVICE_FILE, names)
    except (OSError, ValueError) as exc:
        return {"error": str(exc)}
    return {"saved": names}


def status() -> dict:
    """For the app's screen: running, accounts and who holds the controls."""
    from musegadget import linkstatus
    connected = control.connected()
    on = running()
    # Only the accounts this run connects: a removed or forgotten one (unregistered while
    # running) or a run that ended leaves no connection line behind.
    link = {name: e for name, e in linkstatus.snapshot().items() if on and name in connected}
    out = {"running": on, "accounts": accounts(), "control": control.status(),
           "online": [name for name, up in connected.items() if up],
           "link": link}
    if server_hosts.relay():
        out["relay"] = server_hosts.relay()     # the owner's relay domain in use
    return out


APK_ASSET = "muse-gadget-android.apk"            # arm64-v8a + x86_64
APK_ASSET_32 = "muse-gadget-android-armv7.apk"  # armeabi-v7a (Python 3.11)


def apk_asset(pointer_bytes: int | None = None) -> str:
    """The release APK this app updates from: the 32-bit one when it runs as a 32-bit process."""
    import struct
    return APK_ASSET_32 if (pointer_bytes or struct.calcsize("P")) == 4 else APK_ASSET


def apk_update(folder: str, download: bool = False, get=None) -> dict:
    """The newest release's APK: whether it is newer, and with ``download`` its
    verified copy in ``folder`` for the app to install."""
    from musegadget import updater
    try:
        get = get or updater._get
        asset = apk_asset()
        release = updater.fetch_release(get=get, assets=(asset,))
        newer = (not updater.is_prerelease(release["tag"])     # never auto-offer a pre-release
                 and updater.version_tuple(release["tag"]) > updater.version_tuple(__version__))
        out = {"current": __version__, "latest": updater.plain_version(release["tag"]), "newer": newer,
               "notes": release["notes"]}
        if download and newer:
            out["path"] = str(updater.download(release, Path(folder) / asset, get))
    except updater.UpdateError as exc:
        return {"error": str(exc)}
    return out


# -- 拦截规则 and 自定义命令 (the app's rules screen) -------------------------------

def guard_rules() -> dict:
    """The rules screen: the JSON text, blocked apps, any problem, an example."""
    from musegadget.platforms.android import droidguard
    return droidguard.read_for_app(config.state_dir())


def guard_save(text: str) -> dict:
    """Check and save the rules JSON (empty: no rules); holds from the next command."""
    from musegadget.platforms.android import droidguard
    return droidguard.save_text(text, config.state_dir())


def guard_set_blocked_apps(packages: str) -> dict:
    """The app picker's choice (a JSON list of packages)."""
    from musegadget.platforms.android import droidguard
    return droidguard.set_blocked_apps(packages, config.state_dir())


def guard_set_paused(paused: str) -> dict:
    """The 暂停 switch ("true"/"false"): Muse held off the phone, other rules kept."""
    from musegadget.platforms.android import droidguard
    return droidguard.set_paused(paused, config.state_dir())


def feedback() -> dict:
    """The 操作反馈 switch: whether human_input_started and the like go to the chat."""
    from musegadget import notices
    return notices.status()


def feedback_set(on: str) -> dict:
    """"true": operation feedback posted to the chat; "false": only on Muse's replies."""
    from musegadget import notices
    error = notices.set_chat(str(on).lower() == "true")
    out = notices.status()
    if error:
        out["error"] = f"写入 options.json 失败：{error}"
    return out


def media_options() -> dict:
    """「允许 Muse 使用」 in the app's 权限 card, 摄像头 / 麦克风 rows (options.json camera.enabled / microphone.enabled)."""
    from musegadget import media, options
    return {"camera": options.flag(media.OPT_CAMERA), "microphone": options.flag(media.OPT_MICROPHONE)}


def media_set(kind: str, on: str) -> dict:
    """kind "camera" or "microphone", on "true"/"false"; only the owner, in the app, sets these."""
    from musegadget import media, options
    key = media.OPT_CAMERA if kind == "camera" else media.OPT_MICROPHONE
    try:
        options.set(key, str(on).lower() == "true")
    except (OSError, ValueError) as exc:
        out = media_options()
        out["error"] = f"写入 options.json 失败：{exc}"
        return out
    return media_options()


def custom_commands() -> dict:
    from musegadget.platforms.android import droidcustom
    return droidcustom.for_app(config.state_dir())


def custom_command_read(name: str) -> dict:
    from musegadget.platforms.android import droidcustom
    return droidcustom.read(name, config.state_dir())


def custom_command_save(name: str, text: str) -> dict:
    """Check and save one command file (it is registered when the daemon starts again)."""
    from musegadget.platforms.android import droidcustom
    return droidcustom.save(name, text, config.state_dir())


def custom_command_delete(name: str) -> dict:
    from musegadget.platforms.android import droidcustom
    return droidcustom.delete(name, config.state_dir())
