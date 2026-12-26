"""Android: screen.ocr / screen.find_image (droidvision), input.sequence and routine.*
(droidsteps), the owner's rules (droidguard) and custom commands (droidcustom), with a
fake app bridge. The Kotlin side (Vision.kt, RulesActivity.kt) is checked at the source."""
import json
import struct
import threading
import zlib
from pathlib import Path

import pytest

from musegadget import host, triggers
from musegadget.executor import Executor
from musegadget.platforms.android import (droid, droidcmds, droidcustom, droidguard, droidsteps,
                                          droidtrig, droidvision)
from musegadget.platforms.android.droid import DroidError
from musegadget.raw_input import InputError
from musegadget.triggers import TriggerError

HUB = Path(__file__).resolve().parents[1] / "android/app/src/main/java/com/musegadget/hub"
APP = "com.example.notes"
BANK = "com.example.bank"


def window(package, wid=1, active=True, kind="app", bounds=(0, 0, 1080, 2400), layer=1):
    return {"id": wid, "type": kind, "package": package, "title": package, "bounds": list(bounds),
            "layer": layer, "active": active}


class FakeBridge:
    def __init__(self):
        self.calls = []
        self.front = APP
        self.answers = {}

    def __call__(self, op, args):
        if op == "windows" and "windows" not in self.answers:
            return {"windows": [window(self.front)] if self.front else []}
        self.calls.append((op, args))
        answer = self.answers.get(op, {"done": True})
        return answer(args) if callable(answer) else answer


@pytest.fixture
def bridge(monkeypatch, state):
    monkeypatch.setattr(host, "WINDOWS", False)
    monkeypatch.setattr(host, "ANDROID", True)
    monkeypatch.setattr(droidcmds, "START_POLL_S", 0)
    fake = FakeBridge()
    droid.use(fake)
    droidcmds.TARGET.clear()
    droidguard.forget_cache()
    yield fake
    droid.use(None)
    droidcmds.TARGET.clear()
    droidguard.forget_cache()
    triggers.stop({"all": True}, reason="shutdown")


def ops(bridge, name):
    return [args for op, args in bridge.calls if op == name]


def ocr_answer(*lines, area=(0, 0, 1080, 2400)):
    return {"lines": [{"text": t, "bounds": list(b), "confidence": c, "words": w}
                      for t, b, c, w in lines],
            "area": {"x": area[0], "y": area[1], "width": area[2], "height": area[3]},
            "capture_ms": 5, "ocr_ms": 40, "engine": "mlkit-chinese"}


def png(path: Path, width=8, height=6):
    """A tiny valid PNG (gray gradient) without Pillow."""
    rows = b"".join(b"\x00" + bytes((x * 30 + y * 7) % 256 for x in range(width)) for y in range(height))
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))
    return path


# ---------------------------------------------------------------------------
# screen.ocr
# ---------------------------------------------------------------------------

def test_ocr_lines_have_the_desktop_shape(bridge):
    bridge.answers["ocr"] = ocr_answer(
        ("设置", (100, 300, 220, 350), 0.93, [{"text": "设置", "bounds": [100, 300, 220, 350], "confidence": 0.93}]),
        ("Wi-Fi 已连接", (100, 100, 400, 150), 0.88,
         [{"text": "Wi-Fi", "bounds": [100, 100, 220, 150], "confidence": 0.9},
          {"text": "已连接", "bounds": [240, 100, 400, 150], "confidence": 0.86}]))
    out = droidvision.screen_ocr({})
    assert [l["text"] for l in out["lines"]] == ["Wi-Fi 已连接", "设置"]     # reading order
    first = out["lines"][0]
    assert first["rect"] == {"left": 100, "top": 100, "width": 300, "height": 50}
    assert first["center"] == {"x": 250, "y": 125} and first["score"] == 0.88
    assert out["text"] == "Wi-Fi 已连接\n设置" and out["count"] == 2
    assert out["area"] == {"left": 0, "top": 0, "width": 1080, "height": 2400}
    assert out["engine"] == "mlkit-chinese" and "words" not in first
    assert ops(bridge, "ocr") == [{}]


