import json
import os
import sys

import pytest

from musegadget import commands
from musegadget.commands import InvalidCommand, parse

GOOD = {"description": "Copy photos.", "exec": ["C:\\Tools\\backup.ps1"],
        "optional": {"dry_run": {"type": "boolean", "description": "Only list."}},
        "timeout_ms": 1000}


def test_parse_good_and_spec_adds_grace():
    command = parse("backup.photos", GOOD)
    assert command.spec == {"description": "Copy photos.", "required": {},
                            "optional": GOOD["optional"],
                            "timeout_ms": 1000 + commands.TIMEOUT_GRACE_MS}


@pytest.mark.parametrize("name,data,needle", [
    ("backup", GOOD, "lowercase words"),
    ("Backup.x", GOOD, "lowercase words"),
    ("ui.extra", GOOD, "reserved"),
    ("system.mine", GOOD, "reserved"),
    ("a.b", [], "JSON object"),
    ("a.b", {**GOOD, "shell": True}, "unknown keys"),
    ("a.b", {**GOOD, "description": " "}, "description"),
    ("a.b", {**GOOD, "exec": "C:\\x.exe"}, "list of strings"),
    ("a.b", {**GOOD, "exec": ["backup.ps1"]}, "absolute path"),
    ("a.b", {**GOOD, "required": {"x": {"type": "date", "description": "d"}}}, "type one of"),
    ("a.b", {**GOOD, "required": {"dry_run": {"type": "boolean", "description": "d"}}}, "both"),
    ("a.b", {**GOOD, "timeout_ms": 0}, "timeout_ms"),
    ("a.b", {**GOOD, "timeout_ms": True}, "timeout_ms"),
])
def test_parse_rejects(name, data, needle):
    with pytest.raises(InvalidCommand, match=needle):
        parse(name, data)


def test_unc_and_posix_paths_are_absolute():
    parse("a.b", {**GOOD, "exec": ["\\\\nas\\share\\run.exe"]})
    parse("a.b", {**GOOD, "exec": ["/usr/bin/true"]})


def test_check_params_types():
    command = parse("a.b", {**GOOD, "required": {"items": {"type": "array", "description": "x"}},
                            "optional": {"n": {"type": "integer", "description": "x"},
                                         "opts": {"type": "object", "description": "x"}}})
    assert command.check_params({"items": [1], "n": 2, "extra": 1}) == {"items": [1], "n": 2}
    with pytest.raises(InvalidCommand, match="items is required"):
        command.check_params({})
    with pytest.raises(InvalidCommand, match="n must be an integer"):
        command.check_params({"items": [], "n": True})
    with pytest.raises(InvalidCommand, match="opts must be an object"):
        command.check_params({"items": [], "opts": []})


@pytest.mark.parametrize("program,first", [
    ("C:\\t\\a.ps1", "powershell"), ("C:\\t\\a.PS1", "powershell"),
    ("C:\\t\\a.cmd", None), ("C:\\t\\a.py", sys.executable), ("C:\\t\\a.exe", "C:\\t\\a.exe"),
])
def test_command_line_runs_scripts_through_their_program(program, first):
    line = parse("a.b", {**GOOD, "exec": [program, "--x"]}).command_line()
    assert line[-2:] == [program, "--x"]
    if first:
        assert line[0] == first
    else:
        assert line[1:3] == ["/d", "/c"]


def test_load_skips_bad_files_and_sorts(tmp_path, caplog):
    (tmp_path / "zeta.run.json").write_text(json.dumps(GOOD), encoding="utf-8")
    (tmp_path / "alpha.run.json").write_text("\ufeff" + json.dumps(GOOD), encoding="utf-8")
    (tmp_path / "broken.run.json").write_text("{nope", encoding="utf-8")
    (tmp_path / "file.mine.json").write_text(json.dumps(GOOD), encoding="utf-8")
    (tmp_path / "notes.txt").write_text("ignored")
    (tmp_path / "big.run.json").write_bytes(b" " * (commands.MAX_FILE_BYTES + 1))
    loaded = commands.load(tmp_path)
    assert [c.name for c in loaded] == ["alpha.run", "zeta.run"]
    assert "broken.run.json: not valid JSON" in caplog.text and "reserved" in caplog.text
    assert "larger than" in caplog.text


def test_load_missing_dir_and_dir_location(tmp_path, monkeypatch):
    assert commands.load(tmp_path / "none") == []
    monkeypatch.delenv(commands.COMMANDS_DIR_ENV, raising=False)
    assert commands.commands_dir(tmp_path) == tmp_path / "commands"
    monkeypatch.setenv(commands.COMMANDS_DIR_ENV, str(tmp_path / "x"))
    assert commands.commands_dir(tmp_path) == tmp_path / "x"


@pytest.mark.skipif(not hasattr(os, "symlink") or os.name == "nt", reason="symlinks")
def test_load_refuses_links(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    (real / "a.b.json").write_text(json.dumps(GOOD))
    (tmp_path / "link").symlink_to(real)
    assert commands.load(tmp_path / "link") == []
    os.symlink(real / "a.b.json", real / "c.d.json")
    assert [c.name for c in commands.load(real)] == ["a.b"]
