import json

import pytest

from musegadget import commands, guard
from musegadget.executor import Executor

# Refuses system.run commands that mention Format-Volume; prints why.
CHECK = """import json, sys
req = json.load(sys.stdin)
if 'Format-Volume' in req['params'].get('command', ''):
    print('no formatting disks')
    sys.exit(1)
"""


def _guard(tmp_path, code=CHECK, **extra):
    script = tmp_path / "guard.py"
    script.write_text(code)
    (tmp_path / "guard.json").write_text(json.dumps({"exec": [str(script)], **extra}))
    return guard.load(tmp_path)


def test_no_file_no_guard(tmp_path):
    assert guard.load(tmp_path) is None


def test_guard_refuses_with_its_reason_and_lets_others_run(tmp_path):
    g = _guard(tmp_path, commands=["photos.backup"])
    assert g.commands == ("photos.backup",) and g.covers("photos.backup")
    assert not g.covers("system.run")
    g = _guard(tmp_path)
    assert g.commands == guard.DEFAULT_COMMANDS
    ex = Executor(home=str(tmp_path), guard=g)
    assert ex.check_guard("system.run", {"command": "Format-Volume C"}) == \
        "refused by the owner's guard: no formatting disks"
    assert ex.check_guard("system.run", {"command": "Get-Date"}) == ""
    assert ex.check_guard("ui.windows", {}) == ""          # not a checked command
    refused = ex.run("system.run", {"command": "Format-Volume C"})
    assert refused == {"ok": False, "error": "refused by the owner's guard: no formatting disks"}


def test_guard_star_checks_every_command(tmp_path):
    g = _guard(tmp_path, code="import sys\nsys.stderr.write('locked\\n')\nsys.exit(2)", commands=["*"])
    ex = Executor(home=str(tmp_path), guard=g)
    assert ex.run("ui.windows", {})["error"] == "refused by the owner's guard: locked"


def test_guard_fails_closed(tmp_path):
    slow = _guard(tmp_path, code="import time\ntime.sleep(5)", timeout_ms=200)
    assert "did not answer within 200 ms" in Executor(home=str(tmp_path), guard=slow).check_guard(
        "file.write", {})
    gone = guard.Guard(argv=(str(tmp_path / "missing.exe"),))
    assert "could not start" in Executor(home=str(tmp_path), guard=gone).check_guard("system.run", {})


@pytest.mark.parametrize("content,why", [
    ("{", "not valid JSON"),
    ('{"exec": ["relative.exe"]}', "absolute path"),
    ('{"exec": ["C:\\\\g.exe"], "commands": []}', "commands must be"),
    ('{"exec": ["C:\\\\g.exe"], "timeout_ms": 0}', "timeout_ms"),
    ('{"exec": ["C:\\\\g.exe"], "extra": 1}', "unknown keys"),
])
def test_broken_guard_refuses_what_it_would_check(tmp_path, content, why):
    (tmp_path / "guard.json").write_text(content)
    g = guard.load(tmp_path)
    assert why in g.problem
    reason = Executor(home=str(tmp_path), guard=g).check_guard("system.run", {"command": "x"})
    assert reason.startswith("refused: guard.json is broken") and why in reason


def test_exec_expands_windows_variables(monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", "C:\\Users\\me\\AppData\\Local")
    g = guard.parse({"exec": ["%LOCALAPPDATA%\\MuseGadgetWin\\guard.ps1"]})
    assert g.argv == ("C:\\Users\\me\\AppData\\Local\\MuseGadgetWin\\guard.ps1",)


def test_launch_argv_shared_with_drop_ins():
    assert commands.launch_argv(["C:\\t\\g.ps1", "-x"])[-3:] == ["-File", "C:\\t\\g.ps1", "-x"]