def test_ocr_find_places_the_words_and_says_found(bridge):
    bridge.answers["ocr"] = ocr_answer(
        ("Wi-Fi 已连接", (100, 100, 400, 150), 0.88,
         [{"text": "Wi-Fi", "bounds": [100, 100, 220, 150], "confidence": 0.9},
          {"text": "已连接", "bounds": [240, 100, 400, 150], "confidence": 0.86}]))
    out = droidvision.screen_ocr({"text": "已连接", "words": True})
    assert out["found"] is True and len(out["lines"]) == 1
    assert out["lines"][0]["match"]["center"] == {"x": 320, "y": 125}
    assert len(out["lines"][0]["words"]) == 2
    miss = droidvision.screen_ocr({"find": "已连按"})          # one character misread
    assert miss["found"] is False and miss.get("fuzzy") and miss["lines"][0]["edits"] == 1
    assert miss["lines"][0]["read_as"].startswith("已连")       # desktop ocr.locate_near's pick
    none = droidvision.screen_ocr({"find": "蓝牙", "fuzzy": False})
    assert none["found"] is False and none["lines"] == []


def test_ocr_area_region_and_zoom(bridge):
    bridge.answers["ocr"] = ocr_answer(area=(10, 20, 200, 100))
    droidvision.screen_ocr({"x": 10, "y": 20, "width": 200, "height": 100})
    assert ops(bridge, "ocr")[-1] == {"area": {"x": 10, "y": 20, "width": 200, "height": 100}, "zoom": 2.0}
    droidvision.screen_ocr({"region": "0,0,1000,800", "zoom": 1.5})
    assert ops(bridge, "ocr")[-1] == {"area": {"x": 0, "y": 0, "width": 1000, "height": 800}, "zoom": 1.5}
    bridge.answers["info"] = {"screen": {"width": 1080, "height": 2560}}
    droidvision.screen_ocr({"fast": True})
    assert ops(bridge, "ocr")[-1] == {"zoom": 0.5}
    with pytest.raises(DroidError, match="region or x/y/width/height"):
        droidvision.screen_ocr({"region": "0,0,10,10", "x": 1, "y": 1, "width": 1, "height": 1})
    with pytest.raises(DroidError, match="needs x, y, width and height"):
        droidvision.screen_ocr({"x": 1})
    with pytest.raises(DroidError, match="find or text"):
        droidvision.screen_ocr({"find": "a", "text": "b"})


def test_ocr_app_errors_pass_through(bridge):
    bridge.answers["ocr"] = {"error": "screen.ocr needs a screenshot: Android 11+ through accessibility"}
    with pytest.raises(DroidError, match="Android 11"):
        droidvision.screen_ocr({})


# ---------------------------------------------------------------------------
# screen.find_image
# ---------------------------------------------------------------------------

def found(*matches, template=(40, 30)):
    return {"matches": [{"x": x, "y": y, "width": w, "height": h, "score": s, "scale": sc}
                        for x, y, w, h, s, sc in matches],
            "template": {"width": template[0], "height": template[1]},
            "area": {"x": 0, "y": 0, "width": 1080, "height": 2400}, "capture_ms": 3, "match_ms": 80,
            "engine": "ncc"}


def test_find_image_by_saved_name(bridge, state):
    png(state / "templates" / "发送.png", 40, 30)
    bridge.answers["find_image"] = found((500, 600, 40, 30, 0.97, 1.0), (10, 20, 40, 30, 0.9, 1.0))
    out = droidvision.find_image({"template": "发送", "max_matches": 2, "threshold": 0.9})
    request = ops(bridge, "find_image")[0]
    assert request["template_path"].endswith("templates/发送.png")
    assert request["threshold"] == 0.9 and request["max"] == 2 and request["scales"][0] == 1.0
    assert len(request["scales"]) == 8          # its own size, then the display scales
    assert out["count"] == 2 and out["found"] and out["more"]
    assert out["matches"][0] == {"rect": {"left": 500, "top": 600, "width": 40, "height": 30},
                                 "center": {"x": 520, "y": 615}, "score": 0.97, "scale": 1.0}
    assert out["template"] == {"name": "发送", "width": 40, "height": 30}


