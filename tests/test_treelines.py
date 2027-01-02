"""ui.tree format=lines / interactive=true and ui.act diff / settle (treelines.py,
actsettle.py), with the golden files the iOS Swift copy (TreeLines.swift, checked in
ios/Tests/main.swift on CI) is held to as well."""

import json
import re
from pathlib import Path

import pytest

from musegadget import actsettle, refs, treelines, treemeasure

ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT / "tests" / "fixtures" / "lines"
SWIFT = (ROOT / "ios" / "App" / "Sources" / "TreeLines.swift").read_text(encoding="utf-8")
GOLDEN = [("android_settings", "android"), ("ios_settings", "ios"),
          ("windows_calculator", "windows"), ("ios_edge", "ios")]


def load(name):
    return json.loads((FIX / f"{name}.json").read_text(encoding="utf-8"))


def text(name):
    return (FIX / name).read_text(encoding="utf-8").rstrip("\n")


# ---------------------------------------------------------------- golden lines

@pytest.mark.parametrize("name,platform", GOLDEN)
def test_golden_lines(name, platform):
    payload = load(name)
    assert treelines.golden(payload, platform) == text(f"{name}.txt")
    assert treelines.golden(payload, platform, True) == text(f"{name}.interactive.txt")


def test_android_settings_lines_shape():
    lines = text("android_settings.txt").split("\n")
    assert lines[0] == "screen 1080x2400 · app com.android.settings · portrait · keyboard hidden"
    assert '[5] button "搜索设置" @540,440' in lines            # a clickable TextView is a button
    assert "[6] list @540,1470 scrollable" in lines
    # id-only wrappers (icon_frame, icon, content) have nothing to read or do: left out
    assert not any("icon" in line for line in lines)
    assert "\\u" not in "\n".join(lines)                          # UTF-8 as it is


def test_ios_lines_dedupe_text_and_desc_and_states():
    lines = text("ios_settings.txt").split("\n")
    assert lines[0] == "screen 1179x2556 · app 设置 · portrait · keyboard hidden"
    assert '[11] switch "飞行模式" @589,936 unchecked' in lines   # value 0 -> unchecked, no ="0"
    assert '[14] button "无线局域网" ="HomeWiFi" @589,1068' in lines
    assert not any(line.count('"设置"') > 1 for line in lines)   # text == desc: once
    assert not any("application" in line or " window " in line for line in lines)


def test_ios_edge_quoting_keyboard_focus_ocr():
    lines = text("ios_edge.txt").split("\n")
    assert lines[0].endswith("· keyboard shown · focus [3]")
    assert '[2] navbar "新建 \\"备忘录\\"" @589,225' in lines
    assert any(line.startswith('[3] field "第一行\\n第二行 \\\\ 结尾 😀 / 正文"') for line in lines)
    long = next(line for line in lines if line.startswith("[3]"))
    assert '="' + "x" * 159 + '…"' in long                        # 160 characters at most
    assert '[4] field "密码" @589,1280 disabled password' in lines
    assert '[5] button "完成" @1015,225 selected' in lines
    assert not any(" key " in line or "keyboard @" in line for line in lines)   # keys: header only
    assert lines[-1] == 'ocr "画布上的字" @300,400'


def test_windows_calculator_header_and_roles():
    lines = text("windows_calculator.txt").split("\n")
    assert lines[0] == 'window "Calculator"'
    assert '[6] text "Display is 0" @765,345' in lines
    assert '[5] text "Expression is" @765,295' in lines             # trailing space trimmed
    assert not any("rect" in line or "class_name" in line for line in lines)


def test_interactive_keeps_actionable_and_names_of_unlabelled_rows():
    android = text("android_settings.interactive.txt").split("\n")
    assert '[3] text "设置" @540,265' not in android               # a plain heading: dropped
    assert "[7] button @540,660" in android                        # the row has no label ...
    assert '[10] text "网络和互联网" @613,634' in android            # ... so its texts stay
    windows = text("windows_calculator.interactive.txt").split("\n")
    assert not any(" text " in line for line in windows)
    assert all(" button " in line for line in windows[1:])
    edge = text("ios_edge.interactive.txt").split("\n")
    assert '[8] text "无标签行的标题" @320,1550' in edge             # inside the unlabelled cell
    assert '[10] text "页脚" @320,1830' not in edge                 # outside it


