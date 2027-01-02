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

"""The commands a Muse can invoke on this device (Windows or Linux).

Same command names and result shapes as the upstream Linux SDK. On Windows
``system.run`` is PowerShell and the desktop families (``ui.*``,
``screen.*``, ``input.*``, ``trigger.*``, ``routine.*``, ``browser.*``)
are registered; on Linux ``system.run`` is bash and only the families that
need no desktop are, plus (with an X11 desktop) ``ui.*``, ``screen.*``,
``input.*``, ``routine.*`` and ``app.start`` (X11 or Wayland). Everything runs as the user running the daemon.
"""

from __future__ import annotations

import contextlib
import contextvars
import json
import logging
import os
import platform
import shutil
import socket
import subprocess
import threading
import time

from musegadget import (__version__, activity, actsettle, apps, autoupdate, clipboard, host, browser, coderun, media,
                        control, deadline, device_guide, download, fileops, grid, humaninput, imagefind,
                        indicator, inputlock, network, notices, ocr, outcome, pixels, raw_input, routines,
                        screen, sequence, treemeasure, triggers, updater, waitauth)
from musegadget.platforms.android import droid, droidcmds, droidextra, droidsteps, droidtrig, droidvision
from musegadget.platforms.linux import xinput, xscreen, xsession, xsteps, xwindows
from musegadget.platforms.macos import maccess, macsession, mapps, minput, mpost, mscreen, msteps, mwindows
from musegadget.platforms.windows import background, session, uia, uia_actions, winmgr
from musegadget.commands import DropInCommand, InvalidCommand, launch_argv
from musegadget.guard import Guard
from musegadget.link_client import (
    DEFAULT_MODEL_ID, DEFAULT_MODEL_NAME, DeviceDescription,
    MAX_CONTROL_MESSAGE_BYTES, REGISTER_ID_BYTES, encode_message,
)

log = logging.getLogger(__name__)

DEFAULT_TIMEOUT_S = 120
MAX_TIMEOUT_S = 600
# The control stream accepts at most 256 KiB per message from the device.
# Each output stream is capped by its JSON-escaped size (non-ASCII text
# escapes to \uXXXX, up to 6 bytes a character), so stdout + stderr + the
# envelope always fit.
MAX_OUTPUT_BYTES = 96 * 1024
_RESULT_ENVELOPE_BYTES = 1024
# Windows: start PowerShell without a console window (the autostart daemon
# runs under pythonw, which has none, so each command would flash one).
_CREATE_NO_WINDOW = 0x08000000

# device.health keys every platform has (the iOS app's Commands.swift says the same).
HEALTH_COMMON = ("control_ready (input and ui.* usable now) with control_reason when false; "
                 "version_info {current, prerelease, latest_release (from the last update check, "
                 "else null), channel, auto_update_enabled, auto_update_off_by}.")

