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

"""Commands the PC's owner adds without changing this package.

Windows port of the Linux SDK's commands.py. Each ``<name>.json`` in the
commands directory (``commands`` in the state directory, or
``$MUSEGADGET_COMMANDS_DIR``) declares one command, named after the file.
``backup.photos.json``::

    {
      "description": "Copy today's photos to the NAS.",
      "exec": ["C:\\\\Tools\\\\backup.ps1"],
      "optional": {"dry_run": {"type": "boolean", "description": "Only list."}},
      "timeout_ms": 120000
    }

``description``, ``required`` and ``optional`` are registered with Muse as
they are. ``exec`` is the program and its arguments, the program by absolute
path, run as the daemon's user without a shell or a window; a ``.ps1``,
``.bat``/``.cmd`` or ``.py`` program runs through PowerShell, cmd or this
Python. The declared parameters arrive as one JSON object on stdin. A JSON
object on stdout becomes the result; any other output comes back as
``{"output": ...}``. A non-zero exit, or running past ``timeout_ms``
(default 30 s), is an error.

The directory is read once, when the daemon starts. A file with a problem
is logged and skipped; it never stops the daemon.
"""

from __future__ import annotations

import json
import logging
import os
import re
import stat
import sys
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

COMMANDS_DIR_ENV = "MUSEGADGET_COMMANDS_DIR"
DIR_NAME = "commands"
DEFAULT_TIMEOUT_MS = 30_000
MAX_TIMEOUT_MS = 600_000
# Muse waits this much longer than the command may run, so a timeout
# reaches it as an error rather than as a lost invoke.
TIMEOUT_GRACE_MS = 5_000
MAX_FILE_BYTES = 64 * 1024
MAX_NAME_LEN = 64
_NAME_RE = re.compile(r"[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+")
# The SDK's own families, and this port's: a drop-in never shadows them.
RESERVED_PREFIXES = ("system.", "file.", "device.", "link.",
                     "ui.", "screen.", "input.", "trigger.", "browser.",
                     "camera.", "audio.")
PARAM_TYPES = {
    "string": (str,),
    "integer": (int,),
    "number": (int, float),
    "boolean": (bool,),
    "object": (dict,),
    "array": (list,),
}
_KEYS = {"description", "exec", "required", "optional", "timeout_ms"}
_FILE_ATTRIBUTE_REPARSE_POINT = 0x400


class InvalidCommand(Exception):
    pass


@dataclass(frozen=True)
class DropInCommand:
    name: str
    description: str
    argv: tuple
    required: dict
    optional: dict
    timeout_ms: int

    @property
    def spec(self) -> dict:
        """The entry for ``commands_v2`` in ``link.register``."""
        return {
            "description": self.description,
            "required": self.required,
            "optional": self.optional,
            "timeout_ms": self.timeout_ms + TIMEOUT_GRACE_MS,
        }

    def check_params(self, params: dict) -> dict:
        """The declared parameters from ``params``, or InvalidCommand."""
        for name in self.required:
            if name not in params:
                raise InvalidCommand(f"{name} is required")
        checked = {}
        for name, spec in {**self.required, **self.optional}.items():
            if name not in params:
                continue
            value = params[name]
            types = PARAM_TYPES[spec["type"]]
            # bool is an int in Python, but not in JSON.
            if not isinstance(value, types) or (isinstance(value, bool) and bool not in types):
                article = "an" if spec["type"][0] in "aeiou" else "a"
                raise InvalidCommand(f"{name} must be {article} {spec['type']}")
            checked[name] = value
        return checked

    def command_line(self) -> list[str]:
        return launch_argv(self.argv)


def launch_argv(argv) -> list[str]:
    """argv to start: scripts go through the program that runs them."""
    program, rest = argv[0], list(argv[1:])
    suffix = Path(program).suffix.lower()
    if suffix == ".ps1":
        return ["powershell", "-NoProfile", "-NonInteractive",
                "-ExecutionPolicy", "Bypass", "-File", program, *rest]
    if suffix in (".bat", ".cmd"):
        return [os.environ.get("ComSpec", "cmd.exe"), "/d", "/c", program, *rest]
    if suffix == ".py":
        return [sys.executable, program, *rest]
    return [program, *rest]


def commands_dir(state: Path) -> Path:
    override = os.environ.get(COMMANDS_DIR_ENV)
    return Path(override) if override else Path(state) / DIR_NAME


