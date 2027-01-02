"""iOS orientation: one coordinate model (ios/App/Sources/Orient.swift), used by every
touch path below iOS 27; 27+ keeps its device-tested conversion bit for bit.

The Swift math itself runs in CI (ios.yml step "Orientation math tests":
ios/Tests/main.swift on the macOS runner). Here: the same formulas mirrored in Python
with the same vectors (iPad Pro 11" 834x1194 pt, screenshots 720x1031 / 720x503 from the
2027-01-02 device report), the derivation of the reported landings, and source checks
that every path uses the one conversion."""
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "ios" / "App" / "Sources"
PORTRAIT = (834.0, 1194.0)
SHOTS = {1: (720, 1031), 2: (720, 1031), 3: (720, 503), 4: (720, 503)}


def read(name: str) -> str:
    return (SRC / name).read_text(encoding="utf-8")


# --- the mirror of Orient.swift ---------------------------------------------------

def ui_size(o):
    w, h = PORTRAIT
    return (h, w) if o in (3, 4) else (w, h)


def ui_to_portrait(p, o):
    w, h = PORTRAIT
    x, y = p
    return {2: (w - x, h - y), 3: (w - y, x), 4: (y, h - x)}.get(o, (x, y))


def portrait_to_ui(p, o):
    w, h = PORTRAIT
    x, y = p
    return {2: (w - x, h - y), 3: (y, w - x), 4: (h - y, x)}.get(o, (x, y))


def portrait_rect_to_ui(r, o):
    w, h = PORTRAIT
    x, y, rw, rh = r
    if o == 2:
        return (w - (x + rw), h - (y + rh), rw, rh)
    if o == 3:
        return (y, w - (x + rw), rh, rw)
    if o == 4:
        return (h - (y + rh), x, rh, rw)
    return r


def panel_fraction(x, y, o):
    return {2: (1 - x, 1 - y), 3: (1 - y, x), 4: (y, 1 - x)}.get(o, (x, y))


def event_point(p, o, mode="portrait"):
    return p if mode == "record" else ui_to_portrait(p, o)


def holds(r, p, slack=2.0):
    x, y, w, h = r
    return w > 0 and h > 0 and x - slack <= p[0] <= x + w + slack and y - slack <= p[1] <= y + h + slack


def close(a, b, eps=1e-9):
    return all(abs(i - j) <= eps for i, j in zip(a, b))


# --- the formulas in Orient.swift are the mirrored ones ----------------------------

def test_orient_swift_formulas_match_the_mirror():
    s = read("Orient.swift")
    body = s[s.index("static func uiToPortrait"):s.index("static func portraitToUI")]
    assert "case 2: return CGPoint(x: s.width - p.x, y: s.height - p.y)" in body
    assert "case 3: return CGPoint(x: s.width - p.y, y: p.x)" in body
    assert "case 4: return CGPoint(x: p.y, y: s.height - p.x)" in body
    body = s[s.index("static func portraitToUI"):s.index("static func portraitRectToUI")]
    assert "case 3: return CGPoint(x: p.y, y: s.width - p.x)" in body
    assert "case 4: return CGPoint(x: s.height - p.y, y: p.x)" in body
    body = s[s.index("static func panelFraction"):s.index("// MARK: pre-tap check")]
    assert "case 3: return (1 - y, x)" in body and "case 4: return (y, 1 - x)" in body
    assert 'mode == "record" ? ui : uiToPortrait(ui, o, portrait)' in s
    assert 'mode == "record" ? ((1...4).contains(o) ? o : 1) : 1' in s


@pytest.mark.parametrize("o", [1, 2, 3, 4])
def test_inverse_and_hid_agree_in_every_orientation(o):
    uw, uh = ui_size(o)
    for k in range(30):
        p = (k * uw / 30 + 3.5, (29 - k) * uh / 30 + 1.25)
        assert close(portrait_to_ui(ui_to_portrait(p, o), o), p)
        pp = ui_to_portrait(p, o)
        hid = panel_fraction(p[0] / uw, p[1] / uh, o)
        assert close(hid, (pp[0] / PORTRAIT[0], pp[1] / PORTRAIT[1]))


@pytest.mark.parametrize("o", [1, 2, 3, 4])
def test_tap_from_screenshot_pixel_lands_on_the_aimed_point(o):
    iw, ih = SHOTS[o]
    uw, uh = ui_size(o)
    assert (iw > ih) == (uw > uh)
    px = (iw * 0.21, ih * 0.77)
    ui = (px[0] / iw * uw, px[1] / ih * uh)
    assert close(portrait_to_ui(event_point(ui, o), o), ui)