WINDOWS_SPECS = {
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
            "encoding": {"type": "string", "description": (
                "How output is passed back: auto (default; the system code page on Chinese/"
                "Japanese/Korean Windows, where programs like hostname, ipconfig, ping write in it, "
                "else UTF-8), utf8 (PowerShell text outside that code page, e.g. emoji), oem.")},
        },
        "timeout_ms": MAX_TIMEOUT_S * 1000 + 5000,
    },
    "file.read": {
        "description": ("Read up to 64 KiB of a file, base64-encoded. Call again with next_offset until eof. "
                        "A picture (a saved screenshot): image=true returns it whole as one JPEG, "
                        "scaled to fit, like screen.capture."),
        "required": {
            "path": {"type": "string", "description": "Absolute Windows path, e.g. C:\\Users\\name\\file.txt."},
        },
        "optional": {
            "offset": {"type": "integer", "description": "Byte offset. Default 0."},
            "limit": {"type": "integer", "description": "Max bytes, up to 65536."},
            "image": {"type": "boolean", "description": "Return the picture file as one scaled JPEG."},
            "max_width": {"type": "integer", "description": "image=true: widest picture in px. Default 1280."},
        },
    },
    "file.write": {
        "description": (
            "Write a file in chunks of up to 64 KiB: text (saved as UTF-8) or "
            "data_b64 (binary). Start at offset 0 (bytes), send chunks in order, "
            "set final=true on the last one; the file is replaced atomically, "
            "and only if sha256 (when given) matches. One short text: text + final=true."
        ),
        "required": {
            "path": {"type": "string", "description": "Absolute Windows destination path."},
        },
        "optional": {
            "text": {"type": "string", "description": "This chunk as text, written as UTF-8 without BOM."},
            "data_b64": {"type": "string", "description": "This chunk's bytes, base64-encoded."},
            "offset": {"type": "integer", "description": "Byte offset of this chunk. Default 0."},
            "final": {"type": "boolean", "description": "True on the last chunk. Default false."},
            "sha256": {"type": "string", "description": "Hex SHA-256 of the whole file, checked on the final chunk."},
            "create_parents": {"type": "boolean", "description": "Create missing parent directories. Default false."},
            "overwrite": {"type": "boolean", "description": "Replace an existing file. Default true."},
        },
    },
    "file.list": {
        "description": "List a directory: name, is_dir, size and modified time per entry (max 1000; total and truncated tell when more exist).",
        "required": {
            "path": {"type": "string", "description": "Absolute Windows directory path."},
        },
        "optional": {},
    },
    "device.health": {
        "description": ("Device status: hostname, Windows version, uptime, memory, disk, software version, "
                        "elevated (admin: can drive admin windows), session (console/rdp/other, state, "
                        "locked, note when GUI commands cannot work), dpi (scale, awareness), "
                        "uia (top-level windows UI Automation sees), keep_awake, "
                        "recent_messages (latest sends between accounts: who, when, ok; no text), "
                        "human_input (active: a person used mouse/keyboard in the last 3 s), "
                        "indicator (the on-screen overlay: on/off/degraded). " + HEALTH_COMMON),
        "required": {},
        "optional": {},
    },
    "device.diagnose": {
        "description": ("Check this device and say what to fix: a checklist of the connection per account, "
                        "the proxy, the CA list, device token renewal, the state folder, disk, recent crashes "
                        "and stuck calls, each ok/warn/problem with a one-line fix. Read-only; "
                        "one run at a time."),
        "required": {},
        "optional": {},
    },
    "screen.capture": {
        "description": (
            "Screenshot of the desktop, a monitor, a window or an area. " + screen.SAVED_DOC +
            "Returns width/height, scale "
            "(image px per screen px), origin and source_width/source_height; pass "
            "scale+origin to input.mouse to click image coordinates."
        ),
        "required": {},
        "optional": {
            "monitor": {"type": "integer", "description": "0 = whole virtual desktop (default), 1..n = one monitor (needs mss)."},
            "window": {"type": "string", "description": "Only this window's area (title substring or hwnd); it should be in front unless background."},
            "x": {"type": "integer", "description": "Area: left edge, virtual-desktop pixels (with y, width, height)."},
            "y": {"type": "integer", "description": "Area: top edge."},
            "width": {"type": "integer", "description": "Area: width."},
            "height": {"type": "integer", "description": "Area: height."},
            "max_width": {"type": "integer", "description": "Max image width. Default 1280."},
            "quality": {"type": "integer", "description": "JPEG quality 10-95. Default 70."},
            "save_path": {"type": "string", "description": "Save the JPEG on the PC at this absolute path and return the path instead of the image."},
            "inline": screen.INLINE_SPEC,
            "image_id": screen.IMAGE_ID_SPEC,
            "keep": screen.KEEP_SPEC,
            "background": {"type": "boolean", "description": "Draw the window even if covered (needs window; x/y/width/height then cut it)."},
            **grid.SPECS,
            "marks": {"type": "boolean", "description": "Box and number the controls you can act on (foreground window, or window) by their ref; marks lists ref, name, control_type."},
        },
    },
    "input.mouse": {
        "description": (
            "Raw mouse via SendInput. x/y are virtual-desktop pixels, or "
            "screen.capture image pixels when scale (+origin_x/origin_y) "
            "from that capture is passed. Returns the cursor position."
        ),
        "required": {},
        "optional": {
            "action": {"type": "string", "description": "move/move_by (relative dx/dy)/click (default)/double/right/middle/down/up/drag/scroll."},
            "x": {"type": "number", "description": "X coordinate."},
            "y": {"type": "number", "description": "Y coordinate."},
            "ref": {"type": "integer", "description": "Act on this ref instead of x/y."},
            "end_x": {"type": "number", "description": "Drag end X."},
            "end_y": {"type": "number", "description": "Drag end Y."},
            "to_ref": {"type": "integer", "description": "Drag onto this ref instead of end_x/end_y."},
            "stale_ok": {"type": "boolean", "description": "ref/to_ref: act even if the element changed since it was found."},
            "dx": {"type": "integer", "description": "Scroll horizontal notches, or drag/move_by X offset."},
            "dy": {"type": "integer", "description": "Scroll vertical notches (positive = up), or drag/move_by Y offset."},
            "button": {"type": "string", "description": "left (default)/right/middle."},
            "clicks": {"type": "integer", "description": "Click count. Default 1."},
            "scale": {"type": "number", "description": "screen.capture scale, if x/y are image pixels."},
            "origin_x": {"type": "integer", "description": "screen.capture origin.x."},
            "origin_y": {"type": "integer", "description": "screen.capture origin.y."},
            "window": {"type": "string", "description": "Click only if this window (title, exe or hwnd) is at the point."},
            "check_foreground": {"type": "boolean", "description": (
                "Default true, like input.keyboard: refuse a click whose point is not on the window "
                "last focused or clicked into (or its own popups/dialogs), e.g. another window came "
                "to the front or a picture-in-picture sits there. window=... clicks another window "
                "on purpose; false clicks anyway.")},
        },
    },
    "input.keyboard": {
        "description": "Raw keyboard via SendInput to the focused window: type text (any language), or press a key combo such as ctrl+s, alt+f4, win+r, enter. Returns the foreground window it went to.",
        "required": {},
        "optional": {
            "text": {"type": "string", "description": "Text to type."},
            "keys": {"type": "string", "description": "Key combo, +-separated (ctrl+s, enter); several in order with commas (\"ctrl+a, delete\"). A list [\"ctrl+a\", \"delete\"] is taken too. Media keys (system-wide, no foreground check): volume_up, volume_down, mute, play_pause, next_track, prev_track, media_stop."},
            "window": {"type": "string", "description": "Type only if this window (title, exe or hwnd) is in front."},
            "check_foreground": {"type": "boolean", "description": (
                "Default true: refuse to type when the window in front is not the one last focused "
                "or clicked into (a popup took focus). false to type into whatever is focused. "
                "Note: a win+... or alt+tab combo makes whatever comes to front the new target, so "
                "after one check result.foreground, or pass window=, before typing.")},
        },
    },
}


_DESKTOP_MODULES = (uia, uia_actions, winmgr, screen, raw_input, sequence, routines, ocr,
                    imagefind, triggers, background, browser, apps, clipboard, indicator, waitauth)
_COMMON_MODULES = (updater, autoupdate, coderun, notices, download, media)
# Linux with an X desktop (a cloud host's xrdp/VNC session, a workstation).
from musegadget.platforms.linux import xapps, xatspi, xpost

# routines is platform-neutral: its steps run through input.sequence (xsteps here).
# The same modules serve a Wayland session (platforms/linux/wayland); what it
# cannot do is left out of link.register (Executor.current_builtins).
_X_MODULES = (xwindows, xscreen, xinput, xsteps, xatspi, clipboard, routines, xapps, browser, xpost,
              indicator, waitauth)