def test_linux_and_mac_normalize():
    linux = {"element": {"ref": 1, "name": "Files", "role": "frame", "rect": {"left": 0, "top": 0, "right": 800, "bottom": 600},
                         "center": {"x": 400, "y": 300}, "actions": ["click", "focus"], "children": [
        {"ref": 2, "name": "Open", "role": "push button", "rect": {"left": 10, "top": 10, "right": 90, "bottom": 40},
         "center": {"x": 50, "y": 25}, "actions": ["click", "focus", "invoke"], "enabled": True},
        {"ref": 3, "name": "", "text": "hello", "role": "text", "editable": True, "focused": True,
         "rect": {"left": 10, "top": 50, "right": 300, "bottom": 80}, "center": {"x": 155, "y": 65}, "actions": ["set_value"]},
        {"ref": 4, "name": "Hidden files", "role": "check box", "toggle": "on",
         "rect": {"left": 10, "top": 90, "right": 200, "bottom": 110}, "center": {"x": 105, "y": 100}},
        {"ref": 5, "name": "", "role": "filler", "rect": {"left": 0, "top": 0, "right": 1, "bottom": 1}, "center": {"x": 0, "y": 0}},
    ]}}
    h, e = treelines.normalize(linux, "linux", (1920, 1080))
    out = treelines.render(h, e)[0].split("\n")
    assert out == ['screen 1920x1080 · window "Files" · focus [3]', '[2] button "Open" @50,25',
                   '[3] field "hello" @155,65 focused', '[4] checkbox "Hidden files" @105,100 checked']
    mac = {"window": {"title": "Notes", "exe": "Notes", "hwnd": 7}, "elements": [
        {"ref": 1, "role": "AXWindow", "name": "Notes", "depth": 0, "rect": {"left": 0, "top": 0, "width": 800, "height": 600}},
        {"ref": 2, "role": "AXStaticText", "name": "", "value": "Title", "depth": 1, "rect": {"left": 10, "top": 10, "width": 100, "height": 20}},
        {"ref": 3, "role": "AXCheckBox", "subrole": "AXSwitch", "name": "Sync", "value": 1, "depth": 1,
         "rect": {"left": 10, "top": 40, "width": 40, "height": 20}, "ax_actions": ["AXPress"]},
        {"ref": 4, "role": "AXTextField", "name": "Search", "value": "abc", "depth": 1, "enabled": False,
         "rect": {"left": 200, "top": 10, "width": 100, "height": 20}},
    ]}
    h, e = treelines.normalize(mac, "macos", (1440, 900))
    assert treelines.render(h, e)[0].split("\n") == [
        'screen 1440x900 · app Notes · window "Notes"', '[2] text "Title" @60,20',
        '[3] switch "Sync" @30,50 checked', '[4] field "Search" ="abc" @250,20 disabled']


def test_filter_json_keeps_platform_shape():
    android = treelines.filter_json(load("android_settings"), "android")
    assert [n["ref"] for n in android["nodes"]][:4] == [5, 6, 7, 10] and android["count"] == len(android["nodes"])
    assert android["interactive"] is True
    win = treelines.filter_json(load("windows_calculator"), "windows")
    assert win["tree"]["control_type"] == "Window"                 # the root stays
    flat = []

    def walk(n):
        flat.append(n)
        for k in n.get("children") or []:
            walk(k)
    walk(win["tree"])
    assert all(n["control_type"] == "Button" for n in flat[1:]) and len(flat) == 37


# ---------------------------------------------------------------- diff

def test_diff_golden_matches_fixture():
    d = load("diff_ios")
    h0, e0 = treelines.normalize(d["before"], "ios")
    h1, e1 = treelines.normalize(d["after"], "ios")
    r = treelines.diff(treelines.select(e0), treelines.select(e1), h0["scope"], h1["scope"])
    assert r["changes"] == d["changes"]
    assert r["new_refs"] == d["new_refs"] and r["share"] == d["share"] and r["fallback"] is None
    assert r["changes"][0].startswith("- [21] cell \"个人热点\"")
    assert "+ [999] text \"飞行模式已打开\" @324,880" in r["changes"]
    assert "~ [111] switch \"飞行模式\" @589,936 checked" in r["changes"]


