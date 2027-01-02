"""iOS ui.windows / ui.tree front_state (App Switcher etc.) comes only from reads already done."""
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "ios" / "App" / "Sources"


def test_front_state_uses_no_testmanagerd():
    text = (SRC / "FrontState.swift").read_text(encoding="utf-8")
    for banned in ("_XCT_", "daemonProxy", "daemonSession", "MGXCT.tree", "MGXCT.frontApp", "XCTSession", "await "):
        assert banned not in text, banned
    for key in ('"app_switcher"', '"home_screen"', '"lock_screen"', '"switcher_cards"', "SBSwitcherWindow", '"card:"',
                "多任务界面（App 切换器）在前台，不是某个 App；点卡片或上滑回到 App"):
        assert key in text, key


def test_ui_windows_and_tree_carry_front_state():
    text = (SRC / "CommandsMore.swift").read_text(encoding="utf-8")
    # legacy (<27) and modern (27+) ui.windows both add it; ui.tree adds it from its own nodes.
    assert text.count("p.merge(frontState(bundle: bundle))") == 2
    assert "frontState(bundle: b, nodes: nodes)" in text


def test_capture_path_untouched():
    for name in ("ScreenGeo.swift", "ShotGrid.swift"):
        assert "frontState" not in (SRC / name).read_text(encoding="utf-8")


def test_keep_awake_volume_half_rule():
    text = (SRC / "AgentOps.swift").read_text(encoding="utf-8")
    assert "let order = (level.map { $0 <= 0.5 } ?? false) ? [up, down] : [down, up]" in text
    assert "try s.setCategory(.ambient, mode: .default, options: [.mixWithOthers])" in text
    assert 'return (nil, "unknown")' in text
    assert "Volume keeps down then up" not in text