LINUX_SPECS = {
    "system.run": {
        "description": (
            "Run a bash command on this Linux device (bash -c) and return its stdout, "
            "stderr and exit code. Output over 96 KiB per stream is truncated."
        ),
        "required": {
            "command": {"type": "string", "description": "bash command line to run."},
        },
        "optional": WINDOWS_SPECS["system.run"]["optional"],
        "timeout_ms": MAX_TIMEOUT_S * 1000 + 5000,
    },
    "file.read": {**WINDOWS_SPECS["file.read"], "required": {
        "path": {"type": "string", "description": "Absolute path, e.g. /home/name/file.txt."}}},
    "file.write": {**WINDOWS_SPECS["file.write"], "required": {
        "path": {"type": "string", "description": "Absolute destination path."}}},
    "file.list": {**WINDOWS_SPECS["file.list"], "required": {
        "path": {"type": "string", "description": "Absolute directory path."}}},
    "device.health": {
        "description": "Device status: hostname, OS, uptime, memory, disk, software version, user, root, recent_messages (sends between accounts; no text), human_input (a person's input in the last 3 s). " + HEALTH_COMMON,
        "required": {},
        "optional": {},
    },
    "device.diagnose": {
        "description": ("Check this device and say what to fix: a checklist of the connection per account, "
                        "the proxy, the CA list, device token renewal, the state folder, disk, recent crashes "
                        "and stuck calls, each ok/warn/problem with a one-line fix. Read-only; "
                        "one run at a time."),
        "required": {},
        "optional": {},
    },
}
for _module in _DESKTOP_MODULES:
    WINDOWS_SPECS.update(getattr(_module, "SPECS", {}))
for _module in _COMMON_MODULES:
    WINDOWS_SPECS.update(_module.SPECS)
    LINUX_SPECS.update(_module.SPECS)
LINUX_SPECS.update(triggers.LINUX_SPECS)     # process/file need no desktop


LINUX_DESKTOP_SPECS = dict(LINUX_SPECS)
for _module in _X_MODULES:
    LINUX_DESKTOP_SPECS.update(_module.SPECS)
LINUX_DESKTOP_SPECS.update(ocr.LINUX_SPECS)
LINUX_DESKTOP_SPECS.update(imagefind.LINUX_SPECS)

# A Mac: system.run is bash as the signed-in user (not root); with its GUI session
# (and pyobjc) also screen.capture, input.mouse/keyboard, ui.windows/window,
# app.start and the clipboard. Process/file triggers need no desktop.
MACOS_SPECS = {
    **LINUX_SPECS,
    "system.run": {
        **LINUX_SPECS["system.run"],
        "description": (
            "Run a bash command on this Mac (bash -c, as the signed-in user; zsh and macOS tools "
            "such as open, osascript, defaults, pbcopy are there) and return its stdout, stderr and "
            "exit code. Output over 96 KiB per stream is truncated."
        ),
    },
    "file.read": {**WINDOWS_SPECS["file.read"], "required": {
        "path": {"type": "string", "description": "Absolute path, e.g. /Users/name/file.txt."}}},
}
_MAC_DESKTOP_MODULES = (mwindows, mscreen, minput, msteps, maccess, mpost, mapps, clipboard, routines, browser,
                        indicator, waitauth)
MACOS_DESKTOP_SPECS = dict(MACOS_SPECS)
for _module in _MAC_DESKTOP_MODULES:
    MACOS_DESKTOP_SPECS.update(_module.SPECS)
MACOS_DESKTOP_SPECS.update(ocr.LINUX_SPECS)
MACOS_DESKTOP_SPECS.update(imagefind.LINUX_SPECS)

# An Android phone (the app embeds this daemon): no program updates (the
# APK updates itself), no root shell.
ANDROID_SPECS = {
    "system.run": {
        **LINUX_SPECS["system.run"],
        "description": (
            "Run a shell command in the phone app's own sandbox (sh -c, no root) and "
            "return its stdout, stderr and exit code. Output over 96 KiB per stream is truncated."
        ),
        "required": {"command": {"type": "string", "description": "sh command line to run."}},
    },
    **{name: LINUX_SPECS[name] for name in ("file.read", "file.write", "file.list")},
    **download.SPECS,
    "device.health": {
        "description": "Phone status: version, Android, model, battery, screen, memory, storage, permissions, recent_messages (sends between accounts; no text), human_input (a person touching the phone, approximated), indicator (on/off/degraded), last_exits (how the app's last runs ended: crash, anr, low_memory, killed by the system...). " + HEALTH_COMMON,
        "required": {},
        "optional": {},
    },
    "device.diagnose": {
        "description": ("Check this device and say what to fix: a checklist of the connection per account, "
                        "the proxy, the CA list, device token renewal, the state folder, disk, recent crashes "
                        "and stuck calls, each ok/warn/problem with a one-line fix. Read-only; "
                        "one run at a time."),
        "required": {},
        "optional": {},
    },
    **coderun.SPECS,
    **droidcmds.SPECS,
    **droidextra.SPECS,
    **droidvision.SPECS,
    **droidsteps.SPECS,
    **droidtrig.SPECS,
    **indicator.SPECS,
    **waitauth.SPECS,
    **notices.SPECS,
    **media.SPECS,
}
_ANDROID_MODULES = (coderun, droidcmds, droidextra, droidvision, droidsteps, triggers, indicator,
                    waitauth, notices, download, media)

# Every action a person's input holds back takes force (outcome / humaninput).
FORCE_SPEC = {"type": "boolean", "description": (
    "Act even while a person is using the device (refused with human_interference otherwise); "
    "only when the user asked.")}


def _with_force(specs: dict) -> None:
    for name in outcome.ACTION_COMMANDS - outcome.NOT_HUMAN_CHECKED:
        spec = specs.get(name)
        if spec is None or "force" in spec.get("optional", {}):
            continue        # browser.input has its own force (also covers this)
        specs[name] = {**spec, "optional": {**spec.get("optional", {}), "force": FORCE_SPEC}}


for _specs in (WINDOWS_SPECS, LINUX_SPECS, LINUX_DESKTOP_SPECS, ANDROID_SPECS, MACOS_SPECS,
               MACOS_DESKTOP_SPECS):
    _with_force(_specs)


def command_specs(windows: bool, desktop: bool = False, android: bool = False,
                  macos: bool = False) -> dict:
    """The built-in commands this platform registers."""
    if windows:
        return WINDOWS_SPECS
    if android:
        return ANDROID_SPECS
    if macos:
        return MACOS_DESKTOP_SPECS if desktop else MACOS_SPECS
    return LINUX_DESKTOP_SPECS if desktop else LINUX_SPECS


