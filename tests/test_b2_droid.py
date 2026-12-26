"""Batch 2, Android side: stale refs (stale_ok), ui.wait package / ocr_text,
ui.find include_offscreen, ui.act find_text."""
import pytest

from musegadget.platforms.android import droid, droidcmds
from musegadget.platforms.android.droid import DroidError
from musegadget.executor import Executor


class FakeBridge:
    def __init__(self):
        self.calls = []
        self.answers = {}

    def __call__(self, op, args):
        self.calls.append((op, args))
        answer = self.answers.get(op, {"ok": True})
        return answer(args) if callable(answer) else answer


@pytest.fixture
def bridge():
    fake = FakeBridge()
    fake.answers["windows"] = {"windows": []}
    droid.use(fake)
    yield fake
    droid.use(None)


def ops(bridge, name):
    return [args for op, args in bridge.calls if op == name]


# -- stale refs ---------------------------------------------------------------

def test_act_passes_stale_ok_only_when_asked(bridge):
    droidcmds.act({"ref": 3, "action": "click"})
    assert ops(bridge, "act")[-1] == {"ref": 3, "action": "click"}
    droidcmds.act({"ref": 3, "action": "click", "stale_ok": True})
    assert ops(bridge, "act")[-1]["stale_ok"] is True


def test_act_defaults_to_click_and_returns_snapshot(bridge):
    bridge.answers["act"] = {"done": True, "via": "accessibility", "ref": 3, "snapshot": 7}
    out = droidcmds.act({"ref": 3})
    assert ops(bridge, "act")[-1]["action"] == "click" and out["snapshot"] == 7


def test_stale_error_from_phone_reaches_caller(bridge):
    bridge.answers["act"] = {"error": 'ref 3 is stale (snapshot 2): text "确定"->"取消"; run ui.find again'}
    with pytest.raises(DroidError, match="ref 3 is stale"):
        droidcmds.act({"ref": 3, "action": "click"})


def test_touch_ref_goes_through_stale_check(bridge):
    bridge.answers["center"] = {"x": 10, "y": 20, "snapshot": 4}
    out = droidcmds.touch({"ref": 5, "check_foreground": False})
    assert ops(bridge, "center")[-1] == {"ref": 5}
    assert out["x"] == 10 and out["ref"] == 5 and out["snapshot"] == 4
    droidcmds.touch({"ref": 5, "stale_ok": True, "check_foreground": False})
    assert ops(bridge, "center")[-1] == {"ref": 5, "stale_ok": True}
    bridge.answers["center"] = {"error": "ref 5 is stale (snapshot 4): moved 40 px; run ui.find again"}
    with pytest.raises(DroidError, match="stale"):
        droidcmds.touch({"ref": 5, "check_foreground": False})
    assert len(ops(bridge, "gesture")) == 2      # the stale one never touched


def test_new_params_are_declared():
    specs = Executor(windows=False, android=True).specs(node_id="gadget-abcdef", display_name="p")
    assert {"find_text", "stale_ok", "role", "window", "ref", "action"} <= set(specs["ui.act"]["optional"])
    assert not specs["ui.act"]["required"]
    assert "stale_ok" in specs["input.touch"]["optional"]
    assert "include_offscreen" in specs["ui.find"]["optional"]
    assert "package" in specs["ui.wait"]["optional"]


def test_executor_passes_find_text_through(bridge):
    bridge.answers["find"] = {"nodes": [{"ref": 2, "text": "发送", "class": "Button"}], "snapshot": 1}
    result = Executor(windows=False, android=True).run("ui.act", {"find_text": "发送", "stale_ok": True})
    assert result["ok"], result
    assert ops(bridge, "act")[-1] == {"ref": 2, "action": "click", "stale_ok": True}


# -- include_offscreen ----------------------------------------------------------

