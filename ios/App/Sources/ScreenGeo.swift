import CoreMotion
import UIKit

// MARK: screen geometry: one coordinate space for every input and reading path
//
// "UI points" are points in the interface orientation of the app in front: what
// an upright picture of the screen shows, (0, 0) at its top left. In landscape
// on an iPad Pro 11" that is 1194 x 834, in portrait 834 x 1194.
//
//  - screen.capture (and OCR, find_image, the scroll check) turns the developer
//    services' screenshot upright for the current orientation, so its pixels map to
//    UI points by one scale. The screenshot comes two ways: the panel's portrait
//    framebuffer (turned here), or already upright (iPadOS 26.7.3: 720x503 in
//    landscape, 2027-01-02). A landscape-shaped picture proves the second way; from
//    then on pictures are never turned again (shotsComeUpright).
//  - ui.tree / ui.find / hit frames are UI points (frames XCTest gives in portrait
//    points are turned, see uiRect), scaled to the capture's pixels.
//  - input.touch pixels -> a fraction of the upright picture -> UI points. XCTest
//    takes UI points with the orientation in its event record (WebDriverAgent's
//    way, touch_rotation=record, default) or, with touch_rotation=portrait, MGXCT
//    turns them into portrait points and builds a portrait record. WebDriverAgent
//    takes UI points (viewport coordinates); the HID path takes the panel's own
//    portrait fractions (Bridge.panel).
//
// The orientation, first answer wins, kept for 1 s (refresh):
//  1. setting     input.xctest orientation=1...4 pinned it
//  2. interface / device   testmanagerd (MGXCT.interfaceOrientation), when this
//                 app's XCTest session is open and not refused
//  3. interface   SpringBoard services' getInterfaceOrientation (no XCTest at all;
//                 orientation_via springboardservices)
//  4. (XCTest opened here when allowed, then 2 again)
//  5. screenshot  the last raw screenshot's shape (<= 30 s old): wider than tall =
//                 landscape; taller = portrait only once pictures are known to come
//                 upright. Left or right: gravity (motion), else UIDevice, else the
//                 last landscape side, else landscape_right
//  6. motion      gravity from the accelerometer, read once (flat on a table = no
//                 answer); the device's way up, which an app that does not turn or
//                 the rotation lock can make differ from the screen's
//  7. device      UIDevice.orientation (only updates while this app runs)
//  8. cached      the last answer of 1-3 or 5; 9. assumed  portrait
// Any answer that disagrees with a fresh (<= 3 s) raw screenshot's shape loses to it.
@MainActor
enum ScreenGeo {
    static let orientationKey = "screen_orientation"    // "auto" (default) or "1"..."4"
    static let rotationKey = "touch_rotation"           // "record" (default) or "portrait"

    private(set) static var orientation = 1
    /// interface | device | screenshot | motion | setting | cached | assumed.
    private(set) static var source = "assumed"
    /// Who answered: testmanagerd, springboardservices, screenshot(+motion|+device|+last|+default),
    /// motion, uidevice, input.xctest.
    private(set) static var via = ""
    private static var checkedAt = Date.distantPast
    private static var answeredAt = Date.distantPast
    /// Why SpringBoard services gave no answer last time ("" = it answered).
    private static var springboardError = ""

    /// Sources that know the orientation now (cached / assumed do not).
    static var known: Bool { !["cached", "assumed"].contains(source) }

    // The last raw screenshot from the developer services, before any turning.
    private static var rawShot = CGSize.zero
    private static var rawShotAt = Date.distantPast
    /// A landscape-shaped raw screenshot was seen: the developer services deliver
    /// pictures already upright on this device, so none is turned again.
    private(set) static var shotsComeUpright = UserDefaults.standard.bool(forKey: "shots_come_upright")

    /// Record a raw screenshot's size (takeShot, before turning it).
    static func noteShot(width: Int, height: Int) {
        rawShot = CGSize(width: width, height: height)
        rawShotAt = Date()
        if width > height, !shotsComeUpright {
            shotsComeUpright = true
            UserDefaults.standard.set(true, forKey: "shots_come_upright")
        }
    }

    /// What the last raw screenshot's shape says: true landscape, false portrait, nil
    /// nothing (too old, or portrait-shaped while pictures may be the portrait framebuffer).
    private static func shotSaysLandscape(maxAge: TimeInterval) -> Bool? {
        guard rawShot.width > 0, Date().timeIntervalSince(rawShotAt) <= maxAge else { return nil }
        if rawShot.width > rawShot.height { return true }
        return shotsComeUpright ? false : nil
    }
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