def handlers(windows: bool, desktop: bool = False, android: bool = False,
             macos: bool = False) -> dict:
    if windows:
        modules = _DESKTOP_MODULES + _COMMON_MODULES
    elif android:
        modules = _ANDROID_MODULES
    elif macos:
        modules = _COMMON_MODULES + (triggers,) + (_MAC_DESKTOP_MODULES + (ocr,) if desktop else ())
    else:
        modules = _COMMON_MODULES + (triggers,) + (_X_MODULES + (ocr,) if desktop else ())
    found = {name: handler for module in modules
             for name, handler in getattr(module, "OPERATIONS", {}).items()}
    if not windows and not android and desktop:
        found.update(imagefind.LINUX_OPERATIONS)       # x_grab reads the Mac's screen there
    return found

# Errors a handler raises to tell Muse what went wrong (no traceback logged).
# Listed together because modules call each other (screen -> winmgr).
_USER_ERRORS = (uia.UiaError, winmgr.WindowError, screen.ScreenError, raw_input.InputError,
                ocr.OcrError, imagefind.ImageError, pixels.PixelError, triggers.TriggerError,
                background.BackgroundError, browser.BrowserError, updater.UpdateError, apps.AppError,
                coderun.CodeError, xsession.XError, droid.DroidError, inputlock.InputBusy,
                clipboard.ClipboardError, indicator.IndicatorError, waitauth.WaitAuthError,
                notices.FeedbackError, download.DownloadError,
                macsession.MacError, deadline.Stuck, media.MediaError)
_FILE_OPS = {f"file.{name}" for name in fileops.OPERATIONS}


def _release_keys() -> list[str]:
    """Modifier keys a failed code.run left down, released."""
    if host.MACOS:
        try:
            return minput.release_modifiers() if macsession.desktop() else []
        except Exception:
            return []
    if os.name != "nt":
        if not xsession.facts():
            return []
        try:
            return xsession.run_input(xinput.release_modifiers)
        except Exception:
            return []
    try:
        return uia.release_modifiers()
    except Exception:
        return []


# browser.input's own force (act on a covered element) also lets it past a person's input.
FORCE_IS_HANDLER_PARAM = frozenset({"browser.input"})


def _refused(result: dict, tracker, reason: str) -> dict:
    """A refusal before anything was sent: not_sent for an action command."""
    if tracker is None:
        return result
    return outcome.refused(result, reason)


def _payload_outcome(result: dict) -> tuple[str, str, str]:
    payload = result.get("payload") or {}
    return (payload.get("outcome", outcome.DONE), payload.get("outcome_reason", outcome.SENT),
            "the result was too large to send back")


def ok(payload: dict) -> dict:
    return {"ok": True, "payload": payload}


def error(message: str) -> dict:
    return {"ok": False, "error": message}


def bash_argv(command: str) -> list[str]:
    """The argv system.run executes on Linux: bash (sh when there is none)."""
    shell = shutil.which("bash") or shutil.which("sh") or "/bin/sh"
    return [shell, "-c", command]


# OEM code pages of double-byte locales: native programs (hostname, ipconfig, ping, net)
# write in them whatever the console says, and PowerShell decodes their output with
# [Console]::OutputEncoding, so a UTF-8 setting turns their Chinese into mojibake.
CJK_CODE_PAGES = {932, 936, 949, 950}
ENCODINGS = ("auto", "utf8", "oem")


def oem_code_page() -> int | None:
    """This PC's OEM code page (936 on Simplified Chinese Windows); None off Windows."""
    if os.name != "nt":
        return None
    try:
        import ctypes
        return int(ctypes.windll.kernel32.GetOEMCP())
    except Exception:
        return None


def output_code_page(encoding: str, oem: int | None) -> int | None:
    """The code page system.run asks PowerShell to write in; None for UTF-8."""
    if encoding == "utf8" or not oem:
        return None
    if encoding == "oem" or oem in CJK_CODE_PAGES:
        return oem
    return None


def powershell_argv(command: str, code_page: int | None = None) -> list[str]:
    """The argv system.run executes: PowerShell, no profile, UTF-8 output (or the
    given code page, which native programs' output is then decoded with too)."""
    enc = (f"[System.Text.Encoding]::GetEncoding({int(code_page)})" if code_page
           else "[System.Text.Encoding]::UTF8")
    script = (
        f"[Console]::OutputEncoding={enc};"
        f"$OutputEncoding={enc};"
        + command
    )
    return ["powershell", "-NoProfile", "-NonInteractive",
            "-ExecutionPolicy", "Bypass", "-Command", script]


# True inside a command this executor is already running (code.run's call()).
_NESTED: contextvars.ContextVar = contextvars.ContextVar("musegadget_nested_command", default=False)


