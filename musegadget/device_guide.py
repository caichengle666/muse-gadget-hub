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
MAX_BYTES = 2048
SPEC = {
    "description": "This device's usage guide (Markdown): what it is, its controls and limits.",
    "required": {},
    "optional": {},
}
_LEADING_COMMENT = re.compile(r"\A<!--.*?-->\n*", re.S)


WINDOWS_GUIDE = """# Windows PC gadget

Runs as the signed-in user. Route priority: commands (`system.run`, `file.*`) >
accessibility (`ui.*`, web: `browser.*`) > screen, OCR and coordinates.

- `system.run` is PowerShell. `ui.*`, OCR and image matches return `ref`s.
- Fewer tokens: `ui.tree format=lines interactive=true`; `ui.act diff=true` (only changes).
- `input.sequence`, `trigger.*` run locally (process/file/clipboard/window triggers); `expect` checks the screen, `observe` reports settled changes.
- `routine.*` replays steps; `code.run` runs Python calling commands; `input.post`/`background=true` act on a back window.
- `app.start` opens a program/file, returns the front window: check its title.
- `screen.capture` dots are labelled with screen x,y: click as is (grid_step=100, grid="off").
- Start `browser.*` with `browser.start`; `attach=true` takes over your Chrome/Edge (click Allow).
- Actions return `outcome`: done (`sent` = unconfirmed), not_sent (fix, retry), unknown (check screen, don't repeat). Person using the PC (`device.health` human_input): not_sent `human_interference`; wait 3 s; `force=true` only if asked.
- `device.health`: capabilities; `device.diagnose`: what to fix; `device.update`: latest release; `device.indicator`: your on-screen overlay.
- Owner commands exist; results have `duration_ms`.

Limits: the owner's guard may refuse commands; prompts need a person. Long work: run in background, output to file. GUI needs an unlocked screen; admin windows need an elevated daemon. Empty UI trees: see `ui.tree`.
"""


LINUX_GUIDE = """# Linux computer gadget

A Linux computer without a desktop session, driven as root. How to get
a task done is up to you.

- `system.run` is bash: anything without its own command (packages,
  services, network, scripts).
- `file.*` reads, writes and lists files in place;
  `file.download` fetches a big https file in the background.
- `trigger.*` watches the computer (a process starting or ending, a
  folder changing) and tells you when it happens, with no round trip.
- `code.run` runs Python in the daemon that can `call` any command,
  with loops and waits on the computer itself.
- `device.health`: version, uptime, memory, disk, whether it runs as
  root (it should), `recent_messages` between accounts (no text);
  this guide's `capabilities` is the computer's state now.
- `device.update` installs the newest GitHub release and restarts
  (offline ~30 s; rolls back if the new one fails).
- Commands outside these families are the owner's own.
- Results carry `duration_ms`.

Limits: the owner's guard may refuse a command, with its reason;
nothing can answer an interactive prompt; work longer than a call runs
only if started in the background with its output in a file.
"""


LINUX_DESKTOP_GUIDE = """# Linux computer gadget

A Linux computer with an X11 or Wayland desktop (GNOME, KDE, sway,
Hyprland...), driven as root. How to do a task is up to you.

- `system.run` is bash (programs it starts open on the desktop);
  `file.*` reads, writes and lists files (`file.download`: big https
  files, in the background).
- Desktop: `ui.windows` / `ui.window` list and arrange windows;
  `screen.capture` sees the screen, `screen.ocr` reads its text,
  `screen.find_image` finds a picture on it; `input.mouse` /
  `input.keyboard` act on it like a person (text in any language).
- Web pages: `browser.*` over DevTools (`browser.start` first).
- `screen.capture` labels its dots with screen x,y: click those
  numbers as is (ticks are 1/4 step). E.g. grid_step=100, grid="off".
- With AT-SPI, `ui.tree` / `ui.find` / `ui.wait` / `ui.element_at`
  read controls and text, `ui.act` acts on them (refs work in steps).
  Fewer tokens: `ui.tree format=lines`, `interactive=true`; `ui.act
  diff=true` answers only what changed.
- `input.sequence` and `trigger.*` run steps locally; triggers wait for
  screen, window, element, text (OCR), clipboard, process, file changes.
- `routine.*` replays saved steps; `app.start` opens a program or
  file and returns the window in front: check its title first.
- `code.run` runs Python that can `call` any command.
- Actions return `outcome`: done (`sent` = unconfirmed), not_sent
  (fix, retry), unknown (check screen, don't repeat). Person at the
  desktop (`device.health` human_input): not_sent `human_interference`;
  wait 3 s; `force=true` only if asked.
- `device.health`: the desktop, root, `recent_messages`; `capabilities`
  here is the state now. `device.update` installs the newest release.
- Other commands are the owner's own. Results carry `duration_ms`.

Limits: desktop commands need a running desktop session (local, xrdp,
VNC); `input.post` is X11 only; Wayland offers what its desktop allows;
the guard may refuse a command; long work runs only in the background
with its output in a file.
"""