def test_diff_fallbacks_and_moves():
    _h, e = treelines.normalize(load("ios_settings"), "ios")
    shown = treelines.select(e)
    assert treelines.diff(shown, shown)["changes"] == []
    assert treelines.diff(shown, shown, "设置", "备忘录")["fallback"] == "app_changed"
    moved = [dict(x, y=x["y"] + 400) for x in shown]
    assert treelines.diff(shown, moved)["fallback"] == "large_change"
    nudged = [dict(x, y=x["y"] + 8) for x in shown]                 # within 8 px: not a change
    assert treelines.diff(shown, nudged)["changes"] == []
    one = [dict(shown[0], y=shown[0]["y"] + 9)] + shown[1:]
    assert treelines.diff(shown, one)["changes"] == ["~ " + treelines.line(one[0])]


def test_diff_pairs_equal_labels_in_order():
    a = [treelines._elem(1, "button", "OK", "", (0, 0, 10, 10), []), treelines._elem(2, "button", "OK", "", (0, 20, 10, 30), [])]
    b = [treelines._elem(5, "button", "OK", "", (0, 0, 10, 10), [])]
    r = treelines.diff(a, b)
    assert r["changes"] == ['- [2] button "OK" @5,25'] and r["new_refs"] == {"1": 5}


# ---------------------------------------------------------------- the Swift copy says the same

def _swift_dict(name):
    body = re.search(r"static let %s: \[String: String\] = \[(.*?)\n    \]" % name, SWIFT, re.S).group(1)
    return dict(re.findall(r'"([^"]+)": "([^"]+)"', body))


def _swift_set(name):
    body = re.search(r"static let %s: Set<String> = \[(.*?)\]" % name, SWIFT, re.S).group(1)
    return set(re.findall(r'"([^"]+)"', body))


def test_swift_tables_match_python():
    assert _swift_dict("roles") == treelines.IOS_ROLES
    assert _swift_set("actClasses") == set(treelines.IOS_ACT)
    assert _swift_set("checkable") == set(treelines.IOS_CHECKABLE)
    assert _swift_set("skipClasses") == set(treelines.IOS_SKIP)
    order = re.search(r"static let stateOrder = \[(.*?)\]", SWIFT, re.S).group(1)
    assert tuple(re.findall(r'"([^"]+)"', order)) == treelines.STATE_ORDER
    for name, value in (("specFormat", treelines.SPEC_FORMAT["description"]),
                        ("specInteractive", treelines.SPEC_INTERACTIVE["description"]),
                        ("specDiff", treelines.SPEC_DIFF["description"]),
                        ("specSettle", treelines.SPEC_SETTLE["description"]),
                        ("specSettleMs", treelines.SPEC_SETTLE_MS["description"]),
                        ("treeDoc", treelines.TREE_DOC.strip()), ("actDoc", treelines.ACT_DOC)):
        assert f"static let {name} = {json.dumps(value, ensure_ascii=False)}" in SWIFT, name
    for key, value in (("labelMax", treelines.LABEL_MAX), ("movePx", treelines.MOVE_PX)):
        assert f"static let {key} = {value}" in SWIFT
    assert f"static let fallbackShare = {treelines.FALLBACK_SHARE}" in SWIFT
    assert 'static let sep = " · "' in SWIFT


def test_ci_runs_swift_golden_tests():
    yml = (ROOT / ".github/workflows/ios.yml").read_text(encoding="utf-8")
    assert "ios/App/Sources/TreeLines.swift ios/Tests/main.swift" in yml
    main = (ROOT / "ios" / "Tests" / "main.swift").read_text(encoding="utf-8")
    for name in ("ios_settings", "ios_edge", "diff_ios.json", "app_changed", "large_change"):
        assert name in main


def test_ios_wires_lines_and_settle():
    more = (ROOT / "ios" / "App" / "Sources" / "CommandsMore.swift").read_text(encoding="utf-8")
    assert 'case "ui.act": return await uiActSettled(params)' in more
    assert '"format": ["type": "string", "description": TreeLines.specFormat]' in more
    assert '"diff": ["type": "boolean", "description": TreeLines.specDiff]' in more
    # settle reads go through readTree (the accessibility path ui.tree uses), nothing else
    settle = more[more.index("static func settleRead"):more.index("/// ui.act, then (diff / settle)")]
    assert "await readTree(limits)" in settle and "MGXCT" not in settle and "lastNodes" not in settle
    modern = (ROOT / "ios" / "App" / "Sources" / "XCTPathModern.swift").read_text(encoding="utf-8")
    assert "TreeLines" not in modern and "settle" not in modern.lower()


