// Orientation math tests for ios/App/Sources/Orient.swift (the one coordinate model).
// Run on the macOS CI runner (ios.yml):
//   swiftc ios/App/Sources/Orient.swift ios/App/Sources/LegacyRules.swift ios/Tests/main.swift -o /tmp/orient-tests && /tmp/orient-tests
// Exits non-zero on the first failed group, printing every failure.
import CoreGraphics
import Foundation

var failures = 0
var checks = 0
func expect(_ ok: Bool, _ what: @autoclosure () -> String) {
    checks += 1
    if !ok { failures += 1; print("FAIL: \(what())") }
}
func near(_ a: CGPoint, _ b: CGPoint, _ eps: CGFloat = 1e-9) -> Bool { abs(a.x - b.x) <= eps && abs(a.y - b.y) <= eps }
func near(_ a: CGRect, _ b: CGRect, _ eps: CGFloat = 1e-9) -> Bool {
    abs(a.minX - b.minX) <= eps && abs(a.minY - b.minY) <= eps && abs(a.width - b.width) <= eps && abs(a.height - b.height) <= eps
}

// iPad Pro 11" (iPad13,4): 834 x 1194 pt portrait. Screenshots from the 2027-01-02
// device report: 720 x 1031 (portrait, upside down), 720 x 503 (landscape).
let portrait = CGSize(width: 834, height: 1194)
let shotPortrait = CGSize(width: 720, height: 1031)
let shotLandscape = CGSize(width: 720, height: 503)
let all = [1, 2, 3, 4]
func shot(_ o: Int) -> CGSize { Orient.isLandscape(o) ? shotLandscape : shotPortrait }

// MARK: 1. byte-identical with the code it replaced (27+ uses these through ScreenGeo / Bridge)

// Verbatim copies of the formulas before 2027-01-02 (ScreenGeo.toPortrait / fromPortrait,
// Bridge.panel, MGXCT.m eventPoint).
func oldToPortrait(_ p: CGPoint, _ o: Int, _ s: CGSize) -> CGPoint {
    switch o {
    case 2: return CGPoint(x: s.width - p.x, y: s.height - p.y)
    case 3: return CGPoint(x: s.width - p.y, y: p.x)
    case 4: return CGPoint(x: p.y, y: s.height - p.x)
    default: return p
    }
}
func oldFromPortrait(_ r: CGRect, _ o: Int, _ s: CGSize) -> CGRect {
    guard r.width > 0 || r.height > 0 else { return r }
    switch o {
    case 2: return CGRect(x: s.width - r.maxX, y: s.height - r.maxY, width: r.width, height: r.height)
    case 3: return CGRect(x: r.minY, y: s.width - r.maxX, width: r.height, height: r.width)
    case 4: return CGRect(x: s.height - r.maxY, y: r.minX, width: r.height, height: r.width)
    default: return r
    }
}
func oldPanel(_ x: Double, _ y: Double, _ o: Int) -> (Double, Double) {
    switch o {
    case 2: return (1 - x, 1 - y)
    case 3: return (1 - y, x)
    case 4: return (y, 1 - x)
    default: return (x, y)
    }
}
func oldObjCEventPoint(_ p: CGPoint, _ o: Int, _ s: CGSize, convert: Bool) -> CGPoint {
    if !convert || o == 1 || s.width <= 0 || s.height <= 0 { return p }
    let w = min(s.width, s.height), h = max(s.width, s.height)
    switch o {
    case 2: return CGPoint(x: w - p.x, y: h - p.y)
    case 3: return CGPoint(x: w - p.y, y: p.x)
    case 4: return CGPoint(x: p.y, y: h - p.x)
    default: return p
    }
}