def test_find_image_cut_save_list_delete(bridge, state):
    bridge.answers["find_image"] = found()
    out = droidvision.find_image({"template_rect": {"x": 5, "y": 6, "width": 50, "height": 40},
                                  "save_as": "图标", "scale": 1.5})
    request = ops(bridge, "find_image")[0]
    assert request["template_rect"] == {"x": 5, "y": 6, "width": 50, "height": 40}
    assert request["save_path"].endswith("templates/图标.png") and request["scales"] == [1.5]
    assert out["saved_as"] == "图标" and out["found"] is False and out["count"] == 0
    png(state / "templates" / "图标.png", 50, 40)
    png(state / "templates" / ".trigger-x.png")             # a trigger's own cut: not listed
    assert droidvision.find_image({"list": True}) == {"templates": [{"name": "图标", "width": 50, "height": 40}]}
    assert droidvision.find_image({"delete": "图标"}) == {"deleted": "图标"}
    with pytest.raises(DroidError, match="no saved template"):
        droidvision.find_image({"delete": "图标"})


@pytest.mark.parametrize("params, error", [
    ({}, "give template"),
    ({"template": "nope"}, "no saved template or picture file"),
    ({"template": "a", "template_rect": {"x": 0, "y": 0, "width": 9, "height": 9}}, "not both"),
    ({"template": "a", "save_as": "b"}, "save_as keeps"),
    ({"template_rect": {"x": 0, "y": 0, "width": 0, "height": 9}}, "positive"),
    ({"template_rect": {"x": -5, "y": 0, "width": 9, "height": 9}}, "on the screen"),
    ({"template_rect": {"x": 0, "y": 0, "width": 9, "height": 9}, "save_as": "../x"}, "save_as must be"),
    ({"template": "a", "threshold": 2}, "threshold"),
    ({"template": "a", "scale": 9}, "scale"),
])
def test_find_image_bad_params(bridge, params, error):
    with pytest.raises(DroidError, match=error):
        droidvision.find_image(params)
    assert not ops(bridge, "find_image")


def test_png_size_reads_the_header(tmp_path):
    assert droidvision.png_size(png(tmp_path / "a.png", 13, 7)) == (13, 7)
    (tmp_path / "b.png").write_bytes(b"not a png")
    assert droidvision.png_size(tmp_path / "b.png") is None


# ---------------------------------------------------------------------------
# text / image conditions: triggers, expect, ui.wait
# ---------------------------------------------------------------------------

def test_text_trigger_taps_what_ocr_found(bridge):
    lines = []
    bridge.answers["ocr"] = lambda a: ocr_answer(*lines)
    trigger = triggers.build({"when": "text", "text": "允许", "steps": [{"do": "tap"}],
                              "max_fires": 1, "interval_ms": 350, "x": 0, "y": 1000, "width": 1080, "height": 800})
    assert trigger.interval_s == 0.35
    assert not trigger.condition.check()[0]
    assert ops(bridge, "ocr")[-1] == {"area": {"x": 0, "y": 1000, "width": 1080, "height": 800}}
    lines.append(("始终允许", (300, 1500, 500, 1560), 0.9, []))
    triggers._launch(trigger)
    trigger.thread.join(3)
    assert trigger.state == "done" and trigger.fires == 1
    tap = ops(bridge, "gesture")[0]["strokes"][0]["points"]
    assert tap == [[450, 1530]]       # the words "允许" within the line, from its share of the box


