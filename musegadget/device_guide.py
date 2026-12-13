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

import functools
import re
from importlib import resources

COMMAND = "device.guide"
MAX_BYTES = 4096
SPEC = {
    "description": "This device's usage guide (Markdown): what it is, its controls and limits.",
    "required": {},
    "optional": {},
}
_LEADING_COMMENT = re.compile(r"\A<!--.*?-->\n*", re.S)


WINDOWS_GUIDE = """# Windows PC gadget

This device is a Windows computer running the Muse Gadget SDK Windows
port. Commands run as the signed-in Windows user, in that user's session.

- `system.run` runs a PowerShell command line
  (`powershell -NoProfile -Command ...`) and returns stdout, stderr and
  the exit code. The default working directory is the user's home
  (`C:\\Users\\<user>`); pass `cwd` for another folder. Use Windows
  paths (`C:\\...`) and PowerShell syntax, not bash.
- `file.read` / `file.write` read and write files by absolute Windows
  path, in 64 KiB base64 chunks. `file.list` lists a directory.
- `device.health` reports hostname, Windows version, uptime, memory
  and disk space.
- `screen.capture` returns a base64 JPEG screenshot (monitor 0 =
  whole virtual desktop) with `scale` and `origin`; `input.mouse`
  (move/click/double/right/middle/down/up/drag/scroll), `input.keyboard`
  (Unicode text), `input.key` (combos) and `input.cursor` give raw
  SendInput control. To click a point seen in a capture, pass its
  image x/y plus that capture's `scale`, `origin_x`, `origin_y`.
- GUI programs started by `system.run` open on the user's desktop.
  `ui.*` commands operate GUI
  programs through Windows UI Automation (accessibility tree):
  `ui.windows` lists top-level windows, `ui.focus_window` raises one
  by title, `ui.tree` shows the foreground window's element tree,
  `ui.find` locates elements by name/automation_id/control_type,
  `ui.click` invokes or mouse-clicks one, `ui.type` focuses an
  element and types Unicode text, `ui.key` presses combos like
  `ctrl+c`, `ui.text` reads an element's value/text. Start with
  `ui.tree` or `ui.find` before clicking or typing.
- `ui.*`, `screen.*` and `input.*` need an unlocked screen in the
  user's session; elevated
  (admin/UAC) windows cannot be controlled unless the daemon itself
  runs elevated. Commands needing administrator rights likewise fail
  unless the daemon was started elevated.
"""


@functools.lru_cache(maxsize=1)
def default_guide() -> str:
    """The Windows port's own guide (upstream reads data/guide.md)."""
    return check(WINDOWS_GUIDE)


def check(guide: str) -> str:
    """``guide``, or ``ValueError`` if it is empty or over ``MAX_BYTES`` of UTF-8."""
    size = len(guide.encode("utf-8")) if isinstance(guide, str) else 0
    if not 0 < size <= MAX_BYTES:
        raise ValueError(f"device guide is {size} bytes; it must be 1 to {MAX_BYTES}")
    return guide


def payload(guide: str) -> dict:
    return {"format": "markdown", "guide": guide}