# ---------------------------------------------------------------- specs

def test_specs_on_every_python_platform():
    from musegadget.platforms.android import droidcmds
    from musegadget.platforms.linux import xatspi
    from musegadget.platforms.macos import maccess
    from musegadget.platforms.windows import uia, uia_actions
    for specs in (droidcmds.SPECS, xatspi.SPECS, maccess.SPECS, uia.SPECS):
        assert specs["ui.tree"]["optional"]["format"] == treelines.SPEC_FORMAT
        assert specs["ui.tree"]["optional"]["interactive"] == treelines.SPEC_INTERACTIVE
    for specs in (droidcmds.SPECS, xatspi.SPECS, maccess.SPECS, uia_actions.SPECS):
        for key, spec in treelines.ACT_SPECS.items():
            assert specs["ui.act"]["optional"][key] == spec


def test_measure_counts_lines():
    assert treemeasure.count_nodes({"format": "lines", "lines": "x\ny", "count": 1}) == 1


# ---------------------------------------------------------------- executor glue

class FakeExec:
    def __init__(self, trees, windows=True, android=False, macos=False):
        self.windows, self.android, self.macos = windows, android, macos
        self.trees = list(trees)
        self.calls = []
        self.quiet = []
        self._handlers = {"ui.tree": self.tree}

    def tree(self, params):
        self.calls.append(params)
        self.quiet.append(refs.is_quiet())
        return self.trees.pop(0) if len(self.trees) > 1 else self.trees[0]


def win_tree(display="Display is 0", title="Calculator", hwnd=1, extra=()):
    kids = [{"ref": 5, "name": display, "control_type": "Text", "rect": {"left": 0, "top": 100, "right": 300, "bottom": 140},
             "center": {"x": 150, "y": 120}, "actions": ["click", "focus"]},
            {"ref": 7, "name": "Five", "control_type": "Button", "rect": {"left": 0, "top": 200, "right": 80, "bottom": 250},
             "center": {"x": 40, "y": 225}, "actions": ["click", "focus", "invoke"]}]
    kids += [{"ref": 100 + i, "name": n, "control_type": "Button", "rect": {"left": 0, "top": 300 + 10 * i, "right": 10, "bottom": 305 + 10 * i},
              "center": {"x": 5, "y": 302 + 10 * i}, "actions": ["invoke"]} for i, n in enumerate(extra)]
    return {"snapshot": 1, "tree": {"ref": 1, "name": title, "control_type": "Window", "hwnd": hwnd,
                                    "rect": {"left": 0, "top": 0, "right": 300, "bottom": 400}, "center": {"x": 150, "y": 200},
                                    "children": kids}}


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    actsettle.forget()
    monkeypatch.setattr(actsettle, "screen_size", lambda platform, clock=None: (1920, 1080))
    yield
    actsettle.forget()


def clock_sleep():
    t = [0.0]

    def clock():
        return t[0]

    def sleep(s):
        t[0] += s
    return clock, sleep, t


def test_after_tree_lines_payload_and_baseline():
    ex = FakeExec([win_tree()])
    result = {"ok": True, "payload": win_tree()}
    actsettle.after_tree(ex, {"format": "lines", "interactive": False}, result)
    p = result["payload"]
    assert p["format"] == "lines" and p["count"] == 2 and p["snapshot"] == 1
    assert p["lines"].split("\n")[0] == 'screen 1920x1080 · window "Calculator"'
    assert actsettle.baseline()["scope"] == "1|Calculator"
    treemeasure.attach("ui.tree", result, 12)
    assert p["measure"]["nodes"] == 2
    json_result = {"ok": True, "payload": win_tree()}
    actsettle.after_tree(ex, {"interactive": True}, json_result)
    assert [k["name"] for k in json_result["payload"]["tree"]["children"]] == ["Five"]


