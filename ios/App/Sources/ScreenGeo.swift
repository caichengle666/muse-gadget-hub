import UIKit

// MARK: screen geometry: one coordinate space for every input and reading path
//
// "UI points" are points in the interface orientation of the app in front: what
// an upright picture of the screen shows, (0, 0) at its top left. In landscape
// on an iPad Pro 11" that is 1194 x 834, in portrait 834 x 1194.
//
//  - screen.capture (and OCR, find_image, the scroll check) turns the developer
//    services' screenshot, which is always the panel's portrait framebuffer, upright
//    for the current orientation, so its pixels map to UI points by one scale.
//  - ui.tree / ui.find / hit frames are UI points (frames XCTest gives in portrait
//    points are turned, see uiRect), scaled to the capture's pixels.
//  - input.touch pixels -> a fraction of the upright picture -> UI points. XCTest
//    takes UI points with the orientation in its event record (WebDriverAgent's
//    way, touch_rotation=record, default) or, with touch_rotation=portrait, MGXCT
//    turns them into portrait points and builds a portrait record. WebDriverAgent
//    takes UI points (viewport coordinates); the HID path takes the panel's own
//    portrait fractions (Bridge.panel).
//
// The orientation comes from testmanagerd (MGXCT.interfaceOrientation: the
// interface orientation, else the device's), is kept for 1 s, and can be pinned
// with input.xctest orientation=1...4 when that is wrong.
@MainActor
enum ScreenGeo {
    static let orientationKey = "screen_orientation"    // "auto" (default) or "1"..."4"
    static let rotationKey = "touch_rotation"           // "record" (default) or "portrait"

    private(set) static var orientation = 1
    /// interface | device (testmanagerd), setting (pinned), cached (last answer, no
    /// answer now), assumed (nothing known: portrait).
    private(set) static var source = "assumed"
    private static var checkedAt = Date.distantPast
    private static var answeredAt = Date.distantPast
    /// How the last tree read's frames came: "ui" or "portrait" (turned by uiRect).
    static var frameSpace = "ui"

    /// The panel in portrait points, whatever way this app itself is turned
    /// (UIScreen.bounds follows this app's own orientation, which on an iPad in the
    /// background need not be the front app's).
    static var portrait: CGSize {
        let b = UIScreen.main.nativeBounds
        let s = max(UIScreen.main.nativeScale, 1)
        return CGSize(width: min(b.width, b.height) / s, height: max(b.width, b.height) / s)
    }

    static func isLandscape(_ o: Int) -> Bool { o == 3 || o == 4 }
    static var landscape: Bool { isLandscape(orientation) }

    /// The screen in UI points now.
    static var ui: CGSize {
        let p = portrait
        return landscape ? CGSize(width: p.height, height: p.width) : p
    }

    static var rotationMode: String {
        (UserDefaults.standard.string(forKey: rotationKey) ?? "record") == "portrait" ? "portrait" : "record"
    }

    static var pinned: Int? {
        guard let v = UserDefaults.standard.string(forKey: orientationKey), let n = Int(v), (1...4).contains(n) else { return nil }
        return n
    }

    static func name(_ o: Int) -> String {
        switch o {
        case 2: return "portrait_upside_down"
        case 3: return "landscape_right"       // home button (or the bottom edge) on the right
        case 4: return "landscape_left"
        default: return "portrait"
        }
    }

    /// Orientation names and numbers input.xctest orientation= takes.
    /// nil = not an orientation; .some(nil) = auto; .some(n) = pinned to n.
    static func parse(_ v: Any?) -> Int?? {
        if let n = v as? NSNumber {
            let i = n.intValue
            if i == 0 { return .some(nil) }
            if (1...4).contains(i) { return .some(i) }
            return nil
        }
        guard let s = (v as? String)?.lowercased() else { return nil }
        switch s {
        case "auto", "0", "": return .some(nil)
        case "1", "portrait": return .some(1)
        case "2", "portrait_upside_down", "upside_down": return .some(2)
        case "3", "landscape_right": return .some(3)
        case "4", "landscape_left": return .some(4)
        default: return nil
        }
    }