class Executor:
    """Runs Muse's commands as the user running the daemon."""

    def __init__(self, home: str | None = None,
                 drop_ins: "list[DropInCommand] | tuple" = (),
                 guard: Guard | None = None, windows: bool | None = None,
                 desktop: bool | None = None, android: bool | None = None,
                 macos: bool | None = None) -> None:
        self.home = home or os.path.expanduser("~")
        self.guard = guard
        # A launch / act step of input.sequence (routines, triggers) is app.start / ui.act:
        # the owner's guard sees it as that command too.
        sequence.STEP_GUARD = self.check_guard
        self.windows = host.WINDOWS if windows is None else windows
        self.android = (host.ANDROID and not self.windows) if android is None else android
        self.macos = (host.MACOS and not self.windows and not self.android) if macos is None else macos
        if desktop is None:
            if self.macos:
                desktop = macsession.desktop()
            else:
                desktop = not self.windows and not self.android and xsession.desktop()
        self.desktop = desktop
        self.builtins = command_specs(self.windows, self.desktop, self.android, self.macos)
        self._handlers = handlers(self.windows, self.desktop, self.android, self.macos)
        # The session answers device.guide itself, so a drop-in by that name would never run.
        self._drop_ins = {c.name: c for c in drop_ins
                          if c.name not in self.builtins and c.name != device_guide.COMMAND}
        self.drop_ins = dict(self._drop_ins)
        self.code = coderun.Runtime(self.run, _release_keys)
        # A timed-out code.run still inside a call keeps the device busy (auto-update).
        activity.set_probe("code.run", self.code.stuck)

    def current_builtins(self) -> dict:
        """The built-ins this session can run now: a Linux Wayland session drops the
        desktop commands its desktop cannot serve (decided again at each register)."""
        if self.desktop and not self.windows and not self.android and not self.macos:
            try:
                from musegadget.platforms.linux import wayland
                return wayland.advertised(self.builtins)
            except Exception as exc:        # never fails registration
                log.warning("desktop features unknown: %s", exc)
        return self.builtins

    def specs(self, *, node_id: str = "", display_name: str = "",
              version: str = __version__, model_id: str = DEFAULT_MODEL_ID,
              model_name: str = DEFAULT_MODEL_NAME,
              guide: str | None = None) -> dict:
        """Built-ins, then whole drop-ins in name order while link.register still fits."""
        specs = dict(self.current_builtins())
        device = DeviceDescription(node_id, display_name, version, specs,
                                   model_id, model_name, guide)

        def fits() -> bool:
            encoded = encode_message(device.register_message("0" * REGISTER_ID_BYTES))
            return len(encoded) <= MAX_CONTROL_MESSAGE_BYTES

        if not fits():
            raise ValueError("device metadata and built-in commands exceed the registration budget")
        admitted = {}
        for name, command in sorted(self._drop_ins.items()):
            specs[name] = command.spec
            if fits():
                admitted[name] = command
            else:
                del specs[name]
                log.warning("skipping command %s: link.register would exceed %d bytes",
                            name, MAX_CONTROL_MESSAGE_BYTES)
        self.drop_ins = admitted
        return specs

    def run(self, command: str, params: dict, timeout_ms: int | None = None) -> dict:
        started = time.monotonic()
        # code.run's call() runs here too (its worker thread copies this context):
        # only the outermost command's reply goes to Muse, so only it carries notices.
        outer = not _NESTED.get()
        token = _NESTED.set(True)
        try:
            with activity.command(command):     # in flight / last activity (auto-update waits)
                result = self._run_command(command, params, timeout_ms)
        finally:
            _NESTED.reset(token)
        # Operation feedback waiting for this account (human_input_started) rides on the reply.
        if outer:
            result = notices.attach(result, control.current(), control.chat_session())
        elapsed = int((time.monotonic() - started) * 1000)
        succeeded = bool(result.get("ok"))
        payload = result.get("payload")
        why = result.get("error") or ""
        if command == "system.run" and isinstance(payload, dict):
            succeeded = succeeded and payload.get("exit_code") == 0 and not payload.get("timed_out")
            if not succeeded and not why:
                why = ("timed out" if payload.get("timed_out")
                       else f"exit code {payload.get('exit_code')}")
        control.record_command(control.current(), command, succeeded, elapsed, why)
        return result

    def _run_command(self, command: str, params: dict,
                     timeout_ms: int | None = None) -> dict:
        """Run one command; an action's result always carries its outcome."""
        if not outcome.is_action(command, params):
            indicator.touch(command)    # the AI looking at the screen keeps a lingering overlay up
            return self._run_one(command, params, timeout_ms, None)
        force = params.get("force") is True
        if command not in FORCE_IS_HANDLER_PARAM:
            params = {k: v for k, v in params.items() if k != "force"}
        humaninput.engaged(control.current(), session=control.chat_session())
        # The on-screen indicator: shown at this action's first send, hidden 15 s after the last
        # (other commands in between, such as screenshots, restart that wait).
        shown = indicator.begin(command, params)
        try:
            with outcome.tracking() as tracker, humaninput.bypass(force), \
                    humaninput.watching(outcome.human_checked(command)):
                result = self._run_one(command, params, timeout_ms, tracker)
        finally:
            indicator.end(shown)
        return outcome.apply(result, tracker.sent)

    def _run_one(self, command: str, params: dict, timeout_ms: int | None,
                 tracker: "outcome.Tracker | None") -> dict:
        """``tracker`` is set for an action command: refusals before it is sent say not_sent."""
        started = time.monotonic()
        try:
            refused = control.check(command, params)
            if refused:
                log.info("%s %s", command, refused)
                return _refused(error(refused), tracker, outcome.REFUSED)
            refused = self.check_guard(command, params)
            if refused:
                log.info("%s refused by the guard: %s", command, refused)
                return _refused(error(refused), tracker,
                                getattr(refused, "outcome_reason", None) or outcome.GUARD_REFUSED)
            if tracker is not None and outcome.human_checked(command):
                found = humaninput.interference()
                if found is not None:
                    log.info("%s refused: a person is using the device", command)
                    result = _refused(error(humaninput.refusal_text(found)), tracker,
                                      outcome.HUMAN_INTERFERENCE)
                    result["last_input_age_ms"] = found["last_input_age_ms"]
                    return result
            if command == "system.run":
                result = self.system_run(params, timeout_ms)
            elif command in _FILE_OPS:
                result = self.file_op(command.split(".")[1], params)
            elif command == "device.health":
                result = ok(device_health(self.windows, self.android))
            elif command == "device.diagnose":
                from musegadget import diagnose
                result = ok(diagnose.run())
            elif command == device_guide.COMMAND:
                # The link answers it before it reaches here; code.run's call() does not
                # go through the link, so the executor answers it too.
                result = ok(guide_payload(self.windows, self.android))
            elif command == "code.run":
                try:
                    result = ok(self.code.run(dict(params)))
                except coderun.CodeError as exc:
                    result = error(str(exc))
            elif command in self.drop_ins:
                result = self.run_drop_in(self.drop_ins[command], params)
            elif command in self._handlers:
                try:
                    # One input at a time: keys and clicks of two commands never interleave.
                    with (inputlock.held(command) if inputlock.needs_lock(command, params)
                          else contextlib.nullcontext()):
                        result = ok(self._handlers[command](dict(params)))
                except _USER_ERRORS as exc:
                    result = error(str(exc))
                    # A failure that read something says it too (ui.app_switcher: reason, front_state).
                    fields = getattr(exc, "fields", None)
                    if isinstance(fields, dict):
                        result.update({k: v for k, v in fields.items() if k not in ("ok", "error")})
                    if tracker is not None:
                        result = outcome.apply(result, tracker.sent, exc)
            else:
                return error(f"unsupported command: {command}")
            if result.get("ok") and isinstance(result.get("payload"), dict):
                # format=lines / interactive / the diff baseline; ui.act diff / settle.
                try:
                    if command == "ui.tree":
                        actsettle.after_tree(self, params, result)
                    elif command == "ui.act":
                        actsettle.after_act(self, params, result)
                except Exception as exc:        # the command's own answer still goes back
                    log.warning("%s lines/settle: %s", command, exc)
            elapsed = int((time.monotonic() - started) * 1000)
            if result.get("ok") and isinstance(result.get("payload"), dict):
                result["payload"]["duration_ms"] = elapsed
                treemeasure.attach(command, result, elapsed)
            if tracker is not None:
                result = outcome.apply(result, tracker.sent)
            fitted = fit_result(result)
            if fitted is not result and tracker is not None and result.get("ok"):
                # Too large to send back, but it was done: keep its outcome.
                fitted.update(outcome.make(*_payload_outcome(result)))
            result = fitted
        except Exception as exc:
            log.exception("%s failed", command)
            result = error(f"{type(exc).__name__}: {exc}")
            if tracker is not None:
                if tracker.sent:
                    result = outcome.apply(result, True)
                else:
                    result = _refused(result, tracker, "internal_error")
            return result
        if result.get("ok"):
            log.info("%s ok in %d ms", command, elapsed)
        else:
            log.info("%s failed in %d ms: %s", command, elapsed, str(result.get("error", ""))[:300])
        return result

    def check_guard(self, command: str, params: dict) -> str:
        """Why the owner's guard refuses this command; empty when it may run."""
        guard = self.guard
        rules = getattr(guard, "check", None)
        if rules is not None:       # the phone's own rules (droidguard), then guard.json if any
            refused = rules(command, params)
            if refused:
                return refused
            guard = getattr(guard, "exec_guard", None)
        if guard is None or not guard.covers(command):
            return ""
        if guard.problem:
            return f"refused: {guard.problem}"
        try:
            stdout, stderr, exit_code, timed_out = run_child(
                launch_argv(guard.argv), self.home, guard.timeout_ms / 1000,
                stdin=guard.request(command, params))
        except OSError as exc:
            return f"refused: the guard could not start ({exc})"
        if timed_out:
            return f"refused: the guard did not answer within {guard.timeout_ms} ms"
        if exit_code == 0:
            return ""
        text = (stdout or b"").decode("utf-8", "replace").strip() or \
            (stderr or b"")[-8192:].decode("utf-8", "replace").strip()
        lines = text.splitlines()
        return "refused by the owner's guard" + (f": {lines[-1][:500]}" if lines else "")

    def system_run(self, params: dict, timeout_ms: int | None = None) -> dict:
        command = params.get("command")
        if not isinstance(command, str) or not command.strip():
            return error("command is required")
        try:
            timeout_s = run_timeout_s(params.get("timeout_ms") or timeout_ms)
        except (TypeError, ValueError):
            return error("timeout_ms must be a number of milliseconds")
        cwd = params.get("cwd") or self.home
        if not os.path.isdir(cwd):
            return error(f"cwd is not a directory: {cwd}")
        encoding = str(params.get("encoding") or "auto").lower().replace("-", "")
        if encoding not in ENCODINGS:
            return error(f"encoding must be one of {', '.join(ENCODINGS)}")
        shell = "PowerShell" if self.windows else "bash"
        log.info("system.run via %s (timeout %ss)", shell, timeout_s)
        oem = oem_code_page() if self.windows else None
        code_page = output_code_page(encoding, oem) if self.windows else None
        argv = powershell_argv(command, code_page) if self.windows else bash_argv(command)
        try:
            stdout, stderr, exit_code, timed_out = run_child(argv, cwd, timeout_s)
        except OSError as exc:
            return error(f"could not start {shell}: {exc}")
        out, out_cut = clip_output(stdout or b"", code_page=code_page or oem)
        err, err_cut = clip_output(stderr or b"", code_page=code_page or oem)
        result = {
            "stdout": out,
            "stderr": err,
            "exit_code": exit_code,
            "timed_out": timed_out,
            "truncated": out_cut or err_cut,
        }
        if self.windows:
            result["encoding"] = f"cp{code_page}" if code_page else "utf-8"
            if "\ufffd" in out + err:
                result["note"] = ("some output could not be decoded (a program wrote in another "
                                  "code page); try encoding=" + ("utf8" if code_page else "oem"))
        return ok(result)

    def run_drop_in(self, command: DropInCommand, params: dict) -> dict:
        run_steps = getattr(command, "run_steps", None)
        if run_steps is not None:       # a phone command made of steps (droidcustom)
            try:
                return ok(run_steps(command.check_params(params)))
            except InvalidCommand as exc:
                return error(str(exc))
            except _USER_ERRORS as exc:
                return error(str(exc))
        try:
            request = json.dumps(command.check_params(params)).encode()
        except InvalidCommand as exc:
            return error(str(exc))
        timeout_s = command.timeout_ms / 1000
        log.info("%s (timeout %ss)", command.name, timeout_s)
        try:
            stdout, stderr, exit_code, timed_out = run_child(
                command.command_line(), self.home, timeout_s, stdin=request)
        except OSError as exc:
            return error(f"could not start {command.argv[0]}: {exc}")
        if timed_out:
            return error(f"{command.name} timed out after {timeout_s:g}s")
        if exit_code != 0:
            lines = stderr[-8192:].decode("utf-8", errors="replace").strip().splitlines()
            reason = f": {lines[-1][:500]}" if lines else ""
            return error(f"{command.name} exited with {exit_code}{reason}")
        out, cut = clip_output(stdout or b"")
        if not cut:
            try:
                payload = json.loads(out)
            except ValueError:
                payload = None
            if isinstance(payload, dict):
                return ok(payload)
        return ok({"output": out, "truncated": True} if cut else {"output": out})

    def file_op(self, op: str, params: dict) -> dict:
        try:
            return ok(fileops.OPERATIONS[op](dict(params)))
        except (fileops.FileOpError, OSError, ValueError, KeyError) as exc:
            return error(str(exc) or type(exc).__name__)


