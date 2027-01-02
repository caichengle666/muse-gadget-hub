"""ui.tree carries measure {bytes, elapsed_ms, nodes} with the same keys on every platform."""

import json
from pathlib import Path

from musegadget import treemeasure

ROOT = Path(__file__).resolve().parents[1]


def test_counts_every_platform_shape():
    windows = {"tree": {"ref": 1, "children": [{"ref": 2, "children": [{"ref": 3}]}, {"ref": 4}]},
               "popups": [{"ref": 5, "children": [{"ref": 6}]}], "node_count": 6}
    linux = {"element": {"ref": 1, "children": [{"ref": 2}, {"ref": 3}]}, "node_count": 3}
    mac = {"elements": [{"ref": 1}, {"ref": 2}], "count": 2}
    android = {"nodes": [{"ref": 1}, {"ref": 2}, {"ref": 3}], "count": 3}
    assert treemeasure.count_nodes(windows) == 6
    assert treemeasure.count_nodes(linux) == 3
    assert treemeasure.count_nodes(mac) == 2
    assert treemeasure.count_nodes(android) == 3
    assert treemeasure.count_nodes({}) == 0


def test_bytes_are_compact_utf8_without_measure():
    payload = {"nodes": [{"ref": 1, "text": "设置"}], "count": 1}
    expected = len(json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode())
    payload["measure"] = {"bytes": 999}
    assert treemeasure.size_bytes(payload) == expected


def test_attach_only_on_successful_ui_tree():
    ok = {"ok": True, "payload": {"nodes": [{"ref": 1}], "count": 1}}
    treemeasure.attach("ui.tree", ok, 42)
    assert set(ok["payload"]["measure"]) == {"bytes", "elapsed_ms", "nodes"}
    assert ok["payload"]["measure"]["elapsed_ms"] == 42
    assert ok["payload"]["measure"]["nodes"] == 1
    other = {"ok": True, "payload": {"nodes": []}}
    treemeasure.attach("ui.find", other, 5)
    assert "measure" not in other["payload"]
    failed = {"ok": False, "error": "x"}
    treemeasure.attach("ui.tree", failed, 5)
    assert "payload" not in failed


def test_executor_attaches_measure():
    src = (ROOT / "musegadget" / "executor.py").read_text(encoding="utf-8")
    assert "treemeasure.attach(command, result, elapsed)" in src


def test_ios_uses_the_same_keys():
    swift = (ROOT / "ios" / "App" / "Sources" / "CommandsMore.swift").read_text(encoding="utf-8")
    assert 'payload["measure"] = treeMeasure(' in swift
    assert '["bytes": bytes, "elapsed_ms": elapsedMs, "nodes": nodes]' in swift


def test_specs_mention_measure_on_every_python_platform():
    from musegadget.platforms.android import droidcmds
    from musegadget.platforms.linux import xatspi
    from musegadget.platforms.macos import maccess
    from musegadget.platforms.windows import uia
    for specs in (droidcmds.SPECS, xatspi.SPECS, maccess.SPECS, uia.SPECS):
        assert treemeasure.SPEC in specs["ui.tree"]["description"]
