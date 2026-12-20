"""``routine.*``: steps saved on the PC, replayed without asking Muse.

A flow Muse has worked out once (log in, fill a form, open a report) can
be saved as a routine: the same steps ``input.sequence`` takes, ideally
with ``expect`` checks so a replay stops the moment the screen is not
what it was. ``routine.run`` replays it on the PC in one call; ``vars``
fill ``{{name}}`` placeholders in step text, so one routine serves many
inputs. Each routine keeps how often it ran and whether the last run
finished, so Muse can tell a routine that still works from one that has
gone stale.
"""

from __future__ import annotations

import datetime
import json
import re
import uuid
from pathlib import Path

from musegadget import config, sequence
from musegadget.raw_input import InputError

DIR_NAME = "routines"
MAX_ROUTINES = 200
MAX_DESCRIPTION = 500
_NAME = re.compile(r"^[\w\u4e00-\u9fff .-]{1,64}$")
# Windows device names: "CON.json" (any extension) opens the console, not a file.
_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)),
             *(f"LPT{i}" for i in range(1, 10))}
_PLACEHOLDER = re.compile(r"\{\{\s*([\w\u4e00-\u9fff]+)\s*\}\}")

SPECS = {
    "routine.save": {
        "description": (
            "Save steps on the PC under a name, to replay later with routine.run without "
            "you. steps as for input.sequence (expect checks make a replay stop when the "
            "screen differs); {{name}} in step text is filled from routine.run vars. "
            "Saving an existing name replaces it."
        ),
        "required": {
            "name": {"type": "string", "description": "1-64 letters, digits, Chinese, space, . _ -"},
            "steps": {"type": "array", "description": "Step objects as for input.sequence."},
        },
        "optional": {
            "description": {"type": "string", "description": "What it does and when it applies."},
        },
    },
    "routine.run": {
        "description": (
            "Replay a saved routine on the PC; returns as input.sequence does, plus the "
            "routine's run counts. It stops where an expect is not met."
        ),
        "required": {
            "name": {"type": "string", "description": "The routine's name."},
        },
        "optional": {
            "vars": {"type": "object", "description": "Values for {{name}} placeholders."},
            "observe": {"type": "object", "description": "As for input.sequence."},
        },
        "timeout_ms": sequence.MAX_TOTAL_WAIT_MS + 30_000,
    },
    "routine.list": {
        "description": "Saved routines: name, description, steps, placeholders, runs, last run and whether it finished.",
        "required": {},
        "optional": {
            "name": {"type": "string", "description": "Only this routine, with its steps."},
        },
    },
    "routine.delete": {
        "description": "Delete a saved routine.",
        "required": {
            "name": {"type": "string", "description": "The routine's name."},
        },
    },
}


def routines_dir() -> Path:
    return config.state_dir() / DIR_NAME


def _name(value) -> str:
    name = str(value or "").strip()
    if not _NAME.match(name) or name.startswith("."):
        raise InputError("name must be 1-64 letters, digits, Chinese, space, . _ -")
    if name.split(".")[0].strip().upper() in _RESERVED:
        raise InputError(f"{name!r} is a reserved device name on Windows; choose another name")
    return name


def _path(name: str, directory: Path | None) -> Path:
    return (directory or routines_dir()) / f"{name}.json"


def _load(name: str, directory: Path | None) -> dict:
    path = _path(name, directory)
    if not path.is_file():
        raise InputError(f"no routine named {name!r}; routine.list shows the saved ones")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise InputError(f"routine {name!r} could not be read: {exc}") from None


def _write(name: str, data: dict, directory: Path | None) -> None:
    path = _path(name, directory)
    path.parent.mkdir(parents=True, exist_ok=True)
    # A name of its own per write: two saves at once never share (or swap) a temp file.
    tmp = path.with_name(f".{path.stem}.{uuid.uuid4().hex}.tmp")
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def placeholders(value) -> list[str]:
    """Every {{name}} in the steps, in first-seen order."""
    found: list[str] = []
    def walk(item):
        if isinstance(item, str):
            for name in _PLACEHOLDER.findall(item):
                if name not in found:
                    found.append(name)
        elif isinstance(item, dict):
            for v in item.values():
                walk(v)
        elif isinstance(item, list):
            for v in item:
                walk(v)
    walk(value)
    return found


