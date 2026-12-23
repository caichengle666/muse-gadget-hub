import json
import subprocess

import pytest

from musegadget import executor
from musegadget.executor import Executor, clip_output, fit_result, run_timeout_s
from musegadget.link_client import MAX_CONTROL_MESSAGE_BYTES, encode_message


def test_powershell_argv_utf8_and_flags():
    argv = executor.powershell_argv("Get-Date")
    assert argv[:2] == ["powershell", "-NoProfile"]
    assert "-NonInteractive" in argv and "Bypass" in argv
    assert argv[-1].endswith("Get-Date") and "UTF8" in argv[-1]


@pytest.mark.parametrize("value,expected", [
    (None, 120), ("", 120), (5000, 5.0), ("2500", 2.5),
    (-10, 1.0), (1, 1.0), (10_000_000, 600),
])
def test_run_timeout_clamped(value, expected):
    assert run_timeout_s(value) == expected


def test_clip_output_counts_json_escaping():
    text = ("中文输出" * 40_000).encode()          # 480 KB of 3-byte chars
    out, cut = clip_output(text)
    assert cut
    assert len(json.dumps(out)) <= executor.MAX_OUTPUT_BYTES
    # Two full streams plus the envelope still fit one control message.
    result = {"ok": True, "payload": {"stdout": out, "stderr": out, "exit_code": 0}}
    assert len(encode_message({"method": "link.result", "id": "x" * 36, **result})) \
        < MAX_CONTROL_MESSAGE_BYTES


def test_clip_output_short_and_crlf():
    assert clip_output(b"a\r\nb\r\n") == ("a\nb\n", False)
    assert clip_output(b"\xff") == ("\ufffd", False)


def test_fit_result_replaces_oversize():
    small = {"ok": True, "payload": {"x": 1}}
    assert fit_result(small) is small
    big = fit_result({"ok": True, "payload": {"tree": "x" * 300_000}})
    assert big["ok"] is False and "too large" in big["error"]


class FakeProc:
    def __init__(self, out=b"", err=b"", code=0, hang=False):
        self.out, self.err, self.returncode, self.hang = out, err, code, hang
        self.pid, self.killed, self.calls = 4242, False, 0

    def communicate(self, input=None, timeout=None):
        self.calls += 1
        if self.hang and self.calls == 1:
            raise subprocess.TimeoutExpired("powershell", timeout)
        return self.out, self.err

    def poll(self):
        return None if not self.killed else -9

    def kill(self):
        self.killed = True


def test_system_run_maps_result(monkeypatch, tmp_path):
    seen = {}

    def popen(argv, **kw):
        seen.update(kw, argv=argv)
        return FakeProc(b"hello\r\n", b"warn", 3)

    monkeypatch.setattr(subprocess, "Popen", popen)
    result = Executor(home=str(tmp_path)).run("system.run", {"command": "echo hello"})
    assert result["ok"]
    payload = result["payload"]
    assert payload["stdout"] == "hello\n" and payload["stderr"] == "warn"
    assert payload["exit_code"] == 3 and payload["timed_out"] is False
    assert isinstance(payload["duration_ms"], int)
    assert seen["cwd"] == str(tmp_path)
    assert seen["stdin"] == subprocess.DEVNULL


def test_system_run_timeout_kills(monkeypatch, tmp_path):
    proc = FakeProc(b"partial", hang=True)
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: proc)
    payload = Executor(home=str(tmp_path)).run(
        "system.run", {"command": "sleep", "timeout_ms": 1000})["payload"]
    assert payload["timed_out"] and proc.killed and payload["stdout"] == "partial"


@pytest.mark.parametrize("params,needle", [
    ({}, "command is required"),
    ({"command": "  "}, "command is required"),
    ({"command": "x", "timeout_ms": "abc"}, "timeout_ms"),
    ({"command": "x", "cwd": "/no/such/dir"}, "cwd is not a directory"),
])
def test_system_run_bad_params(params, needle, tmp_path):
    result = Executor(home=str(tmp_path)).run("system.run", params)
    assert result["ok"] is False and needle in result["error"]


def test_unsupported_command():
    assert Executor().run("nope.cmd", {}) == {"ok": False, "error": "unsupported command: nope.cmd"}


def test_specs_fit_registration_budget():
    specs = Executor().specs(node_id="gadget-abcdef", display_name="PC")
    for name in ("system.run", "file.list", "ui.tree", "screen.capture", "input.mouse"):
        assert name in specs


def test_device_health_shape():
    health = executor.device_health()
    for key in ("version", "hostname", "platform", "user"):
        assert key in health


def test_device_health_reports_elevation(monkeypatch):
    monkeypatch.setattr(executor, "is_elevated", lambda: True)
    assert executor.device_health()["elevated"] is True
    monkeypatch.setattr(executor, "is_elevated", lambda: None)
    assert "elevated" not in executor.device_health()


def test_file_and_ui_errors_keep_shape(tmp_path):
    ex = Executor()
    assert ex.run("file.read", {"path": "relative.txt"})["ok"] is False
    assert ex.run("file.list", {"path": str(tmp_path / "missing")})["ok"] is False
    # Off Windows the GUI layers report a clean error instead of crashing.
    for command in ("ui.windows", "screen.capture", "input.keyboard"):
        result = ex.run(command, {"text": "x"} if command == "input.keyboard" else {})
        assert result["ok"] is False and "Windows" in result["error"]


