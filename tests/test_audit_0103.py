"""Audit items of b5adc89 fixed 2027-01-03 (items 7-10) and the Release macOS job."""
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_ipair_helper_with_big_stderr_does_not_deadlock(tmp_path):
    from musegadget import ipair
    helper = tmp_path / "noisy.py"
    helper.write_text(
        "import sys, json\n"
        "sys.stderr.write('x' * 300000)\n"
        "sys.stderr.flush()\n"
        "print(json.dumps({'event': 'progress', 'step': 'a', 'message': 'b'}), flush=True)\n"
        "print(json.dumps({'event': 'result', 'ok': True}), flush=True)\n", encoding="utf-8")
    seen = []
    r = ipair.run_helper(helper, [], on_progress=lambda s, m: seen.append(s), timeout=20)
    assert r.get("ok") is True and seen == ["a"]


def test_ipair_crash_keeps_last_stderr_line(tmp_path):
    from musegadget import ipair
    helper = tmp_path / "crash.py"
    helper.write_text("import sys\nsys.stderr.write('y' * 100000 + '\\nboom at the end\\n')\nsys.exit(3)\n", encoding="utf-8")
    r = ipair.run_helper(helper, [], timeout=20)
    assert r["error_code"] == "helper_crashed" and "boom at the end" in r["error"]


def test_mg_ipair_removes_partial_on_error():
    rs = (ROOT / "tools/ipair/src/main.rs").read_text(encoding="utf-8")
    fn = rs[rs.index("fn write_private("):rs.index("async fn pair(")]
    assert "std::fs::rename(&tmp, path)" in fn and "let _ = std::fs::remove_file(&tmp);" in fn
    assert fn.index("let written =") < fn.index("remove_file")


def test_android_front_state_recents_event_is_confirmed_and_nodes_recycled():
    kt = (ROOT / "android/app/src/main/java/com/musegadget/hub/FrontState.kt").read_text(encoding="utf-8")
    assert "RECENTS_EVENT_MAX_MS" in kt and "now == eventWindow" in kt
    assert "private fun recentsEvent(pkg: String, root: AccessibilityNodeInfo): Boolean" in kt
    assert "if (Build.VERSION.SDK_INT >= 33) return" in kt and "n.recycle()" in kt
    assert "release(found, root)" in kt and kt.count("release(found, root)") == 2
    svc = (ROOT / "android/app/src/main/java/com/musegadget/hub/MuseAccessibility.kt").read_text(encoding="utf-8")
    assert "event.windowId)" in svc


def test_windows_autostart_not_paired_exits_zero():
    import windaemon
    assert windaemon._not_paired_exit({}, autostart=True) == 0
    assert windaemon._not_paired_exit({}) == 2
    ps = (ROOT / "install-autostart.ps1").read_text(encoding="utf-8-sig")
    assert '--no-token-prompt --autostart"' in ps
    assert "MS-TSCH 2.5.4.2" in (ROOT / "windaemon.py").read_text(encoding="utf-8")


def test_release_builds_both_dmgs_without_blocking():
    rel = (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
    for job in ("mac_intel:", "mac_arm64:", "mac_arm64_cross:"):
        assert job in rel
    assert "if: ${{ always() && needs.mac_arm64.result != 'success' }}" in rel
    assert "needs: [version, apk, zips, ipa, mac_intel, mac_arm64, mac_arm64_cross]" in rel
    assert 'mv "$src" "Muse-Gadget-macos-$arch.dmg"' in rel and "::warning::Muse-Gadget-macos-$arch.dmg missing" in rel
    publish = rel[rel.index("  publish:"):]
    assert "always() && github.ref_type == 'tag'" in publish      # never waits on a dmg succeeding
    mac = (ROOT / ".github/workflows/macos.yml").read_text(encoding="utf-8")
    assert "workflow_call:" in mac and "mode:" in mac
    assert "${{ github.workflow }}-macos-" in mac
    assert "if: ${{ inputs.arm64_cross || inputs.mode == 'cross_arm64' }}" in mac
