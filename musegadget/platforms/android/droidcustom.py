"""自定义命令 on an Android phone.

The same commands folder (``commands`` in the state folder) and file format as
on a PC (``commands.py``): one ``<name>.json`` per command, its name, its
description and its parameters registered with Muse. A phone file runs in one
of two ways:

- ``exec``: a program by absolute path, as on a PC; on the phone that is
  ``["/system/bin/sh", "/sdcard/MuseGadget/backup.sh"]`` (a shell script; the
  app's own sandbox, no root). Parameters arrive as JSON on stdin, a JSON
  object printed on stdout is the result.
- ``steps``: phone steps as for ``input.sequence`` (tap, swipe, key, type,
  wait, launch, act, each with expect/window), with ``{{param}}`` placeholders
  filled from the call's parameters. ``wechat.send.json``::

      {"description": "Send a WeChat message to a contact.",
       "required": {"to": {"type": "string", "description": "Contact name."},
                    "text": {"type": "string", "description": "Message."}},
       "steps": [{"do": "launch", "package": "com.tencent.mm"},
                 {"do": "act", "find_text": "{{to}}", "expect": {"when": "element", "text": "{{to}}", "timeout_ms": 5000}},
                 {"do": "type", "text": "{{text}}"}]}

The folder is read when the daemon starts; the app's 自定义命令 card adds,
imports and deletes files and restarts it.
"""

from __future__ import annotations

import json
import logging
import os
import stat
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from musegadget import commands, config, routines, sequence
from musegadget.platforms.android import droidsteps
from musegadget.raw_input import InputError

log = logging.getLogger(__name__)

DEFAULT_STEPS_TIMEOUT_MS = 120_000
_STEPS_KEYS = {"description", "steps", "required", "optional", "timeout_ms"}
EXAMPLE = {
    "description": "Open WeChat and send a message to a contact (WeChat must be logged in).",
    "required": {"to": {"type": "string", "description": "The contact's name as shown in WeChat."},
                 "text": {"type": "string", "description": "The message."}},
    "steps": [
        {"do": "launch", "package": "com.tencent.mm"},
        {"do": "act", "find_text": "{{to}}", "expect": {"when": "element", "text": "{{to}}", "timeout_ms": 8000}},
        {"do": "type", "text": "{{text}}", "expect": {"when": "element", "class_name": "EditText", "timeout_ms": 5000}},
        {"do": "act", "find_text": "发送", "expect": {"when": "element", "text": "发送", "timeout_ms": 3000}},
    ],
    "timeout_ms": 60000,
}


@dataclass(frozen=True)
class StepsCommand(commands.DropInCommand):
    """A command whose body is phone steps (input.sequence) with {{param}} placeholders."""

    steps: list = field(default_factory=list, compare=False)

    def command_line(self) -> list[str]:
        raise InputError(f"{self.name} runs steps, not a program")

    def run_steps(self, params: dict, run=None) -> dict:
        """Fill the placeholders (a parameter not given: empty text) and run the steps."""
        values = {name: ("" if params.get(name) is None else
                         params[name] if isinstance(params[name], str) else json.dumps(params[name], ensure_ascii=False))
                  for name in routines.placeholders(self.steps)}
        result = (run or droidsteps.run_sequence)({"steps": routines.fill(self.steps, values)})
        result["command"] = self.name
        return result


def parse_steps_command(name: str, data: dict) -> StepsCommand:
    """A ``steps`` command file. Raises commands.InvalidCommand."""
    # The name, description and parameter rules are the PC's (commands.parse), checked
    # on a stand-in exec so the rules stay in one place.
    if "exec" in data:
        raise commands.InvalidCommand("give exec or steps, not both")
    unknown = set(data) - _STEPS_KEYS
    if unknown:
        raise commands.InvalidCommand(f"unknown keys: {', '.join(sorted(unknown))}")
    stand_in = {k: v for k, v in data.items() if k != "steps"}
    stand_in.setdefault("timeout_ms", DEFAULT_STEPS_TIMEOUT_MS)
    base = commands.parse(name, {**stand_in, "exec": ["/system/bin/true"]})
    steps = data.get("steps")
    declared = set(base.required) | set(base.optional)
    missing = [p for p in routines.placeholders(steps) if p not in declared]
    if missing:
        raise commands.InvalidCommand(f"steps use {{{{{missing[0]}}}}} but it is not a declared parameter")
    try:
        sample = routines.fill(steps, {p: "x" for p in routines.placeholders(steps)})
        sequence.close_steps(droidsteps.parse_steps(sample))
    except InputError as exc:
        raise commands.InvalidCommand(f"steps: {exc}") from None
    return StepsCommand(base.name, base.description, (), base.required, base.optional,
                        base.timeout_ms, steps=steps)


