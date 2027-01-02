"""给 iPad/iPhone 配对: the computer-made pairing file the iOS Muse Gadget app needs on
iOS / iPadOS 17–26 (on-device pairing only exists from 27 on), made over USB.

The work is done by the helper ``mg-ipair`` (tools/ipair, Rust, the same vendored
idevice crate as the iOS bridge; it does what idevice_pair's "Remote pairing" does).
This module finds the helper, runs it, turns its JSON lines into Chinese texts and
keeps the state a control window shows (PairSession). Platform-neutral: the Mac
dashboard uses it now; the Windows and Linux control windows can use it unchanged
once the helper ships in their zips.

Rules: the pairing file is a credential. Its contents are never logged or printed;
only its path and size are. It is written 0600 in a 0700 folder of the state dir.

Command line (for a helper built by hand on Linux / Windows):
    python -m musegadget.ipair list
    python -m musegadget.ipair pair [--udid UDID] [--kind rp|lockdown] [--out FILE]
"""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

HELPER = "mg-ipair"
KINDS = ("rp", "lockdown")
KIND_LABEL = {"rp": "Remote pairing（推荐）", "lockdown": "lockdown（备用）"}
LIST_TIMEOUT_S = 40.0
PAIR_TIMEOUT_S = 180            # how long the helper waits for 信任 / unlock
FOLDER = "ios-pairing"
ON_DEVICE_MAJOR = 27            # iOS / iPadOS 27+ pair on the device itself

PROGRESS_ZH = {
    "find": "正在找 USB 连接的 {dev}…",
    "session": "正在确认 {dev} 是否已信任这台电脑…",
    "stale": "{dev} 已不再信任这台电脑，重新请求信任…",
    "trust": "请看 {dev}：弹出「要信任此电脑吗？」时点「信任」，再输入设备密码（最多等 3 分钟）",
    "unlock": "请先解锁 {dev}（输入密码），解锁后会弹出「信任」",
    "trusted": "{dev} 已信任这台电脑",
    "save_record_failed": "系统没有记住这次信任（usbmuxd 拒绝保存）",
    "rp_pair": "正在生成 Remote pairing 配对（设备上不会再弹窗）…",
    "rp_verify": "正在在设备上核对这份配对…",
    "write": "正在保存配对文件…",
}

ERRORS_ZH = {
    "device_not_found": "没找到 USB 连接的 iPad/iPhone：换一根数据线或换个 USB 口，设备解锁后再点「刷新」",
    "several_devices": "USB 上连着多台设备：请在列表里选一台",
    "locked": "设备一直是锁定状态：解锁 iPad/iPhone（输入密码）后再试",
    "trust_timeout": "3 分钟内没在设备上点「信任」：拔掉 USB 重新插上，看到「要信任此电脑吗？」点「信任」，再试一次",
    "denied": "设备上点了「不信任」：拔掉 USB 重新插上再试；如果不再弹出，在设备上「设置 › 通用 › 传输或还原 iPad/iPhone › 还原 › 还原位置与隐私」后重插",
    "trust_failed": "设备没有完成信任",
    "session_failed": "设备拒绝了这台电脑的信任记录：拔掉 USB 重插后再试",
    "connect_failed": "连不上设备的 lockdown 服务：拔掉 USB 重插、解锁后再试",
    "rp_failed": "Remote pairing 没有成功：确认设备是 iOS/iPadOS 17 或更新、已解锁，再试一次；仍不行可以改生成 lockdown（备用）文件",
    "record_not_saved": "系统没有保存这台电脑的信任记录，Remote pairing 做不了：可以改生成 lockdown（备用）文件",
    "write_failed": "配对文件存不下来",
    "usage": "配对助手参数不对（程序问题，请把运行记录发给开发者）",
    "helper_missing": "这个版本没有带配对助手 mg-ipair",
    "helper_crashed": "配对助手意外退出",
    "timeout": "配对助手太久没有回应",
}


def device_word(device: dict | None) -> str:
    model = str((device or {}).get("model") or (device or {}).get("device_class") or "")
    if model.startswith("iPad"):
        return "iPad"
    if model.startswith(("iPhone", "iPod")):
        return "iPhone"
    return "iPad/iPhone"