def test_image_trigger_cuts_once_and_cleans_up(bridge, state):
    bridge.answers["find_image"] = lambda a: found((100, 200, 40, 30, 0.95, 1.0)) if "template_path" in a else found()
    cond = droidtrig.make_condition({"when": "image", "template_rect": {"x": 1, "y": 2, "width": 40, "height": 30},
                                     "threshold": 0.9})
    cut = ops(bridge, "find_image")[0]
    temp = Path(cut["save_path"])
    assert temp.name.startswith(".trigger-") and cut["template_rect"]["width"] == 40
    temp.write_bytes(b"x")              # the app wrote it
    hit, point, detail = cond.check()
    assert hit and point == (120, 215) and detail["score"] == 0.95
    assert ops(bridge, "find_image")[-1]["template_path"] == str(temp)
    cond.close()
    assert not temp.exists()


def test_image_condition_needs_a_template(bridge):
    with pytest.raises(TriggerError, match="no saved template"):
        droidtrig.make_condition({"when": "image", "template": "missing"})
    with pytest.raises(TriggerError, match="image needs template"):
        droidtrig.make_condition({"when": "image"})


# ---------------------------------------------------------------------------
# input.sequence on the phone
# ---------------------------------------------------------------------------

def test_sequence_runs_every_phone_step(bridge):
    bridge.answers["center"] = {"x": 70, "y": 80, "snapshot": 3}
    bridge.answers["launch"] = {"opened": APP}
    bridge.answers["find"] = {"nodes": [{"ref": 9, "text": "保存", "bounds": [0, 0, 100, 50], "can": "click"}]}
    bridge.answers["act"] = {"done": True}
    out = droidsteps.run_sequence({"steps": [
        {"do": "launch", "package": APP},
        {"do": "tap", "x": 10, "y": 20, "repeat": 2, "gap_ms": 1},
        {"do": "long", "ref": 5},
        {"do": "swipe", "x": 500, "y": 1800, "end_x": 500, "end_y": 600, "duration_ms": 250},
        {"do": "type", "text": "你好"},
        {"do": "key", "keys": "enter"},
        {"do": "wait", "ms": 1},
        {"do": "act", "find_text": "保存"},
    ]})
    assert out["completed"] is True and out["actions"] == 9 and out["steps"] == 8
    assert [e["do"] for e in out["timeline"]] == ["launch", "tap", "long", "swipe", "type", "key", "wait", "act"]
    gestures = ops(bridge, "gesture")
    assert gestures[0]["strokes"][0]["points"] == [[10, 20]]
    assert gestures[2]["strokes"][0]["points"] == [[70, 80]] and gestures[2]["strokes"][0]["duration_ms"] == 800
    assert gestures[3]["strokes"][0]["points"] == [[500, 1800], [500, 600]]
    assert ops(bridge, "center")[0] == {"ref": 5}
    assert ops(bridge, "type") == [{"text": "你好"}] and ops(bridge, "key") == [{"key": "enter"}]
    assert ops(bridge, "act")[0]["ref"] == 9 and ops(bridge, "launch")[0]["package"] == APP


def test_sequence_taps_where_ocr_found_the_text(bridge):
    bridge.answers["ocr"] = ocr_answer(("登录", (400, 900, 600, 960), 0.9, []))
    out = droidsteps.run_sequence({"steps": [
        {"do": "tap", "expect": {"when": "text", "text": "登录", "timeout_ms": 1000}}]})
    assert out["completed"] and out["timeline"][0]["expect"]["line"] == "登录"
    assert ops(bridge, "gesture")[0]["strokes"][0]["points"] == [[500, 930]]


def test_sequence_stops_where_expect_fails_and_reports(bridge):
    bridge.answers["find"] = {"nodes": []}
    out = droidsteps.run_sequence({"steps": [
        {"do": "tap", "x": 1, "y": 2},
        {"do": "tap", "expect": {"when": "element", "text": "确定", "timeout_ms": 0}},
        {"do": "key", "keys": "back"}]})
    assert out["completed"] is False and out["stopped_at"] == 1
    assert "expect element did not hold" in out["error"]
    assert out["actions"] == 1 and not ops(bridge, "key")


