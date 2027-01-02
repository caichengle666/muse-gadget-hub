#!/usr/bin/env python3
"""Root helper of the Linux control window (linux/app/main.py).

The window runs as the desktop user; the state dir (/var/lib/muse-gadget) belongs to
root, like the official gadget. So every read and change goes through this helper,
started once per window as::

    pkexec <program>/.venv/bin/python linux/app/helper.py serve --state-dir DIR

(without pkexec when the user can write the state dir). It speaks JSON lines on
stdin/stdout: a request ``{"id": 1, "action": "status", "args": {...}}`` gets
``{"id": 1, "result": {...}}``; pairing sends ``{"event": "pair", ...}`` lines as
winpair.py prints. Closing stdin (the window closed) cancels a pairing and ends the
helper. Secrets (SDK tokens, pasted pairing files) only travel on stdin, never in argv.

One-shot use (scripts, tests): ``helper.py call ACTION --state-dir DIR`` reads the
JSON args from stdin and prints one JSON result.

Every action does what the numbered menu (muse-gadget.sh) does, through the same
shared modules (musegadget.transfer, config, options) and the same files.
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

APP = Path(__file__).resolve().parent
PROGRAM = APP.parent.parent
for p in (str(PROGRAM), str(APP)):
    if p not in sys.path:
        sys.path.insert(0, p)

import gui_state as gs  # noqa: E402

UNIT = gs.UNIT
DAEMON = PROGRAM / "windaemon.py"


def unit_file() -> Path:
    return Path(os.environ.get("MUSEGADGET_UNIT_FILE") or f"/etc/systemd/system/{UNIT}")


def _cfg():
    from musegadget import config
    return config


def _root() -> Path:
    return _cfg().state_dir()


def daemon_python() -> str:
    return gs.helper_python(PROGRAM, sys.executable)


# --- daemon ------------------------------------------------------------------------------------

def daemon_pids(proc: str = "/proc", daemon: Path = DAEMON) -> list:
    """Every process running windaemon.py of this program (any user), as pgrep -f does."""
    target = str(daemon)
    real = os.path.realpath(target)
    found = []
    try:
        entries = os.listdir(proc)
    except OSError:
        return found
    for entry in entries:
        if not entry.isdigit() or int(entry) == os.getpid():
            continue
        try:
            with open(os.path.join(proc, entry, "cmdline"), "rb") as f:
                argv = f.read().split(b"\0")
        except OSError:
            continue
        args = [a.decode("utf-8", "replace") for a in argv if a.endswith(b"windaemon.py")]
        if not args:
            continue
        cwd = ""
        if any(not os.path.isabs(a) for a in args):
            try:
                cwd = os.readlink(os.path.join(proc, entry, "cwd"))
            except OSError:
                cwd = ""
        for a in args:
            path = a if os.path.isabs(a) else (os.path.join(cwd, a) if cwd else "")
            if path and (path == target or os.path.realpath(path) == real):
                found.append(int(entry))
                break
    return sorted(found)


def _systemctl(*args, timeout: float = 30) -> subprocess.CompletedProcess | None:
    try:
        return subprocess.run(["systemctl", *args], capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None


def unit_state() -> dict:
    installed = unit_file().is_file()
    enabled = active = ""
    if installed:
        r = _systemctl("is-enabled", UNIT, timeout=10)
        enabled = r.stdout.strip() if r else ""
        r = _systemctl("is-active", UNIT, timeout=10)
        active = r.stdout.strip() if r else ""
    return {"unit_installed": installed, "enabled": enabled, "active": active}


def running() -> bool:
    return bool(daemon_pids())


def start_daemon() -> dict:
    if running():
        return {"ok": True, "message": "守护进程已经在运行。"}
    if unit_file().is_file():
        r = _systemctl("start", UNIT)
        if r is None or r.returncode != 0:
            return {"error": f"systemd 服务启动失败。看：systemctl status {UNIT}"}
    else:
        state = _root()
        state.mkdir(parents=True, exist_ok=True)
        env = dict(os.environ, **{gs.STATE_DIR_ENV: str(state)})
        subprocess.Popen([daemon_python(), str(DAEMON), "--no-token-prompt"], cwd=str(PROGRAM), env=env,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
    return {"ok": True, "message": "已在后台启动，几秒后上线。"}


def stop_daemon() -> dict:
    if unit_file().is_file():
        _systemctl("stop", UNIT)
    for pid in daemon_pids():
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
    deadline = time.monotonic() + 8
    while running() and time.monotonic() < deadline:
        time.sleep(0.25)
    if running():
        return {"error": "没停掉，看 ps 里的 windaemon.py。"}
    return {"ok": True, "message": "已停止。"}


def restart_if_running() -> bool:
    """After an import, forget or delete: a running daemon restarts so every account follows."""
    if not running():
        return False
    stop_daemon()
    start_daemon()
    return True


UNIT_TEXT = """[Unit]
Description=Muse Gadget daemon
After=network-online.target
Wants=network-online.target

