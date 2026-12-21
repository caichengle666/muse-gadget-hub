"""部署说明与代码 under the relay hint (v0.2.14rc5): one source for the Worker code.

relay-worker/worker.js is embedded in the Windows GUI as RCDATA and copied into the APK assets;
both UIs show the deploy steps, copy the code and open the Cloudflare dashboard.
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKER = ROOT / "relay-worker" / "worker.js"
RC = ROOT / "windows" / "Muse-Gadget-Gui.rc"
CPP = ROOT / "windows" / "Muse-Gadget-Gui.cpp"
GRADLE = ROOT / "android" / "app" / "build.gradle.kts"
KT = ROOT / "android" / "app" / "src" / "main" / "java" / "com" / "musegadget" / "hub" / "MainActivity.kt"

NEW_HINT = "中转转发 API 和 Noise（Noise 端到端加密）；配对仍按官方地址校验；设了代理时经代理连中转。"


def _read(p):
    return p.read_text(encoding="utf-8")


def test_worker_source_exists():
    text = _read(WORKER)
    assert "export default" in text and "/v1/noise" in text


def test_windows_rc_embeds_the_worker():
    m = re.search(r'^\s*(\d+)\s+RCDATA\s+"([^"]+)"', _read(RC), re.M)
    assert m, "no RCDATA resource in the .rc"
    # rc.exe / llvm-rc resolve the path relative to the .rc file; GNU windres finds it via -I windows.
    assert (RC.parent / m.group(2)).resolve() == WORKER.resolve()
    assert f"constexpr int kRelayWorkerResource = {m.group(1)};" in _read(CPP)
    for build in (ROOT / "windows" / "build-gui.bat", ROOT / "tools" / "build-gui.sh"):
        assert "-I windows" in _read(build) and "Muse-Gadget-Gui.rc" in _read(build)


def test_gradle_copies_the_same_worker_into_assets():
    g = _read(GRADLE)
    assert 'rootDir.resolve("../relay-worker")' in g and 'include("worker.js")' in g
    assert (GRADLE.parents[1] / ".." / "relay-worker").resolve() == WORKER.parent.resolve()  # rootDir = android/
    assert 'into(layout.buildDirectory.dir("relay-assets/relay-worker"))' in g
    assert 'assets.srcDir(layout.buildDirectory.dir("relay-assets"))' in g
    assert 'RELAY_WORKER_ASSET = "relay-worker/worker.js"' in _read(KT)


def test_windows_guide_button_and_dialog():
    cpp = _read(CPP)
    assert 'relayGuide.kind = FIELD_BUTTON; relayGuide.label = L"部署说明与代码"; relayGuide.tab = 1;' in cpp
    for label in ("复制 Worker 代码", "打开 Cloudflare", "关闭", "https://dash.cloudflare.com/", "已复制"):
        assert label in cpp
    assert "FindResourceW(nullptr, MAKEINTRESOURCEW(kRelayWorkerResource), RT_RCDATA)" in cpp
    assert "SetClipboardData(CF_UNICODETEXT" in cpp
    assert "别开日志" in cpp
    # The fields after the button moved: the restart checkbox is now index 5.
    assert "ds.fields = {box, note, relay, relayNote, relayGuide};" in cpp
    assert "ds.fields.size() > 5 && ds.fields[5].checked" in cpp


def test_android_guide_button_and_dialog():
    kt = _read(KT)
    assert 'ui.secondary("部署说明与代码") { showRelayGuide() }' in kt
    for label in ("复制 Worker 代码", "保存为文件", "打开 Cloudflare", "关闭", "已复制 Worker 代码", "别开日志"):
        assert label in kt
    assert 'CLOUDFLARE_DASH = "https://dash.cloudflare.com/"' in kt
    guide = kt[kt.index("private fun showRelayGuide()"):kt.index("private fun relayGuideDialog")]
    assert "background.post" in guide and "assets.open(RELAY_WORKER_ASSET)" in guide  # off the main thread
    save = kt[kt.index("private fun saveRelayWorker"):]
    assert '"Download"' in save and 'getExternalFilesDir("export")' in save


def test_relay_hint_says_api_is_forwarded():
    assert NEW_HINT in _read(CPP)
    assert NEW_HINT in _read(KT).replace('" +\n            "', "")
    for text in (_read(CPP), _read(KT)):
        assert "只转发 Noise" not in text and "只转发加密数据" not in text