    /// 27+: portrait by default (records built with orientation 1, as the iOS 27
    /// iPhone was device-tested, 7bf36ac); below 27 record. input.xctest touch_rotation= pins it.
    static var rotationMode: String {
        let fallback = XCTSession.path == .modern ? "portrait" : "record"
        return (UserDefaults.standard.string(forKey: rotationKey) ?? fallback) == "portrait" ? "portrait" : "record"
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

    private static func use(_ o: Int, _ how: String, via who: String = "") {
        orientation = o
        source = how
        via = who
        MGXCT.setOrientation(o, portraitSize: portrait, convertToPortrait: rotationMode == "portrait")
        Bridge.hidOrientation = o
    }

    /// Gravity -> the device's way up (1-4), nil when flat or unreadable. Blocking
    /// (~0.1-0.3 s): the accelerometer is started, read once, stopped. No permission
    /// needed; works in the background while the app runs (its keep-alive).
    nonisolated static func gravityOrientation() -> Int? {
        let m = CMMotionManager()
        guard m.isAccelerometerAvailable else { return nil }
        m.accelerometerUpdateInterval = 0.02
        m.startAccelerometerUpdates()
        defer { m.stopAccelerometerUpdates() }
        var a: CMAcceleration?
        for _ in 0..<20 {
            Thread.sleep(forTimeInterval: 0.02)
            if let d = m.accelerometerData { a = d.acceleration; break }
        }
        Thread.sleep(forTimeInterval: 0.04)
        if let d = m.accelerometerData { a = d.acceleration }
        guard let g = a else { return nil }
        // x +1: the device's right edge down (interface landscape left, 4); x -1: left
        // edge down (landscape right, 3); y -1: upright portrait; y +1: upside down.
        let ax = abs(g.x), ay = abs(g.y)
        if max(ax, ay) < 0.5 { return nil }
        if ax > ay { return g.x > 0 ? 4 : 3 }
        return g.y < 0 ? 1 : 2
    }

    /// UIDevice's orientation as 1-4 (same numbers as the interface's), nil when
    /// unknown / flat. Only updates while this app runs.
    private static func uiDeviceOrientation() -> Int? {
        if !UIDevice.current.isGeneratingDeviceOrientationNotifications {
            UIDevice.current.beginGeneratingDeviceOrientationNotifications()
        }
        let raw = UIDevice.current.orientation.rawValue
        return (1...4).contains(raw) ? raw : nil
    }

    /// Landscape, which side: gravity, else UIDevice, else the last landscape side, else right.
    private static func landscapeSide() async -> (Int, String) {
        if let g = await Bridge.run({ () -> Int? in gravityOrientation() }), isLandscape(g) { return (g, "motion") }
        if let d = uiDeviceOrientation(), isLandscape(d) { return (d, "device") }
        if isLandscape(orientation) { return (orientation, "last") }
        return (3, "default")
    }

    /// Portrait, which way: upside down only when gravity (or UIDevice) says so.
    private static func portraitSide() async -> (Int, String) {
        if let g = await Bridge.run({ () -> Int? in gravityOrientation() }), !isLandscape(g) { return (g, "motion") }
        if let d = uiDeviceOrientation(), !isLandscape(d) { return (d, "device") }
        return (1, "default")
    }

    /// Ask which way up the screen is, at most once per `maxAge` s (order at the top).
    /// Opens XCTest's read-only session when it is closed (no banner) unless `open` is
    /// false, and only when SpringBoard services gave no answer.
    static func refresh(maxAge: TimeInterval = 1, open: Bool = true) async {
        if let p = pinned { use(p, "setting", via: "input.xctest"); return }
        if Date().timeIntervalSince(checkedAt) < maxAge {
            MGXCT.setOrientation(orientation, portraitSize: portrait, convertToPortrait: rotationMode == "portrait")
            return
        }
        checkedAt = Date()
        /// An answer, unless a fresh raw screenshot's shape says otherwise.
        func accept(_ o: Int, _ how: String, _ who: String) async -> Bool {
            if let wide = shotSaysLandscape(maxAge: 3), wide != isLandscape(o) {
                if wide {
                    let (side, from) = await landscapeSide()
                    use(side, "screenshot", via: "screenshot+\(from) (\(who) said \(name(o)))")
                } else {
                    let (side, from) = await portraitSide()
                    use(side, "screenshot", via: "screenshot+\(from) (\(who) said \(name(o)))")
                }
                answeredAt = Date()
                return true
            }
            answeredAt = Date()
            use(o, how, via: who)
            return true
        }
        func askTestmanagerd() async -> (Int, String)? {
            let d = await Bridge.run { () -> [String: Any]? in MGXCT.interfaceOrientation(0.8) as? [String: Any] }
            if let o = (d?["orientation"] as? NSNumber)?.intValue, (1...4).contains(o) {
                // Below 27 only an answer counts toward UI access; on 27+ testmanagerd's
                // orientation is no evidence (it answers without UI-testing authorization).
                if XCTSession.path == .legacy { UIAccess.ok("testmanagerd_orientation") }
                return (o, d?["source"] as? String ?? "interface")
            }
            return nil
        }
        let refused = UIAccess.current.state == .denied
        var readable = await XCTSession.shared.isOpen
        // 2. testmanagerd, when the session is open already.
        if readable, !refused, case let (o, how)? = await askTestmanagerd() {
            if await accept(o, how, "testmanagerd") { return }
        }
        // 3. SpringBoard services: no XCTest.
        let sb = await Bridge.run { Bridge.interfaceOrientation() }
        if let o = (sb["orientation"] as? NSNumber)?.intValue, (1...4).contains(o) {
            springboardError = ""
            if await accept(o, "interface", "springboardservices") { return }
        } else {
            springboardError = (sb["error"] as? String) ?? "orientation \(sb["orientation"] ?? "unknown")"
        }
        // 4. Open XCTest (at most 6 s here; a slow first open goes on for the next call).
        if !readable, !refused, open, UserDefaults.standard.object(forKey: "xct_inprocess") as? Bool ?? true,
           Date().timeIntervalSince(answeredAt) > 5 {
            let opening = Opening()
            Task { @MainActor in
                let ok = await XCTSession.shared.ready(.read) == nil
                opening.ok = ok
                opening.done = true
            }
            for _ in 0..<60 where !opening.done { try? await Task.sleep(nanoseconds: 100_000_000) }
            readable = opening.ok
            if readable, case let (o, how)? = await askTestmanagerd() {
                if await accept(o, how, "testmanagerd") { return }
            }
        }
        // 5. The last raw screenshot's shape.
        if let wide = shotSaysLandscape(maxAge: 30) {
            answeredAt = Date()
            if wide {
                let (side, from) = await landscapeSide()
                use(side, "screenshot", via: "screenshot+\(from)")
            } else {
                let (side, from) = await portraitSide()
                use(side, "screenshot", via: "screenshot+\(from)")
            }
            return
        }
        // 6. Gravity.
        if let g = await Bridge.run({ () -> Int? in gravityOrientation() }) {
            use(g, "motion", via: "motion")
            return
        }
        // 7. UIDevice.
        if let d = uiDeviceOrientation() {
            use(d, "device", via: "uidevice")
            return
        }
        if answeredAt > .distantPast { use(orientation, "cached", via: via); return }
        use(1, "assumed", via: "")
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
    nonisolated static func upright(_ cg: CGImage, _ o: Int, comesUpright: Bool = false) -> (CGImage, Int) {
        // Pictures this device's developer services already deliver upright are never
        // turned (turning them again would put a portrait picture on its side).
        if comesUpright { return (cg, 0) }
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
                "orientation_via": via,
                "raw_shot": rawShot.width > 0 ? ([Int(rawShot.width), Int(rawShot.height)] as Any) : (NSNull() as Any),
                "shot_delivered": shotsComeUpright ? "upright" : (rawShot.width > 0 ? "portrait_framebuffer_or_portrait" : "unknown"),
                "springboard_orientation_error": springboardError.isEmpty ? (NSNull() as Any) : (springboardError as Any),
                "screen_points": [Int(u.width.rounded()), Int(u.height.rounded())],
                "portrait_points": [Int(p.width.rounded()), Int(p.height.rounded())],
                "screen_scale": Double(UIScreen.main.nativeScale),
                "touch_rotation": rotationMode,
                "event_record_orientation": (MGXCT.eventSpace()["orientation"] as? NSNumber)?.intValue ?? orientation]
    }

    // MARK: did the screen move

    /// At least this much of the picture changed = it moved (a list scroll changes most of it).
    static let movedThreshold = 0.04

    /// How much of two screenshots differs (0...1), on a 48x64 grey thumbnail with the
    /// top 8 % (status bar: the clock) and bottom 4 % (home indicator) left out; a pixel
    /// counts when its grey level differs by more than 24 of 255.
    nonisolated static func changedFraction(_ a: CGImage, _ b: CGImage) -> Double {
        let w = 48, h = 64
        func grey(_ img: CGImage) -> [UInt8]? {
            var px = [UInt8](repeating: 0, count: w * h)
            let ok = px.withUnsafeMutableBytes { buf -> Bool in
                guard let ctx = CGContext(data: buf.baseAddress, width: w, height: h, bitsPerComponent: 8, bytesPerRow: w,
                                          space: CGColorSpaceCreateDeviceGray(), bitmapInfo: CGImageAlphaInfo.none.rawValue) else { return false }
                ctx.interpolationQuality = .medium
                ctx.draw(img, in: CGRect(x: 0, y: 0, width: w, height: h))
                return true
            }
            return ok ? px : nil
        }
        guard let ga = grey(a), let gb = grey(b) else { return 1 }
        // Rows in memory run top to bottom.
        let top = Int(Double(h) * 0.08), bottom = h - Int(Double(h) * 0.04)
        var changed = 0, total = 0
        for y in top..<bottom {
            for x in 0..<w {
                let i = y * w + x
                total += 1
                if abs(Int(ga[i]) - Int(gb[i])) > 24 { changed += 1 }
            }
        }
        return total > 0 ? Double(changed) / Double(total) : 0
    }
}