[Service]
ExecStart="{py}" "{daemon}" --no-token-prompt
WorkingDirectory={here}
Environment="MUSEGADGET_STATE_DIR={state}"
Restart=on-failure
RestartSec=60
# 2 = nothing paired (all accounts deleted): starting again would only fail again.
RestartPreventExitStatus=2
# device.update's helper must outlive the old daemon to start the new one.
KillMode=process

[Install]
WantedBy=multi-user.target
"""


def install_autostart() -> dict:
    """muse-gadget.sh 10: the same unit file, enabled and started."""
    stop_daemon()
    path = unit_file()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(UNIT_TEXT.format(py=daemon_python(), daemon=DAEMON, here=PROGRAM, state=_root()),
                        encoding="utf-8")
    except OSError as exc:
        return {"error": f"写不了 {path}：{exc}"}
    r1 = _systemctl("daemon-reload")
    r2 = _systemctl("enable", "--now", UNIT)
    if r1 is None or r2 is None or r2.returncode != 0:
        return {"error": f"systemd 服务启动失败。看：systemctl status {UNIT}"}
    return {"ok": True, "message": "已安装并启动，开机不用登录就运行。"}


def uninstall_autostart() -> dict:
    """muse-gadget.sh 11."""
    path = unit_file()
    if not path.is_file():
        return {"ok": True, "message": "没有安装开机自启。"}
    _systemctl("disable", "--now", UNIT)
    try:
        path.unlink()
    except OSError as exc:
        return {"error": f"删不了 {path}：{exc}"}
    _systemctl("daemon-reload")
    return {"ok": True, "message": "已卸载开机自启。"}


# --- status -------------------------------------------------------------------------------------

def _read_json(path: Path):
    try:
        with open(path, encoding="utf-8-sig") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _num(v) -> float:
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else 0


def _read_lines(path: Path) -> list:
    try:
        return gs.route_lines(path.read_text(encoding="utf-8-sig"))
    except OSError:
        return []


def status(now: float | None = None) -> dict:
    """One read of the state dir for the window (no secrets)."""
    config = _cfg()
    from musegadget import options, transfer
    import musegadget
    root = _root()
    now = time.time() if now is None else now
    pids = daemon_pids()
    daemon = {"running": bool(pids), "pids": pids, **unit_state(), "fresh": False,
              "started_at": 0, "hostname": "", "proxy": "", "relay": ""}
    connected, live = {}, {}
    ctl = _read_json(root / "control-status.json")
    if isinstance(ctl, dict):
        age = now - _num(ctl.get("updated_at"))
        if _num(ctl.get("updated_at")) > 0 and -5 <= age <= gs.FRESH_S:
            daemon["fresh"] = True
            for item in ctl.get("accounts") or []:
                if isinstance(item, dict) and isinstance(item.get("name"), str):
                    connected[item["name"]] = item.get("connected") is True
                    live[item["name"]] = item.get("primary") is True
    diag = _read_json(root / "daemon-status.json")
    version = musegadget.__version__
    if isinstance(diag, dict) and pids:
        age = now - _num(diag.get("updated_at"))
        if _num(diag.get("updated_at")) > 0 and -5 <= age <= gs.FRESH_S:
            daemon["started_at"] = _num(diag.get("started_at"))
            daemon["hostname"] = diag.get("hostname") if isinstance(diag.get("hostname"), str) else ""
            daemon["proxy"] = diag.get("proxy") if isinstance(diag.get("proxy"), str) else ""
            daemon["relay"] = diag.get("relay") if isinstance(diag.get("relay"), str) else ""
            if isinstance(diag.get("version"), str) and diag["version"]:
                version = diag["version"]
    ids = transfer.existing_names(root)
    paired = [n for n, _ in config.accounts(root)]
    primary = config.effective_primary(paired, root)
    accounts = []
    for view in config.account_view(ids, root):
        name = view["name"]
        accounts.append({"name": name, "label": view["label"], "note": view["note"],
                         "state": transfer.account_state(name, root),
                         "primary": (live.get(name, False) if live else name == primary) and name in paired,
                         "connected": connected.get(name, False)})
    device = _read_json(root / config.DEVICE_FILE)
    device = {k: (device.get(k) if isinstance(device, dict) and isinstance(device.get(k), str) else "")
              for k in config.DEVICE_KEYS}
    log = gs.log_paths(root)["run"]
    try:
        log_size = log.stat().st_size
    except OSError:
        log_size = -1
    try:
        host = os.uname().nodename
    except OSError:
        host = ""
    return {
        "state_dir": str(root), "program": str(PROGRAM), "version": version,
        "build": musegadget.build_info(), "hostname": daemon["hostname"] or host,
        "daemon": daemon, "accounts": accounts, "main_has_token": (root / config.SDK_TOKEN_FILE).is_file(),
        "options": {k: options.get(k) for k in gs.OPTION_KEYS},
        "device": device,
        "network": {"proxies": _read_lines(PROGRAM / "proxy.txt"),
                    "relay": (_read_lines(PROGRAM / "relay.txt") or [""])[0]},
        "paths": {"state": str(root), "log": str(log), "commands": str(
                      Path(os.environ.get("MUSEGADGET_COMMANDS_DIR") or root / "commands")),
                  "program": str(PROGRAM), "proxy": str(PROGRAM / "proxy.txt"),
                  "relay": str(PROGRAM / "relay.txt")},
        "log_size": log_size,
    }


# --- accounts -------------------------------------------------------------------------------------

def _account_dir(name: str) -> Path:
    return _cfg().account_dir(name, _root())


def _check_name(name: str) -> str:
    if name != gs.MAIN_ACCOUNT and not gs.valid_account_name(name or ""):
        return "账号名称只能用 1–32 个字母、数字、- 或 _，且不能叫 main。"
    return ""


def suggest_name() -> dict:
    from musegadget import transfer
    return {"name": transfer.suggest_name(_root())}


def add_account(name: str, text: str) -> dict:
    """添加账号 by paste or file (menu 2, 1–3): a pairing.json and/or an SDK token, never
    over a paired account. A pairing imported into a running daemon restarts it."""
    from musegadget import transfer
    error = _check_name(name)
    if error:
        return {"error": error}
    root = _root()
    if name == gs.MAIN_ACCOUNT and transfer.existing_names(root) and transfer.account_state(name, root) != "unfinished":
        return {"error": "这台电脑已经有账号了，新账号要另起一个名字。"}
    json_text, token, error = gs.paste_parts(text)
    if error:
        return {"error": error}
    first = json_text or token
    result = transfer.add(name, first, root)
    if "error" in result:
        return {"error": gs.transfer_error(result["error"])}
    out = {"account": name, "pairing": result.get("imported") == "pairing",
           "token": result.get("imported") == "token"}
    if json_text and token:
        r2 = transfer.import_text(_account_dir(name), token, expect="token")
        if "error" in r2:
            out["token_error"] = gs.transfer_error(r2["error"])
        else:
            out["token"] = True
    out["restarted"] = restart_if_running() if out["pairing"] else False
    return out


def set_token(name: str, token: str) -> dict:
    """管理账号 › 更换 SDK 令牌: only a token."""
    from musegadget import transfer
    if _check_name(name):
        return {"error": _check_name(name)}
    token = (token or "").strip()
    if not gs.valid_token(token):
        return {"error": "SDK token 格式不对：应以 mgst_ 开头，共 48 位。"}
    result = transfer.import_text(_account_dir(name), token, expect="token")
    if "error" in result:
        return {"error": gs.transfer_error(result["error"])}
    return {"ok": True}


def replace_pairing(name: str, text: str, force: bool = False) -> dict:
    """替换配对 (confirmed in the window): only a pairing.json, over the one ``name`` has."""
    from musegadget import transfer
    if _check_name(name):
        return {"error": _check_name(name)}
    json_text, _token, error = gs.paste_parts(text)
    if error or not json_text:
        return {"error": error or "请粘贴 pairing.json 的全部内容（从 { 到 }）。"}
    result = transfer.import_text(_account_dir(name), json_text, force=force, expect="pairing", replace=True)
    if "error" in result:
        return {"error": gs.transfer_error(result["error"]),
                "newer": "newer tokens" in result["error"]}
    return {"ok": True, "restarted": restart_if_running()}


def export_account(name: str) -> dict:
    """导出: the texts go back to the window, which writes them where its user picked."""
    from musegadget import transfer
    if _check_name(name):
        return {"error": _check_name(name)}
    directory = _account_dir(name)
    out = {}
    for kind in ("pairing", "token"):
        r = transfer.export_text(directory, kind)
        if "text" in r:
            out[kind] = r["text"]
    if not out:
        return {"error": "这个账号没有有效的配对，也没有保存 SDK token，导出失败。"}
    return out


def forget_account(name: str) -> dict:
    from musegadget import transfer
    if _check_name(name):
        return {"error": _check_name(name)}
    result = transfer.forget(_account_dir(name))
    if "error" in result:
        return {"error": result["error"]}
    return {"ok": True, "restarted": restart_if_running()}


def delete_account(name: str) -> dict:
    from musegadget import transfer
    if _check_name(name):
        return {"error": _check_name(name)}
    # A running daemon stops first (nothing of it writes into the folder or keeps retrying
    # the account), then starts again for the accounts left; none left: it stays stopped.
    was_running = running()
    if was_running:
        stop_daemon()
    result = transfer.delete(name, _root())
    left = bool(_cfg().accounts(_root()))
    if was_running and left:
        start_daemon()
    if "error" in result:
        return {"error": f"删除失败：{result['error']}"}
    return {"ok": True, "primary": result.get("primary", ""), "restarted": was_running and left,
            "stopped": was_running and not left}


def set_primary(name: str) -> dict:
    config = _cfg()
    root = _root()
    if name not in [n for n, _ in config.accounts(root)]:
        return {"error": "只能把已配对的账号设为主账号。"}
    try:
        (root / config.PRIMARY_FILE).write_text(name + "\n", encoding="utf-8")
    except OSError:
        return {"error": "无法写入 primary.txt。"}
    return {"ok": True}


def set_note(name: str, text: str) -> dict:
    from musegadget import transfer
    if _check_name(name):
        return {"error": _check_name(name)}
    text, error = gs.check_note(text)
    if error:
        return {"error": error}
    result = transfer.note(name, text, _root())
    if "error" in result:
        return {"error": "没保存：备注最多 32 字，不能有控制字符。"}
    return {"ok": True, "note": result.get("note", "")}


def set_device(display_name: str = "", model_id: str = "", model_name: str = "") -> dict:
    """菜单 7: only the names Muse shows (device.json); empty = the default."""
    config = _cfg()
    error = gs.check_device(display_name, model_id, model_name)
    if error:
        return {"error": error}
    data = {k: v.strip() for k, v in (("display_name", display_name), ("model_id", model_id),
                                      ("model_name", model_name)) if v.strip()}
    try:
        data = config.check_device(data)
        config.save_json(config.DEVICE_FILE, data, _root())
    except (OSError, ValueError):
        return {"error": "格式不对，没保存。"}
    return {"ok": True, "running": running()}


# --- settings ------------------------------------------------------------------------------------

def set_option(key: str, value) -> dict:
    from musegadget import options
    if key not in gs.OPTION_KEYS or not isinstance(value, bool):
        return {"error": "没有这个选项。"}
    try:
        options.set(key, value)
    except (OSError, ValueError, KeyError) as exc:
        return {"error": f"保存失败：{exc}"}
    return {"ok": True, "value": options.get(key)}


def set_network(proxy: str = "", relay: str = "") -> dict:
    """菜单 14: proxy.txt (one per line) and relay.txt in the program dir."""
    relay_v, error = gs.check_relay(relay)
    if error:
        return {"error": error}
    error = gs.check_proxy_text(proxy)
    if error:
        return {"error": error}
    proxy_path, relay_path = PROGRAM / "proxy.txt", PROGRAM / "relay.txt"
    try:
        lines = gs.route_lines(proxy)
        if lines:
            proxy_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            os.chmod(proxy_path, 0o600)
        else:
            proxy_path.unlink(missing_ok=True)
        if relay_v:
            relay_path.write_text(relay_v + "\n", encoding="utf-8")
        else:
            relay_path.unlink(missing_ok=True)
    except OSError as exc:
        return {"error": f"没保存：{exc}"}
    return {"ok": True, "running": running()}


# --- logs ----------------------------------------------------------------------------------------

def log_tail(lines: int = 300) -> dict:
    path = gs.log_paths(_root())["run"]
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - 256 * 1024))
            text = f.read().decode("utf-8", "replace")
    except FileNotFoundError:
        return {"text": "", "missing": True, "path": str(path)}
    except OSError as exc:
        return {"error": str(exc)}
    return {"text": gs.tail_text(text, int(lines)), "path": str(path)}


def log_clear() -> dict:
    paths = gs.log_paths(_root())
    try:
        with open(paths["run"], "r+b") as f:
            f.truncate(0)
    except FileNotFoundError:
        pass
    except OSError as exc:
        return {"error": str(exc)}
    for extra in paths["rotated"]:
        try:
            extra.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            pass
    return {"ok": True}


# --- pairing (muse-gadget.sh pair: winpair.py --random-addr, Enter confirms) ---------------------

class Pairing:
    """One winpair.py run. ``emit`` gets each event dict (from a reader thread)."""

    def __init__(self, emit) -> None:
        self.emit = emit
        self.proc: subprocess.Popen | None = None
        self.phase = ""
        self.cancelled = False
        self.lock = threading.Lock()

    def active(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def start(self, account: str, token: str = "", start_after: bool = True, argv: list | None = None) -> dict:
        config = _cfg()
        from musegadget import transfer
        with self.lock:
            if self.active():
                return {"error": "上一次配对还没结束。"}
            error = _check_name(account)
            if error:
                return {"error": error}
            root = _root()
            state = config.account_dir(account, root)
            if transfer.account_state(account, root) == "paired":
                return {"error": f"{account} 已经配对了。要重新配对，先「忘记配对」。"}
            token = (token or "").strip()
            saved = bool(config.sdk_token(state, use_env=False)) if state.exists() else False
            if token and not gs.valid_token(token):
                return {"error": "SDK token 格式不对：应以 mgst_ 开头，共 48 位。"}
            if not token and not saved:
                return {"error": "请填写 SDK token。"}
            # A new account's folder made by this attempt goes again when the pairing fails, times
            # out or is cancelled, so the same name can simply be tried again (the rule on every platform).
            made_here = account != gs.MAIN_ACCOUNT and not state.exists()
            if token:
                from token_wizard import save_token
                save_token(state, token)
            cmd = argv or [daemon_python(), "-u", str(PROGRAM / "winpair.py"), "--random-addr", "--no-token-prompt"]
            if account != gs.MAIN_ACCOUNT and argv is None:
                cmd += ["--account", account]
            env = dict(os.environ, PYTHONUNBUFFERED="1", **{gs.STATE_DIR_ENV: str(root)})
            try:
                self.proc = subprocess.Popen(cmd, cwd=str(PROGRAM), env=env, stdin=subprocess.PIPE,
                                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                             text=True, bufsize=1, encoding="utf-8", errors="replace")
            except OSError as exc:
                if made_here:
                    transfer.discard_unfinished_dir(state)
                return {"error": f"配对没有开始：{exc}"}
            self.phase, self.cancelled = "starting", False
            threading.Thread(target=self._follow, args=(self.proc, account, state, made_here, start_after),
                             name="pair-reader", daemon=True).start()
        return {"ok": True, "account": account}

    def _follow(self, proc, account, state, made_here, start_after) -> None:
        from musegadget import transfer
        lines = []
        for raw in proc.stdout:
            line = raw.rstrip("\n")
            lines.append(line)
            del lines[:-50]
            phase, name = gs.phase_from_line(line.strip(), self.phase)
            self.phase = phase
            self.emit({"event": "pair", "line": line, "phase": phase, "name": name})
        code = proc.wait()
        paired = code == 0 and (Path(state) / _cfg().PAIRING_FILE).is_file()
        removed = False
        if not paired and made_here:
            removed = transfer.discard_unfinished_dir(state)
        if paired:
            result, text = "paired", "配对成功。"
        elif self.cancelled:
            result, text = "cancelled", "已取消配对。"
        else:
            result, text = "failed", gs.pair_failure_text(lines)
        started = ""
        if paired and start_after:
            if running():
                restart_if_running()
                started = "restarted"
            else:
                started = "started" if "error" not in start_daemon() else ""
        self.phase = ""
        self.emit({"event": "pair_done", "account": account, "result": result, "text": text,
                   "code": code, "removed": removed, "daemon": started})

    def confirm(self) -> dict:
        """The physical press: Enter on winpair.py's stdin (what the menu tells the user to do)."""
        proc = self.proc
        if proc is None or proc.poll() is not None:
            return {"error": "配对程序没有在运行。"}
        if self.phase != "confirm":
            return {"error": "配对程序没有在等待确认。"}
        try:
            proc.stdin.write("\n")
            proc.stdin.flush()
        except (OSError, ValueError):
            return {"error": "配对程序没有在等待确认。"}
        return {"ok": True}

    def cancel(self) -> dict:
        proc = self.proc
        if proc is None or proc.poll() is not None:
            return {"ok": True}
        self.cancelled = True
        try:
            proc.send_signal(signal.SIGINT)      # winpair's KeyboardInterrupt: closes the radio cleanly
            proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            proc.terminate()
            try:
                proc.wait(timeout=4)
            except subprocess.TimeoutExpired:
                proc.kill()
        except OSError:
            pass
        return {"ok": True}