    @MainActor private final class Opening { var done = false; var ok = false }

    private static func use(_ o: Int, _ how: String) {
        orientation = o
        source = how
        MGXCT.setOrientation(o, portraitSize: portrait, convertToPortrait: rotationMode == "portrait")
        Bridge.hidOrientation = o
    }

    /// Ask which way up the screen is, at most once per `maxAge` s. Opens XCTest's
    /// read-only session when it is closed (no banner) unless `open` is false.
    static func refresh(maxAge: TimeInterval = 1, open: Bool = true) async {
        if let p = pinned { use(p, "setting"); return }
        if Date().timeIntervalSince(checkedAt) < maxAge {
            MGXCT.setOrientation(orientation, portraitSize: portrait, convertToPortrait: rotationMode == "portrait")
            return
        }
        checkedAt = Date()
        var readable = await XCTSession.shared.isOpen
        if !readable, open, UserDefaults.standard.object(forKey: "xct_inprocess") as? Bool ?? true,
           Date().timeIntervalSince(answeredAt) > 5 {
            // At most 6 s here: a slow first open goes on by itself for the next call.
            let opening = Opening()
            Task { @MainActor in
                let ok = await XCTSession.shared.ready(.read) == nil
                opening.ok = ok
                opening.done = true
            }
            for _ in 0..<60 where !opening.done { try? await Task.sleep(nanoseconds: 100_000_000) }
            readable = opening.ok
        }
        if readable {
            let d = await Bridge.run { () -> [String: Any]? in MGXCT.interfaceOrientation(0.8) as? [String: Any] }
            if let o = (d?["orientation"] as? NSNumber)?.intValue, (1...4).contains(o) {
                answeredAt = Date()
                use(o, d?["source"] as? String ?? "interface")
                return
            }
        }
        if answeredAt > .distantPast { use(orientation, "cached"); return }
        use(1, "assumed")
    }

    // MARK: turning points and frames

    /// UI points -> the panel's portrait points.
    static func toPortrait(_ p: CGPoint, _ o: Int? = nil) -> CGPoint {
        let s = portrait
        switch o ?? orientation {
        case 2: return CGPoint(x: s.width - p.x, y: s.height - p.y)
        case 3: return CGPoint(x: s.width - p.y, y: p.x)
        case 4: return CGPoint(x: p.y, y: s.height - p.x)
        default: return p
        }
    }

    /// A frame in portrait points -> UI points (WebDriverAgent's FBRectFromPortraitCoordinates).
    static func fromPortrait(_ r: CGRect, _ o: Int? = nil) -> CGRect {
        guard r.width > 0 || r.height > 0 else { return r }
        let s = portrait
        switch o ?? orientation {
        case 2: return CGRect(x: s.width - r.maxX, y: s.height - r.maxY, width: r.width, height: r.height)
        case 3: return CGRect(x: r.minY, y: s.width - r.maxX, width: r.height, height: r.width)
        case 4: return CGRect(x: s.height - r.maxY, y: r.minX, width: r.height, height: r.width)
        default: return r
        }
    }

    /// A fraction of the upright screen -> UI points.
    static func point(_ fx: Double, _ fy: Double) -> CGPoint {
        let u = ui
        return CGPoint(x: fx * Double(u.width), y: fy * Double(u.height))
    }