for o in all {
    let ui = Orient.uiSize(portrait, o)
    for i in 0...20 {
        for j in 0...20 {
            let f = CGPoint(x: Double(i) / 20, y: Double(j) / 20)
            let p = Orient.fractionToUI(f, ui: ui)
            expect(Orient.uiToPortrait(p, o, portrait) == oldToPortrait(p, o, portrait), "uiToPortrait == old, o=\(o) p=\(p)")
            expect(Orient.eventPoint(p, o, portrait, mode: "portrait") == oldObjCEventPoint(p, o, portrait, convert: true),
                   "eventPoint(portrait) == MGXCT eventPoint, o=\(o) p=\(p)")
            expect(Orient.eventPoint(p, o, portrait, mode: "record") == p, "record mode leaves UI points, o=\(o)")
            let a = Orient.panelFraction(Double(f.x), Double(f.y), o), b = oldPanel(Double(f.x), Double(f.y), o)
            expect(a.0 == b.0 && a.1 == b.1, "panelFraction == Bridge.panel, o=\(o) f=\(f)")
            let r = CGRect(x: p.x * 0.5, y: p.y * 0.5, width: 40 + Double(i), height: 30 + Double(j))
            expect(Orient.portraitRectToUI(r, o, portrait) == oldFromPortrait(r, o, portrait), "portraitRectToUI == old, o=\(o) r=\(r)")
        }
    }
}
// Portrait: every conversion is the identity (27+ portrait behaviour unchanged, bit for bit).
for i in 0...50 {
    let p = CGPoint(x: Double(i) * 16.68, y: Double(i) * 23.88)
    expect(Orient.eventPoint(p, 1, portrait, mode: "portrait") == p, "portrait eventPoint is identity")
    expect(Orient.recordOrientation(1, mode: "portrait") == 1, "portrait record orientation 1")
    expect(Orient.portraitRectToUI(CGRect(origin: p, size: CGSize(width: 10, height: 20)), 1, portrait) == CGRect(origin: p, size: CGSize(width: 10, height: 20)), "portrait frames unchanged")
}

// MARK: 2. the chain, all 4 orientations x (tap, drag edges, tree frames, hit-test space)

for o in all {
    let ui = Orient.uiSize(portrait, o)
    let img = shot(o)
    expect(Orient.isLandscape(o) == (ui.width > ui.height), "UI size shape, o=\(o)")
    // Inverse pairs.
    for k in 0..<30 {
        let p = CGPoint(x: Double(k) * ui.width / 30 + 3.5, y: Double(29 - k) * ui.height / 30 + 1.25)
        expect(near(Orient.portraitToUI(Orient.uiToPortrait(p, o, portrait), o, portrait), p), "portraitToUI inverts uiToPortrait, o=\(o)")
        // The XCTest path (portrait points) and the HID path (panel fractions) reach the
        // same place on the glass.
        let pp = Orient.uiToPortrait(p, o, portrait)
        let f = Orient.uiToFraction(p, ui: ui)
        let hid = Orient.panelFraction(Double(f.x), Double(f.y), o)
        expect(abs(hid.0 - Double(pp.x / portrait.width)) < 1e-9 && abs(hid.1 - Double(pp.y / portrait.height)) < 1e-9,
               "XCTest portrait point == HID panel fraction, o=\(o) p=\(p)")
    }
    // Tap: a pixel of the upright screenshot -> UI -> event; "landing" = where the portrait
    // point shows up on the upright screen = the same UI point.
    let px = CGPoint(x: img.width * 0.21, y: img.height * 0.77)
    let uiP = Orient.fractionToUI(Orient.pixelToFraction(px, image: img), ui: ui)
    let ev = Orient.eventPoint(uiP, o, portrait, mode: "portrait")
    expect(near(Orient.portraitToUI(ev, o, portrait), uiP), "tap lands on the aimed UI point, o=\(o)")
    expect(Orient.recordOrientation(o, mode: "portrait") == 1, "record orientation 1, o=\(o)")
    // Drag: the App Switcher's bottom-edge drag (0.5, 0.997) -> (0.5, 0.5) starts on the
    // panel edge that is the screen's bottom in this orientation.
    let start = Orient.eventPoint(Orient.fractionToUI(CGPoint(x: 0.5, y: 0.997), ui: ui), o, portrait, mode: "portrait")
    let end = Orient.eventPoint(Orient.fractionToUI(CGPoint(x: 0.5, y: 0.5), ui: ui), o, portrait, mode: "portrait")
    let edge: String
    if start.y > portrait.height * 0.99 { edge = "panel_bottom" }
    else if start.y < portrait.height * 0.01 { edge = "panel_top" }
    else if start.x < portrait.width * 0.01 { edge = "panel_left" }
    else if start.x > portrait.width * 0.99 { edge = "panel_right" }
    else { edge = "none" }
    // portrait: bottom; upside down: the panel's top; landscape right (UI top = panel right
    // edge): the UI bottom = panel left; landscape left: panel right.
    let want = [1: "panel_bottom", 2: "panel_top", 3: "panel_left", 4: "panel_right"][o]!
    expect(edge == want, "app switcher drag starts at \(want) in o=\(o), got \(edge) \(start)")
    expect(near(end, CGPoint(x: portrait.width / 2, y: portrait.height / 2)), "drag ends mid-screen, o=\(o)")
    // Tree frames given in portrait points -> UI points hold the UI point of their center.
    let uiFrame = CGRect(x: ui.width * 0.1, y: ui.height * 0.6, width: ui.width * 0.2, height: ui.height * 0.08)
    let c = CGPoint(x: uiFrame.midX, y: uiFrame.midY)
    let pc = Orient.uiToPortrait(c, o, portrait)
    let portraitFrame = CGRect(x: pc.x - (Orient.isLandscape(o) ? uiFrame.height : uiFrame.width) / 2,
                               y: pc.y - (Orient.isLandscape(o) ? uiFrame.width : uiFrame.height) / 2,
                               width: Orient.isLandscape(o) ? uiFrame.height : uiFrame.width,
                               height: Orient.isLandscape(o) ? uiFrame.width : uiFrame.height)
    expect(near(Orient.portraitRectToUI(portraitFrame, o, portrait), uiFrame, 1e-6), "tree frame portrait -> UI, o=\(o)")
    // Hit-test space: an answer in UI points is read as "ui", one in portrait points as
    // "portrait"; an answer that holds the point neither way is nil (unverified).
    let hitUI = Orient.hitFrameInUI(uiFrame, holding: c, o, portrait)
    expect(hitUI?.1 == "ui" && near(hitUI!.0, uiFrame), "hit frame in UI points, o=\(o)")
    if o != 1 {
        let hitP = Orient.hitFrameInUI(portraitFrame, holding: c, o, portrait)
        // Upside down: a frame symmetric about the centre could hold it both ways; this one does not.
        expect(hitP?.1 == "portrait" && near(hitP!.0, uiFrame, 1e-6), "hit frame in portrait points, o=\(o) \(String(describing: hitP))")
    }
    let far = CGRect(x: 1, y: 1, width: 5, height: 5)
    expect(Orient.hitFrameInUI(far, holding: c, o, portrait) == nil, "hit frame elsewhere = unverified, o=\(o)")
}

