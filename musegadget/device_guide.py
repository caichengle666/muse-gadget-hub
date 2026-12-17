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

"""``device.guide``: the device's usage guide, in Markdown."""

from __future__ import annotations

import re

from musegadget import host

COMMAND = "device.guide"
MAX_BYTES = 4096
SPEC = {
    "description": "This device's usage guide (Markdown): what it is, its controls and limits.",
    "required": {},
    "optional": {},
}
_LEADING_COMMENT = re.compile(r"\A<!--.*?-->\n*", re.S)


WINDOWS_GUIDE = """# Windows PC gadget

A Windows computer, driven as the signed-in user in that user's
session. How to get a task done is up to you.

Route priority: commands (`system.run`, `file.*`) > accessibility
(`ui.*`; web pages: `browser.*`) > screen (`screen.*`, `input.*`,
pixels, coordinates).

- `system.run` is PowerShell: anything without its own command.
- Elements from `ui.*`, lines from `screen.ocr` and matches from
  `screen.find_image` carry a `ref`; any command that takes a target
  takes a ref.
- `input.sequence` and `trigger.*` run steps on the PC itself, with
  millisecond timing and no round trip to you; triggers also wait for
  process, file, clipboard and window events. A step's `expect`
  checks the screen first; `observe` returns only what changed once
  the screen settles.
- `routine.*` saves steps on the PC and replays them without you;
  `code.run` runs Python in the daemon that can `call` any command.
- `input.post` and `background=true` work on a window that is not in
  front, without moving the real mouse.
- `browser.*` needs `browser.start` first. `attach=true` takes over
  the user's own Chrome/Edge (remote debugging on at
  chrome://inspect/#remote-debugging, Chrome 144+); the owner must
  click Allow in the browser each time it reconnects.
- `device.health`: what may stop GUI work; this guide's
  `capabilities` is the PC's state now.
- `device.update` installs the newest GitHub release and restarts
  (offline ~30 s; rolls back if the new one fails).
- Commands outside these families are the owner's own.
- Results carry `duration_ms` (OCR/image find also `capture_ms`).

Limits: the owner's guard may refuse a command, with its reason;
nothing can answer an interactive prompt; work longer than a
call runs only if started in the background with its output in a
file. GUI commands need an unlocked screen. Admin windows need the
daemon elevated. Hidden UI Automation trees: Chrome/Edge/Electron
need --force-renderer-accessibility at launch, Java apps
`jabswitch -enable`. Games and canvases have none.
"""


LINUX_GUIDE = """# Linux computer gadget

A Linux computer without a desktop session, driven as root. How to get
a task done is up to you.

- `system.run` is bash: anything without its own command (packages,
  services, network, scripts).
- `file.*` reads, writes and lists files in place.
- `trigger.*` watches the computer (a process starting or ending, a
  folder changing) and tells you when it happens, with no round trip.
- `code.run` runs Python in the daemon that can `call` any command,
  with loops and waits on the computer itself.
- `device.health`: version, uptime, memory, disk, whether it runs as
  root (it should); this guide's `capabilities` is the computer's state now.
- `device.update` installs the newest GitHub release and restarts
  (offline ~30 s; rolls back if the new one fails).
- Commands outside these families are the owner's own.
- Results carry `duration_ms`.

Limits: the owner's guard may refuse a command, with its reason;
nothing can answer an interactive prompt; work longer than a call runs
only if started in the background with its output in a file.
"""


LINUX_DESKTOP_GUIDE = """# Linux computer gadget

A Linux computer with an X11 desktop, driven as root. How to get a task
done is up to you.

- `system.run` is bash: anything without its own command (packages,
  services, network, scripts). Programs it starts open on the desktop.
- `file.*` reads, writes and lists files in place.
- Desktop: `ui.windows` / `ui.window` list and arrange windows;
  `screen.capture` sees the screen; `input.mouse` / `input.keyboard`
  act on it like a person (text in any language).
- `input.sequence` and `trigger.*` run steps on the computer itself,
  with millisecond timing and no round trip to you; triggers also wait
  for screen, window, clipboard, process and file changes.
- `code.run` runs Python in the daemon that can `call` any command,
  with loops and waits on the computer itself.
- `device.health`: version, uptime, memory, disk, root, and the X
  display in use; this guide's `capabilities` is the computer's state now.
- `device.update` installs the newest GitHub release and restarts
  (offline ~30 s; rolls back if the new one fails).
- Commands outside these families are the owner's own.
- Results carry `duration_ms`.

Limits: desktop commands need someone's X session (a local login, xrdp
or VNC) to be running, and do not work on Wayland; the owner's guard may
refuse a command, with its reason; work longer than a call runs only if
started in the background with its output in a file.
"""


ANDROID_GUIDE = """# Android phone gadget

An Android phone, driven through its accessibility service. How to get
a task done is up to you; prefer commands, then accessibility nodes,
then the screen.

- `app.list` / `app.start` find and open apps, links and intents.
- `ui.windows`, `ui.tree`, `ui.find`, `ui.wait` read what is on screen
  as nodes with refs; `ui.act` clicks, edits, scrolls them.
- `screen.capture` sees the screen; `input.touch` taps, long-presses,
  swipes and drags; `input.keyboard` types text (any language) or
  presses back, home, recents, enter and other system keys.
- `clipboard.get` / `clipboard.set`.
- `trigger.*` watches the phone (a node or window appearing, a pixel
  or area changing, an app coming to front, a notification, a file)
  and runs taps and keys at once, with no round trip to you.
- `system.run` is the app's own shell (no root); `file.*` reads,
  writes and lists files the app can reach; `code.run` runs Python in
  the app that can `call` any command, with loops and waits.
- `device.health`: version, Android, battery, screen, permissions.
- Commands outside these families are the owner's own.
- Results carry `duration_ms`.

Limits: screen commands need the screen on and unlocked and the
accessibility service on; `screen.capture` needs Android 11+; secure
screens (payments, passwords) capture black and may refuse input; the
owner's guard may refuse a command, with its reason.
"""


def default_guide() -> str:
    """This platform's own guide (upstream reads data/guide.md)."""
    if host.WINDOWS:
        return check(WINDOWS_GUIDE)
    if host.ANDROID:
        return check(ANDROID_GUIDE)
    from musegadget import xsession
    return check(LINUX_DESKTOP_GUIDE if xsession.desktop() else LINUX_GUIDE)


def check(guide: str) -> str:
    """``guide``, or ``ValueError`` if it is empty or over ``MAX_BYTES`` of UTF-8."""
    size = len(guide.encode("utf-8")) if isinstance(guide, str) else 0
    if not 0 < size <= MAX_BYTES:
        raise ValueError(f"device guide is {size} bytes; it must be 1 to {MAX_BYTES}")
    return guide


def payload(guide: str) -> dict:
    return {"format": "markdown", "guide": guide}
