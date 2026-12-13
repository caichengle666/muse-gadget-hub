# Copyright (c) Meta Platforms, Inc. and affiliates.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""The commands a Muse can invoke on this Windows device.

Windows port of the Linux SDK's executor.py: same command names and result
shapes, but ``system.run`` runs PowerShell as the signed-in user (the daemon
itself runs in that user's session, so there is no separate run-as account),
file operations run in-process via ``musegadget.fileops``, and
``device.health`` reports Windows facts. ``file.list`` is added.
"""

from __future__ import annotations

import logging
import os
import platform
import shutil
import socket
import subprocess
import time

from musegadget import __version__, fileops, raw_input, screen, uia
from musegadget.link_client import (
    DEFAULT_MODEL_ID, DEFAULT_MODEL_NAME, DeviceDescription,
    MAX_CONTROL_MESSAGE_BYTES, REGISTER_ID_BYTES, encode_message,
)

log = logging.getLogger(__name__)

DEFAULT_TIMEOUT_S = 120
MAX_TIMEOUT_S = 600
# The control stream accepts at most 256 KiB per message from the device; leave
# room for the JSON envelope and escaping.
MAX_OUTPUT_BYTES = 96 * 1024

COMMAND_SPECS = {
    "system.run": {
        "description": (
            "Run a PowerShell command on this Windows device "
            "(powershell -NoProfile -Command) and return its stdout, stderr "
            "and exit code. Use Windows paths and PowerShell syntax. Output "
            "over 96 KiB per stream is truncated."
        ),
        "required": {
            "command": {"type": "string", "description": "PowerShell command line to run."},
        },
        "optional": {
            "cwd": {"type": "string",
                    "description": "Working directory. Default: the user's home."},
            "timeout_ms": {"type": "integer",
                           "description": "Kill the command after this long. Default 120000, max 600000."},
        },
        "timeout_ms": MAX_TIMEOUT_S * 1000 + 5000,
    },
    "file.read": {
        "description": "Read up to 64 KiB of a file, base64-encoded. Call again with next_offset until eof.",
        "required": {
            "path": {"type": "string", "description": "Absolute Windows path, e.g. C:\\Users\\name\\file.txt."},
        },
        "optional": {
            "offset": {"type": "integer", "description": "Byte offset. Default 0."},
            "limit": {"type": "integer", "description": "Max bytes, up to 65536."},
        },
    },
    "file.write": {
        "description": (
            "Write a file in chunks of up to 64 KiB (base64). Start at offset 0, "
            "send chunks in order, and set final=true on the last one; the file "
            "is replaced atomically, and only if sha256 (when given) matches."
        ),
        "required": {
            "path": {"type": "string", "description": "Absolute Windows destination path."},
            "data_b64": {"type": "string", "description": "This chunk's bytes, base64-encoded."},
        },
        "optional": {
            "offset": {"type": "integer", "description": "Byte offset of this chunk. Default 0."},
            "final": {"type": "boolean", "description": "True on the last chunk. Default false."},
            "sha256": {"type": "string", "description": "Hex SHA-256 of the whole file, checked on the final chunk."},
            "create_parents": {"type": "boolean", "description": "Create missing parent directories. Default false."},
            "overwrite": {"type": "boolean", "description": "Replace an existing file. Default true."},
        },
    },
    "file.list": {
        "description": "List a directory: name, is_dir, size and modified time per entry (max 1000).",
        "required": {
            "path": {"type": "string", "description": "Absolute Windows directory path."},
        },
        "optional": {},
    },
    "device.health": {
        "description": "Device status: hostname, Windows version, uptime, memory, disk, software version.",
        "required": {},
        "optional": {},
    },
    "ui.windows": {
        "description": "List top-level windows (title, rect, hwnd, foreground) via UI Automation.",
        "required": {},
        "optional": {},
    },
    "ui.focus_window": {
        "description": "Bring a top-level window to the foreground by title substring.",
        "required": {
            "title": {"type": "string", "description": "Window title substring."},
        },
        "optional": {},
    },
    "ui.tree": {
        "description": (
            "Accessibility tree of the foreground window (or `window` title): "
            "name, control_type, automation_id, class, rect, center, enabled. "
            "Use before ui.click/ui.type to see what is on screen."
        ),
        "required": {},
        "optional": {
            "window": {"type": "string", "description": "Window title substring. Default: foreground."},
            "depth": {"type": "integer", "description": "Tree depth. Default 4, max 10."},
            "limit": {"type": "integer", "description": "Max nodes. Default 300, max 1000."},
        },
    },
    "ui.find": {
        "description": "Find elements by name substring, automation_id and/or control_type (e.g. Button, Edit).",
        "required": {},
        "optional": {
            "name": {"type": "string", "description": "Name substring (case-insensitive)."},
            "automation_id": {"type": "string", "description": "Exact automation id."},
            "control_type": {"type": "string", "description": "e.g. Button, Edit, Text, ListItem."},
            "window": {"type": "string", "description": "Window title substring. Default: foreground."},
            "exact": {"type": "boolean", "description": "Exact name match. Default false."},
            "limit": {"type": "integer", "description": "Max matches. Default 20."},
        },
    },
    "ui.click": {
        "description": "Click an element found like ui.find: Invoke pattern if available, else mouse click at its center.",
        "required": {},
        "optional": {
            "name": {"type": "string", "description": "Name substring."},
            "automation_id": {"type": "string", "description": "Exact automation id."},
            "control_type": {"type": "string", "description": "e.g. Button."},
            "window": {"type": "string", "description": "Window title substring."},
            "index": {"type": "integer", "description": "Which match, 0-based. Default 0."},
            "method": {"type": "string", "description": "auto (default), invoke, or mouse."},
            "double": {"type": "boolean", "description": "Double-click (mouse method)."},
            "button": {"type": "string", "description": "left (default) or right (mouse method)."},
        },
    },
    "ui.type": {
        "description": "Type text (Unicode). With name/automation_id/control_type, focuses that element first; via=value sets its Value pattern instead of keystrokes.",
        "required": {
            "text": {"type": "string", "description": "Text to type. Newline presses Enter."},
        },
        "optional": {
            "name": {"type": "string", "description": "Element name substring to focus."},
            "automation_id": {"type": "string", "description": "Exact automation id to focus."},
            "control_type": {"type": "string", "description": "e.g. Edit."},
            "window": {"type": "string", "description": "Window title substring."},
            "via": {"type": "string", "description": "keyboard (default) or value."},
        },
    },
    "ui.key": {
        "description": "Press a key or combo, e.g. enter, tab, esc, ctrl+c, alt+f4, win+r.",
        "required": {
            "keys": {"type": "string", "description": "Key combo, +-separated."},
        },
        "optional": {},
    },
    "ui.text": {
        "description": "Read an element's text (Value pattern, else Text pattern, else name), found like ui.find.",
        "required": {},
        "optional": {
            "name": {"type": "string", "description": "Name substring."},
            "automation_id": {"type": "string", "description": "Exact automation id."},
            "control_type": {"type": "string", "description": "e.g. Edit, Document."},
            "window": {"type": "string", "description": "Window title substring."},
            "index": {"type": "integer", "description": "Which match, 0-based. Default 0."},
        },
    },
    "screen.capture": {
        "description": (
            "Screenshot as base64 JPEG (capped to fit one control message). "
            "Returns width/height, scale (image px per screen px), origin "
            "and screen size; pass scale+origin to input.mouse to click "
            "image coordinates."
        ),
        "required": {},
        "optional": {
            "monitor": {"type": "integer", "description": "0 = whole virtual desktop (default), 1..n = one monitor (needs mss)."},
            "max_width": {"type": "integer", "description": "Max image width. Default 1280."},
            "quality": {"type": "integer", "description": "JPEG quality 10-95. Default 70."},
        },
    },
    "input.mouse": {
        "description": (
            "Raw mouse via SendInput. x/y are virtual-desktop pixels, or "
            "screen.capture image pixels when scale (+origin_x/origin_y) "
            "from that capture is passed."
        ),
        "required": {},
        "optional": {
            "action": {"type": "string", "description": "move/click (default)/double/right/middle/down/up/drag/scroll."},
            "x": {"type": "number", "description": "X coordinate."},
            "y": {"type": "number", "description": "Y coordinate."},
            "end_x": {"type": "number", "description": "Drag end X."},
            "end_y": {"type": "number", "description": "Drag end Y."},
            "dx": {"type": "integer", "description": "Scroll horizontal notches, or drag X offset."},
            "dy": {"type": "integer", "description": "Scroll vertical notches (positive = up), or drag Y offset."},
            "button": {"type": "string", "description": "left (default)/right/middle."},
            "clicks": {"type": "integer", "description": "Click count. Default 1."},
            "scale": {"type": "number", "description": "screen.capture scale, if x/y are image pixels."},
            "origin_x": {"type": "integer", "description": "screen.capture origin.x."},
            "origin_y": {"type": "integer", "description": "screen.capture origin.y."},
        },
    },
    "input.keyboard": {
        "description": "Type Unicode text into the focused window (newline = Enter).",
        "required": {
            "text": {"type": "string", "description": "Text to type."},
        },
        "optional": {},
    },
    "input.key": {
        "description": "Press a key or combo, e.g. enter, tab, esc, ctrl+c, alt+f4, win+r.",
        "required": {
            "keys": {"type": "string", "description": "Key combo, +-separated."},
        },
        "optional": {},
    },
    "input.cursor": {
        "description": "Current cursor position and virtual-screen rect.",
        "required": {},
        "optional": {},
    },
}


def ok(payload: dict) -> dict:
    return {"ok": True, "payload": payload}


def error(message: str) -> dict:
    return {"ok": False, "error": message}


def powershell_argv(command: str) -> list[str]:
    """The argv system.run executes: PowerShell, no profile, UTF-8 output."""
    script = (
        "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8;"
        "$OutputEncoding=[System.Text.Encoding]::UTF8;"
        + command
    )
    return ["powershell", "-NoProfile", "-NonInteractive",
            "-ExecutionPolicy", "Bypass", "-Command", script]


class Executor:
    """Runs Muse's commands as the user running the daemon."""

    def __init__(self, home: str | None = None) -> None:
        self.home = home or os.path.expanduser("~")

    def specs(self, *, node_id: str = "", display_name: str = "",
              version: str = __version__, model_id: str = DEFAULT_MODEL_ID,
              model_name: str = DEFAULT_MODEL_NAME,
              guide: str | None = None) -> dict:
        specs = dict(COMMAND_SPECS)
        device = DeviceDescription(node_id, display_name, version, specs,
                                   model_id, model_name, guide)
        encoded = encode_message(device.register_message("0" * REGISTER_ID_BYTES))
        if len(encoded) > MAX_CONTROL_MESSAGE_BYTES:
            raise ValueError("device metadata and built-in commands exceed the registration budget")
        return specs

    def run(self, command: str, params: dict, timeout_ms: int | None = None) -> dict:
        started = time.monotonic()
        try:
            if command == "system.run":
                result = self.system_run(params, timeout_ms)
            elif command in ("file.read", "file.write", "file.list"):
                result = self.file_op(command.split(".")[1], params)
            elif command == "device.health":
                result = ok(device_health())
            elif command in uia.OPERATIONS:
                result = self.ui_op(command, params)
            elif command in screen.OPERATIONS:
                result = self.screen_op(command, params)
            elif command in raw_input.OPERATIONS:
                result = self.input_op(command, params)
            else:
                return error(f"unsupported command: {command}")
        except Exception as exc:
            log.exception("%s failed", command)
            return error(f"{type(exc).__name__}: {exc}")
        log.info("%s %s in %d ms", command,
                 "ok" if result.get("ok") else "failed",
                 int((time.monotonic() - started) * 1000))
        return result

    def system_run(self, params: dict, timeout_ms: int | None = None) -> dict:
        command = params.get("command")
        if not isinstance(command, str) or not command.strip():
            return error("command is required")
        requested = params.get("timeout_ms") or timeout_ms
        timeout_s = min(int(requested) / 1000 if requested else DEFAULT_TIMEOUT_S,
                        MAX_TIMEOUT_S)
        cwd = params.get("cwd") or self.home
        log.info("system.run via PowerShell (timeout %ss)", timeout_s)
        started = time.monotonic()
        creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        try:
            proc = subprocess.Popen(
                powershell_argv(command), cwd=cwd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                creationflags=creationflags,
            )
        except OSError as exc:
            return error(f"could not start PowerShell: {exc}")
        timed_out = False
        try:
            stdout, stderr = proc.communicate(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            timed_out = True
            _kill_tree(proc)
            stdout, stderr = proc.communicate()
        out, out_cut = _clip(stdout or b"")
        err, err_cut = _clip(stderr or b"")
        return ok({
            "stdout": out,
            "stderr": err,
            "exit_code": proc.returncode,
            "timed_out": timed_out,
            "truncated": out_cut or err_cut,
            "duration_ms": int((time.monotonic() - started) * 1000),
        })

    def file_op(self, op: str, params: dict) -> dict:
        try:
            return ok(fileops.OPERATIONS[op](dict(params)))
        except (fileops.FileOpError, OSError, ValueError, KeyError) as exc:
            return error(str(exc) or type(exc).__name__)

    def ui_op(self, command: str, params: dict) -> dict:
        try:
            return ok(uia.OPERATIONS[command](dict(params)))
        except uia.UiaError as exc:
            return error(str(exc))

    def screen_op(self, command: str, params: dict) -> dict:
        try:
            return ok(screen.OPERATIONS[command](dict(params)))
        except screen.ScreenError as exc:
            return error(str(exc))

    def input_op(self, command: str, params: dict) -> dict:
        try:
            return ok(raw_input.OPERATIONS[command](dict(params)))
        except raw_input.InputError as exc:
            return error(str(exc))


def _kill_tree(proc: subprocess.Popen) -> None:
    """Kill the command and its children (taskkill /T on Windows)."""
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       check=False)
    else:
        proc.kill()


def _clip(data: bytes) -> tuple[str, bool]:
    cut = len(data) > MAX_OUTPUT_BYTES
    text = data[:MAX_OUTPUT_BYTES].decode("utf-8", errors="replace")
    return text, cut


def device_health() -> dict:
    health: dict = {
        "version": __version__,
        "hostname": socket.gethostname(),
        "platform": platform.platform(),
        "user": os.environ.get("USERNAME") or os.path.basename(os.path.expanduser("~")),
    }
    try:
        import ctypes
        health["uptime_s"] = int(ctypes.windll.kernel32.GetTickCount64() // 1000)
    except Exception:
        pass
    try:
        import ctypes

        class _MemStatus(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong),
                        ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong),
                        ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong),
                        ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong),
                        ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

        status = _MemStatus(dwLength=ctypes.sizeof(_MemStatus))
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            health["memory_mb"] = {
                "total": status.ullTotalPhys // (1024 * 1024),
                "available": status.ullAvailPhys // (1024 * 1024),
            }
    except Exception:
        pass
    try:
        disk = shutil.disk_usage(os.path.expanduser("~"))
        health["disk_gb"] = {"total": round(disk.total / 1e9, 1),
                             "free": round(disk.free / 1e9, 1)}
    except OSError:
        pass
    return health