ANDROID_GUIDE = """# Android phone gadget

An Android phone, driven through its accessibility service. Prefer
commands, then accessibility nodes, then the screen.

- `app.list` / `app.start` find and open apps, links and intents.
- `ui.windows`, `ui.tree` (+`front_state`), `ui.find`, `ui.wait` read
  nodes with refs; `ui.act` clicks, edits, scrolls them;
  `ui.app_switcher` opens Recents (`open=<package>` taps a card).
  Fewer tokens: `ui.tree format=lines`, `interactive=true`; `ui.act
  diff=true` answers only what changed.
- `screen.capture` sees the screen; its dots are labelled with screen
  x,y: tap those numbers as is (grid_step=100, grid="lines" or "off").
- `input.touch` taps, long-presses, swipes, drags, pinches;
  `input.keyboard` types text (any language) or presses keys.
- `screen.ocr` reads text (Chinese, English) with centers to tap;
  `screen.find_image` finds a picture (self-drawn apps).
- `input.sequence` runs steps in one call (tap, swipe, key, type, wait,
  launch, act), each may `expect` an element, window, text or image and
  tap where it matched; `routine.*` replays steps.
- `trigger.*` watches the phone (node, window, pixel, area, OCR text,
  image, app in front, notification, file), runs steps. `clipboard.*`.
- `system.run` is the app's shell (no root); `file.*`; `code.run`
  runs Python that can `call` any command.
- `device.health` (battery, permissions, human_input);
  `device.diagnose` says what to fix.
- Actions return `outcome`: done (`sent` = unconfirmed), not_sent
  (fix, retry), unknown (check screen, don't repeat). Person touching
  the phone: not_sent `human_interference`; wait 3 s; `force=true` only
  if asked.
- Other commands are the owner's own; results carry `duration_ms`.

Limits: UI, touch and keyboard need the accessibility service on;
without it, screenshots, OCR and pixels need the owner's screen
recording grant (no taps). Accessibility screenshots need Android
11+; secure screens capture black and may refuse input; the owner's
rules may refuse a command (`policy`: don't retry).
"""


MAC_GUIDE = """# Mac gadget

The signed-in user's Mac (not root). Route priority: commands (`system.run`,
`file.*`) > accessibility (`ui.*`, web: `browser.*`) > screen, OCR, points.

- `system.run` is bash (`open`, `osascript`, `defaults`, `mdfind`).
- `ui.tree`/`ui.find`/`ui.act`/`ui.wait`/`ui.element_at` read the window's
  accessibility tree; `screen.ocr` (Apple Vision) and `screen.find_image`
  find text and pictures. All return `ref`s; a `ref_stale` outcome means
  find it again.
- Fewer tokens: `ui.tree format=lines` (a line per element), `interactive=true`
  (actionable only); `ui.act diff=true` answers only what changed.
- `ui.windows`/`ui.window` list and arrange windows. `app.start` opens a
  program, file or page and returns the front window: check its title.
- `input.mouse`/`input.keyboard` act like a person (text in any language,
  past Chinese input methods); `input.post` acts on a back window.
- Coordinates are points (Retina pixels halved); `screen.capture` dots are
  labelled with screen x,y: click them as is. Shortcuts use cmd (cmd+s).
- `input.sequence` (key_down shift/cmd hold for later steps) and
  `trigger.*` run locally; `routine.*` replays steps; `code.run` runs
  Python calling commands. `browser.start` then `browser.*` drives Chrome.
- Actions return `outcome`: done (`sent` = unconfirmed), not_sent (fix,
  retry), unknown (check screen, don't repeat). Person at the Mac:
  not_sent `human_interference`; wait 3 s; `force=true` only if asked.
- `device.health` (`mac_desktop`: permissions), `device.indicator`,
  `device.update`. Owner commands exist; results have `duration_ms`.

Limits: input and windows need Accessibility, pictures and titles Screen
Recording, ui.window System Events (Automation); a locked screen blocks
the desktop; no prompt can be answered.
"""


def default_guide() -> str:
    """This platform's own guide (upstream reads data/guide.md)."""
    if host.WINDOWS:
        return check(WINDOWS_GUIDE)
    if host.ANDROID:
        return check(ANDROID_GUIDE)
    if host.MACOS:
        return check(MAC_GUIDE)
    from musegadget.platforms.linux import xsession
    return check(LINUX_DESKTOP_GUIDE if xsession.desktop() else LINUX_GUIDE)


def check(guide: str) -> str:
    """``guide``, or ``ValueError`` if it is empty or over ``MAX_BYTES`` of UTF-8."""
    size = len(guide.encode("utf-8")) if isinstance(guide, str) else 0
    if not 0 < size <= MAX_BYTES:
        raise ValueError(f"device guide is {size} bytes; it must be 1 to {MAX_BYTES}")
    return guide


def payload(guide: str) -> dict:
    return {"format": "markdown", "guide": guide}