def test_act_diff_reports_changes_after_settling():
    keys = ("One", "Two", "Three", "Four")
    ex = FakeExec([win_tree(extra=keys)])
    actsettle.after_tree(ex, {"window": "Calculator"}, {"ok": True, "payload": win_tree(extra=keys)})
    ex.trees = [win_tree("Display is 5", extra=keys), win_tree("Display is 5", extra=keys)]
    clock, sleep, _t = clock_sleep()
    act = {"ok": True, "payload": {"action": "invoke", "ref": 7}}
    actsettle.after_act(ex, {"ref": 7, "diff": True}, act, clock, sleep)
    p = act["payload"]
    assert p["settled"] is True and p["settle_reads"] == 2 and "diff_fallback" not in p
    assert p["changes"].split("\n") == ['- [5] text "Display is 0" @150,120', '+ [5] text "Display is 5" @150,120']
    assert p["new_refs"] == {}                                     # desktop refs stay
    assert ex.calls[-1] == {"window": "Calculator"}                # the last ui.tree's reading
    assert ex.quiet == [False, False]                              # diff hands refs out as ui.tree
    assert p["header"].startswith("screen 1920x1080")


def test_act_diff_fallbacks():
    ex = FakeExec([win_tree()])
    clock, sleep, _t = clock_sleep()
    act = {"ok": True, "payload": {}}
    actsettle.after_act(ex, {"diff": True}, act, clock, sleep)
    assert act["payload"]["diff_fallback"] == "no_baseline" and act["payload"]["tree_lines"].startswith("screen")
    # another window in front
    actsettle.after_tree(ex, {}, {"ok": True, "payload": win_tree()})
    ex.trees = [win_tree(title="Settings", hwnd=2)]
    act = {"ok": True, "payload": {}}
    actsettle.after_act(ex, {"diff": True}, act, *clock_sleep()[:2])
    assert act["payload"]["diff_fallback"] == "app_changed"
    # never the same twice: settle_timeout
    actsettle.after_tree(ex, {}, {"ok": True, "payload": win_tree()})
    counter = iter(range(1000))
    ex._handlers["ui.tree"] = lambda params: win_tree(f"Display is {next(counter)}")
    act = {"ok": True, "payload": {}}
    actsettle.after_act(ex, {"diff": True, "settle_ms": 700}, act, *clock_sleep()[:2])
    assert act["payload"]["diff_fallback"] == "settle_timeout" and act["payload"]["settled"] is False
    assert 700 <= act["payload"]["settle_ms_used"] <= 800
    # more than 60% changed
    actsettle.after_tree(ex, {}, {"ok": True, "payload": win_tree()})
    ex._handlers["ui.tree"] = ex.tree
    ex.trees = [win_tree(extra=("a", "b", "c", "d"))]
    act = {"ok": True, "payload": {}}
    actsettle.after_act(ex, {"diff": True}, act, *clock_sleep()[:2])
    assert act["payload"]["diff_fallback"] == "large_change"
    # a failed action is left alone
    failed = {"ok": False, "error": "stale"}
    actsettle.after_act(ex, {"diff": True}, failed)
    assert failed == {"ok": False, "error": "stale"}


def test_settle_only_reads_quietly_and_keeps_refs():
    ex = FakeExec([win_tree()])
    clock, sleep, _t = clock_sleep()
    act = {"ok": True, "payload": {"ref": 7}}
    actsettle.after_act(ex, {"settle": True}, act, clock, sleep)
    p = act["payload"]
    assert p["settled"] is True and "changes" not in p and "tree_lines" not in p
    assert set(ex.quiet) == {True}
    assert p["settle_ms_used"] >= 100


def test_settle_ms_bounds():
    assert actsettle.settle_ms({}) == 1500
    assert actsettle.settle_ms({"settle_ms": 99999}) == 5000
    assert actsettle.settle_ms({"settle_ms": -5}) == 0
    assert actsettle.wants({"settle_ms": 300}) == (False, True)
    assert actsettle.wants({"settle": False, "diff": False}) == (False, False)


def test_refs_quiet_keeps_what_was_handed_out():
    table = refs.Table()
    props = {"runtime_id": (1, 2), "name": "OK", "rect": {"left": 0, "top": 0, "right": 10, "bottom": 10}}
    ref = table.add_element(props, 5)
    with refs.quiet():
        assert table.add_element({**props, "name": "Changed"}, 5) == ref
        assert table.add_element({"runtime_id": (9,), "name": "new"}, 5) == 0
    assert table.get(ref)["name"] == "OK"
    assert refs.is_quiet() is False