def test_sequence_window_step_runs_only_with_its_app_in_front(bridge):
    out = droidsteps.run_sequence({"steps": [{"do": "key", "keys": "enter", "window": "com.other"}]})
    assert out["completed"] is False and "no window of an app like 'com.other'" in out["error"]
    bridge.answers["windows"] = {"windows": [window(APP, 1), window("com.other", 2, active=False, layer=0)]}
    out = droidsteps.run_sequence({"steps": [{"do": "key", "keys": "enter", "window": "com.other"}]})
    assert out["completed"] is False and "is not in front" in out["error"]


@pytest.mark.parametrize("steps, error", [
    ([{"do": "click", "x": 1, "y": 1}], "do must be one of"),
    ([{"do": "tap"}], "needs x and y"),
    ([{"do": "tap", "x": 1, "y": 1, "ref": 3}], "not both"),
    ([{"do": "swipe", "x": 1, "y": 1}], "needs end_x"),
    ([{"do": "key", "keys": "f5"}], "keys must be one of"),
    ([{"do": "launch"}], "launch needs"),
    ([{"do": "act", "action": "click"}], "act needs ref or find_text"),
    ([{"do": "act", "find_text": "a", "action": "fly"}], "action must be one of"),
    ([{"do": "tap", "x": 1, "y": 1, "expect": {"when": "process"}}], "expect.when must be one of"),
    ([{"do": "wait", "ms": 700_000}], "ms must be"),
    ([{"do": "tap", "x": 1, "y": 1, "button": "left"}], "does not take button"),
])
def test_sequence_bad_steps(bridge, steps, error):
    with pytest.raises(InputError, match=error):
        droidsteps.run_sequence({"steps": steps})
    assert not ops(bridge, "gesture")


def test_sequence_refuses_observe(bridge):
    with pytest.raises(InputError, match="observe is not available"):
        droidsteps.run_sequence({"steps": [{"do": "wait", "ms": 1}], "observe": {}})


def test_trigger_steps_are_the_sequence_steps(bridge):
    steps = droidtrig.parse_steps([{"do": "launch", "package": APP}, {"do": "tap"}])
    assert steps[1]["point"] is None            # a trigger acts on its matched point
    bridge.answers["launch"] = {"opened": APP}
    sent = droidtrig.Runner().run(steps, (5, 6), threading.Event())
    assert sent == 2 and ops(bridge, "gesture")[0]["strokes"][0]["points"] == [[5, 6]]
    with pytest.raises(TriggerError, match="do must be one of"):
        droidtrig.parse_steps([{"do": "click"}])


# ---------------------------------------------------------------------------
# routine.* on the phone
# ---------------------------------------------------------------------------

def test_routines_save_run_list_delete_on_the_phone(bridge, state):
    ex = Executor(windows=False, android=True)
    saved = ex.run("routine.save", {"name": "发消息", "description": "type and send",
                                    "steps": [{"do": "type", "text": "{{msg}}"}, {"do": "key", "keys": "enter"}]})
    assert saved["ok"], saved
    assert saved["payload"]["placeholders"] == ["msg"]
    ran = ex.run("routine.run", {"name": "发消息", "vars": {"msg": "晚上好"}})
    assert ran["ok"] and ran["payload"]["completed"] and ran["payload"]["routine"]["runs"] == 1
    assert ops(bridge, "type") == [{"text": "晚上好"}]
    listed = ex.run("routine.list", {})["payload"]
    assert listed["routines"][0]["name"] == "发消息" and listed["routines"][0]["last_ok"] is True
    bad = ex.run("routine.save", {"name": "x", "steps": [{"do": "click", "x": 1, "y": 1}]})
    assert not bad["ok"] and "do must be one of" in bad["error"]
    assert ex.run("routine.delete", {"name": "发消息"})["ok"]