# --- dispatch ----------------------------------------------------------------------------------

def actions(pairing: Pairing) -> dict:
    return {
        "status": lambda a: status(),
        "suggest_name": lambda a: suggest_name(),
        "add": lambda a: add_account(a.get("name", ""), a.get("text", "")),
        "set_token": lambda a: set_token(a.get("name", ""), a.get("token", "")),
        "replace": lambda a: replace_pairing(a.get("name", ""), a.get("text", ""), bool(a.get("force"))),
        "export": lambda a: export_account(a.get("name", "")),
        "forget": lambda a: forget_account(a.get("name", "")),
        "delete": lambda a: delete_account(a.get("name", "")),
        "primary": lambda a: set_primary(a.get("name", "")),
        "note": lambda a: set_note(a.get("name", ""), a.get("text", "")),
        "device": lambda a: set_device(a.get("display_name", ""), a.get("model_id", ""), a.get("model_name", "")),
        "option": lambda a: set_option(a.get("key", ""), a.get("value")),
        "network": lambda a: set_network(a.get("proxy", ""), a.get("relay", "")),
        "daemon_start": lambda a: start_daemon(),
        "daemon_stop": lambda a: stop_daemon(),
        "daemon_restart": lambda a: (stop_daemon(), start_daemon())[1],
        "autostart_install": lambda a: install_autostart(),
        "autostart_remove": lambda a: uninstall_autostart(),
        "log_tail": lambda a: log_tail(a.get("lines", 300)),
        "log_clear": lambda a: log_clear(),
        "pair_start": lambda a: pairing.start(a.get("account", gs.MAIN_ACCOUNT), a.get("token", ""),
                                              bool(a.get("start_after", True))),
        "pair_confirm": lambda a: pairing.confirm(),
        "pair_cancel": lambda a: pairing.cancel(),
    }