def os_name(device: dict) -> str:
    word = device_word(device)
    return {"iPad": "iPadOS", "iPhone": "iOS"}.get(word, "iOS")


def major(version: str | None) -> int | None:
    m = re.match(r"\s*(\d+)", str(version or ""))
    return int(m.group(1)) if m else None


def needs_file(device: dict) -> bool | None:
    """True on 17–26 (this file is the only way), False on 27+ (the device pairs itself),
    None when the version is unknown. 16 and older cannot run the developer services."""
    v = major(device.get("version"))
    if v is None:
        return None
    return v < ON_DEVICE_MAJOR


def usbmuxd_hint(platform: str | None = None) -> str:
    platform = platform or sys.platform
    if platform == "darwin":
        return ("macOS 自带的 usbmuxd 没有回应：重新插拔设备；仍不行就重启 Mac"
                "（或在终端运行 sudo killall -9 usbmuxd，它会自动重启）")
    if platform.startswith("win"):
        return ("找不到 Apple 的设备服务（Apple Mobile Device Service）：请从 Microsoft Store 安装「Apple Devices」"
                "（或安装 iTunes），装好后重插设备；已安装的话在「服务」里启动 Apple Mobile Device Service")
    return ("找不到 usbmuxd：请安装并启动它（Debian/Ubuntu：sudo apt install usbmuxd，"
            "然后 sudo systemctl start usbmuxd），再重插设备")


def error_text(result: dict, platform: str | None = None) -> str:
    code = str(result.get("error_code") or "")
    if code == "no_usbmuxd":
        return usbmuxd_hint(platform)
    base = ERRORS_ZH.get(code, "配对没有完成")
    detail = _clean(str(result.get("error") or ""))
    return f"{base}（{detail}）" if detail and code not in ("device_not_found", "several_devices", "denied") else base


def _clean(text: str) -> str:
    """An error line safe to show and log: one line, short, no long base64 / hex runs."""
    text = " ".join(text.split())
    text = re.sub(r"[A-Za-z0-9+/=]{40,}", "…", text)
    return text[:240]


def progress_text(step: str, message: str = "", device: dict | None = None) -> str:
    template = PROGRESS_ZH.get(step)
    if template:
        return template.format(dev=device_word(device))
    return _clean(message) or step


def describe(device: dict) -> str:
    """One line: 名字 · 型号 · 系统 版本 (build)."""
    parts = [str(device.get("name") or device_word(device))]
    if device.get("model"):
        parts.append(str(device["model"]))
    if device.get("version"):
        build = f"（{device['build']}）" if device.get("build") else ""
        parts.append(f"{os_name(device)} {device['version']}{build}")
    return " · ".join(parts)


def developer_mode_text(device: dict) -> tuple[str, str]:
    """(text, tone) tone: good / warn / unknown."""
    dm = device.get("developer_mode")
    if dm is True:
        return "开发者模式：已打开", "good"
    if dm is False:
        return ("开发者模式：未打开。在 {d} 上「设置 › 隐私与安全性 › 开发者模式」打开，按提示重启并确认，"
                "否则之后「挂载」会失败").format(d=device_word(device)), "warn"
    if not device.get("trusted"):
        return "开发者模式：信任这台电脑后才能读到", "unknown"
    return "开发者模式：读不到（iOS 16 以前没有这个开关）", "unknown"


def trust_text(device: dict) -> tuple[str, str]:
    if device.get("trusted"):
        return "已信任这台电脑", "good"
    if device.get("session_error") == "locked":
        return "设备已锁定：请解锁", "warn"
    if device.get("pair_record"):
        return "设备已不再信任这台电脑：生成时会重新请求「信任」", "warn"
    return "还没信任这台电脑：生成时设备会弹出「信任」", "unknown"


def version_note(device: dict) -> str:
    need = needs_file(device)
    v = major(device.get("version"))
    if need is False:
        return (f"{os_name(device)} {device.get('version')} 可以直接在 {device_word(device)} 上配对"
                "（Muse Gadget › 第 1 步），不需要这个文件；要用文件也可以")
    if v is not None and v < 17:
        return f"{os_name(device)} {device.get('version')} 太旧：Muse Gadget 需要 iOS/iPadOS 17 或更新"
    return ""