@pytest.mark.parametrize("o,edge", [(1, "bottom"), (2, "top"), (3, "left"), (4, "right")])
def test_app_switcher_drag_starts_at_the_bottom_edge_of_the_current_orientation(o, edge):
    uw, uh = ui_size(o)
    x, y = event_point((0.5 * uw, 0.997 * uh), o)
    w, h = PORTRAIT
    got = ("bottom" if y > h * 0.99 else "top" if y < h * 0.01 else
           "left" if x < w * 0.01 else "right" if x > w * 0.99 else "none")
    assert got == edge
    assert close(event_point((0.5 * uw, 0.5 * uh), o), (w / 2, h / 2))


@pytest.mark.parametrize("o", [1, 2, 3, 4])
def test_tree_frame_and_hit_space(o):
    uw, uh = ui_size(o)
    f = (uw * 0.1, uh * 0.6, uw * 0.2, uh * 0.08)
    c = (f[0] + f[2] / 2, f[1] + f[3] / 2)
    pc = ui_to_portrait(c, o)
    land = o in (3, 4)
    pw, ph = (f[3], f[2]) if land else (f[2], f[3])
    pf = (pc[0] - pw / 2, pc[1] - ph / 2, pw, ph)
    assert close(portrait_rect_to_ui(pf, o), f, 1e-6)
    assert holds(f, c)
    if o != 1:
        assert not holds(pf, c)            # read as UI points it would be "unverified"
        assert holds(portrait_rect_to_ui(pf, o), c)


def test_portrait_is_the_identity():
    for i in range(51):
        p = (i * 16.68, i * 23.88)
        assert event_point(p, 1) == p
        assert portrait_rect_to_ui((p[0], p[1], 10, 20), 1) == (p[0], p[1], 10, 20)


# --- the device report, derived ---------------------------------------------------

def key_center(col, row, top, ui):
    cw, rh = ui[0] / 4, (ui[1] - top) / 5
    return (cw * (col + 0.5), top + rh * (row + 0.5))