# ---------------------------------------------------------------------------
# 拦截规则
# ---------------------------------------------------------------------------

def rules(state, data):
    (state).mkdir(parents=True, exist_ok=True)
    (state / droidguard.FILE_NAME).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    droidguard.forget_cache()


def test_blocked_app_cannot_be_opened_or_touched(bridge, state):
    rules(state, {"blocked_apps": [BANK]})
    ex = Executor(windows=False, android=True, guard=droidguard.RuleGuard(state))
    out = ex.run("app.start", {"package": BANK})
    assert not out["ok"] and "com.example.bank is a blocked app" in out["error"]
    bridge.answers["apps"] = {"apps": [{"package": BANK, "label": "银行"}]}
    assert "blocked app" in ex.run("app.start", {"name": "银行"})["error"]
    assert ex.run("app.start", {"package": APP})["ok"]
    bridge.front = BANK
    out = ex.run("input.touch", {"x": 10, "y": 10, "check_foreground": False})
    assert not out["ok"] and "is in front (a blocked app)" in out["error"]
    assert "blocked app" in ex.run("input.keyboard", {"text": "123456"})["error"]
    assert ex.run("input.keyboard", {"keys": "home"})["ok"]          # leaving it is fine
    assert ex.run("screen.ocr", {}) is not None                       # reading is not input
    assert not ops(bridge, "gesture") and not ops(bridge, "type")


def test_blocked_app_holds_for_sequence_and_trigger_steps(bridge, state):
    rules(state, {"blocked_apps": [BANK]})
    bridge.front = BANK
    out = droidsteps.run_sequence({"steps": [{"do": "tap", "x": 5, "y": 5}]})
    assert out["completed"] is False and "blocked app" in out["error"]
    steps = droidtrig.parse_steps([{"do": "tap"}])
    with pytest.raises(TriggerError, match="blocked app"):
        droidtrig.Runner().run(steps, (1, 1), threading.Event())
    bridge.front = APP
    bridge.answers["windows"] = {"windows": [window(APP, 1, bounds=(0, 0, 1080, 1200)),
                                             window(BANK, 2, active=False, bounds=(0, 1200, 1080, 2400))]}
    out = droidsteps.run_sequence({"steps": [{"do": "tap", "x": 5, "y": 1500}]})
    assert "the point is on com.example.bank" in out["error"]
    assert not ops(bridge, "gesture")


def test_rules_contains_paths_deletes_and_front_app(bridge, state, tmp_path):
    photo = tmp_path / "DCIM" / "a.jpg"
    photo.parent.mkdir()
    photo.write_bytes(b"jpg")
    rules(state, {"rules": [
        {"commands": ["system.run", "code.run"], "contains": ["reboot"], "reason": "不允许重启"},
        {"deletes_in": [str(photo.parent)]},
        {"commands": ["file.read"], "path": ["/sdcard/Private"]},
        {"commands": ["screen.*"], "when_app": ["com.android.settings"]},
    ]})
    guard = droidguard.RuleGuard(state)
    assert guard.check("system.run", {"command": "sleep 1; REBOOT"}) == "refused by the owner's rules: 不允许重启"
    assert "not allowed" in guard.check("system.run", {"command": f"rm -f {photo}"})
    assert guard.check("system.run", {"command": f"ls {photo.parent}"}) == ""
    assert guard.check("code.run", {"code": f"import os; os.remove({str(photo)!r})"})
    assert guard.check("file.write", {"path": str(photo), "text": "x"})             # replaces a photo
    assert guard.check("file.write", {"path": str(photo.parent / "new.jpg"), "text": "x"}) == ""
    assert guard.check("file.read", {"path": "/storage/emulated/0/Private/x.txt"})   # /sdcard alias
    assert guard.check("file.read", {"path": "/sdcard/Public/x.txt"}) == ""
    assert guard.check("screen.capture", {}) == ""
    bridge.front = "com.android.settings"
    assert "while com.android.settings is in front" in guard.check("screen.capture", {})
    assert guard.check("device.health", {}) == ""