def next_steps(kind: str, device: dict | None = None, copied: bool = False) -> list[str]:
    dev = device_word(device)
    steps = [
        f"在 {dev} 上打开 Muse Gadget → 第 1 步「导入配对文件」→ 点「导入」",
        ("选「从剪贴板粘贴」：这台电脑已把配对拷到剪贴板，同一 Apple ID 的 "
         f"{dev} 会通过通用剪贴板收到（两台都打开蓝牙和 Wi-Fi、「接力」，约 2 分钟内粘贴）"
         if copied else
         "选「从剪贴板粘贴」（先在这里点「拷贝到剪贴板」，通过通用剪贴板传过去），"
         f"或选「选择文件」（先用隔空投送把文件发到 {dev}，存到「文件」App 里）"),
        "导入成功后点「连接」",
        "连接成功后点「挂载」（开发者镜像，第一次会下载）",
    ]
    if kind == "lockdown":
        steps.append("lockdown 文件是备用：如果「连接」在第 2 步报 ConnectionReset，请改用 Remote pairing 文件")
    steps.append("这个文件等于这台设备的钥匙：导入后可以删掉，不要发给别人")
    return steps


def file_name(device: dict, kind: str) -> str:
    name = re.sub(r"[^\w\-]+", "-", str(device.get("name") or device_word(device)), flags=re.UNICODE).strip("-")
    udid = re.sub(r"[^0-9A-Za-z]", "", str(device.get("udid") or ""))[-8:]
    suffix = "remote-pairing" if kind == "rp" else "lockdown"
    return f"{name or 'device'}-{udid or 'unknown'}-{suffix}.plist"


def pairing_folder(state: Path) -> Path:
    folder = Path(state) / FOLDER
    folder.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(folder, 0o700)
    except OSError:
        pass
    return folder


def clipboard_text(path: Path) -> str:
    """What the iOS app's 「从剪贴板粘贴」 takes: the XML plist text (starts with "<"),
    or base64 of a binary plist. Never log the returned value."""
    data = Path(path).read_bytes()
    stripped = data.lstrip()
    if stripped.startswith(b"<"):
        try:
            return stripped.decode("utf-8")
        except UnicodeDecodeError:
            pass
    return base64.b64encode(data).decode("ascii")


def _exe_name(platform: str) -> str:
    return HELPER + (".exe" if platform.startswith("win") else "")


def find_helper(env=None, platform: str | None = None, executable: str | None = None,
                meipass: str | None = None, root: Path | None = None) -> Path | None:
    """The helper: MUSEGADGET_IPAIR, then inside the app (PyInstaller: next to the
    frozen runtime, Contents/Frameworks on a Mac), then bin/ of the program folder, then
    tools/ipair's cargo output, then PATH."""
    env = os.environ if env is None else env
    platform = platform or sys.platform
    name = _exe_name(platform)
    explicit = env.get("MUSEGADGET_IPAIR", "")
    if explicit:
        return Path(explicit) if Path(explicit).is_file() else None
    meipass = meipass if meipass is not None else getattr(sys, "_MEIPASS", "")
    executable = executable or sys.executable
    root = root or Path(__file__).resolve().parent.parent
    places = []
    if meipass:
        places += [Path(meipass) / name, Path(meipass) / "helpers" / name]
    exe_dir = Path(executable).resolve().parent
    places += [exe_dir / name, exe_dir.parent / "Frameworks" / name, exe_dir.parent / "Resources" / name]
    places += [root / "bin" / name, root / "tools" / "ipair" / "bin" / name,
               root / "tools" / "ipair" / "target" / "release" / name]
    for place in places:
        if place.is_file():
            return place
    found = shutil.which(name, path=env.get("PATH"))
    return Path(found) if found else None