def test_find_include_offscreen(bridge):
    bridge.answers["find"] = {"nodes": [{"ref": 1}], "snapshot": 1}
    droidcmds.find({"text": "x"})
    assert "include_offscreen" not in ops(bridge, "find")[-1]
    droidcmds.find({"text": "x", "include_offscreen": True})
    assert ops(bridge, "find")[-1]["include_offscreen"] is True


# -- find_text ------------------------------------------------------------------

def node(ref, text, offscreen=False, cls="TextView"):
    out = {"ref": ref, "text": text, "class": cls, "bounds": [0, ref * 10, 100, ref * 10 + 10]}
    if offscreen:
        out["offscreen"] = True
    return out


def test_find_text_one_visible_match_acts(bridge):
    bridge.answers["find"] = {"nodes": [node(1, "OK"), node(2, "Cancel OK", offscreen=True)]}
    out = droidcmds.act({"find_text": "ok"})
    query = ops(bridge, "find")[-1]
    assert query["any_text"] == "ok" and query["include_offscreen"] is True
    assert ops(bridge, "act")[-1]["ref"] == 1 and out["node"]["text"] == "OK"


def test_find_text_exact_match_wins(bridge):
    bridge.answers["find"] = {"nodes": [node(1, "Send later"), node(2, "Send"), node(3, "Resend")]}
    droidcmds.act({"find_text": "send", "action": "long_click"})
    assert ops(bridge, "act")[-1] == {"ref": 2, "action": "long_click"}


def test_find_text_none_visible(bridge):
    bridge.answers["find"] = {"nodes": [node(1, "OK", offscreen=True), node(2, "OK!", offscreen=True)]}
    with pytest.raises(DroidError, match="no visible element with text 'OK'; 2 matches are offscreen; scroll first"):
        droidcmds.act({"find_text": "OK"})
    bridge.answers["find"] = {"nodes": []}
    with pytest.raises(DroidError, match=r"no visible element with text 'OK'$"):
        droidcmds.act({"find_text": "OK"})
    assert not ops(bridge, "act")


def test_find_text_many_lists_candidates(bridge):
    bridge.answers["find"] = {"nodes": [node(i, f"Item {i}") for i in range(1, 8)]}
    with pytest.raises(DroidError) as exc:
        droidcmds.act({"find_text": "item"})
    msg = str(exc.value)
    assert msg.startswith("7 visible elements match 'item'")
    assert "ref 1 TextView 'Item 1' [0, 10, 100, 20]" in msg and "ref 5" in msg
    assert "ref 6" not in msg and "(+2 more)" in msg
    assert not ops(bridge, "act")


def test_find_text_role_and_window(bridge):
    bridge.answers["windows"] = {"windows": [
        {"id": 41, "type": "app", "package": "com.tencent.mm", "layer": 2, "active": True,
         "bounds": [0, 0, 100, 100]}]}
    bridge.answers["find"] = {"nodes": [node(4, "发送", cls="Button")]}
    droidcmds.act({"find_text": "发送", "role": "Button", "window": "com.tencent.mm"})
    query = ops(bridge, "find")[-1]
    assert query["class_name"] == "Button" and query["window"] == 41
    droidcmds.act({"find_text": "发送", "window": "41"})
    assert ops(bridge, "find")[-1]["window"] == 41


def test_find_text_and_ref_are_exclusive(bridge):
    with pytest.raises(DroidError, match="not both"):
        droidcmds.act({"find_text": "OK", "ref": 1})
    with pytest.raises(DroidError, match="give ref"):
        droidcmds.act({"action": "click"})
    assert not bridge.calls


# -- ui.wait --------------------------------------------------------------------

def fake_clock(step=0.25):
    t = [0.0]

    def clock():
        t[0] += step
        return t[0]
    return clock


