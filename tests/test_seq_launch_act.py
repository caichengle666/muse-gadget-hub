"""launch / act steps in input.sequence on every platform (2027-01-03): the desktops'
(sequence.py), Android's (droidsteps) and the iPhone's (SeqSteps.swift) use the same
param names and wording."""
from pathlib import Path

import pytest

from musegadget import sequence
from musegadget.platforms.android import droidsteps
from musegadget.raw_input import InputError

ROOT = Path(__file__).resolve().parent.parent
SWIFT = ROOT / "ios" / "App" / "Sources"


def _err(fn, steps):
    with pytest.raises(InputError) as info:
        fn(steps)
    return str(info.value)


# -- desktop parser -----------------------------------------------------------

def test_desktop_parses_launch_and_act():
    steps = sequence.parse_steps([
        {"do": "launch", "name": "gedit"},
        {"do": "act", "find_text": "Search", "action": "set_text", "text": "bluetooth"},
        {"do": "click", "expect": {"when": "window", "window": "gedit", "timeout_ms": 100}},
    ])
    assert steps[0]["app"] == {"name": "gedit"}
    assert steps[1]["act"] == {"action": "set_text", "find_text": "Search", "text": "bluetooth"}
    sequence.close_steps(steps)


def test_desktop_launch_uri_args_wait():
    step = sequence.parse_steps([{"do": "launch", "uri": "https://example.com", "wait_ms": 500}])[0]
    assert step["app"] == {"name": "https://example.com", "wait_ms": 500}
    step = sequence.parse_steps([{"do": "launch", "name": "gedit", "args": "/tmp/a.txt"}])[0]
    assert step["app"]["args"] == "/tmp/a.txt"


@pytest.mark.parametrize("steps, want", [
    ([{"do": "launch"}], "step 0: launch needs name or uri (text)"),
    ([{"do": "launch", "name": 3}], "step 0: launch needs name or uri (text)"),
    ([{"do": "launch", "name": "a", "uri": "b"}], "step 0: give name or uri, not both"),
    ([{"do": "launch", "package": "com.x"}], "step 0: launch does not take package"),
    ([{"do": "act"}], "step 0: act needs ref or find_text (one of them)"),
    ([{"do": "act", "ref": 2, "find_text": "a"}], "step 0: act needs ref or find_text (one of them)"),
    ([{"do": "act", "find_text": "a", "action": "set_text"}], "step 0: set_text needs text"),
    ([{"do": "act", "find_text": "a", "action": "fly"}], "step 0: action must be one of"),
    ([{"do": "act", "find_text": "a", "role": 5}], "step 0: role must be text"),
])
def test_desktop_wording(steps, want):
    assert _err(sequence.parse_steps, steps).startswith(want)


def test_android_wording_matches_desktop_for_act():
    for steps in ([{"do": "act"}], [{"do": "act", "find_text": "a", "action": "set_text"}]):
        assert _err(droidsteps.parse_steps, steps) == _err(sequence.parse_steps, steps)


# -- desktop runner -----------------------------------------------------------

class _Runner(sequence.Runner):
    pass


def _runner(calls, fail=None):
    def launch(params):
        calls.append(("app.start", params))
        if fail == "launch":
            from musegadget import apps
            raise apps.AppError("no such program")
        return {}

    def act(params):
        calls.append(("ui.act", params))
        if fail == "act":
            from musegadget.platforms.linux.xsession import XError
            raise XError("no visible element with text Search")
        return {}
    return _Runner(send=lambda _e: None, send_mouse=lambda *a, **k: calls.append(("mouse", a)),
                   sleep=lambda _s: None, launch=launch, act=act, check_window=lambda _w: None)


def test_runner_runs_launch_then_act(monkeypatch):
    monkeypatch.setattr(sequence, "STEP_GUARD", None)
    calls = []
    runner = _runner(calls)
    steps = sequence.parse_steps([{"do": "launch", "name": "gedit"},
                                  {"do": "act", "find_text": "Search", "action": "click"}])
    runner.run(steps)
    assert calls == [("app.start", {"name": "gedit"}), ("ui.act", {"action": "click", "find_text": "Search"})]
    assert [o["outcome"] for o in runner.outcomes] == ["done", "done"]


def test_runner_stops_at_failing_step_with_index(monkeypatch):
    monkeypatch.setattr(sequence, "STEP_GUARD", None)
    calls = []
    result = sequence.run_sequence({"steps": [{"do": "launch", "name": "gedit"},
                                              {"do": "act", "find_text": "Search"},
                                              {"do": "click", "x": 1, "y": 1}]},
                                   runner=_runner(calls, fail="act"))
    assert result["completed"] is False and result["stopped_at"] == 1
    assert result["error"] == "step 1 (act): no visible element with text Search"
    assert [c[0] for c in calls] == ["app.start", "ui.act"]      # the click never ran


