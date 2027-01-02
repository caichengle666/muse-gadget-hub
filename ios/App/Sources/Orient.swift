import CoreGraphics
import Foundation

// MARK: the coordinate model, one function per conversion (pure math, no UIKit)
//
// Every touch walks the same chain, whatever the route:
//
//   pixel of the upright screenshot           (what the AI sees: 720x1031 portrait,
//        |  pixelToFraction                     720x503 landscape on the iPad Pro 11")
//   fraction of the upright screen (0...1)    (unit=fraction starts here)
//        |  fractionToUI
//   UI point, interface orientation o         (834x1194 / 1194x834 pt; tree frames live here)
//        |  eventPoint(mode)                  XCTest: portrait points + record orientation 1
//        v                                    (mode portrait) or UI points + record o (record)
//   the event API's space                     HID: panelFraction (the panel's portrait fraction)
//
// Orientation numbers are UIInterfaceOrientation's (SpringBoard services answer the
// same): 1 portrait, 2 upside down, 3 landscape right (home button / bottom edge on the
// right; the UI's top is the panel's right edge), 4 landscape left.
//
// Why "portrait" is what XCTest takes (device proof 2027-01-02, iPad13,4 iPadOS 26.7.3):
// records built as "UI points + record orientation 3" landed where the same numbers
// lie as PORTRAIT panel points (7 -> 2 in Calculator, search -> General in Settings):
// testmanagerd did not apply the record's orientation. WebDriverAgent (v2-v4
// FBXCTestDaemonsProxy.orientationWithApplication) builds the record with portrait
// unless XCTRunnerDaemonSession.useLegacyEventCoordinateTransformationPath, and turns
// viewport points into portrait ones (FBInvertPointForApplication). The iOS 27 iPhone
// (device-proven) always used portrait records.
enum Orient {
    static func isLandscape(_ o: Int) -> Bool { o == 3 || o == 4 }

    /// The panel in portrait points (short side first), from any size.
    static func portraitSize(_ s: CGSize) -> CGSize {
        CGSize(width: min(s.width, s.height), height: max(s.width, s.height))
    }

    /// The screen in UI points for orientation `o`.
    static func uiSize(_ portrait: CGSize, _ o: Int) -> CGSize {
        let p = portraitSize(portrait)
        return isLandscape(o) ? CGSize(width: p.height, height: p.width) : p
    }

    /// A pixel of the upright screenshot -> a fraction of the upright screen.
    static func pixelToFraction(_ px: CGPoint, image: CGSize) -> CGPoint {
        guard image.width > 0, image.height > 0 else { return px }
        return CGPoint(x: px.x / image.width, y: px.y / image.height)
    }

    /// A fraction of the upright screen -> UI points.
    static func fractionToUI(_ f: CGPoint, ui: CGSize) -> CGPoint {
        CGPoint(x: f.x * ui.width, y: f.y * ui.height)
    }

    /// UI points -> a fraction of the upright screen.
    static func uiToFraction(_ p: CGPoint, ui: CGSize) -> CGPoint {
        guard ui.width > 0, ui.height > 0 else { return p }
        return CGPoint(x: p.x / ui.width, y: p.y / ui.height)
    }

    /// UI points -> the panel's portrait points (inverse of portraitToUI).
    static func uiToPortrait(_ p: CGPoint, _ o: Int, _ portrait: CGSize) -> CGPoint {
        let s = portraitSize(portrait)
        switch o {
        case 2: return CGPoint(x: s.width - p.x, y: s.height - p.y)
        case 3: return CGPoint(x: s.width - p.y, y: p.x)
        case 4: return CGPoint(x: p.y, y: s.height - p.x)
        default: return p
        }
    }

    /// The panel's portrait points -> UI points (where a portrait point shows up on the
    /// upright screen).
    static func portraitToUI(_ p: CGPoint, _ o: Int, _ portrait: CGSize) -> CGPoint {
        let s = portraitSize(portrait)
        switch o {
        case 2: return CGPoint(x: s.width - p.x, y: s.height - p.y)
        case 3: return CGPoint(x: p.y, y: s.width - p.x)
        case 4: return CGPoint(x: s.height - p.y, y: p.x)
        default: return p
        }
    }

