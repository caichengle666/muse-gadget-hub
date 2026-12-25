"""Popups, self-drawn windows and pruning in ui.tree / ui.find."""

from musegadget.platforms.windows import prune, surfaces, uia


def props(name="", ctype=50033, hwnd=0, actions=None, rid=None, **extra):
    return {"name": name, "control_type": ctype, "automation_id": "", "class_name": "",
            "rect": {"left": 0, "top": 0, "right": 10, "bottom": 10}, "enabled": True,
            "offscreen": False, "hwnd": hwnd, "process_id": 1, "runtime_id": rid or (id(name),),
            "password": False, "focused": False, "actions": actions or ["click", "focus"], **extra}


def test_tooltip_detection():
    assert surfaces.is_tooltip("tooltips_class32", 0, "")
    assert surfaces.is_tooltip("Xaml", surfaces.WS_EX_TRANSPARENT, "x")
    flags = surfaces.WS_EX_TOOLWINDOW | surfaces.WS_EX_NOACTIVATE
    assert surfaces.is_tooltip("Popup", flags, "")
    assert not surfaces.is_tooltip("Popup", flags, "Find")
    assert not surfaces.is_tooltip("#32768", 0, "")


def test_popup_belongs_to_main():
    assert surfaces.is_popup_of(1, [5, 1], 0, 100, 50, False)       # owned dialog, anywhere
    menu = surfaces.WS_POPUP
    assert surfaces.is_popup_of(1, [], menu, 100, 10_000, True)     # captionless dropdown
    assert not surfaces.is_popup_of(1, [], menu, 100, 10_000, False)  # elsewhere (a taskbar)
    assert not surfaces.is_popup_of(1, [], menu | surfaces.WS_CAPTION, 100, 10_000, True)
    assert not surfaces.is_popup_of(1, [], menu, 20_000, 10_000, True)  # another main window
    assert not surfaces.is_popup_of(1, [], 0, 100, 10_000, True)
    assert surfaces.overlaps((0, 0, 10, 10), (10, 5, 20, 8))         # a menu hanging off an edge
    assert not surfaces.overlaps((0, 0, 10, 10), (11, 0, 20, 10))