    /// Which space a tree's frames are in, from the frames themselves (landscape only;
    /// portrait and upside down need nothing: upside down frames are not known to come
    /// turned). `windows` are the app's window frames: full-screen ones say it at once
    /// (landscape-shaped = UI points, the portrait size = portrait points). Else
    /// something reaching below the landscape height while nothing reaches right of
    /// the portrait width is a portrait tree. Else UI points.
    static func space(of frames: [CGRect], windows: [CGRect]) -> String {
        guard landscape else { return "ui" }
        let p = portrait
        func near(_ a: CGFloat, _ b: CGFloat) -> Bool { abs(a - b) <= 2 }
        for w in windows where w.width > 0 && w.height > 0 {
            if near(w.width, p.height) && near(w.height, p.width) { return "ui" }
            if near(w.width, p.width) && near(w.height, p.height) { return "portrait" }
        }
        var maxX: CGFloat = 0, maxY: CGFloat = 0
        for r in frames where r.width > 0 && r.height > 0 && r.width < p.height * 2 {
            maxX = max(maxX, r.maxX)
            maxY = max(maxY, r.maxY)
        }
        return maxY > p.width + 4 && maxX <= p.width + 4 ? "portrait" : "ui"
    }

    /// A frame from a tree read -> UI points, by the last read's space.
    static func uiRect(_ r: CGRect) -> CGRect {
        frameSpace == "portrait" ? fromPortrait(r) : r
    }

    // MARK: the screenshot

    /// The framebuffer picture turned upright for orientation `o`, and by how many
    /// degrees (clockwise) it was turned. A picture already the UI's shape (wider than
    /// tall in landscape) is left as it is; upside down turns 180.
    nonisolated static func upright(_ cg: CGImage, _ o: Int) -> (CGImage, Int) {
        let w = CGFloat(cg.width), h = CGFloat(cg.height)
        let portraitShaped = w < h
        let t: CGAffineTransform
        let size: CGSize
        let degrees: Int
        switch o {
        case 3 where portraitShaped:        // UI top is the panel's right edge
            t = CGAffineTransform(a: 0, b: -1, c: 1, d: 0, tx: 0, ty: w)
            size = CGSize(width: h, height: w)
            degrees = 270
        case 4 where portraitShaped:        // UI top is the panel's left edge
            t = CGAffineTransform(a: 0, b: 1, c: -1, d: 0, tx: h, ty: 0)
            size = CGSize(width: h, height: w)
            degrees = 90
        case 2 where portraitShaped:
            t = CGAffineTransform(a: -1, b: 0, c: 0, d: -1, tx: w, ty: h)
            size = CGSize(width: w, height: h)
            degrees = 180
        default:
            return (cg, 0)
        }
        // Core Graphics only (any thread). `t` maps the raw picture's top-left pixel
        // coordinates to the upright one's; the flips around it turn Core Graphics'
        // bottom-left origin into top-left and back for the image draw.
        guard let ctx = CGContext(data: nil, width: Int(size.width), height: Int(size.height), bitsPerComponent: 8, bytesPerRow: 0,
                                  space: CGColorSpace(name: CGColorSpace.sRGB) ?? CGColorSpaceCreateDeviceRGB(),
                                  bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue) else { return (cg, 0) }
        ctx.interpolationQuality = .none
        ctx.translateBy(x: 0, y: size.height)
        ctx.scaleBy(x: 1, y: -1)
        ctx.concatenate(t)
        ctx.translateBy(x: 0, y: h)
        ctx.scaleBy(x: 1, y: -1)
        ctx.draw(cg, in: CGRect(x: 0, y: 0, width: w, height: h))
        guard let out = ctx.makeImage() else { return (cg, 0) }
        return (out, degrees)
    }

    /// The keys screen.capture, device.info, device.health and ui.tree report.
    static var report: [String: Any] {
        let u = ui, p = portrait
        return ["orientation": name(orientation), "orientation_id": orientation, "orientation_source": source,
                "screen_points": [Int(u.width.rounded()), Int(u.height.rounded())],
                "portrait_points": [Int(p.width.rounded()), Int(p.height.rounded())],
                "screen_scale": Double(UIScreen.main.nativeScale),
                "touch_rotation": rotationMode,
                "event_record_orientation": (MGXCT.eventSpace()["orientation"] as? NSNumber)?.intValue ?? orientation]
    }
}