def handle(table: dict, action: str, args) -> dict:
    fn = table.get(action)
    if fn is None:
        return {"error": f"unknown action {action}"}
    try:
        return fn(args if isinstance(args, dict) else {})
    except Exception as exc:        # one bad action never ends the session
        return {"error": f"{type(exc).__name__}: {exc}"}


def serve(stdin=None, stdout=None) -> int:
    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout
    out_lock = threading.Lock()

    def emit(obj: dict) -> None:
        with out_lock:
            try:
                stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
                stdout.flush()
            except (OSError, ValueError):
                pass

    pairing = Pairing(emit)
    table = actions(pairing)
    emit({"event": "ready", "euid": os.geteuid(), "state_dir": str(_root())})

    def run(req: dict) -> None:
        emit({"id": req.get("id"), "result": handle(table, str(req.get("action", "")), req.get("args"))})

    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except ValueError:
            emit({"event": "error", "error": "bad request"})
            continue
        if not isinstance(req, dict):
            continue
        threading.Thread(target=run, args=(req,), name="helper-req", daemon=True).start()
    pairing.cancel()       # the window closed: never leave the radio advertising
    return 0


def main(argv: list | None = None) -> int:
    ap = argparse.ArgumentParser(description="Muse Gadget Linux GUI root helper")
    ap.add_argument("mode", choices=("serve", "call"))
    ap.add_argument("action", nargs="?", default="")
    ap.add_argument("--state-dir", default="")
    args = ap.parse_args(argv)
    if args.state_dir:
        os.environ[gs.STATE_DIR_ENV] = args.state_dir
    os.chdir(PROGRAM)
    if args.mode == "serve":
        return serve()
    data = sys.stdin.read() if not sys.stdin.isatty() else ""
    try:
        payload = json.loads(data) if data.strip() else {}
    except ValueError:
        payload = {}
    result = handle(actions(Pairing(lambda e: print(json.dumps(e, ensure_ascii=False), flush=True))),
                    args.action, payload)
    print(json.dumps(result, ensure_ascii=False))
    return 1 if "error" in result else 0


if __name__ == "__main__":
    sys.exit(main())