def parse_file(name: str, raw: bytes):
    """One command file's bytes -> DropInCommand or StepsCommand; InvalidCommand when bad."""
    if len(raw) > commands.MAX_FILE_BYTES:
        raise commands.InvalidCommand(f"larger than {commands.MAX_FILE_BYTES} bytes")
    try:
        data = json.loads(raw.decode("utf-8-sig"))
    except (ValueError, RecursionError) as exc:
        raise commands.InvalidCommand(f"not valid JSON: {type(exc).__name__}") from None
    if isinstance(data, dict) and "steps" in data:
        return parse_steps_command(name, data)
    return commands.parse(name, data)


def load(directory: Path) -> list:
    """The valid commands in ``directory`` (exec and steps), sorted by name; a bad file is
    logged and skipped, never stops the daemon."""
    directory = Path(directory)
    try:
        st = os.lstat(directory)
    except FileNotFoundError:
        return []
    except OSError as exc:
        log.warning("can't read commands from %s: %s", directory, type(exc).__name__)
        return []
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        log.warning("skipping commands directory %s: not a plain directory", directory)
        return []
    found = []
    for entry in list_files(directory):
        if entry.get("problem"):
            log.warning("skipping %s: %s", directory / entry["file"], entry["problem"])
        else:
            found.append(entry["command"])
    if found:
        log.info("commands from %s: %s", directory, ", ".join(c.name for c in found))
    return found


def list_files(directory: Path) -> list[dict]:
    """Every .json in the folder: {file, name, command | problem}."""
    try:
        names = sorted(n for n in os.listdir(directory) if n.lower().endswith(".json"))
    except OSError:
        return []
    out = []
    for file in names:
        path = Path(directory) / file
        name = file[:-len(".json")]
        entry = {"file": file, "name": name}
        try:
            st = os.lstat(path)
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
                raise commands.InvalidCommand("not a regular file")
            with open(path, "rb") as f:
                entry["command"] = parse_file(name, f.read(commands.MAX_FILE_BYTES + 1))
        except commands.InvalidCommand as exc:
            entry["problem"] = str(exc)
        except OSError as exc:
            entry["problem"] = f"can't read it: {type(exc).__name__}"
        except Exception as exc:        # never let one file stop the rest
            entry["problem"] = f"{type(exc).__name__} while loading"
        out.append(entry)
    return out


# ---------------------------------------------------------------------------
# The app's 自定义命令 card
# ---------------------------------------------------------------------------

def folder(state: Path | None = None) -> Path:
    return commands.commands_dir(Path(state or config.state_dir()))


def for_app(state: Path | None = None) -> dict:
    directory = folder(state)
    shown = []
    for entry in list_files(directory):
        item = {"name": entry["name"], "file": entry["file"]}
        command = entry.get("command")
        if command is not None:
            item.update(kind="steps" if isinstance(command, StepsCommand) else "exec",
                        description=command.description)
        else:
            item["problem"] = entry["problem"]
        shown.append(item)
    return {"commands": shown, "dir": str(directory),
            "example": json.dumps(EXAMPLE, ensure_ascii=False, indent=2), "example_name": "wechat.send"}


def save(name: str, text: str, state: Path | None = None) -> dict:
    """Check one command (its name without .json, its JSON) and write it to the folder."""
    name = str(name or "").strip()
    if name.lower().endswith(".json"):
        name = name[:-len(".json")]
    raw = str(text or "").encode("utf-8")
    try:
        command = parse_file(name, raw)
    except commands.InvalidCommand as exc:
        return {"error": str(exc)}
    directory = folder(state)
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / f"{command.name}.json"
    tmp = directory / f".{command.name}.{uuid.uuid4().hex}.tmp"
    try:
        tmp.write_bytes(raw)
        tmp.replace(target)
    finally:
        tmp.unlink(missing_ok=True)
    return {"saved": command.name, "kind": "steps" if isinstance(command, StepsCommand) else "exec"}


def delete(name: str, state: Path | None = None) -> dict:
    name = str(name or "").strip()
    target = folder(state) / f"{name}.json"
    if not name or "/" in name or name.startswith(".") or not target.is_file():
        return {"error": f"no command {name!r}"}
    target.unlink()
    return {"deleted": name}


def read(name: str, state: Path | None = None) -> dict:
    name = str(name or "").strip()
    target = folder(state) / f"{name}.json"
    if not name or "/" in name or name.startswith(".") or not target.is_file():
        return {"error": f"no command {name!r}"}
    try:
        return {"name": name, "text": target.read_text(encoding="utf-8-sig")}
    except (OSError, UnicodeDecodeError) as exc:
        return {"error": f"can't read it: {type(exc).__name__}"}