def _drop_in(tmp_path, name="photos.backup", **extra):
    from musegadget import commands
    script = tmp_path / "cmd.py"
    script.write_text(extra.pop("code", "import json,sys\nprint(json.dumps({'got': json.load(sys.stdin)}))\n"))
    data = {"description": "test", "exec": [str(script)],
            "optional": {"n": {"type": "integer", "description": "x"}}, **extra}
    return commands.parse(name, data)


def test_drop_in_registered_and_run(tmp_path):
    ex = Executor(home=str(tmp_path), drop_ins=[_drop_in(tmp_path)])
    specs = ex.specs(node_id="gadget-abcdef", display_name="PC")
    assert specs["photos.backup"]["description"] == "test"
    result = ex.run("photos.backup", {"n": 3, "ignored": 1})
    assert isinstance(result["payload"].pop("duration_ms"), int)
    assert result == {"ok": True, "payload": {"got": {"n": 3}}}
    assert ex.run("photos.backup", {"n": "x"})["error"] == "n must be an integer"


def test_drop_in_plain_output_errors_and_timeout(tmp_path):
    plain = _drop_in(tmp_path, code="print('hi')")
    ex = Executor(home=str(tmp_path), drop_ins=[plain])
    ex.specs()
    payload = ex.run("photos.backup", {})["payload"]
    assert payload.pop("duration_ms") >= 0 and payload == {"output": "hi\n"}
    failing = _drop_in(tmp_path, code="import sys\nsys.stderr.write('first\\nboom\\n')\nsys.exit(4)")
    ex = Executor(home=str(tmp_path), drop_ins=[failing])
    ex.specs()
    assert ex.run("photos.backup", {})["error"] == "photos.backup exited with 4: boom"
    slow = _drop_in(tmp_path, code="import time\ntime.sleep(5)", timeout_ms=200)
    ex = Executor(home=str(tmp_path), drop_ins=[slow])
    ex.specs()
    assert "timed out" in ex.run("photos.backup", {})["error"]


def test_drop_in_never_shadows_built_ins_and_respects_budget(tmp_path, monkeypatch):
    from musegadget import commands
    clash = commands.DropInCommand("device.guide", "x", ("C:\\a.exe",), {}, {}, 1000)
    big = commands.DropInCommand("zz.big", "x" * 300_000, ("C:\\a.exe",), {}, {}, 1000)
    ok_one = commands.DropInCommand("aa.small", "small", ("C:\\a.exe",), {}, {}, 1000)
    ex = Executor(drop_ins=[clash, big, ok_one])
    specs = ex.specs()
    assert "aa.small" in specs and "zz.big" not in specs and specs.get("device.guide") is None
    assert set(ex.drop_ins) == {"aa.small"}
    assert ex.run("zz.big", {})["error"] == "unsupported command: zz.big"


def test_sequence_and_trigger_steps_are_arrays():
    specs = Executor().specs()
    assert specs["input.sequence"]["required"]["steps"]["type"] == "array"
    assert specs["trigger.start"]["optional"]["steps"]["type"] == "array"
    assert "notify" in specs["trigger.start"]["optional"]


def test_system_run_code_page_on_chinese_windows():
    """hostname 猪毛pc came back as mojibake under UTF-8 (2026-12-18): on a CJK
    code page PowerShell writes, and native output is decoded, in that code page."""
    assert executor.output_code_page("auto", 936) == 936
    assert executor.output_code_page("auto", 437) is None          # Western Windows: UTF-8
    assert executor.output_code_page("utf8", 936) is None
    assert executor.output_code_page("oem", 437) == 437
    argv = executor.powershell_argv("hostname", 936)
    assert "GetEncoding(936)" in argv[-1] and "UTF8" not in argv[-1]
    gbk = "猪毛pc\n".encode("gbk") + "✓ ok\n".encode("utf-8")
    assert executor.decode_output(gbk, 936) == "猪毛pc\n✓ ok\n"
    out, cut = clip_output("猪毛pc\r\n".encode("gbk"), code_page=936)
    assert out == "猪毛pc\n" and not cut


@pytest.mark.parametrize("flags", [(True, False, False), (False, True, False),
                                   (False, False, True), (False, False, False)])
def test_every_listed_command_is_answered(flags):
    """device.guide was listed but 'unsupported' through code.run (2026-12-18)."""
    windows, desktop, android = flags
    e = Executor(windows=windows, desktop=desktop, android=android)
    special = {"system.run", "device.health", "device.diagnose", "code.run", "device.guide"} | executor._FILE_OPS
    assert [n for n in e.builtins if n not in e._handlers and n not in special] == []


def test_device_guide_through_code_run(monkeypatch):
    e = Executor(windows=False, desktop=False, android=False)
    out = e.run("code.run", {"code": "call('device.guide')['format']"})
    assert out["payload"]["value"] == "markdown"
    health = e.run("device.health", {})["payload"]
    assert "build" in health