def test_broken_rules_refuse_until_fixed_and_reload(bridge, state):
    (state).mkdir(parents=True, exist_ok=True)
    (state / droidguard.FILE_NAME).write_text("{not json", encoding="utf-8")
    droidguard.forget_cache()
    ex = Executor(windows=False, android=True, guard=droidguard.RuleGuard(state))
    out = ex.run("clipboard.get", {})
    assert not out["ok"] and "guard-rules.json is broken" in out["error"]
    assert ex.run("device.health", {})["ok"]
    assert droidguard.save_text('{"rules": [{"commands": ["clipboard.get"]}]}', state)["saved"]
    assert "clipboard.get is not allowed" in ex.run("clipboard.get", {})["error"]
    assert droidguard.save_text("", state)["saved"]            # no rules: the file goes
    assert not (state / droidguard.FILE_NAME).exists()
    bridge.answers["clipboard_get"] = {"text": "hi"}
    assert ex.run("clipboard.get", {})["ok"]


@pytest.mark.parametrize("text, error", [
    ("[]", "JSON object"),
    ('{"block": []}', "unknown keys"),
    ('{"blocked_apps": "com.x"}', None),
    ('{"blocked_apps": ["bad pkg!"]}', "not valid"),
    ('{"rules": [{}]}', "matches nothing"),
    ('{"rules": [{"regex": "("}]}', "regex"),
    ('{"rules": [{"path": ["sdcard"]}]}', "absolute path"),
    ('{"rules": [{"commands": ["system.run"], "colour": 1}]}', "unknown keys"),
    ("{oops", "not valid JSON"),
])
def test_rule_file_validation(state, text, error):
    out = droidguard.save_text(text, state)
    if error is None:
        assert out.get("saved") and out["blocked_apps"] == ["com.x"]
    else:
        assert error in out["error"]


def test_app_picker_keeps_the_advanced_rules(state):
    droidguard.save_text('{"rules": [{"commands": ["system.run"], "contains": ["rm"]}]}', state)
    out = droidguard.set_blocked_apps(json.dumps([BANK, "com.tencent.mm"]), state)
    assert out["saved"] and out["rules"] == 1
    shown = droidguard.read_for_app(state)
    assert shown["blocked_apps"] == [BANK, "com.tencent.mm"] and shown["rules"] == 1 and not shown["problem"]
    assert json.loads(shown["text"])["rules"][0]["contains"] == ["rm"]
    assert "blocked_apps" in json.loads(shown["example"])
    droidguard.set_blocked_apps("[]", state)
    assert "blocked_apps" not in json.loads(droidguard.read_for_app(state)["text"])


# ---------------------------------------------------------------------------
# 自定义命令
# ---------------------------------------------------------------------------

STEPS_COMMAND = {
    "description": "Type a note.",
    "required": {"text": {"type": "string", "description": "What to type."}},
    "optional": {"send": {"type": "boolean", "description": "Press enter."}},
    "steps": [{"do": "launch", "package": APP}, {"do": "type", "text": "{{text}}"}],
}


def test_steps_command_loads_and_runs_through_the_executor(bridge, state):
    assert droidcustom.save("notes.type", json.dumps(STEPS_COMMAND), state)["kind"] == "steps"
    assert droidcustom.save("tools.backup", json.dumps(
        {"description": "Back up.", "exec": ["/system/bin/sh", "/sdcard/backup.sh"]}), state)["kind"] == "exec"
    loaded = droidcustom.load(droidcustom.folder(state))
    assert [c.name for c in loaded] == ["notes.type", "tools.backup"]
    bridge.answers["launch"] = {"opened": APP}
    ex = Executor(windows=False, android=True, drop_ins=loaded)
    specs = ex.specs(node_id="gadget-abcdef", display_name="phone")
    assert specs["notes.type"]["required"] == STEPS_COMMAND["required"]
    out = ex.run("notes.type", {"text": "买牛奶"})
    assert out["ok"], out
    assert out["payload"]["completed"] and out["payload"]["command"] == "notes.type"
    assert ops(bridge, "type") == [{"text": "买牛奶"}]
    assert "text is required" in ex.run("notes.type", {})["error"]


