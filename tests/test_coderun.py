"""code.run: snippets with every command at hand, and the screen marks."""

import time

import pytest

from musegadget import coderun, executor, marks


def runtime(answers=None, released=()):
    calls = []

    def call(command, params):
        calls.append((command, params))
        return (answers or {}).get(command, {"ok": True, "payload": {"echo": params}})
    rt = coderun.Runtime(call, lambda: list(released))
    return rt, calls


def test_print_value_and_persistent_names():
    rt, _ = runtime()
    out = rt.run({"code": "x = 2\nprint('hi', x)\nx * 21"})
    assert out["completed"] and out["stdout"] == "hi 2\n" and out["value"] == 42
    assert rt.run({"code": "x + 1"})["value"] == 3
    assert "error" in rt.run({"code": "x", "reset": True})


def test_call_runs_commands_and_raises_on_errors():
    rt, calls = runtime({"ui.find": {"ok": False, "error": "no window"}})
    out = rt.run({"code": "r = call('input.keyboard', keys='enter')\nr['echo']"})
    assert out["value"] == {"keys": "enter"} and calls[0][0] == "input.keyboard"
    out = rt.run({"code": "try:\n    call('ui.find', {'name': 'OK'})\nexcept CommandFailed as e:\n    print(e)"})
    assert out["stdout"] == "ui.find: no window\n" and out["completed"]


def test_loop_until_a_condition():
    seen = iter([[], [], [{"ref": 3}]])
    rt = coderun.Runtime(lambda c, p: {"ok": True, "payload": {"matches": next(seen)}})
    out = rt.run({"code": "n = 0\nwhile not call('ui.find', name='Done')['matches']:\n    n += 1\nn"})
    assert out["value"] == 2


def test_timeout_stops_a_busy_loop_and_releases_keys():
    rt, _ = runtime(released=["ctrl"])
    started = time.monotonic()
    out = rt.run({"code": "while True:\n    pass", "timeout_ms": 200})
    assert time.monotonic() - started < 3
    assert not out["completed"] and "RunStopped" in out["error"] and out["released"] == ["ctrl"]
    out = rt.run({"code": "sleep(30)", "timeout_ms": 150})
    assert not out["completed"] and "stopped after" in out["error"]


def test_errors_keep_stdout_and_name_the_line():
    rt, _ = runtime()
    out = rt.run({"code": "print('before')\n1/0"})
    assert out["stdout"] == "before\n" and "ZeroDivisionError" in out["error"] and "line 2" in out["error"]
    assert rt.run({"code": "raise SystemExit"})["completed"] is False
    with pytest.raises(coderun.CodeError, match="syntax error line 1"):
        rt.run({"code": "def ("})
    with pytest.raises(coderun.CodeError):
        rt.run({"code": "  "})


def test_long_output_is_cut_and_values_fall_back_to_repr():
    rt, _ = runtime()
    out = rt.run({"code": "print('x' * 30000)\nobject()"})
    assert len(out["stdout"]) == coderun.MAX_STDOUT_CHARS and out["stdout_truncated"]
    assert out["value"].startswith("<object object")


def test_executor_routes_code_run_through_the_guard(tmp_path, monkeypatch):
    ex = executor.Executor(home=str(tmp_path))
    out = ex.run("code.run", {"code": "call('device.health')['platform'] != ''"})
    assert out["ok"] and out["payload"]["value"] is True and "duration_ms" in out["payload"]
    monkeypatch.setattr(ex, "check_guard", lambda c, p: "refused: no" if c == "device.health" else "")
    out = ex.run("code.run", {"code": "call('device.health')"})
    assert "CommandFailed: device.health: refused: no" in out["payload"]["error"]
    assert "code.run" in executor.command_specs(True) and "code.run" in executor.command_specs(False)


def test_marks_pick_and_draw():
    from PIL import Image
    rect = {"left": 100, "top": 100, "width": 200, "height": 100}

    def entry(ref, ctype, x, y, enabled=True, actions=("click", "focus")):
        return {"ref": ref, "name": f"n{ref}", "control_type": ctype, "enabled": enabled,
                "actions": list(actions), "rect": {"left": x - 10, "top": y - 5, "width": 20, "height": 10},
                "center": {"x": x, "y": y}}
    entries = [entry(1, "Button", 150, 150), entry(2, "Text", 160, 150),
               entry(3, "Pane", 170, 150, actions=("click", "focus", "scroll")),
               entry(4, "Button", 50, 50), entry(5, "Edit", 200, 150, enabled=False)]
    chosen = marks.pick(entries, rect)
    assert [e["ref"] for e in chosen] == [1, 3]
    image = Image.new("RGB", (200, 100), (0, 0, 0))
    legend = marks.draw(image, rect, chosen)
    assert legend == [{"ref": 1, "name": "n1", "control_type": "Button"},
                      {"ref": 3, "name": "n3", "control_type": "Pane"}]
    assert image.getpixel((40, 50)) == marks.COLOR      # left edge of ref 1's box


def test_call_passes_a_commands_own_command_parameter():
    """system.run takes `command`; it must not clash with call()'s first argument."""
    rt, calls = runtime()
    out = rt.run({"code": "call('system.run', command='dir', params='x')['echo']"})
    assert out["value"] == {"command": "dir", "params": "x"} and calls[0][0] == "system.run"


def test_runs_say_which_variables_carry_over():
    rt, _ = runtime()
    first = rt.run({"code": "a = 1\nimport os"})
    assert first["kept"] == ["a", "os"] and "carried_over" not in first
    second = rt.run({"code": "b = a + 1", "keep": False})
    assert second["carried_over"] == ["a", "os"] and second["kept"] == []
    assert "error" in rt.run({"code": "a"})