def parse(name: str, data: dict) -> DropInCommand:
    """Validate one command file's contents. Raises InvalidCommand."""
    if len(name) > MAX_NAME_LEN or not _NAME_RE.fullmatch(name):
        raise InvalidCommand(
            "the file name must be the command name, like backup.photos.json "
            "(lowercase words joined by dots)")
    if name.startswith(RESERVED_PREFIXES):
        raise InvalidCommand(f"names starting with {', '.join(RESERVED_PREFIXES)} are reserved")
    if not isinstance(data, dict):
        raise InvalidCommand("the file must hold a JSON object")
    unknown = set(data) - _KEYS
    if unknown:
        raise InvalidCommand(f"unknown keys: {', '.join(sorted(unknown))}")
    description = data.get("description")
    if not isinstance(description, str) or not description.strip():
        raise InvalidCommand("description is required")
    argv = check_exec(data.get("exec"))
    required = _params(data.get("required", {}), "required")
    optional = _params(data.get("optional", {}), "optional")
    both = set(required) & set(optional)
    if both:
        raise InvalidCommand(f"both required and optional: {', '.join(sorted(both))}")
    timeout_ms = data.get("timeout_ms", DEFAULT_TIMEOUT_MS)
    if (not isinstance(timeout_ms, int) or isinstance(timeout_ms, bool)
            or not 0 < timeout_ms <= MAX_TIMEOUT_MS):
        raise InvalidCommand(f"timeout_ms must be an integer from 1 to {MAX_TIMEOUT_MS}")
    return DropInCommand(name, description, tuple(argv), required, optional, timeout_ms)


def check_exec(argv) -> list:
    """A valid ``exec`` list, or InvalidCommand."""
    if (not isinstance(argv, list) or not argv
            or not all(isinstance(arg, str) and arg for arg in argv)):
        raise InvalidCommand("exec must be a list of strings: the program and its arguments")
    if not _is_absolute(argv[0]):
        raise InvalidCommand("exec must start with the program's absolute path")
    return argv


def _is_absolute(path: str) -> bool:
    """C:\\x\\y.exe or \\\\server\\share\\y.exe (checked the Windows way on any OS)."""
    return bool(re.match(r"^([A-Za-z]:[\\/]|\\\\[^\\]+\\[^\\]+)", path)) or os.path.isabs(path)


def _params(value, key: str) -> dict:
    if not isinstance(value, dict):
        raise InvalidCommand(f"{key} must be an object of parameters")
    for name, spec in value.items():
        if (not isinstance(spec, dict) or not isinstance(spec.get("type"), str)
                or spec["type"] not in PARAM_TYPES
                or not isinstance(spec.get("description"), str)
                or set(spec) != {"type", "description"}):
            raise InvalidCommand(
                f"{key}.{name} must be {{\"type\": ..., \"description\": ...}} with type one of "
                f"{', '.join(PARAM_TYPES)}")
    return value


def _is_link(st: os.stat_result) -> bool:
    return stat.S_ISLNK(st.st_mode) or bool(
        getattr(st, "st_file_attributes", 0) & _FILE_ATTRIBUTE_REPARSE_POINT)


def load(directory: Path) -> list:
    """The valid commands in ``directory``, sorted by name.

    A missing directory has none. A file with a problem is logged and skipped.
    """
    directory = Path(directory)
    try:
        st = os.lstat(directory)
    except FileNotFoundError:
        return []
    except OSError as exc:
        log.warning("can't read commands from %s: %s", directory, type(exc).__name__)
        return []
    if _is_link(st) or not stat.S_ISDIR(st.st_mode):
        log.warning("skipping commands directory %s: not a plain directory", directory)
        return []
    try:
        names = sorted(n for n in os.listdir(directory) if n.lower().endswith(".json"))
    except OSError as exc:
        log.warning("can't read commands from %s: %s", directory, type(exc).__name__)
        return []
    commands = []
    for name in names:
        path = directory / name
        try:
            commands.append(_load_file(path))
        except InvalidCommand as exc:
            log.warning("skipping %s: %s", path, exc)
        except Exception as exc:
            # Exception text may contain the file's secrets: log only its type.
            log.warning("skipping %s: %s while loading definition", path, type(exc).__name__)
    if commands:
        log.info("commands from %s: %s", directory, ", ".join(c.name for c in commands))
    return commands


def _load_file(path: Path) -> DropInCommand:
    try:
        st = os.lstat(path)
        if _is_link(st) or not stat.S_ISREG(st.st_mode):
            raise InvalidCommand("not a regular file")
        if st.st_size > MAX_FILE_BYTES:
            raise InvalidCommand(f"larger than {MAX_FILE_BYTES} bytes")
        with open(path, "rb") as f:
            raw = f.read(MAX_FILE_BYTES + 1)
        if len(raw) > MAX_FILE_BYTES:
            raise InvalidCommand(f"larger than {MAX_FILE_BYTES} bytes")
        data = json.loads(raw.decode("utf-8-sig"))
    except OSError as exc:
        raise InvalidCommand(f"can't read it: {type(exc).__name__}") from exc
    except (ValueError, RecursionError) as exc:
        raise InvalidCommand(f"not valid JSON: {type(exc).__name__}") from exc
    return parse(path.name[:-len(".json")], data)