def test_steps_command_checks_and_folder_listing(state):
    bad = dict(STEPS_COMMAND, steps=[{"do": "type", "text": "{{who}}"}])
    assert "{{who}} but it is not a declared parameter" in droidcustom.save("a.b", json.dumps(bad), state)["error"]
    assert "do must be one of" in droidcustom.save(
        "a.b", json.dumps(dict(STEPS_COMMAND, steps=[{"do": "click"}])), state)["error"]
    assert "reserved" in droidcustom.save("input.mine", json.dumps(STEPS_COMMAND), state)["error"]
    assert "exec or steps" in droidcustom.save(
        "a.b", json.dumps(dict(STEPS_COMMAND, exec=["/system/bin/sh"])), state)["error"]
    droidcustom.save("a.ok", json.dumps(STEPS_COMMAND), state)
    (droidcustom.folder(state) / "broken.thing.json").write_text("{", encoding="utf-8")
    shown = droidcustom.for_app(state)
    assert [c["name"] for c in shown["commands"]] == ["a.ok", "broken.thing"]
    assert shown["commands"][0]["kind"] == "steps" and "not valid JSON" in shown["commands"][1]["problem"]
    assert json.loads(shown["example"])["steps"]
    assert droidcustom.read("a.ok", state)["text"].startswith("{")
    assert droidcustom.delete("a.ok", state) == {"deleted": "a.ok"}
    assert "no command" in droidcustom.delete("../x", state)["error"]


def test_android_specs_and_handlers_cover_the_new_commands():
    from musegadget import executor
    specs = executor.command_specs(False, android=True)
    handlers = executor.handlers(False, android=True)
    for name in ("screen.ocr", "screen.find_image", "input.sequence", "routine.save", "routine.run",
                 "routine.list", "routine.delete"):
        assert name in specs and name in handlers
    assert "on the phone" in specs["routine.save"]["description"]
    assert "launch" in specs["input.sequence"]["description"]
    assert "text" in specs["trigger.start"]["required"]["when"]["description"]


# ---------------------------------------------------------------------------
# Kotlin, at the source
# ---------------------------------------------------------------------------

def test_kotlin_bridge_routes_vision_and_bundles_the_chinese_model():
    bridge = (HUB / "Bridge.kt").read_text(encoding="utf-8")
    for op in ('"ocr" -> Vision.ocr(a, ::frame)', '"find_image" -> Vision.findImage(a, ::frame)',
               '"image_size" -> Vision.imageSize(a)'):
        assert op in bridge
    vision = (HUB / "Vision.kt").read_text(encoding="utf-8")
    assert "ChineseTextRecognizerOptions" in vision and "Tasks.await" in vision
    gradle = (HUB.parents[5] / "build.gradle.kts").read_text(encoding="utf-8")
    assert 'implementation("com.google.mlkit:text-recognition-chinese:' in gradle
    assert "play-services-mlkit" not in gradle          # bundled: no download, no Google Play


def test_kotlin_rules_screen_uses_the_python_entry_points():
    from musegadget.platforms.android import droidapp
    src = (HUB / "RulesActivity.kt").read_text(encoding="utf-8")
    for name in ("guard_rules", "guard_save", "guard_set_blocked_apps", "custom_commands",
                 "custom_command_save", "custom_command_delete", "custom_command_read"):
        assert f'"{name}"' in src and callable(getattr(droidapp, name))
    manifest = (HUB.parents[3] / "AndroidManifest.xml").read_text(encoding="utf-8")
    assert 'android:name=".RulesActivity"' in manifest
