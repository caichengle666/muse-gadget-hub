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
//  2. (removed 2027-01-02: testmanagerd's orientation over XCTest's daemon proxy)
//  3. interface   SpringBoard services' getInterfaceOrientation (no XCTest at all;
//                 orientation_via springboardservices)
//  4. (removed 2027-01-02: opening XCTest from here)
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
    static let rotationKey = "touch_rotation"           // "portrait" (default) or "record"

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

    /// portrait by default on every system: records built with orientation 1 and
    /// portrait points (27+: as the iOS 27 iPhone was device-tested, 7bf36ac; below 27
    /// since 2027-01-02: "record" put landscape taps where the same numbers lie as
    /// portrait points on iPadOS 26.7.3, see Orient.swift). input.xctest touch_rotation= pins it.
    static var rotationMode: String {
        (UserDefaults.standard.string(forKey: rotationKey) ?? "portrait") == "record" ? "record" : "portrait"
    }
    /// Who chose rotationMode: setting (input.xctest touch_rotation=) or default.
    static var rotationBy: String { UserDefaults.standard.string(forKey: rotationKey) == nil ? "default" : "setting" }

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


    /// When the orientation last changed between two known answers (the turn was first
    /// seen then); input waits Orient.settleAfterTurn after it (settle()).
    private(set) static var changedAt = Date.distantPast
    /// SpringBoard services and a fresh screenshot disagreed on the last read (the shot won).
    private(set) static var disagreed = false
    /// That disagreement as (SpringBoard's answer, shot is landscape); nil = none.
    private(set) static var disagreePair: (Int, Bool)?
    /// A disagreement already waited out once with nothing moving (LegacyRules.disagreementOpen).
    private static var standingPair: (Int, Bool)?
    /// The last read disagreed and that disagreement was not waited out before: capture
    /// and input wait for it once; a standing one costs nothing (rc3 paid 0.5-1 s on every
    /// capture, tap and hit test while SpringBoard and the shot kept disagreeing).
    static var openDisagreement: Bool {
        guard disagreed, let p = disagreePair else { return false }
        return LegacyRules.disagreementOpen(springboard: p.0, shotLandscape: p.1, standing: standingPair)
    }
    /// The disagreement outlived a wait and a second read with the orientation unchanged.
    static func markDisagreementStanding() {
        if disagreed, let p = disagreePair { standingPair = p }
    }

    /// The last full read a capture made (below 27), for LegacyRules.captureReuse.
    static var captureReadAt = Date.distantPast
    static var captureReadShape = CGSize.zero
    static var captureReadGravity: Int?
    /// The gravity reading of the previous capture (LegacyRules.gravityWait).
    static var lastCaptureGravity: Int?
    /// The raw size of the last screenshot (takeShot compares it with captureReadShape).
    static var lastRawShot: CGSize { rawShot }
    private static var lastKnown = 0

    /// high: the interface (SpringBoard services) or the pin; medium: the screenshot's
    /// shape, gravity or UIDevice (or the interface overruled by a fresh shot); low:
    /// cached / assumed.
    static var confidence: String {
        if disagreed { return "medium" }
        switch source {
        case "interface", "setting": return "high"
        case "cached", "assumed": return "low"
        default: return "medium"
        }
    }

    private static func use(_ o: Int, _ how: String, via who: String = "") {
        if !["cached", "assumed"].contains(how) {
            if lastKnown != 0, lastKnown != o { changedAt = Date() }
            lastKnown = o
        }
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

    /// gravityOrientation on a work thread when `on` (below 27), else nil (27+ reads none).
    nonisolated static func gravityIf(_ on: Bool) async -> Int? {
        guard on else { return nil }
        return await Bridge.run { () -> Int? in gravityOrientation() }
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
    /// Never asks testmanagerd and never opens XCTest (`open` is kept for the callers
    /// and ignored since 2027-01-02).
    static func refresh(maxAge: TimeInterval = 1, open: Bool = true) async {
        if let p = pinned { use(p, "setting", via: "input.xctest"); return }
        if Date().timeIntervalSince(checkedAt) < maxAge {
            MGXCT.setOrientation(orientation, portraitSize: portrait, convertToPortrait: rotationMode == "portrait")
            return
        }
        checkedAt = Date()
        /// An answer, unless a fresh raw screenshot's shape says otherwise.
        disagreed = false
        disagreePair = nil
        func accept(_ o: Int, _ how: String, _ who: String) async -> Bool {
            if let wide = shotSaysLandscape(maxAge: 3), wide != isLandscape(o) {
                disagreed = true
                disagreePair = (o, wide)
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
            standingPair = nil          // SpringBoard and the shot agree again
            use(o, how, via: who)
            return true
        }
        // 2 and 4 are gone (2027-01-02, 蔡总's iPhone 27 lead: the "自动化正在运行"
        // banner went right after a screen.capture). Every screen.capture, tap and hit
        // test came through here, and with automation on this asked testmanagerd over
        // XCTest's daemon proxy (_XCT_getInterfaceOrientationWithCompletion:, then
        // _XCT_getDeviceOrientationWithCompletion:, abandoned after 0.4 s each), and with
        // the session closed screen.capture opened XCTest itself (authorize, session
        // rebuild, DDI status that can reopen the tunnel). 7bf36ac (iOS 27 verified)
        // did none of that. Now the orientation never touches testmanagerd or XCTest,
        // on every system: SpringBoard services, the screenshot's shape, gravity, UIDevice.
        // 3. SpringBoard services: no XCTest.
        let sb = await Bridge.run { Bridge.interfaceOrientation() }
        if let o = (sb["orientation"] as? NSNumber)?.intValue, (1...4).contains(o) {
            springboardError = ""
            if await accept(o, "interface", "springboardservices") { return }
        } else {
            springboardError = (sb["error"] as? String) ?? "orientation \(sb["orientation"] ?? "unknown")"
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

    /// UI points -> the panel's portrait points (Orient.uiToPortrait).
    static func toPortrait(_ p: CGPoint, _ o: Int? = nil) -> CGPoint {
        Orient.uiToPortrait(p, o ?? orientation, portrait)
    }

    /// A frame in portrait points -> UI points (Orient.portraitRectToUI, WebDriverAgent's
    /// FBRectFromPortraitCoordinates).
    static func fromPortrait(_ r: CGRect, _ o: Int? = nil) -> CGRect {
        Orient.portraitRectToUI(r, o ?? orientation, portrait)
    }

    /// A fraction of the upright screen -> UI points (Orient.fractionToUI).
    static func point(_ fx: Double, _ fy: Double) -> CGPoint {
        Orient.fractionToUI(CGPoint(x: fx, y: fy), ui: ui)
    }

    /// UI points -> the point XCTest's event record takes now, and the record's orientation.
    static func eventPoint(_ p: CGPoint) -> CGPoint { Orient.eventPoint(p, orientation, portrait, mode: rotationMode) }
    static var recordOrientation: Int { Orient.recordOrientation(orientation, mode: rotationMode) }

    // MARK: settle before input (below 27)

    /// Before input is sent: the orientation read now (not the 1 s cache), and when it
    /// turned under Orient.settleAfterTurn ago, or SpringBoard services and the screenshot
    /// disagree, wait and read again until two reads agree (at most ~1.5 s). Returns the
    /// wait in ms and whether the orientation is still moving (true = input must not go out).
    /// waitedMs counts only the waits (0 = read once and went ahead), so it is reported
    /// on every legacy touch as orientation_settle_ms.
    static func settle() async -> (waitedMs: Int, unsettled: Bool) {
        let start = Date()
        // A read under 0.3 s old is this same command's (hitInfo settles, then the tap).
        await refresh(maxAge: 0.3, open: false)
        var reads = 0
        var slept = 0.0
        while Date().timeIntervalSince(start) < 1.5 {
            let wait = Orient.settleWait(sinceTurn: changedAt == .distantPast ? nil : Date().timeIntervalSince(changedAt))
            let open = openDisagreement
            if wait <= 0 && !open { break }
            let before = orientation
            let nap = max(wait, open ? 0.5 : 0.1)
            slept += nap
            try? await Task.sleep(nanoseconds: UInt64(nap * 1_000_000_000))
            await refresh(maxAge: 0, open: false)
            reads += 1
            // Disagreement that does not go away is not movement: the shot's answer stands,
            // and the same disagreement costs no wait again (markDisagreementStanding).
            if disagreed, orientation == before, reads >= 1 { markDisagreementStanding(); break }
        }
        let moving = Orient.settleWait(sinceTurn: changedAt == .distantPast ? nil : Date().timeIntervalSince(changedAt)) > 0
        return (Int(slept * 1000), moving)
    }

    // MARK: settings kept from older builds

    /// Set whenever touch_rotation is stored by this build or later (input.xctest), and by
    /// the one-time migration below.
    static let rotationMigratedKey = "touch_rotation_migrated_6a1a55a"

    /// Once per install, at launch: a touch_rotation=record stored before 6a1a55a made
    /// portrait the default overrode it (iPadOS 26.7.3 health: touch_rotation record,
    /// touch_rotation_by setting, until input.xctest touch_rotation=auto). It is dropped
    /// (auto = portrait) and logged; a value stored after this build stays.
    static func migrateStoredRotation() {
        let d = UserDefaults.standard
        // Below 27 only: 27+ has had portrait records since 7bf36ac, so a stored value
        // there was someone's choice (and 27+ behaviour is left exactly as it is).
        guard XCTSession.path == .legacy, !d.bool(forKey: rotationMigratedKey) else { return }
        let stored = d.string(forKey: rotationKey)
        if LegacyRules.dropStoredRotation(stored: stored, migrated: false) {
            d.removeObject(forKey: rotationKey)
            EventLog.add("设置迁移：旧版本存的 touch_rotation=record 已清除，改用默认 portrait（6a1a55a 起默认；需要时 input.xctest touch_rotation=record 再设）")
        }
        d.set(true, forKey: rotationMigratedKey)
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
                "touch_rotation_by": rotationBy,
                "orientation_confidence": confidence,
                "orientation_changed_s_ago": changedAt == .distantPast ? (NSNull() as Any) : (Int(Date().timeIntervalSince(changedAt)) as Any),
                // Below 27 with the XCTest session already open only: XCTRunnerDaemonSession.sharedSession
                // would start a session, and this report rides on every screen.capture, which must
                // never touch XCTest (27+: DVT screenshot only; eed194b, cc91a79).
                "legacy_event_transform": XCTSession.path == .legacy && MGXCT.sessionOpened()
                    ? (MGXCT.legacyEventTransform().map { $0 as Any } ?? NSNull()) : NSNull(),
                "event_record_orientation": XCTSession.path == .modern
                    ? ((MGXCT.eventSpace()["orientation"] as? NSNumber)?.intValue ?? orientation) : recordOrientation]
    }

    // MARK: did the screen move

    /// At least this much of the picture changed = it moved (a list scroll changes most of it).
    static let movedThreshold = 0.04
    /// A tap counts as having changed the screen from this much (a key highlight or a
    /// calculator digit is a few cells of the 48x64 thumbnail; the clock is left out).
    static let tapChangedThreshold = 0.002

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