def fill(value, values: dict):
    """The steps with {{name}} replaced from ``values``."""
    if isinstance(value, str):
        return _PLACEHOLDER.sub(lambda m: str(values[m.group(1)]), value)
    if isinstance(value, dict):
        return {k: fill(v, values) for k, v in value.items()}
    if isinstance(value, list):
        return [fill(v, values) for v in value]
    return value


def _check(steps) -> None:
    """Parse the steps (placeholders filled with a stand-in) to catch mistakes now."""
    sample = fill(steps, {name: "x" for name in placeholders(steps)})
    parsed = sequence.parse_steps(sample)
    sequence.close_steps(parsed)


def save(params: dict, directory: Path | None = None, check=_check) -> dict:
    name = _name(params.get("name"))
    steps = params.get("steps")
    check(steps)
    description = params.get("description")
    if description is not None and (not isinstance(description, str)
                                    or len(description) > MAX_DESCRIPTION):
        raise InputError(f"description must be text up to {MAX_DESCRIPTION} characters")
    folder = directory or routines_dir()
    replaced = _path(name, folder).is_file()
    if not replaced and folder.is_dir() and len(list(folder.glob("*.json"))) >= MAX_ROUTINES:
        raise InputError(f"{MAX_ROUTINES} routines saved already; routine.delete some first")
    data = {"name": name, "description": description or "", "steps": steps,
            "saved_at": _now(), "runs": 0, "finished": 0, "last_run": None, "last_ok": None}
    _write(name, data, folder)
    return {"saved": name, "replaced": replaced, "steps": len(steps),
            "placeholders": placeholders(steps)}


def run(params: dict, directory: Path | None = None, run_steps=None) -> dict:
    name = _name(params.get("name"))
    data = _load(name, directory)
    values = params.get("vars") or {}
    if not isinstance(values, dict):
        raise InputError("vars must be an object of placeholder values")
    missing = [p for p in placeholders(data["steps"]) if p not in values]
    if missing:
        raise InputError(f"vars missing for {', '.join(missing)}")
    request = {"steps": fill(data["steps"], values)}
    if params.get("observe") is not None:
        request["observe"] = params["observe"]
    result = (run_steps or sequence.run_sequence)(request)
    data["runs"] = data.get("runs", 0) + 1
    data["finished"] = data.get("finished", 0) + bool(result.get("completed"))
    data["last_run"], data["last_ok"] = _now(), bool(result.get("completed"))
    _write(name, data, directory)
    result["routine"] = {"name": name, "runs": data["runs"], "finished": data["finished"]}
    return result


def list_routines(params: dict, directory: Path | None = None) -> dict:
    if params.get("name"):
        data = _load(_name(params["name"]), directory)
        return {**data, "placeholders": placeholders(data["steps"])}
    folder = directory or routines_dir()
    out = []
    for path in sorted(folder.glob("*.json")) if folder.is_dir() else ():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            out.append({"name": path.stem, "error": "unreadable"})
            continue
        out.append({"name": data.get("name", path.stem), "description": data.get("description", ""),
                    "steps": len(data.get("steps") or []),
                    "placeholders": placeholders(data.get("steps")),
                    "runs": data.get("runs", 0), "finished": data.get("finished", 0),
                    "last_run": data.get("last_run"), "last_ok": data.get("last_ok")})
    return {"routines": out, "count": len(out)}


def delete(params: dict, directory: Path | None = None) -> dict:
    name = _name(params.get("name"))
    path = _path(name, directory)
    if not path.is_file():
        raise InputError(f"no routine named {name!r}")
    path.unlink()
    return {"deleted": name}


def _now() -> str:
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


OPERATIONS = {"routine.save": save, "routine.run": run,
              "routine.list": list_routines, "routine.delete": delete}