def run_helper(helper: Path | None, args: list[str], on_progress=None, timeout: float = 240.0,
               popen=subprocess.Popen) -> dict:
    """Run the helper; each progress line goes to ``on_progress(step, message)``; the
    result line is returned. A missing helper, a crash or a hang becomes ok:false."""
    if helper is None:
        return {"ok": False, "error_code": "helper_missing"}
    kwargs = {}
    if sys.platform.startswith("win"):
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        # a .py stand-in (tests) runs under this Python
        argv = [sys.executable, str(helper)] if str(helper).endswith(".py") else [str(helper)]
        proc = popen([*argv, *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                     stdin=subprocess.DEVNULL, **kwargs)
    except OSError as exc:
        return {"ok": False, "error_code": "helper_missing", "error": str(exc)}
    result: dict | None = None
    killer = threading.Timer(timeout, lambda: _kill(proc))
    killer.daemon = True
    killer.start()
    started = time.monotonic()
    # stderr is drained on its own thread while stdout streams (audit of b5adc89, item 7):
    # a helper that writes more than the pipe holds (~64 KB) to stderr would otherwise
    # block on it while this loop waits on stdout, a deadlock until the timeout.
    err_chunks: list = []
    drain = None
    if getattr(proc, "stderr", None) is not None:
        drain = threading.Thread(target=_drain, args=(proc.stderr, err_chunks), daemon=True)
        drain.start()
    try:
        for raw in proc.stdout:
            line = raw.decode("utf-8", "replace").strip() if isinstance(raw, bytes) else str(raw).strip()
            if not line.startswith("{"):
                continue
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if msg.get("event") == "progress":
                if on_progress is not None:
                    on_progress(str(msg.get("step") or ""), str(msg.get("message") or ""))
            elif msg.get("event") == "result":
                result = msg
        proc.wait()
    finally:
        killer.cancel()
    if result is None:
        if time.monotonic() - started >= timeout - 0.5:
            return {"ok": False, "error_code": "timeout"}
        if drain is not None:
            drain.join(timeout=2)
        err = b"".join(c if isinstance(c, bytes) else str(c).encode() for c in err_chunks)
        text = err.decode("utf-8", "replace")
        return {"ok": False, "error_code": "helper_crashed",
                "error": _clean(text.strip().splitlines()[-1] if text.strip() else f"exit {proc.returncode}")}
    return result


_STDERR_KEEP = 64 * 1024


def _drain(stream, chunks: list) -> None:
    """Read a pipe to its end, keeping only its last _STDERR_KEEP bytes."""
    kept = 0
    try:
        while True:
            chunk = stream.read(4096) if hasattr(stream, "read") else b""
            if not chunk:
                break
            chunks.append(chunk)
            kept += len(chunk)
            while kept > _STDERR_KEEP and len(chunks) > 1:
                kept -= len(chunks.pop(0))
    except Exception:
        pass


def _kill(proc) -> None:
    try:
        proc.kill()
    except Exception:
        pass


def list_devices(helper: Path | None, popen=subprocess.Popen) -> dict:
    """{"ok", "devices": [...] (USB first), "error_code"/"error"}."""
    result = run_helper(helper, ["list"], timeout=LIST_TIMEOUT_S, popen=popen)
    devices = [d for d in result.get("devices") or [] if isinstance(d, dict)]
    devices.sort(key=lambda d: (d.get("connection") != "usb", str(d.get("name") or "")))
    result["devices"] = devices
    return result


class PairSession:
    """What a control window shows on its 「给 iPad/iPhone 配对」 page. Thread-safe:
    refresh() and pair() block (run them off the UI thread); snapshot() is cheap."""

    def __init__(self, state: Path, helper_finder=find_helper, popen=subprocess.Popen,
                 platform: str | None = None) -> None:
        self.state = Path(state)
        self.finder = helper_finder
        self.popen = popen
        self.platform = platform or sys.platform
        self.lock = threading.Lock()
        self.devices: list[dict] = []
        self.list_error = ""
        self.listed = False
        self.busy = ""               # udid being paired
        self.busy_kind = ""
        self.progress: list[str] = []
        self.result: dict | None = None
        self.refreshing = False

    def helper(self) -> Path | None:
        return self.finder()

    def refresh(self) -> None:
        with self.lock:
            if self.busy or self.refreshing:
                return
            self.refreshing = True
        try:
            r = list_devices(self.helper(), popen=self.popen)
        finally:
            with self.lock:
                self.refreshing = False
        with self.lock:
            self.listed = True
            if r.get("ok"):
                self.devices = [d for d in r["devices"] if d.get("connection") == "usb"]
                self.list_error = ""
            else:
                self.devices = []
                self.list_error = error_text(r, self.platform)

    def device(self, udid: str) -> dict | None:
        with self.lock:
            return next((dict(d) for d in self.devices if d.get("udid") == udid), None)

    def pair(self, udid: str, kind: str = "rp", folder: Path | None = None, log=None) -> dict:
        """Make the file for ``udid``; returns the result (with "path", "message")."""
        if kind not in KINDS:
            kind = "rp"
        device = self.device(udid) or {"udid": udid}
        with self.lock:
            if self.busy:
                return {"ok": False, "error_code": "busy", "message": "上一份配对还没做完"}
            self.busy, self.busy_kind, self.progress, self.result = udid, kind, [], None
        out = (folder or pairing_folder(self.state)) / file_name(device, kind)

        def on_progress(step: str, message: str) -> None:
            line = progress_text(step, message, device)
            with self.lock:
                if not self.progress or self.progress[-1] != line:
                    self.progress.append(line)
            if log is not None:
                log(line)

        args = ["pair", "--kind", kind, "--udid", udid, "--out", str(out), "--timeout", str(PAIR_TIMEOUT_S)]
        try:
            r = run_helper(self.helper(), args, on_progress, timeout=PAIR_TIMEOUT_S + 150, popen=self.popen)
        except Exception as exc:             # never leave the page stuck on busy
            r = {"ok": False, "error_code": "helper_crashed", "error": str(exc)}
        if r.get("ok"):
            info = r.get("device") if isinstance(r.get("device"), dict) else {}
            merged = {**device, **info}
            if r.get("developer_mode") is not None:
                merged["developer_mode"] = r["developer_mode"]
            merged["trusted"] = True
            r["device"] = merged
            r["path"] = str(r.get("path") or out)
            r["message"] = f"已生成 {KIND_LABEL[kind]} 配对文件（{r.get('bytes', '?')} 字节）"
        else:
            r["message"] = error_text(r, self.platform)
        if log is not None:
            log(r["message"])
        with self.lock:
            self.busy, self.busy_kind = "", ""
            self.result = r
            if r.get("ok"):
                for d in self.devices:
                    if d.get("udid") == udid:
                        d.update(r["device"])
        return r

    def clear_result(self) -> None:
        with self.lock:
            self.result = None
            self.progress = []

    def snapshot(self) -> dict:
        with self.lock:
            return {"devices": [dict(d) for d in self.devices], "list_error": self.list_error,
                    "listed": self.listed, "busy": self.busy, "busy_kind": self.busy_kind,
                    "progress": list(self.progress), "result": dict(self.result) if self.result else None}

    def digest(self) -> str:
        return json.dumps(self.snapshot(), sort_keys=True, ensure_ascii=False, default=str)


def _cli(argv: list[str]) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="python -m musegadget.ipair", description="给 iPad/iPhone 配对（USB）")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    p = sub.add_parser("pair")
    p.add_argument("--udid", default="")
    p.add_argument("--kind", choices=KINDS, default="rp")
    p.add_argument("--out", default="")
    a = ap.parse_args(argv)
    helper = find_helper()
    if a.cmd == "list":
        r = list_devices(helper)
        if not r.get("ok"):
            print(error_text(r))
            return 1
        if not r["devices"]:
            print("USB 上没有 iPad/iPhone")
        for d in r["devices"]:
            print(f"{describe(d)}  UDID {d.get('udid')}  [{d.get('connection')}]  "
                  f"{trust_text(d)[0]}；{developer_mode_text(d)[0]}")
        return 0
    from musegadget import config
    session = PairSession(config.state_dir())
    session.refresh()
    udid = a.udid
    if not udid:
        snap = session.snapshot()
        if len(snap["devices"]) != 1:
            print(snap["list_error"] or ("USB 上没有 iPad/iPhone" if not snap["devices"] else "连着多台设备：请用 --udid 选一台"))
            return 1
        udid = snap["devices"][0]["udid"]
    folder = Path(a.out).parent if a.out else None
    r = session.pair(udid, a.kind, folder=folder, log=print)
    if r.get("ok") and a.out and Path(r["path"]) != Path(a.out):
        shutil.move(r["path"], a.out)
        r["path"] = a.out
    if r.get("ok"):
        print("文件：" + r["path"])
        for i, step in enumerate(next_steps(a.kind, r.get("device")), 1):
            print(f"{i}. {step}")
    return 0 if r.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(_cli(sys.argv[1:]))