def test_wait_ocr_text_reads_the_screen(bridge):
    bridge.answers["ocr"] = {"lines": [{"text": "hello world", "bounds": [10, 20, 110, 40],
                                        "confidence": 0.9, "words": []}],
                             "area": {"x": 0, "y": 0, "width": 1080, "height": 2400}}
    out = droidcmds.wait({"ocr_text": "hello"})
    assert out["ok"] and out["text"]["text"] == "hello world"
    assert out["matched"]["kind"] == "text" and out["text"]["center"] == {"x": 35, "y": 30}   # "hello" within "hello world"
    assert ops(bridge, "ocr") == [{}]           # the whole screen, read once


def test_wait_package_in_front(bridge):
    fronts = iter(["com.android.launcher", "com.android.launcher", "com.tencent.mm"])

    def windows(_args):
        return {"windows": [{"id": 7, "type": "app", "package": next(fronts), "layer": 1,
                             "active": True, "bounds": [0, 0, 1, 1]}]}
    bridge.answers["windows"] = windows
    out = droidcmds.wait({"package": "com.tencent.mm"}, clock=fake_clock(), sleep=lambda s: None)
    assert out["ok"] and out["checks"] == 3 and out["matched"]["kind"] == "window"
    assert out["matched"]["package"] == out["window"]["package"] == "com.tencent.mm"
    assert not ops(bridge, "find")


def test_wait_package_gone_and_timeout(bridge):
    bridge.answers["windows"] = {"windows": [{"id": 7, "type": "app", "package": "com.tencent.mm",
                                              "layer": 1, "active": True, "bounds": [0, 0, 1, 1]}]}
    with pytest.raises(DroidError, match=r"timed out after \d+ ms waiting for window .* to disappear"):
        droidcmds.wait({"package": "com.tencent.mm", "gone": True, "timeout_ms": 1000},
                       clock=fake_clock(), sleep=lambda s: None)
    bridge.answers["windows"] = {"windows": []}
    out = droidcmds.wait({"package": "com.tencent.mm", "gone": True}, clock=fake_clock(),
                         sleep=lambda s: None)
    assert out["ok"] and out["gone"] is True and out["was_present"] is False
    assert out["matched"] == {"kind": "window", "package": "com.tencent.mm"}


def test_wait_package_with_selector_still_filters_nodes(bridge):
    bridge.answers["find"] = {"nodes": [{"ref": 9, "text": "OK"}]}
    out = droidcmds.wait({"text": "OK", "package": "com.x"}, clock=fake_clock(), sleep=lambda s: None)
    assert ops(bridge, "find")[0] == {"max": 1, "keep": False, "text": "OK", "package": "com.x"}
    assert ops(bridge, "find")[-1] == {"max": 1, "add": True, "text": "OK", "package": "com.x"}
    assert out["element"] == {"ref": 9, "text": "OK"}
    assert out["matched"] == {"kind": "element", "ref": 9, "text": "OK"}


def test_find_text_button_and_its_text_view_are_one_match(monkeypatch):
    from musegadget.platforms.android import droidcmds
    nodes = [{"ref": 1, "class": "LinearLayout", "desc": "打开", "can": "click", "bounds": [0, 0, 300, 60]},
             {"ref": 2, "class": "TextView", "text": "打开", "bounds": [20, 10, 80, 50]},
             {"ref": 3, "class": "TextView", "text": "保存", "bounds": [0, 70, 300, 120]}]
    monkeypatch.setattr(droidcmds.droid, "call", lambda op, **k: {"nodes": nodes})
    assert droidcmds._find_one({"find_text": "打开"})["ref"] == 1


def test_find_text_prefers_the_clickable_one(monkeypatch):
    from musegadget.platforms.android import droidcmds
    nodes = [{"ref": 1, "class": "TextView", "text": "登录", "bounds": [0, 0, 60, 20]},
             {"ref": 2, "class": "Button", "text": "登录", "can": "click", "bounds": [0, 300, 300, 360]}]
    monkeypatch.setattr(droidcmds.droid, "call", lambda op, **k: {"nodes": nodes})
    assert droidcmds._find_one({"find_text": "登录"})["ref"] == 2
