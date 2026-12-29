"""The owner's guard: a program of theirs that may refuse a command first.

``guard.json`` in the state directory turns it on::

    {"exec": ["%LOCALAPPDATA%\\\\MuseGadgetWin\\\\guard.ps1"], "commands": ["system.run", "file.write"]}

Before each listed command (``"*"`` = every command; default ``system.run``,
``file.write`` and ``code.run``; a listed ``file.write`` covers ``file.download``
too, whose ``params`` name the file as ``dest``) the daemon runs ``exec`` with ``{"command", "params"}``
as JSON on stdin. Exit 0 lets the command run; any other exit refuses it,
with the program's last output line as the reason. A guard that cannot be
read, started or answered within ``timeout_ms`` (default 5000) refuses:
the owner asked for a check, so nothing passes unchecked.

No file, no guard: every command runs.
"""

from __future__ import annotations

import json
import logging
import ntpath
from dataclasses import dataclass
from pathlib import Path

from musegadget import commands

log = logging.getLogger(__name__)

FILE_NAME = "guard.json"
DEFAULT_COMMANDS = ("system.run", "file.write", "code.run")
DEFAULT_TIMEOUT_MS = 5000
WRITES_LIKE_FILE_WRITE = frozenset({"file.download"})
MAX_TIMEOUT_MS = 60_000
_KEYS = {"exec", "commands", "timeout_ms"}


@dataclass(frozen=True)
class Guard:
    argv: tuple = ()
    commands: tuple = DEFAULT_COMMANDS
    timeout_ms: int = DEFAULT_TIMEOUT_MS
    problem: str = ""          # guard.json is broken: refuse what it would check

    def covers(self, command: str) -> bool:
        # file.download writes a file too: a guard on file.write checks it as well.
        return ("*" in self.commands or command in self.commands
                or (command in WRITES_LIKE_FILE_WRITE and "file.write" in self.commands))

    def request(self, command: str, params: dict) -> bytes:
        return json.dumps({"command": command, "params": params}).encode()


def parse(data) -> Guard:
    """Validate guard.json's contents. Raises commands.InvalidCommand."""
    if not isinstance(data, dict):
        raise commands.InvalidCommand("the file must hold a JSON object")
    unknown = set(data) - _KEYS
    if unknown:
        raise commands.InvalidCommand(f"unknown keys: {', '.join(sorted(unknown))}")
    exec_ = data.get("exec")
    if isinstance(exec_, list):     # %LOCALAPPDATA% and the like, as Windows writes them
        exec_ = [ntpath.expandvars(a) if isinstance(a, str) else a for a in exec_]
    argv = commands.check_exec(exec_)
    names = data.get("commands", list(DEFAULT_COMMANDS))
    if (not isinstance(names, list) or not names
            or not all(isinstance(n, str) and n for n in names)):
        raise commands.InvalidCommand('commands must be a list of command names, or ["*"]')
    timeout_ms = data.get("timeout_ms", DEFAULT_TIMEOUT_MS)
    if (not isinstance(timeout_ms, int) or isinstance(timeout_ms, bool)
            or not 0 < timeout_ms <= MAX_TIMEOUT_MS):
        raise commands.InvalidCommand(f"timeout_ms must be an integer from 1 to {MAX_TIMEOUT_MS}")
    return Guard(tuple(argv), tuple(names), timeout_ms)


def load(state: Path) -> Guard | None:
    """The guard in ``state``, None without guard.json, or one that refuses when it is broken."""
    path = Path(state) / FILE_NAME
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return None
    except OSError as exc:
        return _broken(path, f"can't read it: {type(exc).__name__}")
    try:
        guard = parse(json.loads(raw.decode("utf-8-sig")))
    except commands.InvalidCommand as exc:
        return _broken(path, str(exc))
    except (ValueError, RecursionError) as exc:
        return _broken(path, f"not valid JSON: {type(exc).__name__}")
    log.info("guard %s checks %s", guard.argv[0], ", ".join(guard.commands))
    return guard


def _broken(path: Path, why: str) -> Guard:
    log.error("%s is broken (%s): refusing the commands it would check", path, why)
    return Guard(problem=f"{FILE_NAME} is broken: {why}")