// MARK: 3. the pre-tap check

let key7 = CGRect(x: 0, y: 406.8, width: 298.5, height: 106.8)
let key2 = CGRect(x: 298.5, y: 620.4, width: 298.5, height: 106.8)
expect(Orient.sameTarget(hitFrame: key2, hitText: "2", target: key7, targetText: "7") == "mismatch", "7 vs 2 = mismatch")
expect(Orient.sameTarget(hitFrame: key7, hitText: "7", target: key7, targetText: "7") == "match", "same key = match")
expect(Orient.sameTarget(hitFrame: key7.insetBy(dx: 40, dy: 20), hitText: "", target: key7, targetText: "7") == "match", "label inside its button = match")
expect(Orient.sameTarget(hitFrame: .zero, hitText: "", target: key7, targetText: "7") == "unknown", "no frame, no text = unknown")

// MARK: 4. the device report, derived (iPad13,4, iPadOS 26.7.3, be8aa18, touch_rotation record)
//
// With touch_rotation record the record carried orientation 3 and UI points. If testmanagerd
// ignores the record's orientation and reads the numbers as PORTRAIT panel points, a UI point
// P lands at portraitToUI(P). Calculator in landscape: 4 key columns across the 1194 pt
// width, 5 rows filling the screen below the display (row 1 AC/⌫ +/- % ÷, row 2 7 8 9 ×,
// row 3 4 5 6 -, row 4 1 2 3 +, row 5 🖩 0 . =). For EVERY keypad top between 88 pt and 460 pt
// (the keypad filling the lower 45-90 % of the screen) the centre of 7 lands on 2.
func keyCenter(col: Int, row: Int, top: CGFloat, ui: CGSize) -> CGPoint {
    let cw = ui.width / 4, rh = (ui.height - top) / 5
    return CGPoint(x: cw * (CGFloat(col) + 0.5), y: top + rh * (CGFloat(row) + 0.5))
}
func keyAt(_ p: CGPoint, top: CGFloat, ui: CGSize) -> (Int, Int)? {
    guard p.y >= top, p.x >= 0, p.x < ui.width, p.y < ui.height else { return nil }
    return (Int(p.x / (ui.width / 4)), Int((p.y - top) / ((ui.height - top) / 5)))
}
let uiL = Orient.uiSize(portrait, 3)
var tops = 0
for t in stride(from: 90.0, through: 460.0, by: 10.0) {
    let seven = keyCenter(col: 0, row: 1, top: t, ui: uiL)
    let landed = Orient.portraitToUI(seven, 3, portrait)             // the bug: UI numbers read as portrait
    expect(keyAt(landed, top: t, ui: uiL).map { $0 == (1, 3) } == true, "record bug: 7 lands on 2 (top \(t)), landed \(landed)")
    let fixed = Orient.portraitToUI(Orient.eventPoint(seven, 3, portrait, mode: "portrait"), 3, portrait)
    expect(keyAt(fixed, top: t, ui: uiL).map { $0 == (0, 1) } == true, "fix: 7 lands on 7 (top \(t))")
    tops += 1
}
expect(tops == 38, "tops covered")
// Upside down: the same bug lands at the point mirrored through the screen's centre.
let uiU = Orient.uiSize(portrait, 2)
let clear = keyCenter(col: 0, row: 0, top: 520, ui: uiU)
let mirrored = Orient.portraitToUI(clear, 2, portrait)
expect(near(mirrored, CGPoint(x: uiU.width - clear.x, y: uiU.height - clear.y)), "upside-down bug = point mirror")
expect(near(Orient.portraitToUI(Orient.eventPoint(clear, 2, portrait, mode: "portrait"), 2, portrait), clear), "fix: upside-down lands on the aimed key")