def test_windows_remember_quiet_leaves_stale_look(monkeypatch):
    from musegadget.platforms.windows import uia
    props = {"runtime_id": (77, 1), "name": "Play", "control_type": 50000, "class_name": "",
             "rect": {"left": 0, "top": 0, "right": 10, "bottom": 10}}
    ref = uia.remember(props, 1)
    with refs.quiet():
        assert uia.remember({**props, "name": "Pause"}, 1) == ref
    with pytest.raises(uia.UiaError):
        uia.check_fresh(ref, {**props, "name": "Pause"})               # still refused as stale


def test_android_settle_reads_keep_false(monkeypatch):
    from musegadget.platforms.android import droid, droidcmds
    calls = []
    tree = {"package": "com.x", "nodes": [{"ref": 1, "class": "Button", "text": "OK", "bounds": [0, 0, 10, 10], "can": "click"}],
            "count": 1, "scanned": 1, "snapshot": 3, "screen_size": [1080, 2400], "keyboard": False}

    def call(op, **args):
        calls.append((op, args))
        return json.loads(json.dumps(tree)) if op == "tree" else {"front_state": "app"}
    monkeypatch.setattr(droid, "call", call)
    monkeypatch.setattr(droidcmds, "front_state", lambda: {"front_state": "app"})
    ex = FakeExec([{}], windows=False, android=True)
    clock, sleep, _t = clock_sleep()
    act = {"ok": True, "payload": {}}
    actsettle.after_act(ex, {"settle": True}, act, clock, sleep)
    trees = [a for op, a in calls if op == "tree"]
    assert trees and all(a.get("keep") is False and a.get("extras") is True for a in trees)
    calls.clear()
    actsettle.after_tree(ex, {}, {"ok": True, "payload": json.loads(json.dumps(tree))})
    act = {"ok": True, "payload": {}}
    actsettle.after_act(ex, {"diff": True}, act, clock, sleep)
    trees = [a for op, a in calls if op == "tree"]
    assert trees and all("keep" not in a for a in trees)           # refs handed out as ui.tree
    assert act["payload"]["changes"] == "" and act["payload"]["header"].startswith("screen 1080x2400 · app com.x")
    # ui.tree format=lines asks the phone for the header facts
    calls.clear()
    droidcmds.tree({"format": "lines"})
    assert calls[0][1].get("extras") is True
    calls.clear()
    droidcmds.tree({})
    assert "extras" not in calls[0][1] and "keep" not in calls[0][1]


def test_executor_runs_the_glue():
    src = (ROOT / "musegadget" / "executor.py").read_text(encoding="utf-8")
    assert "actsettle.after_tree(self, params, result)" in src
    assert "actsettle.after_act(self, params, result)" in src
    kotlin = (ROOT / "android/app/src/main/java/com/musegadget/hub/Nodes.kt").read_text(encoding="utf-8")
    assert "if (keep) reset()" in kotlin and 'o.put("screen_size"' in kotlin
    bridge = (ROOT / "android/app/src/main/java/com/musegadget/hub/Bridge.kt").read_text(encoding="utf-8")
    assert 'a.optBoolean("keep", true), a.optBoolean("extras", false)' in bridge


def test_guides_mention_lines_everywhere():
    from musegadget import device_guide
    for guide in (device_guide.WINDOWS_GUIDE, device_guide.LINUX_DESKTOP_GUIDE, device_guide.ANDROID_GUIDE,
                  device_guide.MAC_GUIDE):
        assert "format=lines" in guide and "interactive=true" in guide and "diff=true" in guide
        assert len(guide.encode()) <= device_guide.MAX_BYTES
    swift = (ROOT / "ios" / "App" / "Sources" / "Commands.swift").read_text(encoding="utf-8")
    guide = swift[swift.index('static let guide = """'):]
    guide = guide[:guide.index('"""\n', 30)]
    assert "format=lines interactive=true" in guide and "diff=true" in guide
    assert "1. Look: `screen.capture`" in guide and "4. Check: `screen.capture` after each step" in guide