def test_guard_sees_launch_as_app_start(monkeypatch):
    seen = []
    monkeypatch.setattr(sequence, "STEP_GUARD",
                        lambda command, params: seen.append((command, params)) or
                        ("refused by the owner's guard: no games" if command == "app.start" else ""))
    calls = []
    result = sequence.run_sequence({"steps": [{"do": "launch", "name": "steam"}]}, runner=_runner(calls))
    assert result["completed"] is False
    assert "refused by the owner's guard" in result["error"]
    assert seen == [("app.start", {"name": "steam"})] and calls == []


def test_ui_act_params_per_platform(monkeypatch):
    act = {"action": "set_text", "find_text": "Search", "text": "x"}
    monkeypatch.setattr(sequence.host, "WINDOWS", True)
    monkeypatch.setattr(sequence.host, "MACOS", False)
    assert sequence.ui_act_params(act) == {"action": "set_value", "find_text": "Search", "value": "x"}
    monkeypatch.setattr(sequence.host, "WINDOWS", False)
    monkeypatch.setattr(sequence.host, "MACOS", True)
    assert sequence.ui_act_params(act) == {"action": "set_text", "name": "Search", "text": "x"}
    monkeypatch.setattr(sequence.host, "MACOS", False)
    assert sequence.ui_act_params(act) == act


def test_linux_and_mac_runners_route_app_steps():
    for path in ("musegadget/platforms/linux/xsteps.py", "musegadget/platforms/macos/msteps.py"):
        text = (ROOT / path).read_text(encoding="utf-8")
        assert "if kind in sequence.APP_KINDS:\n            self._app_step(step)" in text, path


# -- iPhone (Swift source; compiled and unit-tested in ios.yml's math tests) ----

def test_ios_steps_share_android_names_and_wording():
    seq = (SWIFT / "SeqSteps.swift").read_text(encoding="utf-8")
    for fragment in ('"launch": ["package", "name", "uri"]',
                     '"act": ["ref", "find_text", "role", "action", "text"]',
                     "launch needs package, name or uri (text)",
                     "act needs ref or find_text (one of them)",
                     "set_text needs text",
                     "does not take"):
        assert fragment in seq, fragment
    droid = (ROOT / "musegadget/platforms/android/droidsteps.py").read_text(encoding="utf-8")
    for fragment in ("launch needs package, name or uri (text)", "act needs ref or find_text (one of them)",
                     "set_text needs text", "no x/y and nothing matched to act on"):
        assert fragment in droid, fragment


def test_ios_run_step_launch_act_and_tap_at_expect():
    more = (SWIFT / "CommandsMore.swift").read_text(encoding="utf-8")
    start = more.index("static func runStep(")
    body = more[start:more.index("static func runSteps(", start)]
    assert 'case "launch":' in body and "launchStep(step)" in body
    assert 'case "act":' in body and "uiAct(p)" in body
    assert 'no x/y and nothing matched to act on' in body
    assert "SeqSteps.problem(steps, allowMatch: false)" in more       # input.sequence checks first
    assert "SeqSteps.problem(steps, allowMatch: true)" in more        # trigger.start too
    assert '"step \\(i) (\\(stepKind)): \\(text)"' in more                   # the error names the step


def test_ios_set_text_below_27_clears_with_xctest_not_hid():
    more = (SWIFT / "CommandsMore.swift").read_text(encoding="utf-8")
    start = more.index("static func uiAct(")
    body = more[start:more.index("static func uiWait(", start)]
    legacy = body[body.index("if XCTSession.path == .legacy {\n                // Below 27 CoreDevice HID"):]
    assert "MGXCT.typeText(text" in legacy and '"\\u{8}"' in legacy
    assert legacy.index("MGXCT.typeText") < legacy.index('Bridge.key(k)')   # HID only in the 27+ branch
    assert '"cleared_via"' in body


def test_ios_launch_waits_for_front_like_android():
    more = (SWIFT / "CommandsMore.swift").read_text(encoding="utf-8")
    body = more[more.index("static func launchStep("):]
    body = body[:body.index("\n    }\n")]
    assert "appStart(p)" in body and "activeBundle()" in body and '"target"' in body
    seq = (SWIFT / "SeqSteps.swift").read_text(encoding="utf-8")
    assert "startChecks = 10" in seq and "200_000_000" in seq
    droid = (ROOT / "musegadget/platforms/android/droidcmds.py").read_text(encoding="utf-8")
    assert "START_CHECKS = 10" in droid and "START_POLL_S = 0.2" in droid


def test_ios_capture_and_modern_path_untouched_by_steps():
    modern = (SWIFT / "XCTPathModern.swift").read_text(encoding="utf-8")
    assert "SeqSteps" not in modern and "launchStep" not in modern
    seq = (SWIFT / "SeqSteps.swift").read_text(encoding="utf-8")
    assert "_XCT_" not in seq and "MGXCT" not in seq