_children: set = set()             # system.run / guard children still running
_children_lock = threading.Lock()


def kill_children() -> None:
    """At shutdown: end every system.run still running (its tree), so the pool
    thread waiting on it returns now instead of at its timeout (up to 600 s), and
    stop file.download jobs (their partial files stay for a resume)."""
    with contextlib.suppress(Exception):
        download.stop_all()
    with _children_lock:
        running = list(_children)
    for proc in running:
        with contextlib.suppress(Exception):
            _kill_tree(proc)


def run_child(argv: list, cwd: str, timeout_s: float,
              stdin: bytes | None = None) -> tuple[bytes, bytes, int | None, bool]:
    """Run ``argv`` without a window. Returns stdout, stderr, exit code, timed out.

    On timeout the whole process tree is killed. Raises OSError if it can't start.
    """
    creationflags = 0
    if os.name == "nt":
        creationflags = subprocess.CREATE_NEW_PROCESS_GROUP | _CREATE_NO_WINDOW
    proc = subprocess.Popen(
        argv, cwd=cwd,
        stdin=subprocess.DEVNULL if stdin is None else subprocess.PIPE,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        creationflags=creationflags,
        # Linux: its own process group, so a timeout kills what it started too
        # (bash -c "a & b" would otherwise leave a and b running, holding the pipes).
        start_new_session=os.name != "nt",
    )
    timed_out = False
    with _children_lock:
        _children.add(proc)
    try:
        stdout, stderr = proc.communicate(input=stdin, timeout=timeout_s)
    except subprocess.TimeoutExpired:
        timed_out = True
        _kill_tree(proc)
        try:
            stdout, stderr = proc.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            # A grandchild still holds the pipes open, so reading them
            # again would block forever: report without the output.
            stdout, stderr = b"", "output lost: a child process kept the pipes open".encode()
    finally:
        with _children_lock:
            _children.discard(proc)
    return stdout or b"", stderr or b"", proc.returncode, timed_out