// MARK: 5. settle after a turn

expect(Orient.settleWait(sinceTurn: nil) == 0, "no turn: no wait")
expect(abs(Orient.settleWait(sinceTurn: 0.1) - 0.5) < 1e-9, "0.1 s after a turn: wait 0.5 s")
expect(Orient.settleWait(sinceTurn: 0.6) == 0, "settled at 0.6 s")
expect(Orient.settleWait(sinceTurn: 5) == 0, "long after: no wait")

// MARK: 6. below-27 rules (LegacyRules.swift)

// keep_awake: one unanswered pulse or 3 refusals in a row stop pulses.
expect(LegacyRules.stopPulses(consecutiveRefused: 0, noAnswer: true), "no answer stops at once")
expect(!LegacyRules.stopPulses(consecutiveRefused: 2, noAnswer: false), "2 refusals go on")
expect(LegacyRules.stopPulses(consecutiveRefused: 3, noAnswer: false), "3 refusals stop")
// capture settle
expect(LegacyRules.captureSettle(disagreed: false, sinceTurn: nil, gravityDisagrees: false) == nil, "steady: no settle")
expect(LegacyRules.captureSettle(disagreed: false, sinceTurn: 0.2, gravityDisagrees: false).map { $0.reason == "turned" && abs($0.wait - 0.4) < 1e-9 } == true, "turned 0.2 s ago: wait 0.4")
expect(LegacyRules.captureSettle(disagreed: true, sinceTurn: 5, gravityDisagrees: false)?.reason == "shape_vs_springboard", "shape vs springboard")
expect(LegacyRules.captureSettle(disagreed: false, sinceTurn: nil, gravityDisagrees: true)?.reason == "gravity", "gravity")
expect(LegacyRules.captureSettle(disagreed: true, sinceTurn: 0.1, gravityDisagrees: true)?.reason == "turned", "a turn wins")
// the stored touch_rotation of older builds
expect(LegacyRules.dropStoredRotation(stored: "record", migrated: false), "old record dropped")
expect(!LegacyRules.dropStoredRotation(stored: "record", migrated: true), "record set on this build stays")
expect(!LegacyRules.dropStoredRotation(stored: "portrait", migrated: false), "portrait stays")
expect(!LegacyRules.dropStoredRotation(stored: nil, migrated: false), "nothing stored")
// hit note: warning only, for an empty container where the tree had a control / text
let clickable: Set<String> = ["Button", "Cell", "StaticText", "SearchField"]
let staleNote = LegacyRules.hitNote(hitClass: "Other", hitText: "", treeClass: "Button", treeText: "7", treeStale: true, clickable: clickable)
expect(staleNote?.hasPrefix("screen changed since ui.tree") == true, "stale tree + empty Other = screen changed note")
expect(LegacyRules.hitNote(hitClass: "Other", hitText: "", treeClass: "Button", treeText: "7", treeStale: false, clickable: clickable) != nil, "fresh tree + empty Other = note")
expect(LegacyRules.hitNote(hitClass: "Button", hitText: "", treeClass: "Button", treeText: "7", treeStale: true, clickable: clickable) == nil, "a control hit: no note")
expect(LegacyRules.hitNote(hitClass: "Other", hitText: "General", treeClass: "Button", treeText: "7", treeStale: true, clickable: clickable) == nil, "container with text: no note")
expect(LegacyRules.hitNote(hitClass: "Other", hitText: "", treeClass: nil, treeText: "", treeStale: true, clickable: clickable) == nil, "tree had nothing there: no note")
expect(LegacyRules.hitNote(hitClass: "Other", hitText: "", treeClass: "Other", treeText: "", treeStale: true, clickable: clickable) == nil, "tree had only a container: no note")

print("orientation tests: \(checks) checks, \(failures) failed")
exit(failures == 0 ? 0 : 1)