    /// A frame in portrait points -> UI points (WebDriverAgent's FBRectFromPortraitCoordinates).
    static func portraitRectToUI(_ r: CGRect, _ o: Int, _ portrait: CGSize) -> CGRect {
        guard r.width > 0 || r.height > 0 else { return r }
        let s = portraitSize(portrait)
        switch o {
        case 2: return CGRect(x: s.width - r.maxX, y: s.height - r.maxY, width: r.width, height: r.height)
        case 3: return CGRect(x: r.minY, y: s.width - r.maxX, width: r.height, height: r.width)
        case 4: return CGRect(x: s.height - r.maxY, y: r.minX, width: r.height, height: r.width)
        default: return r
        }
    }

    /// How XCTest takes event points: "portrait" (portrait points, record orientation 1)
    /// or "record" (UI points, record orientation o).
    static func eventPoint(_ ui: CGPoint, _ o: Int, _ portrait: CGSize, mode: String) -> CGPoint {
        mode == "record" ? ui : uiToPortrait(ui, o, portrait)
    }

    /// The orientation the event record is built with.
    static func recordOrientation(_ o: Int, mode: String) -> Int {
        mode == "record" ? ((1...4).contains(o) ? o : 1) : 1
    }

    /// A fraction of the upright screen -> the panel's portrait fraction (HID digitizer).
    static func panelFraction(_ x: Double, _ y: Double, _ o: Int) -> (Double, Double) {
        switch o {
        case 2: return (1 - x, 1 - y)
        case 3: return (1 - y, x)       // landscape right: the UI's top is the panel's right edge
        case 4: return (y, 1 - x)
        default: return (x, y)
        }
    }

    // MARK: pre-tap check

    /// Below 27, the points the accessibility hit test is asked at for a fraction of the
    /// upright screen, in order, with the space each is in: the tap's own event point first
    /// (portrait points by default; UI points with mode "record"), then the UI point; one
    /// ask when the two are the same (portrait). AgentOps.hitInfo and device.selftest's hit
    /// test both go through this (CI checks every orientation).
    static func hitAsks(_ f: CGPoint, _ o: Int, _ portrait: CGSize, mode: String) -> [(point: CGPoint, space: String)] {
        let ui = fractionToUI(f, ui: uiSize(portrait, o))
        let first = eventPoint(ui, o, portrait, mode: mode)
        if first == ui { return [(ui, "ui")] }
        return [(first, mode == "record" ? "ui" : "portrait"), (ui, "ui")]
    }

    /// Whether `r` holds `p` (2 pt slack).
    static func holds(_ r: CGRect, _ p: CGPoint, slack: CGFloat = 2) -> Bool {
        r.width > 0 && r.height > 0 && r.insetBy(dx: -slack, dy: -slack).contains(p)
    }

    /// The hit test's answer read in UI points: its frame as given ("ui") or turned from
    /// portrait points ("portrait"), whichever holds the UI point; nil when neither does.
    static func hitFrameInUI(_ frame: CGRect, holding ui: CGPoint, _ o: Int, _ portrait: CGSize) -> (CGRect, String)? {
        if holds(frame, ui) { return (frame, "ui") }
        let turned = portraitRectToUI(frame, o, portrait)
        if o != 1, holds(turned, ui) { return (turned, "portrait") }
        return nil
    }

    /// Is the element the hit test names the one the AI aimed at? Same text (either
    /// empty counts as unknown), or frames that overlap (a label inside its button, a
    /// cell around its text). "match", "mismatch" (no overlap and different text) or
    /// "unknown" (nothing to compare).
    static func sameTarget(hitFrame: CGRect, hitText: String, target: CGRect, targetText: String) -> String {
        let ht = hitText.trimmingCharacters(in: .whitespaces), tt = targetText.trimmingCharacters(in: .whitespaces)
        if !ht.isEmpty, !tt.isEmpty, ht == tt { return "match" }
        guard hitFrame.width > 0, hitFrame.height > 0, target.width > 0, target.height > 0 else { return "unknown" }
        if hitFrame.intersects(target.insetBy(dx: -1, dy: -1)) { return "match" }
        return "mismatch"
    }

    // MARK: settle after a turn

    /// The screen turns with an animation (~0.4-0.5 s), and an app's frames settle after
    /// its reported orientation (WebDriverAgent docs/multiple-displays.md "Waiting for
    /// rotated layouts"). Input waits until this long after the turn was first seen.
    static let settleAfterTurn: TimeInterval = 0.6

    /// How long to wait before input, `sinceTurn` s after a turn was first seen (nil = no
    /// turn seen): 0 when settled.
    static func settleWait(sinceTurn: TimeInterval?) -> TimeInterval {
        guard let t = sinceTurn, t >= 0, t < settleAfterTurn else { return 0 }
        return settleAfterTurn - t
    }
}