def run_timeout_s(requested) -> float:
    """system.run timeout in seconds from a timeout_ms value, clamped to 1..600."""
    if requested in (None, ""):
        return DEFAULT_TIMEOUT_S
    return max(1.0, min(float(requested) / 1000, MAX_TIMEOUT_S))


def _kill_tree(proc: subprocess.Popen) -> None:
    """Kill the command and its children (taskkill /T on Windows, its
    process group elsewhere)."""
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       creationflags=_CREATE_NO_WINDOW, check=False)
    else:
        import signal
        try:
            os.killpg(proc.pid, signal.SIGKILL)     # the group run_child started it in
        except (ProcessLookupError, PermissionError, OSError):
            pass
    if proc.poll() is None:
        proc.kill()


def decode_output(data: bytes, code_page: int | None = None) -> str:
    """Command output as text: UTF-8 line by line, and a line that is not valid UTF-8
    in ``code_page`` (a native program that ignored the console's encoding)."""
    if code_page is None:
        return data.decode("utf-8", errors="replace")
    codec = f"cp{int(code_page)}"
    out = []
    for line in data.split(b"\n"):
        try:
            out.append(line.decode("utf-8"))
        except UnicodeDecodeError:
            try:
                out.append(line.decode(codec, errors="replace"))
            except LookupError:
                out.append(line.decode("utf-8", errors="replace"))
    return "\n".join(out)


def clip_output(data: bytes, budget: int = MAX_OUTPUT_BYTES,
                code_page: int | None = None) -> tuple[str, bool]:
    """Decode command output, cut so its JSON-escaped form fits ``budget``."""
    text = decode_output(data.replace(b"\r\n", b"\n"), code_page)
    if len(json.dumps(text)) <= budget:
        return text, False
    low, high = 0, min(len(text), budget)
    while low < high:       # longest prefix whose JSON form fits
        mid = (low + high + 1) // 2
        if len(json.dumps(text[:mid])) <= budget:
            low = mid
        else:
            high = mid - 1
    return text[:low], True


def fit_result(result: dict) -> dict:
    """The result, or an error naming its size when it cannot fit one control message."""
    size = len(encode_message({"method": "link.result", "id": "0" * 36, **result}))
    if size <= MAX_CONTROL_MESSAGE_BYTES - _RESULT_ENVELOPE_BYTES:
        return result
    return error(f"result too large ({size} bytes, limit "
                 f"{MAX_CONTROL_MESSAGE_BYTES - _RESULT_ENVELOPE_BYTES}); "
                 "ask for less, e.g. a lower limit/depth or a narrower path")


def is_elevated() -> bool | None:
    """True when the daemon runs as administrator (None off Windows)."""
    if os.name != "nt":
        return None
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return None


def guide_payload(windows: bool, android: bool) -> dict:
    """device.guide as the link returns it: the guide plus this device's live state."""
    payload = device_guide.payload(device_guide.default_guide())
    if windows or android:
        try:
            from musegadget import capabilities
            payload["capabilities"] = capabilities.read()
        except Exception as exc:        # never fails the guide
            log.warning("device.guide capabilities unavailable: %s", type(exc).__name__)
    return payload