def key_at(p, top, ui):
    if not (0 <= p[0] < ui[0] and top <= p[1] < ui[1]):
        return None
    return (int(p[0] // (ui[0] / 4)), int((p[1] - top) // ((ui[1] - top) / 5)))


@pytest.mark.parametrize("top", [90 + 10 * i for i in range(38)])
def test_record_mode_put_7_on_2_in_landscape_right_and_the_fix_does_not(top):
    """touch_rotation record: UI points + record orientation 3. testmanagerd read the
    numbers as portrait panel points, so UI point P landed at portraitToUI(P): for every
    keypad top between 90 and 460 pt the 7 key's centre lands inside the 2 key."""
    ui = ui_size(3)
    seven = key_center(0, 1, top, ui)
    assert key_at(portrait_to_ui(seven, 3), top, ui) == (1, 3)      # col 2, row 4 = "2"
    assert key_at(portrait_to_ui(event_point(seven, 3), 3), top, ui) == (0, 1)


def test_upside_down_record_mode_is_a_point_mirror():
    ui = ui_size(2)
    clear = key_center(0, 0, 520, ui)
    assert close(portrait_to_ui(clear, 2), (ui[0] - clear[0], ui[1] - clear[1]))
    assert close(portrait_to_ui(event_point(clear, 2), 2), clear)


# --- every path uses the one conversion -------------------------------------------

def test_legacy_touch_paths_use_orient_and_the_explicit_record_api():
    ag = read("AgentOps.swift")
    legacy = ag[ag.index("static func xctGesture("):ag.index("static func xctGestureModern(")]
    assert "ScreenGeo.settle()" in legacy and "orientation_unsettled" in legacy
    assert "ScreenGeo.eventPoint(Orient.fractionToUI(" in legacy
    assert "recordOrientation:" in legacy
    # 27+ gesture code is the device-tested one: UI points, MGXCT converts (unchanged).
    modern = ag[ag.index("static func xctGestureModern("):ag.index("static func sendStrokes(")]
    assert "MGXCT.gesture(box.params[\"fingers\"] as? [[[NSNumber]]] ?? [], name: box.params[\"name\"] as? String ?? \"gesture\") }" in modern
    assert "settle" not in modern and "Orient." not in modern
    sk = read("SoftKeys.swift")
    assert "MGXCT.tap(at: e, recordOrientation: o)" in sk and "XCTSession.path == .modern" in sk
    geo = read("ScreenGeo.swift")
    assert "Orient.uiToPortrait(p, o ?? orientation, portrait)" in geo
    assert "Orient.portraitRectToUI(r, o ?? orientation, portrait)" in geo
    assert '?? "portrait") == "record" ? "record" : "portrait"' in geo
    br = read("Bridge.swift")
    assert "Orient.panelFraction(x, y, hidOrientation)" in br
    m = (SRC / "MGXCT.m").read_text(encoding="utf-8")
    assert "convert ? eventPoint(point) : point" in m
    assert "return [self gesture:fingers name:name orientation:recordOrientation() convert:YES];" in m
    assert "useLegacyEventCoordinateTransformationPath" in m


def test_every_touch_funnels_into_xct_gesture():
    cm = read("CommandsMore.swift")
    assert "await xctGesture([[(fx, fy, 0)]], name: \"tap\"" in cm          # ui.act click
    assert "name: \"scroll\"" in cm                                          # ui.act scroll
    ag = read("AgentOps.swift")
    assert "if let r = await xctGesture(fingers, name: name, via: via) { return r }" in ag   # multi/pinch strokes
    sw = read("AppSwitcher.swift")
    assert "agentTouch([\"action\": \"drag\", \"unit\": \"fraction\"" in sw


def test_pre_tap_hit_check_is_legacy_only_and_refuses_with_reason():
    ag = read("AgentOps.swift")
    assert 'r["reason"] = "hit_mismatch"' in ag
    fn = ag[ag.index("static func hitMismatch("):]
    assert "guard XCTSession.path == .legacy" in fn
    assert "lastNodesAt > AwakeGate.shared.lastRealInput" in ag
    cm = read("CommandsMore.swift")
    assert "hitMismatch(await hitInfo(cx, cy), target: n" in cm


def test_keep_awake_below_27_pulses_through_xctest_device_events():
    ag = read("AgentOps.swift")
    assert '"pulse_via"' in ag and '"xctest_device_event"' in ag
    assert "MGXCT.deviceEventViaXCUIDevicePage(0x0C, usage: usage, duration: hold, timeout: timeout)" in ag
    assert "LegacyRules.pulseKeyTimeout(hold: hold, elapsed:" in ag
    assert '"brightness-up": (0x6F, 0.03)' in ag and '"volume-down": (0xEA, 0.08)' in ag
    assert "let box = legacyPulse ? await xctPulse(order) : await offPulse(order)" in ag
    assert "UIApplication.shared.isIdleTimerDisabled = true" in ag and "UIApplication.shared.isIdleTimerDisabled = false" in ag
    assert '"volume_app_state"' in ag
    # 27+ pulses stay the device-proven HID buttons.
    br = read("Bridge.swift")
    assert "r = tunnel(repeatable: false) { mg_button(name) }" in br


# --- 2027-01-02 iPad 26.7.3 run of 6a1a55a --------------------------------------------

def test_legacy_pulse_uses_xcuidevice_and_stops_honestly():
    m = (SRC / "MGXCT.m").read_text(encoding="utf-8")
    fn = m[m.index("+ (NSString *)deviceEventViaXCUIDevicePage:"):m.index("+ (NSString *)pressLockButton {")]
    assert "performDeviceEvent:error:" in fn and "onMainThreadExpiring(timeout" in fn
    assert "_XCT_performDeviceEvent" not in fn.split("return onMainThreadExpiring")[1]
    ag = read("AgentOps.swift")
    assert "LegacyRules.stopPulses(consecutiveRefused: legacyPulseRefused" in ag
    assert 'awakeInfo["pulse_via"] = "none"' in ag and '"pulses_off_reason"' in ag and '"awake_only_in_front"' in ag
    rules = read("LegacyRules.swift")
    assert "static let pulseRefusalsToStop = 3" in rules


def test_legacy_capture_settles_and_always_reports_settle_ms():
    cm = read("Commands.swift")
    fn = cm[cm.index("static func takeShot()"):cm.index("static var lastCaptureDigest")]
    assert "LegacyRules.captureSettle(" in fn and "LegacyRules.captureReuse(" in fn and "LegacyRules.gravityWait(" in fn
    assert 'out["orientation_settle_ms"] = settleMs' in fn and 'out["orientation_unsettled"] = unsettled' in fn
    assert 'out["orientation_read"] = readHow' in fn and "ScreenGeo.markDisagreementStanding()" in fn
    assert "if legacy {" in fn
    assert '"orientation_settle_ms", "orientation_unsettled"' in cm
    ag = read("AgentOps.swift")
    assert 'out["orientation_settle_ms"] = settled.waitedMs      // always' in ag


def test_stored_record_rotation_is_migrated_once_below_27():
    geo = read("ScreenGeo.swift")
    fn = geo[geo.index("static func migrateStoredRotation()"):]
    assert "guard XCTSession.path == .legacy, !d.bool(forKey: rotationMigratedKey)" in fn
    assert "d.removeObject(forKey: rotationKey)" in fn and "EventLog.add(" in fn
    app = read("MuseGadgetApp.swift")
    assert "ScreenGeo.migrateStoredRotation()" in app
    cm = read("Commands.swift")
    assert "UserDefaults.standard.set(true, forKey: ScreenGeo.rotationMigratedKey)" in cm


def test_hit_note_warns_without_refusing():
    ag = read("AgentOps.swift")
    assert 'p["hit_note"] = n' in ag
    fn = ag[ag.index("static func hitNote(_ hit:"):ag.index("static func hitMismatch(")]
    assert "return nil" in fn and "fail(" not in fn
    assert "treeStale: lastNodesAt <= AwakeGate.shared.lastRealInput" in fn


def test_ci_compiles_legacy_rules_into_the_math_tests():
    yml = (ROOT / ".github/workflows/ios.yml").read_text(encoding="utf-8")
    assert "ios/App/Sources/LegacyRules.swift ios/App/Sources/TreeLines.swift ios/Tests/main.swift" in yml


def test_rc3_selftest_regression_fixes_2027_01_03():
    ag = read("AgentOps.swift")
    st = ag[ag.index("static func selftest("):ag.index("// MARK: 9. keep awake")]
    # hit test: same points as a tap (Orient.hitAsks), answered-empty passes below 27 only
    assert "if !modern, LegacyRules.hitAnsweredEmpty(MGXCT.lastHitError())" in st
    assert 'out["timing_ms"] = timing' in st and "main_thread_event_s" in st
    assert "lastShotTiming" in st
    hit = ag[ag.index("static func hitInfo("):ag.index("static func hitInfo(") + 4000]
    assert "Orient.hitAsks(CGPoint(x: fx, y: fy), o, portrait, mode: ScreenGeo.rotationMode)" in hit
    # pulses: no XCUIDevice press with this app in front or into a fresh command (legacy only)
    assert "} else if XCTSession.path == .legacy,\n                              let hold = LegacyRules.pulseSkip(" in ag
    acc = read("Accounts.swift")
    assert "Commands.runningCommands[running] = Date()" in acc
    geo = read("ScreenGeo.swift")
    settle = geo[geo.index("static func settle()"):geo.index("// MARK: settings kept from older builds")]
    assert "let open = openDisagreement" in settle and "markDisagreementStanding()" in settle
    orient = read("Orient.swift")
    assert "static func hitAsks(" in orient


def test_legacy_unlock_wakes_through_xcuidevice_and_reports_via():
    au = read("AutoUnlock.swift")
    assert "MGXCT.pressHomeViaXCUIDevice(4)" in au and 'wakeVia = "xcuidevice_home"' in au
    assert 'typeVia = "keypad_taps"' in au and 'typeVia = "xctest_type"' in au
    assert '"wake_via"' in au and '"type_via"' in au
    # 27+ keeps the CoreDevice HID wake and typing
    assert 'wakeVia = "hid"\n        let r = await Commands.off { Bridge.button("home") }' in au
    assert "let t = await Commands.off { Bridge.type(code) }" in au
    m = (SRC / "MGXCT.m").read_text(encoding="utf-8")
    fn = m[m.index("+ (NSString *)pressHomeViaXCUIDevice:"):m.index("+ (NSString *)prepare {")]
    assert "onMainThreadExpiring(timeout" in fn and '"pressButton:"' in fn
    ex = m[m.index("static NSString *onMainThreadExpiring(NSTimeInterval timeout, NSString *(^work)(void)) {"):]
    assert "if (expired) return;" in ex


def test_low_power_mode_reported_and_logged_ios():
    ka = read("KeepAlive.swift")
    assert "NSProcessInfoPowerStateDidChange" in ka and "isLowPowerModeEnabled" in ka
    cm = read("Commands.swift")
    assert 'p["low_power_mode"] = KeepAlive.lowPowerMode' in cm
    ag = read("AgentOps.swift")
    assert 'r["low_power_mode"] = KeepAlive.lowPowerMode' in ag
