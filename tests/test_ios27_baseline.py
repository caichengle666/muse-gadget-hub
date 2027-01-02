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
    assert 'if XCTSession.path == .legacy { UIAccess.ok("testmanagerd_orientation") }' in geo


def test_27_touch_routing_xctest_only_while_automation_on_and_hid_on_refusal():
    ops = read(SRC / "AgentOps.swift")
    modern = ops[ops.index("static func xctGestureModern"):ops.index("/// Strokes [(t_ms, x, y)]")]
    assert "reopenAfterIdle" not in modern and "checkUIAccess" not in modern
    assert "!(await XCTSession.shared.writing)" in modern
    assert "xctFallback = e" in modern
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
    geo = read(SRC / "ScreenGeo.swift")
    assert 'XCTSession.path == .modern ? "portrait" : "record"' in geo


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