def test_learns_empty_windows_in_front_and_rechecks(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(surfaces, "LEARNED", surfaces._Learned(lambda: now[0]))
    monkeypatch.setattr(surfaces, "window_key", lambda h: (9, "MyCanvas") if h == 3 else (9, "UnityWndClass"))
    front = [3]
    monkeypatch.setattr(surfaces, "_user32", lambda: type("U", (), {"GetForegroundWindow": lambda self: front[0]})())
    assert surfaces.self_drawn(4).startswith("window class UnityWndClass")
    surfaces.record(3, 0)
    assert surfaces.self_drawn(3) == ""
    surfaces.record(3, 0)
    assert "empty 2 times" in surfaces.self_drawn(3)
    now[0] = surfaces.RECHECK_S + 1
    assert surfaces.self_drawn(3) == ""         # read once more after a while
    surfaces.record(3, 0)
    assert surfaces.self_drawn(3) != ""         # still empty: skipped again at once
    surfaces.record(3, 5)
    assert surfaces.self_drawn(3) == ""
    front[0] = 8                                # a window behind others teaches nothing
    surfaces.record(3, 0)
    surfaces.record(3, 0)
    assert surfaces.self_drawn(3) == ""


def test_collapse_hoists_wrappers_keeps_named_and_root():
    leaf = {"name": "OK", "control_type": "Button", "actions": ["click", "focus", "invoke"]}
    tree = {"name": "", "control_type": "Pane", "children": [
        {"name": "", "control_type": "Pane", "children": [
            {"name": "", "control_type": "Group", "children": [leaf]}]},
        {"name": "", "control_type": "Custom", "children": []},
        {"name": "Tools", "control_type": "Pane", "children": [
            {"name": "", "control_type": "Group", "children": []}]},
    ]}
    tree, removed = prune.collapse(tree)
    assert removed == 4
    assert [c["name"] for c in tree["children"]] == ["OK", "Tools"]
    assert tree["children"][1]["children"] == []


def test_wrapper_with_state_or_id_is_kept():
    assert not prune.anonymous_container({"control_type": "Pane", "automation_id": "main"})
    assert not prune.anonymous_container({"control_type": "Group", "toggle": "on"})
    assert not prune.anonymous_container({"control_type": "Pane", "actions": ["click", "focus", "scroll"]})
    assert prune.anonymous_container({"control_type": "Group", "actions": ["click", "focus"]})


def _fake_tree(monkeypatch, nodes, kids, popups=(), drawn=""):
    monkeypatch.setattr(uia, "_root_for", lambda params: ("root", 7))
    monkeypatch.setattr(uia, "_cached", lambda el: (el, True))
    monkeypatch.setattr(uia, "read", lambda el, cached: nodes[el])
    monkeypatch.setattr(uia, "_children", lambda el: [(k, True) for k in kids.get(el, [])])
    monkeypatch.setattr(uia, "remember", lambda p, window: f"{p['name']}@{window}")
    monkeypatch.setattr(uia, "_load_uia", lambda: (type("A", (), {"ElementFromHandle": lambda s, h: f"pop{h}"})(), None))
    monkeypatch.setattr(surfaces, "popups", lambda hwnd: list(popups))
    monkeypatch.setattr(surfaces, "self_drawn", lambda hwnd: drawn)
    recorded = []
    monkeypatch.setattr(surfaces, "record", lambda hwnd, found: recorded.append((hwnd, found)))
    return recorded


def test_tree_prunes_noise_wraps_and_adds_popups(monkeypatch):
    nodes = {"root": props("Main", 50032, hwnd=7, rid=(1,)),
             "wrap": props("", 50033, rid=(2,)), "ok": props("OK", 50000, rid=(3,)),
             "bar": props("", 50014, rid=(4,)), "pop12": props("Menu", 50009, hwnd=12, rid=(5,)),
             "item": props("Open", 50011, rid=(6,))}
    kids = {"root": ["wrap", "bar"], "wrap": ["ok"], "pop12": ["item"]}
    recorded = _fake_tree(monkeypatch, nodes, kids, popups=[12])
    out = uia.ui_tree({})
    assert [c["name"] for c in out["tree"]["children"]] == ["OK"]
    assert out["pruned"] == 2
    assert out["popups"][0]["ref"] == "Menu@12"
    assert out["popups"][0]["children"][0]["ref"] == "Open@12"
    assert recorded == [(7, 2)]
    raw = uia.ui_tree({"raw": True})
    assert [c["control_type"] for c in raw["tree"]["children"]] == ["Pane", "ScrollBar"]
    assert "pruned" not in raw


def test_tree_skips_self_drawn_window_but_reads_its_popups(monkeypatch):
    nodes = {"root": props("Game", 50032, hwnd=7, rid=(1,)), "pop12": props("Quit?", 50032, rid=(2,))}
    _fake_tree(monkeypatch, nodes, {"root": ["x"]}, popups=[12], drawn="window class UnityWndClass draws its own UI")
    out = uia.ui_tree({})
    assert out["tree"]["children"] == []
    assert "UnityWndClass" in out["note"] and "screen.*" in out["note"]
    assert out["popups"][0]["name"] == "Quit?"


def test_find_searches_popups_first_and_marks_them(monkeypatch):
    monkeypatch.setattr(uia, "_root_for", lambda params: ("main", 7))
    monkeypatch.setattr(uia, "_window_hwnd", lambda params: 7)
    monkeypatch.setattr(surfaces, "popups", lambda hwnd: [12])
    monkeypatch.setattr(surfaces, "self_drawn", lambda hwnd: "")
    monkeypatch.setattr(surfaces, "record", lambda hwnd, found: None)
    monkeypatch.setattr(uia, "_load_uia", lambda: (type("A", (), {"ElementFromHandle": lambda s, h: "popup"})(), None))
    table = {"popup": [("p1", props("Save", 50011, rid=(1,)))], "main": [("m1", props("Save", 50000, rid=(2,)))]}
    monkeypatch.setattr(uia, "_candidates", lambda root, *c: iter([(e, True) for e, _ in table[root]]))
    by_el = {e: p for rows in table.values() for e, p in rows}
    monkeypatch.setattr(uia, "read", lambda el, cached: dict(by_el[el]))
    monkeypatch.setattr(uia, "_parent_summary", lambda el: None)
    windows = []
    monkeypatch.setattr(uia, "remember", lambda p, window: windows.append(window) or len(windows))
    monkeypatch.setattr(uia, "_background_note", lambda params: None)
    out = uia.ui_find({"name": "Save"})
    assert [m["control_type"] for m in out["matches"]] == ["MenuItem", "Button"]
    assert out["matches"][0]["popup"] is True and "popup" not in out["matches"][1]
    assert windows == [12, 7]


def test_listing_drops_noise_but_criteria_keep_it(monkeypatch):
    monkeypatch.setattr(uia, "_root_for", lambda params: ("main", 0))
    monkeypatch.setattr(uia, "_window_hwnd", lambda params: 0)
    rows = [("a", props("", 50014)), ("b", props("", 50026)), ("c", props("Go", 50000))]
    monkeypatch.setattr(uia, "_candidates", lambda root, *c: iter([(e, True) for e, _ in rows]))
    monkeypatch.setattr(uia, "read", lambda el, cached: dict(dict(rows)[el]))
    monkeypatch.setattr(uia, "_parent_summary", lambda el: None)
    monkeypatch.setattr(uia, "remember", lambda p, window: 1)
    monkeypatch.setattr(uia, "_background_note", lambda params: None)
    assert [m["name"] for m in uia.ui_find({})["matches"]] == ["Go"]
    assert len(uia.ui_find({"raw": True})["matches"]) == 3
    assert len(uia.ui_find({"control_type": "ScrollBar"})["matches"]) == 1


def test_find_on_self_drawn_window_says_why(monkeypatch):
    monkeypatch.setattr(uia, "_root_for", lambda params: ("main", 7))
    monkeypatch.setattr(uia, "_window_hwnd", lambda params: 7)
    monkeypatch.setattr(surfaces, "popups", lambda hwnd: [])
    monkeypatch.setattr(surfaces, "self_drawn", lambda hwnd: "window class GLFW30 draws its own UI")
    monkeypatch.setattr(uia, "_background_note", lambda params: None)
    out = uia.ui_find({"name": "Start"})
    assert out["count"] == 0 and "GLFW30" in out["note"]


def test_popup_also_in_the_main_tree_is_reported_once(monkeypatch):
    monkeypatch.setattr(uia, "_root_for", lambda params: ("main", 7))
    monkeypatch.setattr(surfaces, "popups", lambda hwnd: [12])
    monkeypatch.setattr(surfaces, "self_drawn", lambda hwnd: "")
    monkeypatch.setattr(uia, "_load_uia", lambda: (type("A", (), {"ElementFromHandle": lambda s, h: "popup"})(), None))
    item = props("Copy", 50011, rid=(42,))
    monkeypatch.setattr(uia, "_candidates", lambda root, *c: iter([("x", True)]))
    monkeypatch.setattr(uia, "read", lambda el, cached: dict(item))
    found = uia._find_elements({"name": "Copy"}, 10)
    assert len(found) == 1 and found[0][1]["popup_hwnd"] == 12
