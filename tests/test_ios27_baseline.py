"""iOS/iPadOS 27+ runs what was last device-tested on an iPhone with iOS 27
(7bf36ac taps/trees, 7d12a01 startup/typing; 蔡总 2027-01-02). These source checks
keep the 27+ pieces isolated from the changes made for iOS 26 and older."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "ios" / "App" / "Sources"


def read(p: Path) -> str:
    return p.read_text(encoding="utf-8")


def test_ddi_table_puts_27_on_personalized_before_the_cryptex_row():
    s = read(SRC / "Automation.swift")
    table = s[s.index("static let table"):s.index("]", s.index("static let table") + 60)]
    rows = re.findall(r"\(\((\d+), (\d+)\), Plan\(method: \.(\w+)", table)
    assert rows[0] == ("27", "0", "personalized")
    assert ("26", "4", "cryptex") in rows
    assert rows.index(("27", "0", "personalized")) < rows.index(("26", "4", "cryptex"))
    # A DDI cryptex left on 27+ is uninstalled first, and ensureMounted notices it.
    assert "Bridge.uninstallDDICryptex()" in s and "modernSystem" in s
    assert 'Bridge.ddiMounted()["method"]' in s


def test_health_reports_the_really_mounted_method_build_and_signing():
    s = read(SRC / "Commands.swift")
    for key in ("ddi_mounted_method", '"build"', '"signing"'):
        assert key in s
    sig = read(SRC / "Signing.swift")
    assert "get-task-allow" in sig and "embedded" in sig and "SecTaskCopyValueForEntitlement" in sig
    assert "签名没有 get-task-allow（非开发证书），testmanagerd 不会授权，请用开发证书（个人 Apple ID 侧载）重签" in sig
    for kind in ("development", "ad-hoc", "enterprise", "none"):
        assert f'"{kind}"' in sig
    assert "MGBuildCommit" in sig


def test_27_authorizes_with_7bf36acs_authorize_test():
    modern = read(SRC / "XCTPathModern.swift")
    assert "Bridge.xctAuthorizeModern" in modern and "Bridge.xctAuthorize(" not in modern
    more = read(ROOT / "ios/bridge/src/more.rs")
    assert "pub extern \"C\" fn mg_xct_authorize_modern" in more
    assert "self_session_on_rsd_v1" in more
    vendor = read(ROOT / "ios/bridge/vendor/idevice/src/services/dvt/xctest/mod.rs")
    v1 = vendor[vendor.index("pub async fn self_session_on_rsd_v1"):]
    v1 = v1[:v1.index("\n    }\n")]
    assert "ctrl_proxy.authorize_test(ios_major_version, pid).await?;" in v1
    assert "authorize_test_reply" not in v1


def test_27_probe_is_diagnostics_only():
    modern = read(SRC / "XCTPathModern.swift")
    probe = modern[modern.index("func probeUIAccessModern"):]
    assert "interfaceOrientation" not in probe and "testmanagerd_orientation" not in probe
    assert "probeUIAccessModern()" not in modern[modern.index("func readyModern"):modern.index("func checkUIAccessModern")]
    auto = read(SRC / "Automation.swift")
    assert "if Self.path == .legacy, let e = await checkUIAccess()" in auto
    geo = read(SRC / "ScreenGeo.swift")
    # Since 2027-01-02 the orientation never asks testmanagerd (no XCTest from capture / touch).
    assert "MGXCT.interfaceOrientation" not in geo and "XCTSession.shared.ready" not in geo


def test_27_touch_routing_xctest_only_while_automation_on_and_hid_on_refusal():
    ops = read(SRC / "AgentOps.swift")
    modern = ops[ops.index("static func xctGestureModern"):ops.index("/// Strokes [(t_ms, x, y)]")]
    assert "reopenAfterIdle" not in modern and "checkUIAccess" not in modern
    assert "!(await XCTSession.shared.writing)" in modern
    assert "xctFallback = XCTRefusal.is41(e) ? \"refused_41\" : e" in modern
    hit = ops[ops.index("static func hitInfo"):ops.index("await ScreenGeo.refresh(open: false)", ops.index("static func hitInfo"))]
    assert "reopenAfterIdle" not in hit
    cmds = read(SRC / "Commands.swift")
    assert "useXCT = await XCTSession.shared.writing" in cmds
    # ui.tree / find / act / windows still reopen (271fc37's honest reporting kept).
    assert "if let e = await XCTSession.shared.reopenAfterIdle() { return e }" in read(SRC / "CommandsMore.swift")


def test_27_mgxct_startup_and_synthesis_baseline():
    m = read(SRC / "MGXCT.m")
    assert "if (enableLate && !modernPath)" in m
    assert "if (enableGaveUp && !modernPath)" in m
    syn = m[m.index("+ (NSString *)synthesizeModern:"):m.index("+ (NSString *)synthesize:(id)record")]
    assert "swallowed" not in syn and "eventPathSetting" not in syn
    assert "if (modernPath) return [self synthesizeModern:record timeout:timeout];" in m
    assert "MGXCT.setModernPath(path == .modern)" in read(SRC / "Automation.swift")


def test_27_records_default_portrait():
    # Portrait records are the default on every system since 2027-01-02 (below 27 the
    # record default put landscape taps in the wrong place on iPadOS 26.7.3); 27+ unchanged.
    geo = read(SRC / "ScreenGeo.swift")
    assert '(UserDefaults.standard.string(forKey: rotationKey) ?? "portrait") == "record" ? "record" : "portrait"' in geo


def test_ios_yml_builds_two_ipas():
    y = read(ROOT / ".github/workflows/ios.yml")
    assert "MuseGadget-ios27.ipa" in y and "rm -rf build/P27/Payload/MuseGadget.app/PlugIns" in y
    assert "name: MuseGadget-ios27" in y and "name: MuseGadget-unsigned" in y
    assert "MGBuildCommit" in y and "MGBuildVariant ios27" in y
    assert "MuseGadget-ios27.ipa" in read(ROOT / ".github/workflows/release.yml")


def test_bridge_headers_agree():
    a = set(re.findall(r"char \*(mg_\w+)\(", read(ROOT / "ios/bridge/musebridge.h")))
    b = set(re.findall(r"char \*(mg_\w+)\(", read(SRC / "MuseGadget-Bridging-Header.h")))
    assert a == b
    rust = set(re.findall(r'pub extern "C" fn (mg_\w+)', read(ROOT / "ios/bridge/src/lib.rs") + read(ROOT / "ios/bridge/src/more.rs") + read(ROOT / "ios/bridge/src/lockpair.rs")))
    assert {"mg_ddi_mounted", "mg_uninstall_ddi_cryptex", "mg_xct_authorize_modern"} <= a & rust
    assert a <= rust


def test_no_claim_that_433cf68_was_tested_on_ios27():
    for name in ("XCTPath.swift", "XCTPathModern.swift"):
        s = read(SRC / name)
        assert "433cf68 and later were not tested" in s or "NOT tested" in s


def test_27_testmanagerd_refusal_is_sticky_per_automation_session():
    ref = read(SRC / "XCTRefusal.swift")
    assert "testmanagerd 拒绝 UI 操作（41）：签名和镜像都正常，请试：设置 › 开发者 › 启用 UI 自动化 关掉再开并重启" in ref
    for k in ['"count"', '"first_at"', '"last_error"', '"actions_refused"']:
        assert k in ref
    modern = read(SRC / "XCTPathModern.swift")
    start = modern.index("automation = true")
    assert "XCTRefusal.automationOpened()" in modern[start:start + 400]
    auto = read(SRC / "Automation.swift")
    assert "XCTRefusal.note(e, source: source)" in auto
    assert "if XCTSession.path == .modern { return XCTRefusal.authorized }" in auto
    assert '"testmanagerd_refusal"] = XCTRefusal.report' in auto
    ops = read(SRC / "AgentOps.swift")
    modern_touch = ops[ops.index("static func xctGestureModern"):ops.index("/// Strokes [(t_ms, x, y)]")]
    assert 'xctFallback = "refused_41"' in modern_touch
    assert 'UIAccess.denied(e, source: "hit_test")' in ops
    cmds = read(SRC / "Commands.swift")
    assert 'p["testmanagerd_refusal"] = XCTRefusal.report' in cmds


def test_27_typing_is_not_reported_done_without_proof():
    cmds = read(SRC / "Commands.swift")
    assert 'r["reason"] = "typing_not_verified"' in cmds
    assert 'extra["verified_by"] = "ocr"' in cmds
    auto = read(SRC / "Automation.swift")
    assert "if Self.path == .modern, XCTRefusal.actionsRefused, !UIAccess.sendAnyway" in auto
    out = read(SRC / "ActionOutcome.swift")
    assert '"typing_not_verified": unknown' in out and 'sentUnverified = "sent_unverified"' in out


def test_27_taps_checked_against_the_screen_and_hid_stream_diagnostics():
    ops = read(SRC / "AgentOps.swift")
    assert 'p["outcome"] = ActionOutcome.sentUnverified' in ops
    rs = read(ROOT / "ios/bridge/src/lib.rs")
    assert "fn stream_fresh(s: &Stream)" in rs and "!stream_fresh(k)" in rs
    assert '"stream": stream' in rs and "MIN_TOUCH_GAP_MS" in rs


def test_capture_touches_no_testmanagerd_and_never_drops_a_held_tunnel():
    cmds = read(SRC / "Commands.swift")
    shot = cmds[cmds.index("static func takeShot"):cmds.index("static var lastCaptureDigest")]
    assert "await ScreenGeo.refresh(maxAge: 0, open: false)" in shot and "MGXCT" not in shot
    assert "XCTSession.shared" not in shot
    cap = cmds[cmds.index("static func capture("):cmds.index("// MARK: touch")]
    assert "MGXCT" not in cap and "XCTSession.shared.ready" not in cap and "automation_lost" in cap
    bridge = read(SRC / "Bridge.swift")
    assert "if !kind.before, xctHeld() {" in bridge
    rs = read(ROOT / "ios/bridge/src/lib.rs")
    assert "let held = more::xct_held();" in rs and "!complete && !held" in rs
    assert "SHOT_CACHED_FIRST_TIMEOUT" not in rs
    auto = read(SRC / "Automation.swift")
    assert "func noteUse() { if automation { lastUse = Date() } }" in auto


def test_27_capture_is_rc2s_dvt_screenshot_only_and_no_session_diagnostics():
    cmds = read(SRC / "Commands.swift")
    shot = cmds[cmds.index("static func takeShot"):cmds.index("static var lastCaptureDigest")]
    # 27+: no orientation read at all in the capture; every refresh / settle sits in the
    # legacy block (2027-01-02: settle after a turn, below 27 only).
    legacy_at = shot.index("if legacy {\n            let since")
    before, legacy = shot[:legacy_at], shot[legacy_at:]
    assert "ScreenGeo.refresh" not in before and "AwakeGate" not in before
    # 2027-01-03: the gravity read rides along with the shot below 27 only; 27+ reads nothing.
    assert "let legacy = XCTSession.path == .legacy" in before
    assert "async let gravityRead: Int? = ScreenGeo.gravityIf(legacy)" in before
    geo = read(SRC / "ScreenGeo.swift")
    assert "guard on else { return nil }" in geo[geo.index("static func gravityIf"):]
    end = legacy.index("\n        let o = ScreenGeo.orientation")
    assert "ScreenGeo.refresh" not in legacy[end:]
    modern = read(SRC / "XCTPathModern.swift")
    assert "MGXCT.sessionDiagnostics()" not in modern
    auto = read(SRC / "Automation.swift")
    assert "if Self.path == .legacy || UIAccess.wantDiagnostics { r[\"runner\"] = MGXCT.sessionDiagnostics() }" in auto