def device_health(windows: bool | None = None, android: bool = False) -> dict:
    windows = host.WINDOWS if windows is None else windows
    from musegadget import build_info
    health: dict = {
        "version": __version__,
        "build": build_info(),
        "hostname": socket.gethostname(),
        "platform": platform.platform(),
        "user": (os.environ.get("USERNAME") or os.environ.get("USER")
                 or os.path.basename(os.path.expanduser("~"))),
    }
    if windows:
        health.update(_windows_facts())
    elif host.MACOS and not android:
        health.update(_mac_facts())
    else:
        health.update(_linux_facts())
    if android:
        health.pop("root", None)
    try:
        disk = shutil.disk_usage(os.path.expanduser("~"))
        health["disk_gb"] = {"total": round(disk.total / 1e9, 1),
                             "free": round(disk.free / 1e9, 1)}
    except OSError:
        pass
    if windows:
        health.update(session.facts(uia.top_level_count))
        health["keep_awake"] = session.awake()
    elif android:
        try:
            health["phone"] = droid.call("info")
        except droid.DroidError as exc:
            health["phone_error"] = str(exc)
        try:        # how the app's last runs ended (Android 11+): crash, ANR, low memory, killed...
            exits = droid.call("exit_info").get("exits")
            if exits:
                health["last_exits"] = exits
        except droid.DroidError:
            pass
    elif host.MACOS:
        health["mac_desktop"] = macsession.facts()
    else:
        health.update(xsession.facts())
    from musegadget import powerstate
    # low_power_mode: same key on iOS / Android / Windows; None + note on a Linux / macOS desktop
    health.update(powerstate.facts(windows, android, health.get("phone")))
    daemon = daemon_process()
    if daemon:
        health["daemon"] = daemon
    from musegadget import deadline
    health["stuck_calls"] = deadline.stuck()    # calls past their deadline, still blocked
    from musegadget import linkstatus
    health["link"] = linkstatus.snapshot()       # each account's connection step and last failure
    if not android:
        health["ocr"] = ocr.status()
        health["find_image"] = {"engine": imagefind.backend()}
        health.update(updater.health())
        health["auto_update"] = autoupdate.status()
    if len(network.pool()) > 1:
        health["proxies"] = network.pool()
    from musegadget import server_hosts
    if server_hosts.relay():
        health["relay"] = server_hosts.relay()      # the owner's relay domain in use
    try:
        from musegadget import crashreport
        crash = crashreport.last_crash()
        if crash:
            health["last_crash"] = crash     # redacted: type and file:line only
    except Exception:
        pass
    health["human_input"] = humaninput.status()     # a person using the mouse/keyboard/touch now
    health["feedback"] = notices.status()           # operation feedback: chat or replies only
    if windows or android or ("device.indicator" in LINUX_DESKTOP_SPECS and
                              (macsession.desktop() if host.MACOS else xsession.desktop())):
        health["indicator"] = indicator.status()    # the on-screen overlay: on/off/degraded
    from musegadget import controlready
    health.update(controlready.judge(
        health, windows, android, bool(host.MACOS and not windows and not android),
        None if windows or android or host.MACOS else xsession.desktop()))
    health["version_info"] = autoupdate.version_info(android=android)
    health.update(control.health())
    for account in health.get("accounts") or ():
        account["inbox"] = triggers.notify.inbox(account.get("name")) or "main"   # message.inbox
    from musegadget import msglog
    # message.send / notify_account between accounts here: who, whom, when, ok (never the text)
    health["recent_messages"] = msglog.recent(msglog.HEALTH_COUNT, text=False)
    return health


def daemon_process() -> dict:
    """This daemon's own pid, memory and threads (psutil; {} without it)."""
    try:
        import psutil
        me = psutil.Process()
        with me.oneshot():
            mem = me.memory_info()
            return {"pid": me.pid, "rss_mb": round(mem.rss / 1048576, 1),
                    "threads": me.num_threads(),
                    "started": int(me.create_time())}
    except Exception:
        return {}


def _linux_facts(proc: str = "/proc") -> dict:
    out: dict = {}
    if hasattr(os, "geteuid"):
        out["root"] = os.geteuid() == 0
    try:
        with open(os.path.join(proc, "uptime"), encoding="ascii") as f:
            out["uptime_s"] = int(float(f.read().split()[0]))
    except (OSError, ValueError, IndexError):
        pass
    try:
        info = {}
        with open(os.path.join(proc, "meminfo"), encoding="ascii") as f:
            for line in f:
                key, _, value = line.partition(":")
                info[key] = int(value.split()[0])        # kB
        out["memory_mb"] = {"total": info["MemTotal"] // 1024,
                            "available": info["MemAvailable"] // 1024}
    except (OSError, ValueError, KeyError, IndexError):
        pass
    return out


def _sysctl(name: str, run=subprocess.run) -> str:
    try:
        done = run(["sysctl", "-n", name], capture_output=True, timeout=3)
        return done.stdout.decode("ascii", "replace").strip() if done.returncode == 0 else ""
    except (OSError, subprocess.TimeoutExpired):
        return ""


def _mac_facts(run=subprocess.run, now=time.time) -> dict:
    """root, uptime, memory and the macOS version on a Mac (no /proc there)."""
    out: dict = {}
    if hasattr(os, "geteuid"):
        out["root"] = os.geteuid() == 0
    boot = _sysctl("kern.boottime", run)          # { sec = 1700000000, usec = 0 } ...
    try:
        sec = int(boot.split("sec =", 1)[1].split(",", 1)[0])
        out["uptime_s"] = max(0, int(now() - sec))
    except (IndexError, ValueError):
        pass
    try:
        total = int(_sysctl("hw.memsize", run))
        memory = {"total": total // 1048576}
        try:
            import psutil
            memory["available"] = int(psutil.virtual_memory().available // 1048576)
        except Exception:
            pass
        out["memory_mb"] = memory
    except ValueError:
        pass
    version = platform.mac_ver()[0]
    if version:
        out["macos"] = version
    return out


def _windows_facts() -> dict:
    out: dict = {}
    elevated = is_elevated()
    if elevated is not None:
        out["elevated"] = elevated
    try:
        import ctypes
        tick = ctypes.windll.kernel32.GetTickCount64
        tick.restype = ctypes.c_ulonglong  # default c_int wraps after 24.8 days
        out["uptime_s"] = int(tick() // 1000)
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
            out["memory_mb"] = {
                "total": status.ullTotalPhys // (1024 * 1024),
                "available": status.ullAvailPhys // (1024 * 1024),
            }
    except Exception:
        pass
    return out
