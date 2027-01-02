import AVFoundation
import Foundation
import UIKit

// Agent operation layer, improved from what the best iPhone automation projects do
// (2026-12): iCTRL (Apache-2.0: synthesized XCTest touches, bounded snapshots, tap
// feedback, OCR fallback, scroll feedback, circuit breaker), iphone-mcp (app names,
// self-healing, selftest, keep-awake) and Fingertip (an action budget). Each one is
// reimplemented here on this app's own pieces; no code is copied.
//
//  1. Touches through this app's own XCTest event synthesizer (no WebDriverAgent, no
//     CoreDevice screen stream), falling back to WebDriverAgent, then HID.
//  2. Tree reads bounded in breadth as well as depth (max_children).
//  3. A tap reports what it hit, and warns when it hit nothing.
//  4. ui.tree / ui.find add OCR when the accessibility tree is thin or has no match.
//  5. Direction swipes report whether the screen moved; ui.scroll_to scrolls until an
//     element or text shows, and stops at the end of the list.
//  6. A circuit breaker: while an XCTest call is stuck past its deadline, the next UI
//     call is refused at once, naming the stuck call; diagnostics always answer.
//  7. App names resolved by score (exact > prefix > contains) over Home Screen names,
//     Apple's apps in English/Chinese/Japanese/Korean, and names that opened before.
//  8. Read-only commands retry once after a dropped connection; device.selftest.
//  9. device.keep_awake (a non-keyboard event only after interval_s with no input,
//     paused while Muse is idle), automatic while the AI acts, and the wake key.
// 10. An action budget per rolling window, set by the owner in guard.json.
extension Commands {

    // MARK: 1. touch routing

    /// One finger: points (x, y in 0...1 of the screen, t in seconds from the start).
    typealias Finger = [(Double, Double, Double)]

    /// How touches go out: auto (XCTest when automation is on, else WebDriverAgent
    /// when it runs, else HID), xctest, wda or hid. input.touch via= overrides it.
    static var touchVia: String { UserDefaults.standard.string(forKey: "touch_via") ?? "auto" }

    /// A touch not sent because XCTest could not get ready, with its reason
    /// (automation_needs_user, relaunching: the app is restarting as a test host).
    static func readyFail(_ text: String, _ e: String) -> [String: Any] {
        var r = fail(text)
        // 27+: as 433cf68 (no route key here); below 27 the route says nothing went out.
        if XCTSession.path == .legacy { r["route"] = "none" }
        if e.hasPrefix("automation_needs_user") { r["reason"] = "automation_needs_user" }
        else if e.hasPrefix("relaunching") { r["reason"] = "relaunching"; r["retry_after_s"] = 30 }
        else if e.hasPrefix("runner_bundle_missing") { r["reason"] = "runner_bundle_missing" }
        return r
    }

    /// The XCTest result keys an input.touch result keeps when a caller rebuilds it.
    static func xctKeys(_ r: [String: Any]) -> [String: Any] {
        let p = r["payload"] as? [String: Any] ?? [:]
        var out: [String: Any] = [:]
        for k in ["route", "via", "orientation", "record_orientation", "warning", "ui_access", "xctest_authorized",
                  "ui_access_detail", "ui_access_via", "ui_access_age_s"] {
            if let v = p[k] { out[k] = v }
        }
        return out
    }

    /// Send fingers through XCTest. nil = XCTest is not the route for this one (the
    /// caller goes on to WebDriverAgent / HID); else the result.
    static func xctGesture(_ fingers: [Finger], name: String, via: String?) async -> [String: Any]? {
        let want = (via ?? touchVia).lowercased()
        if want == "hid" || want == "wda" { return nil }
        if XCTSession.path == .modern { return await xctGestureModern(fingers, name: name, want: want) }
        // 27+: automation the idle stop ended is reopened before this touch, not skipped
        // for HID (a touch that went nowhere while the AI thinks automation is on).
        if let e = await XCTSession.shared.reopenAfterIdle() {
            return XCTReopen.failure(name == "tap" ? "点按" : "手势（\(name)）", e)
        }
        if want == "xctest" {
            if let e = await XCTSession.shared.ready(.write) { return readyFail("XCTest touch: \(e)", e) }
        } else if !(await XCTSession.shared.writing) {
            // Below iOS 27 there is no CoreDevice HID touch to fall back to: start XCTest
            // automation instead (unless WebDriverAgent is running to take it).
            guard XCTSession.iosMajor < 27, !(await wdaAlive()) else { return nil }
            if let e = await XCTSession.shared.ready(.write) {
                return readyFail("XCTest touch: \(e) (\(Lab.systemVersion) has no HID touch path, so XCTest is the only route)", e)
            }
        }
        // Automation on is not proof: a runner testmanagerd does not authorize gets every
        // event "sent" and nothing lands (iPadOS 26.7.3). Refused -> said so, nothing sent
        // (27+ in auto goes on to WebDriverAgent / HID instead).
        if let e = await XCTSession.shared.checkUIAccess(), UIAccess.current.state == .denied, !UIAccess.sendAnyway {
            if want != "xctest", XCTSession.iosMajor >= 27 {
                xctNote("XCTest 不让操作界面（\(e)），改用 WebDriverAgent / HID")
                return nil
            }
            return UIAccess.failure(name == "tap" ? "点按" : "手势（\(name)）", e)
        }
        // The orientation now, settled (never the 1 s cache, never mid-turn), then each
        // point down the one chain (Orient.swift): fraction of the upright screen -> UI
        // points -> the event's space (portrait points, record orientation 1 by default).
        let settled = await ScreenGeo.settle()
        if settled.unsettled {
            var r = fail("the screen is still turning (\(ScreenGeo.name(ScreenGeo.orientation)), source \(ScreenGeo.source)); nothing was touched: take screen.capture again once it has settled")
            r["reason"] = "orientation_unsettled"
            r["route"] = "none"
            r["orientation_settle_ms"] = settled.waitedMs
            return r
        }
        let size = ScreenGeo.ui
        let record = ScreenGeo.recordOrientation
        let points: [[[NSNumber]]] = fingers.map { f in
            f.map { pt in
                let e = ScreenGeo.eventPoint(Orient.fractionToUI(CGPoint(x: pt.0, y: pt.1), ui: size))
                return [NSNumber(value: Double(e.x)), NSNumber(value: Double(e.y)), NSNumber(value: pt.2)]
            }
        }
        let box = ParamBox(["fingers": points, "name": name, "record": record])
        let e = await offText {
            MGXCT.gesture(box.params["fingers"] as? [[[NSNumber]]] ?? [], name: box.params["name"] as? String ?? "gesture",
                          recordOrientation: box.params["record"] as? Int ?? 1)
        }
        if e == nil || e?.hasPrefix("unknown") == true { ActionTrace.mark() }
        guard let e else {
            var out: [String: Any] = ["via": "xctest", "route": "xctest_" + MGXCT.lastPath(),
                                      "orientation": ScreenGeo.name(ScreenGeo.orientation),
                                      "orientation_confidence": ScreenGeo.confidence,
                                      "touch_rotation": ScreenGeo.rotationMode,
                                      "record_orientation": record]
            out["orientation_settle_ms"] = settled.waitedMs      // always, 0 = no wait
            out.merge(UIAccess.report) { _, b in b }
            if UIAccess.current.state != .ok {
                out["warning"] = "XCTest accepted the event, but testmanagerd has not proven it lets this app drive the screen (ui_access \(UIAccess.current.state.rawValue)): check with screen.capture"
            }
            return ok(out)
        }
        if e.hasPrefix("unknown") {
            var r = fail("the XCTest touch gave no answer in time; it may have gone through, so it was not repeated: check with screen.capture (\(e))")
            r["reason"] = "send_error"
            return r
        }
        UIAccess.note(e, source: "gesture")
        if want == "xctest" || XCTSession.iosMajor < 27 {
            var r = fail("XCTest touch refused, nothing sent (\(MGXCT.lastPath())): \(e)")
            r["reason"] = UIAccess.isDenial(e) ? "xctest_unavailable" : "send_error"
            r["route"] = "none"
            if UIAccess.isDenial(e) { r["hint"] = UIAccess.hint; r["setting"] = UIAccess.settingPath }
            return r
        }
        xctNote("XCTest touch refused (\(e)); WebDriverAgent / HID instead")
        return nil
    }

    /// Why the last touch left XCTest for HID / WebDriverAgent ("" = it did not):
    /// input.touch answers it as xctest_fallback.
    static var xctFallback = ""

    /// iOS/iPadOS 27+: the routing the iOS 27 iPhone used (auto): XCTest only while
    /// automation is already on, else WebDriverAgent / HID; XCTest refusing the event
    /// falls back to HID (xctest_fallback). After the idle stop touches go HID: no
    /// automation is reopened just for a touch (Chinese typing and ui.tree / find /
    /// act / windows reopen it). The UI access probe is diagnostics only and never
    /// decides the route. via=xctest still forces XCTest (starting it).
    static func xctGestureModern(_ fingers: [Finger], name: String, want: String) async -> [String: Any]? {
        let what = name == "tap" ? "点按" : "手势（\(name)）"
        if want == "xctest" {
            if let e = await XCTSession.shared.ready(.write) { return readyFail("XCTest touch: \(e)", e) }
            // Refused in this automation session (41): an XCTest touch would be "done"
            // with nothing landing. via=xctest asked for XCTest only: nothing sent.
            if XCTRefusal.actionsRefused, !UIAccess.sendAnyway {
                var r = UIAccess.failure(what, XCTRefusal.lastRefusal)
                r["testmanagerd_refusal"] = XCTRefusal.report
                return r
            }
        } else if !(await XCTSession.shared.writing) {
            return nil
        } else if XCTRefusal.actionsRefused, !UIAccess.sendAnyway {
            // Automation on, but testmanagerd refused UI actions in this session (41,
            // sticky until automation is turned on again): HID, never an XCTest "done".
            xctFallback = "refused_41"
            xctFallbackDetail = XCTRefusal.lastRefusal
            return nil
        }
        await ScreenGeo.refresh(open: false)
        let size = ScreenGeo.ui
        let points: [[[NSNumber]]] = fingers.map { f in
            f.map { [NSNumber(value: $0.0 * Double(size.width)), NSNumber(value: $0.1 * Double(size.height)), NSNumber(value: $0.2)] }
        }
        let box = ParamBox(["fingers": points, "name": name])
        let e = await offText { MGXCT.gesture(box.params["fingers"] as? [[[NSNumber]]] ?? [], name: box.params["name"] as? String ?? "gesture") }
        if e == nil || e?.hasPrefix("unknown") == true { ActionTrace.mark() }
        guard let e else {
            var out: [String: Any] = ["via": "xctest", "route": "xctest_" + MGXCT.lastPath(),
                                      "orientation": ScreenGeo.name(ScreenGeo.orientation),
                                      "record_orientation": (MGXCT.eventSpace()["orientation"] as? NSNumber)?.intValue ?? 1]
            out.merge(UIAccess.report) { _, b in b }
            if UIAccess.current.state == .denied {
                out["warning"] = "XCTest accepted the event, but testmanagerd refused an earlier UI read (\(UIAccess.current.why)): check with screen.capture"
            } else if (XCTRefusal.authorized as? Bool) != true {
                out["warning"] = "XCTest accepted the event, but testmanagerd has not yet answered this automation session as authorized: a tap is checked against the screen"
            }
            return ok(out)
        }
        if e.hasPrefix("unknown") {
            // It may have gone out: never sent again by another route (a second tap).
            var r = fail("the XCTest touch gave no answer in time; it may have gone through, so it was not repeated: check with screen.capture (\(e))")
            r["reason"] = "send_error"
            return r
        }
        UIAccess.note(e, source: "gesture")
        if want == "xctest" {
            var r = fail("XCTest touch refused, nothing sent (\(MGXCT.lastPath())): \(e)")
            r["reason"] = UIAccess.isDenial(e) ? "xctest_unavailable" : "send_error"
            r["route"] = "none"
            if UIAccess.isDenial(e) { r["hint"] = UIAccess.hint; r["setting"] = UIAccess.settingPath }
            return r
        }
        xctFallback = XCTRefusal.is41(e) ? "refused_41" : e
        xctFallbackDetail = e
        xctNote("XCTest touch refused (\(e)); HID instead")
        return nil
    }

    /// The refusal text behind xctest_fallback when it is a code ("refused_41").
    static var xctFallbackDetail = ""

    /// Strokes [(t_ms, x, y)] (fractions of the upright screen, one list per finger):
    /// through XCTest when it is the route, else the HID path.
    static func sendStrokes(_ strokes: [[(Double, Double, Double)]], name: String, via: String?) async -> [String: Any] {
        let fingers: [Finger] = strokes.map { $0.map { ($0.1, $0.2, $0.0 / 1000) } }
        if let r = await xctGesture(fingers, name: name, via: via) { return r }
        let all = strokes
        let r = await off { Bridge.strokes(all) }
        if (r["ok"] as? Bool) != true { return hidFail(r) }
        return ok(["via": "hid", "route": "hid"])
    }

    /// A failed HID touch. Below iOS 27 the CoreDevice HID path does not exist, so
    /// say that and name the route that works instead of a bare service error.
    static func hidFail(_ r: [String: Any]) -> [String: Any] {
        let e = (r["error"] as? String) ?? "failed"
        guard XCTSession.iosMajor < 27 else { return fail(e) }
        var f = fail("the HID touch path is not on \(Lab.systemVersion) (CoreDevice HID touch needs 27+), so this touch was not sent; touches go through XCTest: leave via unset (or via=xctest) and it starts automation by itself (input.xctest action=start turns it on now). HID said: \(e)")
        f["reason"] = "hid_unavailable"
        return f
    }

    /// input.touch's gesture as XCTest fingers (tap, double, long, swipe, drag; drag and
    /// swipe also take a polyline in points). nil = no XCTest form for this action.
    static func fingers(_ action: String, _ params: [String: Any], _ ux: Double, _ uy: Double, fraction: Bool) -> [Finger]? {
        func end() -> (Double, Double)? {
            guard let a = number(params["end_x"]), let b = number(params["end_y"]) else { return nil }
            return unit(a, b, fraction: fraction)
        }
        /// points [[x, y], ...] (same unit as x/y): a path through every point.
        func path() -> [(Double, Double)]? {
            guard let list = params["points"] as? [Any], list.count >= 2, list.count <= 64 else { return nil }
            var out: [(Double, Double)] = []
            for item in list {
                guard let p = item as? [Any], p.count >= 2, let x = number(p[0]), let y = number(p[1]),
                      let u = unit(x, y, fraction: fraction) else { return nil }
                out.append(u)
            }
            return out
        }
        let s = { (ms: Double) in ms / 1000 }
        /// A duration parameter in seconds, held to 0..30 s like the HID/WDA paths.
        func dur(_ key: String, _ fallback: Double) -> Double {
            let v = number(params[key]) ?? fallback
            return s(max(0, min(v, 30_000)))
        }
        switch action {
        case "tap":
            return [[(ux, uy, 0)]]
        case "double":
            let gap = s(max(30, min(number(params["gap_ms"]) ?? 80, 400)))
            return [[(ux, uy, 0)], [(ux, uy, 0.05 + gap)]]
        case "long":
            return [[(ux, uy, 0), (ux, uy, dur("duration_ms", 800))]]
        case "swipe":
            let way = path() ?? end().map { [(ux, uy), $0] }
            guard let way, let last = way.last else { return nil }
            let sideways = abs(last.0 - ux) > 2 * abs(last.1 - uy)
            let ms = dur("duration_ms", sideways ? 180 : 400)
            let fling = jsonBool(params["fling"]) ?? sideways
            var f: Finger = way.enumerated().map { i, p in (p.0, p.1, ms * Double(i) / Double(max(1, way.count - 1))) }
            if !fling { f.append((last.0, last.1, ms + 0.12)) }    // rests before lifting: stops where it ends
            return [f]
        case "drag":
            let way = path() ?? end().map { [(ux, uy), $0] }
            guard let way, let last = way.last else { return nil }
            let hold = dur("hold_ms", 600)
            let move = dur("duration_ms", 800)
            let endHold = dur("end_hold_ms", 1000)
            var f: Finger = [(way[0].0, way[0].1, 0), (way[0].0, way[0].1, hold)]
            for (i, p) in way.enumerated().dropFirst() {
                f.append((p.0, p.1, hold + move * Double(i) / Double(way.count - 1)))
            }
            f.append((last.0, last.1, hold + move + endHold))
            return [f]
        default:
            return nil
        }
    }

    // MARK: 3. what a tap hits

    /// Why the last hitInfo returned nil ("" = it answered).
    static var hitWhy = ""
    /// Recent hit-test answer times (s), newest last.
    static var hitTimes: [Double] = []
    static func noteHitTime(_ t: Double) {
        hitTimes.append(t)
        if hitTimes.count > 8 { hitTimes.removeFirst() }
    }
    /// The typical (median) answer time, nil before the first answer.
    static var hitTypical: Double? {
        guard !hitTimes.isEmpty else { return nil }
        return hitTimes.sorted()[hitTimes.count / 2]
    }
    /// How long a hit test may take: 2.5 x the typical answer, 0.6-2 s (1.2 s before any answer).
    static var hitBudget: Double {
        guard let t = hitTypical else { return 1.2 }
        return max(0.6, min(2.0, t * 2.5))
    }

    static let emptyTypes: Set<String> = ["Other", "Window", "Application", "Group", "ScrollView", "Table", "CollectionView", "Any"]

    /// The element under a point (0...1), read before tapping it: class, text, id,
    /// bounds in input.touch pixels, the ref from the last ui.tree when it is one of
    /// those, and empty=true when nothing tappable is there. nil = not known (XCTest's
    /// session is not open, refused, or no answer within the budget): the tap goes
    /// ahead anyway, and hitWhy says why.
    /// Below 27: each ask of the last hit test (space, point, ms, answer) for the selftest.
    static var lastHitAsks: [String] = []

    static func hitInfo(_ fx: Double, _ fy: Double) async -> [String: Any]? {
        hitWhy = ""
        lastHitAsks = []
        guard MGXCT.sessionOpened() else { hitWhy = "XCTest session not open"; return nil }
        // 27+: after the idle stop XCTest still holds the released session: never ask the
        // dead one, and never reopen automation just for a hit test (the tap goes HID).
        if XCTSession.path == .modern, !(await XCTSession.shared.isOpen) {
            hitWhy = await XCTSession.shared.idleStopped ? "XCTest session not open (automation idle-stopped; touches go HID until something needs XCTest)" : "XCTest session not open"
            return nil
        }
        // 27+: refused in this automation session (41): asking again is refused again.
        if XCTSession.path == .modern, XCTRefusal.actionsRefused {
            hitWhy = "testmanagerd refused UI actions in this automation session (XCTDaemonErrorDomain 41); the tap goes HID and is checked against the screen. \(XCTRefusal.hint)"
            return nil
        }
        // Below 27 the orientation is read now and settled (the tap that follows reads it
        // again); 27+ as device-tested.
        if XCTSession.path == .legacy { _ = await ScreenGeo.settle() } else { await ScreenGeo.refresh(open: false) }
        let size = ScreenGeo.ui
        let pt = ScreenGeo.point(fx, fy)
        // The point the tap goes to, in UI points. Which space the accessibility hit
        // test takes is checked, not assumed: an answer whose frame does not hold the
        // point it was asked about is asked again with the portrait point (landscape
        // and upside down), and the answer that holds its point wins.
        let budget = hitBudget
        func ask(_ p: CGPoint) async -> [String: Any] {
            let t = Date()
            let d = await off { (MGXCT.element(at: p, timeout: budget) as? [String: Any]) ?? [:] }
            if !d.isEmpty { noteHitTime(Date().timeIntervalSince(t)) }
            return d
        }
        func holds(_ d: [String: Any], _ p: CGPoint) -> Bool {
            let f = rect(d["frame"])
            return f.width > 0 && f.height > 0 && f.insetBy(dx: -2, dy: -2).contains(p)
        }
        var r: [String: Any]
        var frame: CGRect
        var space: String
        if XCTSession.path == .legacy {
            // Below 27: ask first in the space the tap itself goes out in (portrait points by
            // default, ScreenGeo.eventPoint), then in UI points; an answer counts when its
            // frame, read as UI points or turned from portrait points, holds the UI point.
            let o = ScreenGeo.orientation, portrait = ScreenGeo.portrait
            let asks = Orient.hitAsks(CGPoint(x: fx, y: fy), o, portrait, mode: ScreenGeo.rotationMode)
            r = [:]; frame = .zero; space = "unverified"
            var firstAnswer: [String: Any] = [:]
            lastHitAsks = []
            for (p, name) in asks {
                let t = Date()
                let d = await ask(p)
                lastHitAsks.append("\(name) (\(Int(p.x.rounded())),\(Int(p.y.rounded()))) \(Int(Date().timeIntervalSince(t) * 1000)) ms: "
                                   + (d.isEmpty ? (MGXCT.lastHitError().isEmpty ? "no answer" : MGXCT.lastHitError()) : "\(d["class"] ?? "?")"))
                if d.isEmpty { continue }
                if firstAnswer.isEmpty { firstAnswer = d }
                if let got = Orient.hitFrameInUI(rect(d["frame"]), holding: pt, o, portrait) {
                    r = d; frame = got.0
                    space = got.1 == "ui" ? name : (name == "ui" ? "ui_point_portrait_frame" : name + "_portrait_frame")
                    break
                }
            }
            if r.isEmpty, !firstAnswer.isEmpty { r = firstAnswer; frame = rect(firstAnswer["frame"]) }
            lastHitSpace = space
        } else {
            r = await ask(pt)
            frame = rect(r["frame"])
            space = "ui"
        }
        if XCTSession.path == .modern, ScreenGeo.orientation != 1, !r.isEmpty, !holds(r, pt) {
            let pp = ScreenGeo.toPortrait(pt)
            let again = await ask(pp)
            if !again.isEmpty, holds(again, pp) {
                r = again
                frame = ScreenGeo.fromPortrait(rect(again["frame"]))
                space = "portrait"
            } else if ScreenGeo.fromPortrait(frame).insetBy(dx: -2, dy: -2).contains(pt) {
                frame = ScreenGeo.fromPortrait(frame)      // asked right, frame came in portrait points
                space = "ui_point_portrait_frame"
            } else {
                space = "unverified"
            }
        }
        guard !r.isEmpty else {
            let e = MGXCT.lastHitError()
            if UIAccess.isDenial(e) {
                // 27+ since 2027-01-02: a refused hit test (41) marks the automation session
                // actions_refused, so this tap goes HID instead of an XCTest "done".
                UIAccess.denied(e, source: "hit_test")
                hitWhy = "testmanagerd refused the hit test (\(e)): \(UIAccess.hint)"
            } else if e == "no_reply" {
                hitWhy = "no answer from the accessibility hit test within \(String(format: "%.1f", budget)) s (budget adapts to the last answers, at most 2 s; typical \(hitTypical.map { String(format: "%.2f s", $0) } ?? "unknown"))"
            } else if e == "empty" {
                hitWhy = "the hit test answered with no element at this point"
            } else {
                hitWhy = e.isEmpty ? "no answer from the accessibility hit test" : e
            }
            return nil
        }
        UIAccess.okAbout(pid: (r["pid"] as? NSNumber)?.intValue ?? 0, "hit_test")
        func label(_ d: [String: Any]) -> String {
            for k in ["label", "value", "title", "identifier"] { if let s = d[k] as? String, !s.isEmpty { return s } }
            for c in d["children"] as? [[String: Any]] ?? [] { let l = label(c); if !l.isEmpty { return l } }
            return ""
        }
        let t = Int(number(r["type"]) ?? 0)
        let cls = t >= 0 && t < xcTypes.count ? xcTypes[t] : "Other"
        let text = label(r)
        let sx = imageSize.width > 0 ? imageSize.width / size.width : 1
        let sy = imageSize.height > 0 ? imageSize.height / size.height : 1
        var hit: [String: Any] = ["class": cls,
                                  "bounds": [Int(frame.minX * sx), Int(frame.minY * sy), Int(frame.maxX * sx), Int(frame.maxY * sy)],
                                  "point": [Int((pt.x * sx).rounded()), Int((pt.y * sy).rounded())],
                                  "hit_space": space]
        if space == "unverified" {
            hit["hint"] = "the element reported for this point does not contain it (hit test unverified in \(ScreenGeo.name(ScreenGeo.orientation))): check the result with screen.capture"
        }
        if !text.isEmpty { hit["text"] = String(text.prefix(120)) }
        if let id = r["identifier"] as? String, !id.isEmpty, id != text { hit["id"] = id }
        if let n = lastNodes.values.first(where: { $0.cls == cls && $0.text == text && dist($0.rect, frame) < 8 }) { hit["ref"] = n.ref }
        if emptyTypes.contains(cls) && text.isEmpty {
            hit["empty"] = true
            hit["hint"] = "the point is on empty space (\(cls)), not on a control: if nothing happened, look again with screen.capture or ui.find"
        }
        if (r["enabled"] as? Bool) == false { hit["enabled"] = false }
        if XCTSession.path == .legacy {
            hit["frame_ui"] = [Double(frame.minX), Double(frame.minY), Double(frame.width), Double(frame.height)]
        }
        return hit
    }

    /// The hit test's point space on the last legacy hit (portrait / ui / ...).
    static var lastHitSpace = ""

    /// The element the AI aims at under UI point `pt`: the smallest clickable element of
    /// the last ui.tree / ui.find read holding it, only when that read is newer than the
    /// last input, under 60 s old and in the orientation now (else the screen may have
    /// changed since, and nothing is compared).
    static func aimedNode(_ pt: CGPoint) -> Node? {
        guard lastNodesAt > AwakeGate.shared.lastRealInput, Date().timeIntervalSince(lastNodesAt) < 60,
              lastNodesOrientation == ScreenGeo.orientation else { return nil }
        let holding = lastNodes.values.filter { clickTypes.contains($0.cls) && $0.visible && Orient.holds($0.rect, pt, slack: 0) }
        return holding.min { $0.rect.width * $0.rect.height < $1.rect.width * $1.rect.height }
    }

    /// Below 27, a warning only (hit_note; the tap still goes out): the hit test finds an
    /// empty container at the point while the last ui.tree (any age under 10 min, same
    /// orientation) had a control or a text there. When input reached the screen after that
    /// tree it is "screen changed since ui.tree" (aimedNode skips such a tree for the
    /// refusal on purpose: a tree older than the last input says nothing sure about the
    /// screen now, and a screenshot is never grounds to refuse). LegacyRules.hitNote.
    static func hitNote(_ hit: [String: Any], at pt: CGPoint) -> String? {
        guard XCTSession.path == .legacy, (hit["empty"] as? Bool) == true,
              Date().timeIntervalSince(lastNodesAt) < 600, lastNodesOrientation == ScreenGeo.orientation else { return nil }
        let holding = lastNodes.values.filter {
            $0.visible && !LegacyRules.containerTypes.contains($0.cls) && (clickTypes.contains($0.cls) || !$0.text.isEmpty)
                && Orient.holds($0.rect, pt, slack: 0)
        }
        guard let n = holding.min(by: { $0.rect.width * $0.rect.height < $1.rect.width * $1.rect.height }) else { return nil }
        return LegacyRules.hitNote(hitClass: hit["class"] as? String ?? "", hitText: hit["text"] as? String ?? "",
                                   treeClass: n.cls, treeText: n.text,
                                   treeStale: lastNodesAt <= AwakeGate.shared.lastRealInput, clickable: clickTypes)
    }

    /// Below 27, before a tap: the hit test at the tap's point (in the tap's own space)
    /// against the element the AI aimed at (`target`, else the last tree's element under
    /// the point). A mismatch (different text and no overlap) = the tap would land on
    /// something else: refused, nothing touched. nil = go ahead.
    static func hitMismatch(_ hit: [String: Any]?, target: Node?, at pt: CGPoint) -> [String: Any]? {
        guard XCTSession.path == .legacy, let hit, let aim = target ?? aimedNode(pt) else { return nil }
        let f = hit["frame_ui"] as? [Double] ?? []
        let hf = f.count == 4 ? CGRect(x: f[0], y: f[1], width: f[2], height: f[3]) : .zero
        let text = hit["text"] as? String ?? ""
        var verdict = Orient.sameTarget(hitFrame: hf, hitText: text, target: aim.rect, targetText: aim.text)
        // No answer held the point (hit_space unverified): its frame may be in either
        // space, so it is a mismatch only read both ways.
        if verdict == "mismatch", (hit["hit_space"] as? String) == "unverified" {
            let turned = Orient.portraitRectToUI(hf, ScreenGeo.orientation, ScreenGeo.portrait)
            verdict = Orient.sameTarget(hitFrame: turned, hitText: text, target: aim.rect, targetText: aim.text)
        }
        guard verdict == "mismatch" else { return nil }
        var r = fail("the element at this point is \(hit["class"] ?? "?") \"\(hit["text"] ?? "")\", not \(aim.cls) \"\(aim.text)\" (ref \(aim.ref)) that the last ui.tree shows there; nothing was touched. The screen changed or turned since, or the point is off: take ui.tree / screen.capture again (feedback=false skips this check)")
        r["reason"] = "hit_mismatch"
        r["route"] = "none"
        r["hit"] = hit
        r["target"] = ["ref": aim.ref, "class": aim.cls, "text": aim.text, "bounds": bounds(aim.rect)]
        r["orientation"] = ScreenGeo.name(ScreenGeo.orientation)
        r["orientation_confidence"] = ScreenGeo.confidence
        r["touch_rotation"] = ScreenGeo.rotationMode
        return r
    }

    /// input.touch with the agent-layer additions: what a tap hit (feedback=false skips
    /// it) and, for a direction swipe, whether the screen moved (check_moved=false skips).
    static func agentTouch(_ params: [String: Any]) async -> [String: Any] {
        await XCTSession.shared.noteUse()
        let action = (params["action"] as? String ?? "tap").lowercased()
        let fraction = (params["unit"] as? String)?.lowercased() == "fraction"
        // Pixels of a capture taken the other way up would land somewhere else now.
        if !fraction, imageOrientation != 0, params["x"] != nil || params["fingers"] != nil {
            await ScreenGeo.refresh(open: false)
            // Known orientation: compare it. Unknown (cached / assumed): compare the shape of
            // the last capture with a fresh screenshot's (when shots come upright).
            // Left / right is only compared when the interface itself (or the pin) said it;
            // a side guessed from gravity can flip with the screen unchanged.
            var turned: String?
            let exact = ["interface", "setting"].contains(ScreenGeo.source)
            if exact, ScreenGeo.orientation != imageOrientation {
                turned = "\(ScreenGeo.name(imageOrientation)) -> \(ScreenGeo.name(ScreenGeo.orientation)) (\(ScreenGeo.source))"
            } else if ScreenGeo.known, !exact, ScreenGeo.landscape != ScreenGeo.isLandscape(imageOrientation) {
                turned = "\(ScreenGeo.name(imageOrientation)) -> \(ScreenGeo.name(ScreenGeo.orientation)) (\(ScreenGeo.source))"
            } else if imageSize.width > 0, imageSize.height > 0 {
                let wasWide = imageSize.width > imageSize.height
                var wideNow: Bool? = ScreenGeo.known ? ScreenGeo.landscape : nil
                if wideNow == nil, ScreenGeo.shotsComeUpright, let shot = (await takeShot()).image {
                    wideNow = shot.width > shot.height
                }
                if let w = wideNow, w != wasWide {
                    turned = "\(wasWide ? "landscape" : "portrait") picture -> \(w ? "landscape" : "portrait") screen"
                }
            }
            if let turned {
                var r = fail("the screen turned since the last screen.capture (\(turned)): take screen.capture again, x/y are that picture's pixels; nothing was touched")
                r["reason"] = "orientation_changed"
                return r
            }
        }
        var hit: [String: Any]?
        var hitNoteNow: String?
        if ["tap", "double", "long"].contains(action), jsonBool(params["feedback"]) ?? true,
           let x = number(params["x"]), let y = number(params["y"]), let (ux, uy) = unit(x, y, fraction: fraction) {
            hit = await hitInfo(ux, uy)
            // Below 27: the hit test at the tap's own point disagrees with the element the
            // last ui.tree shows there -> refused, nothing touched (feedback=false skips).
            if let refusal = hitMismatch(hit, target: nil, at: ScreenGeo.point(ux, uy)) {
                return refusal
            }
            if let h = hit { hitNoteNow = hitNote(h, at: ScreenGeo.point(ux, uy)) }
        }
        let checkMoved = action == "swipe" && params["x"] == nil && params["direction"] != nil && (jsonBool(params["check_moved"]) ?? true)
        let wantedHit = ["tap", "double", "long"].contains(action) && (jsonBool(params["feedback"]) ?? true)
        var before: CGImage?
        if checkMoved { before = (await takeShot()).image }
        // 27+: a tap, double tap or long press is checked against the screen unless it
        // goes through an XCTest session testmanagerd has answered as authorized: a HID
        // tap can be "done" without landing (iPhone 27.2.1, 2027-01-02: ×, 6 and = of a
        // calculator run), and so can an XCTest one in a refused session. verify=false skips.
        let proven = await tapProvenByXCTest(params)
        let verifyTap = XCTSession.path == .modern && ["tap", "double", "long"].contains(action)
            && (jsonBool(params["verify"]) ?? true) && !proven
        var tapBefore: CGImage?
        if verifyTap { tapBefore = (await takeShot()).image }
        let allow = jsonBool(params["allow_unauthorized"]) == true
        xctFallback = ""
        xctFallbackDetail = ""
        var r = await UIAccess.$sendAnyway.withValue(allow) { await touch(params) }
        let fellBack = xctFallback
        let fellBackDetail = xctFallbackDetail
        xctFallback = ""
        xctFallbackDetail = ""
        guard (r["ok"] as? Bool) == true else {
            if r["route"] == nil { r["route"] = "none" }
            if !fellBack.isEmpty { r["xctest_fallback"] = fellBack }
            if !fellBackDetail.isEmpty, fellBackDetail != fellBack { r["xctest_fallback_detail"] = fellBackDetail }
            r.merge(UIAccess.report) { a, _ in a }
            if XCTRefusal.everRefused { r["testmanagerd_refusal"] = XCTRefusal.report }
            return r
        }
        var p = r["payload"] as? [String: Any] ?? [:]
        if !fellBack.isEmpty { p["xctest_fallback"] = fellBack }
        if !fellBackDetail.isEmpty, fellBackDetail != fellBack { p["xctest_fallback_detail"] = fellBackDetail }
        if fellBack == "refused_41" { p["testmanagerd_refusal"] = XCTRefusal.report }
        // Which route delivered it, and whether XCTest is proven authorized, on every touch.
        if p["route"] == nil {
            // The XCTest path actually used (direct / daemon / daemon_proxy), never a bare "xctest".
            let via = p["via"] as? String ?? "unknown"
            p["route"] = via == "xctest" ? "xctest_" + (MGXCT.lastPath().isEmpty ? "direct" : MGXCT.lastPath()) : via
        }
        p.merge(UIAccess.report) { a, _ in a }
        if let hit {
            p["hit"] = hit
            if let h = hit["hint"] { p["hint"] = h }
            if let n = hitNoteNow { p["hit_note"] = n }
        } else if wantedHit {
            // Never silently missing: say why there is no hit test.
            let why: String
            if !MGXCT.sessionOpened() { why = "XCTest session not open" }
            else if !hitWhy.isEmpty { why = hitWhy }
            else if UIAccess.current.state == .denied { why = "testmanagerd refuses UI requests (\(UIAccess.current.why)): \(UIAccess.hint)" }
            else { why = "no answer from the accessibility hit test" }
            p["hit"] = ["answered": false, "why": why, "budget_s": (hitBudget * 100).rounded() / 100]
        }
        if verifyTap, let b = tapBefore {
            // Long presses open menus late: wait a little longer after them.
            try? await Task.sleep(nanoseconds: action == "long" ? 700_000_000 : 450_000_000)
            if let a = (await takeShot()).image {
                let changed = ScreenGeo.changedFraction(b, a)
                let landed = changed >= ScreenGeo.tapChangedThreshold
                p["screen_changed"] = landed
                p["changed_fraction"] = (changed * 1000).rounded() / 1000
                if !landed {
                    p["outcome"] = ActionOutcome.sentUnverified
                    p["outcome_reason"] = "screen_unchanged"
                    p["outcome_detail"] = "sent (\(p["route"] ?? "?")), but the screen did not change: it may not have landed, or the control has no visible effect. Not repeated: check with screen.capture before tapping again"
                    p["hint"] = "the screen did not change after this tap: take screen.capture; if nothing happened, tap again (HID taps can drop), or look at input.xctest testmanagerd_refusal"
                }
            } else {
                p["screen_changed"] = NSNull()
            }
        }
        if checkMoved {
            try? await Task.sleep(nanoseconds: 600_000_000)       // let the list settle
            let after = await takeShot()
            if let a = after.image, let b = before {
                // Against this call's own before-shot, by how much of the picture changed
                // (status bar and home indicator left out): a clock tick, a blinking cursor or
                // a flashing scroll bar is not a move (a digest compare called those moved).
                let changed = ScreenGeo.changedFraction(b, a)
                let moved = changed >= ScreenGeo.movedThreshold
                p["moved"] = moved
                p["moved_fraction"] = (changed * 1000).rounded() / 1000
                if !moved { p["hint"] = "the screen did not change: the end of the list, nothing there scrolls, or the swipe did not land" }
            }
        }
        r["payload"] = p
        return r
    }

    /// 27+: this tap will go through XCTest in an automation session testmanagerd has
    /// answered as authorized (no screen check needed).
    static func tapProvenByXCTest(_ params: [String: Any]) async -> Bool {
        let via = ((params["via"] as? String) ?? touchVia).lowercased()
        if via == "hid" || via == "wda" { return false }
        guard await XCTSession.shared.writing, !XCTRefusal.actionsRefused else { return false }
        return (XCTRefusal.authorized as? Bool) == true
    }

    // MARK: 4. OCR when the tree is thin

    /// The tree has almost nothing on screen to go by (a web view, a game, a canvas).
    static func thin(_ shown: [[String: Any]]) -> Bool {
        shown.filter { !((($0["text"] as? String) ?? "").isEmpty) }.count <= 2
    }

    static func ocrItems(matching text: String? = nil) async -> [[String: Any]]? {
        let (lines, error) = await ocr(area: nil, fast: false)
        if error != nil { return nil }
        let pick = text.map { t in lines.filter { squash($0.text).contains(squash(t)) } } ?? lines
        return pick.prefix(80).map(lineDict)
    }

    // MARK: 5. scroll to

    static func scrollTo(_ params: [String: Any]) async -> [String: Any] {
        if let why = await MuseGuard.refuseFront("touch") { return guardFail(why) }
        let ocrText = (params["ocr_text"] as? String) ?? ""
        guard hasCriteria(params) || !ocrText.isEmpty else { return fail("give text, desc, id, class_name or ocr_text") }
        let dir = (params["direction"] as? String ?? "up").lowercased()
        guard ["up", "down", "left", "right"].contains(dir) else { return fail("direction must be up, down, left or right") }
        let most = clampInt(number(params["max_swipes"]), min: 1, max: 30, default: 10)
        // The end of the list: what is on screen (texts and their places) is the same as
        // before the last swipe. A screenshot compare is not enough here: at the end iOS
        // bounces and flashes the scroll bar, so the pixels change though nothing new shows.
        var lastSeen: String?
        var same = 0
        for swipes in 0...most {
            if Task.isCancelled { return cancelledFail() }
            var seen = ""
            if !ocrText.isEmpty {
                let (lines, error) = await ocr(area: nil, fast: false)
                if error == nil {
                    if let hit = lines.first(where: { squash($0.text).contains(squash(ocrText)) }) {
                        return ok(["found": lineDict(hit), "swipes": swipes, "by": "ocr"])
                    }
                    seen = lines.map { "\($0.text)@\(Int($0.rect.minY / 8))" }.joined(separator: "|")
                }
            } else {
                let (nodes, error) = await readTree()
                if let error { return treeError(error) }
                if let n = nodes.first(where: { matches($0, params) && $0.visible && onScreen($0.rect) }) {
                    lastNodes = Dictionary(uniqueKeysWithValues: nodes.map { ($0.ref, $0) })
                    return ok(["found": describe(n), "swipes": swipes, "by": "tree"])
                }
                seen = nodes.filter { $0.visible && onScreen($0.rect) && !$0.text.isEmpty }
                    .map { "\($0.text)@\(Int($0.rect.minY / 4))" }.joined(separator: "|")
            }
            if let lastSeen, !seen.isEmpty, seen == lastSeen {
                same += 1
                if same >= 1 {
                    var f = fail("not found: reached the end of the list after \(swipes) swipe(s) (the screen stopped changing)")
                    f["reason"] = "not_found"
                    f["end_of_list"] = true
                    f["swipes"] = swipes
                    return f
                }
            }
            lastSeen = seen
            if swipes == most { break }
            let r = await agentTouch(["action": "swipe", "direction": dir, "via": params["via"] ?? NSNull(),
                                      "feedback": false, "check_moved": false])
            if (r["ok"] as? Bool) != true { return r }
            do { try await Task.sleep(nanoseconds: 500_000_000) } catch { return cancelledFail() }      // let the list settle
        }
        var f = fail("not found after \(most) swipes")
        f["reason"] = "not_found"
        return f
    }

    // MARK: 6. circuit breaker

    /// A call still running on the phone after its deadline.
    struct StuckCall { let command: String; let started: Date }
    /// Stuck calls by a per-call number, so two stuck calls of one command are both kept.
    static var stuckCalls: [Int: StuckCall] = [:]
    static var stuckSeq = 0
    /// The UI commands a stuck XCTest call holds up (screenshots, app launches and
    /// diagnostics do not go through it).
    static func xctFamily(_ command: String) -> Bool {
        command.hasPrefix("ui.") || command == "input.keyboard" || command == "screen.ocr" || command == "ui.scroll_to"
    }

    static func stuckRefusal(_ command: String) -> [String: Any]? {
        guard xctFamily(command) else { return nil }
        let held = stuckCalls.values.filter { xctFamily($0.command) }.sorted { $0.started < $1.started }
        guard let first = held.first else { return nil }
        var r = fail("busy: \(first.command) from \(Int(Date().timeIntervalSince(first.started))) s ago is still stuck in XCTest on the \(thisDevice), so \(command) was not queued behind it; screen.capture and input.touch still work, or input.xctest action=stop to reset")
        r["reason"] = "busy"
        r["stuck_calls"] = stuckReport()
        return r
    }

    static func stuckReport() -> [[String: Any]] {
        let all = stuckCalls.values.sorted { $0.started < $1.started }
        return all.map { ["command": $0.command, "age_s": Int(Date().timeIntervalSince($0.started))] }
    }

    // MARK: 7. app names

    /// Apple's apps under the names people call them in English, Japanese, Korean and
    /// everyday Chinese (the Home Screen name comes from the phone itself).
    static let appleAliases: [String: [String]] = [
        "com.apple.Preferences": ["Settings", "設定", "설정"],
        "com.apple.mobilenotes": ["Notes", "メモ", "메모", "笔记"],
        "com.apple.mobilesafari": ["Safari", "浏览器", "ブラウザ"],
        "com.apple.mobileslideshow": ["Photos", "写真", "사진", "相册", "图库"],
        "com.apple.camera": ["Camera", "カメラ", "카메라", "拍照"],
        "com.apple.mobilecal": ["Calendar", "カレンダー", "캘린더"],
        "com.apple.mobiletimer": ["Clock", "Alarm", "時計", "시계", "闹钟", "计时器"],
        "com.apple.MobileSMS": ["Messages", "iMessage", "SMS", "メッセージ", "메시지", "短信", "消息"],
        "com.apple.mobilephone": ["Phone", "電話", "전화", "拨号"],
        "com.apple.mobilemail": ["Mail", "メール", "메일", "邮箱"],
        "com.apple.Maps": ["Maps", "マップ", "지도"],
        "com.apple.weather": ["Weather", "天気", "날씨"],
        "com.apple.reminders": ["Reminders", "リマインダー", "미리 알림", "提醒"],
        "com.apple.AppStore": ["App Store", "应用商店", "苹果商店"],
        "com.apple.Music": ["Music", "Apple Music", "ミュージック", "음악"],
        "com.apple.calculator": ["Calculator", "計算機", "계산기", "计算机"],
        "com.apple.DocumentsApp": ["Files", "ファイル", "파일", "文件管理"],
        "com.apple.Health": ["Health", "ヘルスケア", "건강"],
        "com.apple.Passbook": ["Wallet", "Apple Pay", "ウォレット", "지갑"],
        "com.apple.facetime": ["FaceTime", "视频通话"],
        "com.apple.MobileAddressBook": ["Contacts", "連絡先", "연락처", "联系人"],
        "com.apple.VoiceMemos": ["Voice Memos", "ボイスメモ", "음성 메모", "录音"],
        "com.apple.findmy": ["Find My", "探す", "나의 찾기", "查找我的"],
        "com.apple.shortcuts": ["Shortcuts", "ショートカット", "단축어", "捷径"],
        "com.apple.tv": ["Apple TV", "TV"],
        "com.apple.podcasts": ["Podcasts", "ポッドキャスト", "팟캐스트"],
        "com.apple.iBooks": ["Books", "ブック", "도서", "书籍"],
        "com.apple.stocks": ["Stocks", "株価", "주식", "股票"],
        "com.apple.Home": ["Home", "ホーム", "홈", "家居"],
        "com.apple.measure": ["Measure", "計測", "측정", "测量"],
        "com.apple.Translate": ["Translate", "翻訳", "번역"],
        "com.apple.compass": ["Compass", "コンパス", "나침반"],
        "com.apple.Magnifier": ["Magnifier", "拡大鏡", "돋보기"],
        "com.apple.freeform": ["Freeform", "フリーボード", "프리폼"],
        "com.apple.journal": ["Journal", "ジャーナル", "저널", "日记"],
        "com.apple.Fitness": ["Fitness", "フィットネス", "피트니스", "运动"],
        "com.apple.tips": ["Tips", "ヒント", "팁"],
        "com.apple.Passwords": ["Passwords", "パスワード", "암호"],
    ]

    static let aliasKey = "app_aliases"

    /// Names that opened an app before (what the user calls it), name -> bundle id.
    static var rememberedNames: [String: String] {
        (UserDefaults.standard.dictionary(forKey: aliasKey) as? [String: String]) ?? [:]
    }

    /// The remembered names, oldest use first (for trimming to 200).
    static let aliasOrderKey = "app_aliases_order"

    static func rememberName(_ name: String, _ bundle: String) {
        let key = name.lowercased()
        var all = rememberedNames
        all[key] = bundle
        var order = (UserDefaults.standard.stringArray(forKey: aliasOrderKey) ?? []).filter { all[$0] != nil && $0 != key }
        // Names saved before the order was kept count as the oldest.
        let known = Set(order)
        let legacy = all.keys.filter { $0 != key && !known.contains($0) }.sorted()
        order = legacy + order + [key]
        // Drop the oldest, never the name just used.
        while all.count > 200, !order.isEmpty {
            all[order.removeFirst()] = nil
        }
        UserDefaults.standard.set(all, forKey: aliasKey)
        UserDefaults.standard.set(order, forKey: aliasOrderKey)
    }

    /// The app for a name: a name that opened it before, else the best score over the
    /// Home Screen name, the bundle's own name, Apple's aliases and the bundle id:
    /// exact 3, starts with 2, contains 1. One best -> it; several -> candidates.
    static func resolveApp(_ name: String, _ apps: [[String: Any]]) -> (String?, String, [[String: Any]]) {
        let installed = Set(apps.compactMap { $0["bundle_id"] as? String })
        if let b = rememberedNames[name.lowercased()], installed.contains(b) { return (b, "remembered", []) }
        let q = name.trimmingCharacters(in: .whitespaces)
        func score(_ s: String) -> Int {
            if s.isEmpty { return 0 }
            if s.caseInsensitiveCompare(q) == .orderedSame { return 3 }
            if s.range(of: q, options: [.caseInsensitive, .anchored, .diacriticInsensitive]) != nil { return 2 }
            return contains(s, q) ? 1 : 0
        }
        var best = 0
        var hits: [[String: Any]] = []
        for a in apps {
            let b = a["bundle_id"] as? String ?? ""
            let names = [a["label"] as? String ?? "", a["name"] as? String ?? ""] + (appleAliases[b] ?? [])
            let sc = max(names.map(score).max() ?? 0, b.localizedCaseInsensitiveContains(q) ? 1 : 0)
            if sc > best { best = sc; hits = [a] } else if sc == best && sc > 0 { hits.append(a) }
        }
        if hits.count == 1, let b = hits[0]["bundle_id"] as? String {
            return (b, ["", "contains", "prefix", "exact"][best], [])
        }
        return (nil, "", hits)
    }

    // MARK: 8. self-healing reads and the self-test

    static let retryOnce: Set<String> = ["ui.tree", "ui.find", "ui.windows", "ui.alert", "screen.capture", "screen.ocr", "screen.find_image", "app.list", "device.info"]

    /// A failure a fresh connection may fix (the tunnel or the XCTest session dropped).
    static func transient(_ r: [String: Any]) -> Bool {
        guard (r["ok"] as? Bool) != true else { return false }
        let e = ((r["error"] as? String) ?? "").lowercased()
        return ["broken pipe", "connection reset", "connection refused", "not connected", "tunnel", "session_dead", "invalidated", "timed out", "eof"].contains { e.contains($0) }
    }

    static func selftest(_ params: [String: Any], link: MuseLink) async -> [String: Any] {
        var steps: [[String: Any]] = []
        // Every step has a hard budget and the whole run at most 45 s (it took 88-90 s
        // and timed out on iPadOS 26 when XCTest hung): a step over its budget is
        // reported as timed out (its work goes on in the background, nothing waits for
        // it), and steps after the run's budget are skipped, each saying so.
        let runStart = Date()
        // 27+: 55 s (the screenshot step gets 15 s there; the command's timeout is 60 s).
        let modern = XCTSession.path == .modern
        let runBudget = modern ? 55.0 : 45.0
        var timedOut: [String] = []
        var mainHeld = 0.0
        func step(_ name: String, budget: Double, _ work: @escaping @MainActor @Sendable () async -> (Bool, String)) async {
            let left = runBudget - Date().timeIntervalSince(runStart) - 0.5
            if left < 0.5 {
                steps.append(["step": name, "ok": false, "ms": 0, "skipped": true, "detail": "skipped: the self-test's \(Int(runBudget)) s budget was used up"])
                return
            }
            let b = min(budget, left)
            let t = Date()
            let r = await withDeadline(b) { await work() }
            let ms = Int(Date().timeIntervalSince(t) * 1000)
            mainHeld = max(mainHeld, MGXCT.mainThreadEventSeconds())
            if let r {
                steps.append(["step": name, "ok": r.0, "ms": ms, "detail": r.1])
            } else {
                timedOut.append(name)
                steps.append(["step": name, "ok": false, "ms": ms, "timed_out": true, "budget_s": b,
                              "detail": "no result within \(String(format: "%.0f", b)) s (this step's budget); it goes on in the background"])
            }
        }
        await step("developer services (loopback route, tunnel)", budget: 6) {
            let r = await off { Bridge.status() }
            return ((r["ok"] as? Bool) == true, (r["ok"] as? Bool) == true ? "route \(r["route"] ?? "?")" : (r["error"] as? String ?? "not connected"))
        }
        await step("developer disk image", budget: 4) {
            let r = await off { Bridge.status() }
            if (r["ddi_mounted"] as? Bool) == true { return (true, "mounted") }
            let missing = (r["missing"] as? [String]) ?? []
            let names = (r["names"] as? [String]) ?? []
            if !missing.isEmpty, (r["ok"] as? Bool) == true {
                return (false, "missing \(missing.joined(separator: ", ")); services offered (\(names.count)): \(names.joined(separator: ", "))")
            }
            return (false, "not mounted: open the app's 首页 and mount it")
        }
        // 27+: 15 s (an iPhone's full-size PNG over a DVT connection that may need a
        // reconnect; 6 s was set on an iPad with a ~720 px picture).
        await step("screenshot", budget: modern ? 15 : 6) {
            let r = await off { Bridge.screenshot(to: Bridge.supportDir.appendingPathComponent("muse-selftest.png")) }
            return ((r["ok"] as? Bool) == true, (r["ok"] as? Bool) == true ? "\(r["bytes"] ?? 0) bytes" : (r["error"] as? String ?? "failed"))
        }
        await step("XCTest session", budget: 20) {
            let e = await ensureInProcess()
            let info = (await XCTSession.shared.report())["authorize"] as? [String: Any] ?? [:]
            var extra = info.isEmpty ? "" : " (service \(info["service"] ?? "?"), authorize reply \(info["authorize_reply"] ?? "?"))"
            let sg = Signing.report
            extra += "; build \(Build.info["commit"] ?? "?"), signing \(sg["profile_type"] ?? "?") get-task-allow \(sg["get_task_allow"] ?? "?")"
            return (e == nil, (e ?? "open") + extra)
        }
        await step("UI automation authorized (设置 › 开发者 › 启用 UI 自动化)", budget: 8) {
            // Reads need automation mode on some systems: turn it on first (no typing).
            if let e = await XCTSession.shared.ready(.write) { return (false, "「设置 › 开发者 › 启用 UI 自动化」/ 开启自动化失败：\(e)") }
            if let e = await XCTSession.shared.checkUIAccess(force: true) {
                let c = UIAccess.current
                return (false, c.state == .denied
                        ? "「设置 › 开发者 › 启用 UI 自动化」开着也被拒时，是 testmanagerd 没授权本 App 的 XCTest 会话：\(e)。\(UIAccess.hint)"
                        : "testmanagerd 没回答（\(e)）；\(UIAccess.hint)")
            }
            return (true, "authorized (\(UIAccess.current.via))")
        }
        await step("app in front", budget: 5) {
            let b = await frontmostBundle()
            let conf = lastFrontHow["confidence"] as? String ?? "?"
            if conf == "none" { return (false, "unknown: \(lastFrontHow["why"] ?? "XCTest named no active app") (not assuming SpringBoard)") }
            return (!b.isEmpty, "\(b) (\(lastFrontHow["how"] ?? "?"), confidence \(conf))")
        }
        await step("accessibility tree", budget: 6) {
            let (nodes, error) = await readTree()
            if let error, UIAccess.isDenial(error) || UIAccess.current.state == .denied {
                return (false, "「设置 › 开发者 › 启用 UI 自动化」/ XCTest 授权：\(error)。\(UIAccess.hint)")
            }
            return (error == nil && !nodes.isEmpty, error ?? "\(nodes.count) elements")
        }
        await step("OCR", budget: 6) {
            let t = Date()
            let (lines, error) = await ocr(area: nil, fast: true)
            // Where the time went (below 27: shot, orientation read cached/fresh, settle).
            let lt = lastShotTiming
            let total = Int(Date().timeIntervalSince(t) * 1000)
            let shotTotal = lt["total_ms"] as? Int ?? 0
            let timing = "shot \(lt["shot_ms"] ?? "?") ms, orientation \(lt["orientation_read"] ?? "?") \(lt["orientation_read_ms"] ?? 0) ms, settle \(lt["orientation_settle_ms"] ?? 0) ms, text recognition \(max(0, total - shotTotal)) ms"
            return (error == nil, (error ?? "\(lines.count) lines") + " (\(timing))")
        }
        await step("orientation", budget: 5) {
            // A fresh raw screenshot for the shape check (below 27; 27+ takes no second shot).
            if !modern { _ = await takeShot() }
            await ScreenGeo.refresh(maxAge: 0, open: false)
            let g = ScreenGeo.report
            return (ScreenGeo.known,
                    "\(g["orientation"] ?? "?") (source \(g["orientation_source"] ?? "?"), via \(g["orientation_via"] ?? "?")), raw screenshot \(g["raw_shot"] ?? "?") (\(g["shot_delivered"] ?? "?")), \(g["screen_points"] ?? "?") pt, touch_rotation \(g["touch_rotation"] ?? "?")")
        }
        await step("hit test (no tap)", budget: 4) {
            // The centre of the upright screen (fraction 0.5, 0.5), asked through the same
            // points a tap there uses (Orient.hitAsks: the tap's portrait point first, then
            // the UI point; one ask in portrait). "No AXElement found" is testmanagerd's
            // answer that nothing is at that point (or the app in front did not answer its
            // accessibility in time): the hit test itself works, so it passes, saying so.
            let where_ = "\(ScreenGeo.name(ScreenGeo.orientation)), \(Int(ScreenGeo.ui.width))x\(Int(ScreenGeo.ui.height)) pt"
            guard let h = await hitInfo(0.5, 0.5) else {
                let asked = lastHitAsks.isEmpty ? "" : "; asked: " + lastHitAsks.joined(separator: "; ")
                if !modern, LegacyRules.hitAnsweredEmpty(MGXCT.lastHitError()) {
                    return (true, "answered: no accessibility element at the screen's centre (\(where_)); the hit test works\(asked)")
                }
                if !MGXCT.sessionOpened() { return (false, "no answer: XCTest session not open") }
                if !hitWhy.isEmpty { return (false, "no answer: \(hitWhy)") }
                if UIAccess.current.state == .denied { return (false, "no answer: 「设置 › 开发者 › 启用 UI 自动化」/ XCTest 授权被拒（\(UIAccess.current.why)）。\(UIAccess.hint)") }
                return (false, "no answer from the accessibility hit test")
            }
            return (true, "\(h["class"] ?? "?") \(h["text"] ?? "") (\(where_), hit_space \(h["hit_space"] ?? "?"))")
        }
        let w = await XCTSession.shared.writing
        let access = UIAccess.current
        let routeOK = modern || !(w && access.state == .denied)
        steps.append(["step": "touch route", "ok": routeOK, "ms": 0,
                      "detail": w && modern ? "xctest while automation is on, hid when xctest refuses (ui_access \(access.state.rawValue): diagnostics only)"
                              : w ? (access.state == .denied ? "xctest: automation on but testmanagerd refuses it, touches are refused (xctest_unavailable)"
                                                              : "xctest (automation on, ui_access \(access.state.rawValue), event path \(MGXCT.eventPathSetting()))")
                                  : (await wdaAlive() ? "wda" : (XCTSession.iosMajor < 27 ? "xctest (starts on the first touch; no HID touch below 27)" : "hid (xctest only while automation is on; touches never reopen it)"))])
        let passed = steps.filter { ($0["ok"] as? Bool) == true }.count
        var out: [String: Any] = ["steps": steps, "passed": passed, "total": steps.count, "all_ok": passed == steps.count,
                                  "elapsed_ms": Int(Date().timeIntervalSince(runStart) * 1000), "budget_s": Int(runBudget)]
        if let slow = steps.max(by: { ($0["ms"] as? Int ?? 0) < ($1["ms"] as? Int ?? 0) }) {
            out["slowest"] = ["step": slow["step"] ?? "?", "ms": slow["ms"] ?? 0]
        }
        if !timedOut.isEmpty { out["timed_out"] = timedOut }
        // Each step's ms at a glance (the steps carry them too), and whether an XCUIDevice
        // event (keep_awake pulse, unlock wake) held the main thread during the run.
        var timing: [String: Int] = [:]
        for s in steps { if let n = s["step"] as? String { timing[n] = s["ms"] as? Int ?? 0 } }
        out["timing_ms"] = timing
        if mainHeld > 0 { out["main_thread_event_s"] = (mainHeld * 10).rounded() / 10 }
        let skipped = steps.filter { ($0["skipped"] as? Bool) == true }.compactMap { $0["step"] as? String }
        if !skipped.isEmpty { out["skipped"] = skipped }
        return ok(out)
    }

    // MARK: 9. keep awake

    /// Manual keep-awake's end (nil in auto mode or when off).
    static var awakeUntil: Date?
    /// "manual" (device.keep_awake), "auto" (started by an action command) or nil.
    static var awakeMode: String?
    static var awakeTask: Task<Void, Never>?
    /// Which loop is current: an older task, cancelled but still waking up from its
    /// sleep, must not clear the state the newer one set.
    static var awakeGeneration = 0
    static var awakeInfo: [String: Any] = [:]
    /// When any Muse command last came in (Accounts.run).
    static var lastCommandAt = Date()
    static let idleStop: TimeInterval = 120
    /// When an action command (one that starts auto mode) last came in. Auto mode
    /// counts its idle time from this and real input only: screenshots, ui.tree and
    /// health polls do not keep it alive.
    static var lastActionAt = Date.distantPast
    /// Auto mode stops 30 min after the last action whatever else goes on.
    static let autoCap: TimeInterval = 1800
    /// Auto mode: a pulse once nothing reached the phone for this long, safely under
    /// the shortest Auto-Lock (30 s).
    static let autoPulseEvery: TimeInterval = 20
    /// How often the loop looks (it sends only when a pulse is due).
    static let awakeTick: UInt64 = 5_000_000_000
    /// device.keep_awake on=false also keeps auto mode off until then (10 minutes).
    static var autoAwakeOffUntil = Date.distantPast
    static let autoAwakeOffFor: TimeInterval = 600
    /// Actions that send nothing to the screen do not start auto mode.
    static let autoAwakeSkip: Set<String> = ["location.set", "location.clear", "app.install", "app.uninstall", "clipboard.set"]

    /// Auto mode (Accounts.runInner, before an action runs): make sure a keep-awake
    /// loop runs while the AI operates. Never on a locked phone, never over a manual
    /// keep_awake (that one wins), not within 10 minutes of keep_awake on=false.
    static func ensureAutoAwake(_ command: String) {
        guard !autoAwakeSkip.contains(command) else { return }
        lastActionAt = Date()
        guard awakeTask == nil, Date() >= autoAwakeOffUntil, MGXCT.lockState() != 1 else { return }
        // The action is about to send input: no pulse before it lands.
        AwakeGate.shared.noteInput()
        startAwake(mode: "auto", until: nil, interval: autoPulseEvery, event: "brightness", hold: false)
        EventLog.add("自动保持亮屏：AI 开始操作，已开启（2 分钟没有操作或锁屏即停）")
    }

    static func stopAwake() {
        UIApplication.shared.isIdleTimerDisabled = false
        awakeTask?.cancel()
        awakeTask = nil
        awakeGeneration += 1
        awakeUntil = nil
        awakeMode = nil
    }

    /// The keep_awake entry of device.health.
    static func awakeReport() -> Any {
        guard let mode = awakeMode else {
            let left = autoAwakeOffUntil.timeIntervalSinceNow
            if left > 0 { return ["mode": "off", "auto_off_minutes_left": Int(ceil(left / 60))] as [String: Any] }
            return NSNull()
        }
        var r = awakeInfo
        r["mode"] = mode
        if let u = awakeUntil { r["minutes_left"] = Int(u.timeIntervalSinceNow / 60) }
        r["low_power_mode"] = KeepAlive.lowPowerMode
        let held = MGXCT.mainThreadEventSeconds()
        if held > 0 { r["main_thread_event_s"] = (held * 10).rounded() / 10 }
        return r
    }

    static func keepAwake(_ params: [String: Any]) async -> [String: Any] {
        for key in ["on", "hold"] where params[key] != nil && !(params[key] is NSNull) && !isJSONBool(params[key]) {
            return fail("\(key) must be true or false")
        }
        let on = jsonBool(params["on"]) ?? true
        guard on else {
            stopAwake()
            autoAwakeOffUntil = Date().addingTimeInterval(autoAwakeOffFor)
            EventLog.add("保持亮屏：已关闭（自动模式 10 分钟内不再开启）")
            return ok(["keep_awake": false, "auto_off_minutes": Int(autoAwakeOffFor / 60)])
        }
        let minutes = max(1, min(number(params["minutes"]) ?? 30, 240))
        let interval = max(10, min(number(params["interval_s"]) ?? 50, 290))
        let event = (params["event"] as? String ?? "brightness").lowercased()
        let events = ["brightness", "volume"]
        guard events.contains(event) else { return fail("event must be one of \(events.joined(separator: ", "))") }
        let hold = jsonBool(params["hold"]) == true
        autoAwakeOffUntil = .distantPast
        lastCommandAt = Date()
        startAwake(mode: "manual", until: Date().addingTimeInterval(minutes * 60), interval: interval, event: event, hold: hold)
        var started: [String: Any] = ["keep_awake": true, "mode": "manual", "until_minutes": Int(minutes), "event": event,
                   "interval_s": Int(interval), "hold": hold, "pulse_via": awakeInfo["pulse_via"] ?? "hid"]
        if XCTSession.path == .legacy, legacyPulsesOff != nil {
            started["pulses_off_reason"] = legacyPulsesOff ?? "failed"
            started["awake_only_in_front"] = true
            started["note"] = pulsesOffNote
            return ok(started)
        }
        started["note"] = "an event only after interval_s with no input; keep it ~10 s under Auto-Lock. Without this call it runs by itself while you act (auto)."
        return ok(started)
    }

    /// One keep-awake loop (manual or auto). Every 5 s it looks; it sends a user-activity
    /// event only when nothing reached the phone for `interval` s (AwakeGate.lastInput:
    /// touches, keys, buttons, typing, the AI's own brightness/volume keys), so while
    /// the AI operates nothing is sent at all. The event is a brightness (default) or
    /// volume key pressed both ways so nothing changes in the end. Both are consumer
    /// keys, not keyboard keys, so the owner's text field never sees them (a keyboard
    /// key such as F13 popped the paste menu; the bare consumer usage did not count as
    /// activity; device test 2026-12-27). The two presses never interleave with a
    /// button/key command (AwakeGate), and none goes out for 10 s after the AI's own
    /// brightness/volume key. Auto stops after 2 min with no action command and no real
    /// input (reads and health polls do not count) or 30 min after the last action; manual pauses
    /// then unless hold. Never wakes a locked phone: once it is locked, the loop stops.
    static func startAwake(mode: String, until: Date?, interval: TimeInterval, event: String, hold: Bool) {
        awakeTask?.cancel()
        awakeGeneration += 1
        let generation = awakeGeneration
        awakeMode = mode
        awakeUntil = until
        awakeInfo = ["event": event, "interval_s": Int(interval), "hold": hold, "sent": 0, "skipped": 0, "failed": 0,
                     "pulse_via": XCTSession.path == .legacy ? "xctest_device_event" : "hid",
                     "idle_timer_disabled": true]
        if XCTSession.path == .legacy, legacyPulsesOff != nil { markPulsesOff() }
        // Apple: isIdleTimerDisabled keeps the system from dimming and locking while this
        // app is in front (no effect while another app is): on for the loop's lifetime.
        UIApplication.shared.isIdleTimerDisabled = true
        lastPulseAt = nil
        // Detached: the loop must not carry the starting action's trace or account.
        awakeTask = Task.detached { @MainActor in
            var sent = 0, skipped = 0, idle = 0, failed = 0
            var why = ""
            while !Task.isCancelled {
                if let until, Date() >= until { break }
                if MGXCT.lockState() == 1 { why = mode == "auto" ? "自动保持亮屏：手机已锁，停止" : "保持亮屏：手机已锁，停止"; break }
                // Manual: idle = no command at all for 2 min. Auto: no action command and no
                // real input (pulses do not count) for 2 min, or 30 min since the last action.
                let since = mode == "auto" ? max(lastActionAt, AwakeGate.shared.lastRealInput) : lastCommandAt
                let idleNow = !hold && Date().timeIntervalSince(since) >= idleStop
                if mode == "auto" {
                    if idleNow { why = "自动保持亮屏：2 分钟没有操作，停止"; break }
                    if Date().timeIntervalSince(lastActionAt) >= autoCap { why = "自动保持亮屏：距上次操作已 30 分钟，停止"; break }
                }
                if Date().timeIntervalSince(AwakeGate.shared.lastInput) >= interval {
                    if idleNow {
                        idle += 1
                    } else if await XCTSession.shared.inUse {
                        skipped += 1 // XCTest typing or an event under way
                        if awakeGeneration == generation { awakeInfo["skip_reason"] = "xctest_busy" }
                    } else if XCTSession.path == .legacy,
                              let hold = LegacyRules.pulseSkip(selfActive: UIApplication.shared.applicationState == .active,
                                                               commandRunningFor: newestCommandRunningFor) {
                        // Below 27 a pulse is an XCUIDevice press on the main thread: not with
                        // this app in front (idle_timer_disabled already keeps the screen on)
                        // and not into a Muse command that just started (LegacyRules.pulseSkip).
                        skipped += 1
                        if awakeGeneration == generation { awakeInfo["skip_reason"] = hold }
                    } else {
                        // Away from the end the level is at first: in the lower half up then
                        // down, in the upper half down then up. Down then up at the lowest
                        // step (volume 0, darkest) would leave it one step up for good, and
                        // up then down at the top one step down.
                        // Volume: read through the kept ambient session / KVO (VolumeWatch);
                        // unknown or stale = this pulse uses brightness instead (no volume
                        // order is net-zero at both ends, and brightness is readable).
                        var level: Double? = Double(UIScreen.main.brightness)
                        var pulseEvent = event
                        if event == "volume" {
                            let v = await awakeVolume()
                            if let l = v.level { level = l } else { pulseEvent = "brightness" }
                            if awakeGeneration == generation {
                                awakeInfo["volume_source"] = v.source
                                awakeInfo["volume_target"] = v.target
                                if let l = v.level { awakeInfo["volume"] = (l * 100).rounded() / 100 } else { awakeInfo["volume"] = NSNull() }
                                awakeInfo["volume_age_s"] = v.ageS.map { $0 as Any } ?? NSNull()
                                if let e = v.error { awakeInfo["volume_error"] = e } else { awakeInfo.removeValue(forKey: "volume_error") }
                                // Whether this app was in front at the read (cannot_start_playing is
                                // iOS refusing audio to an app in the background).
                                switch UIApplication.shared.applicationState {
                                case .active: awakeInfo["volume_app_state"] = "active"
                                case .inactive: awakeInfo["volume_app_state"] = "inactive"
                                default: awakeInfo["volume_app_state"] = "background"
                                }
                            }
                        }
                        let (up, down) = pulseEvent == "volume" ? ("volume-up", "volume-down") : ("brightness-up", "brightness-down")
                        let order = (level.map { $0 <= 0.5 } ?? false) ? [up, down] : [down, up]
                        if event == "volume", awakeGeneration == generation {
                            awakeInfo["volume_order"] = pulseEvent != "volume" ? "brightness_instead" : order.first == up ? "up_then_down" : "down_then_up"
                        }
                        // 27+: CoreDevice HID buttons (device-proven). Below 27 there is no HID
                        // button service ("Remote control requires iOS 27.0 or later", CoreDevice
                        // 9021, iPadOS 26.7.3): the same consumer usages go through this app's
                        // XCTest as a device event (XCDeviceEvent, what XCUIDevice.press sends).
                        let legacyPulse = XCTSession.path == .legacy
                        if legacyPulse, legacyPulsesOff != nil {
                            // Stopped for this run (no answer / refused): nothing sent, nothing
                            // counted; the loop goes on for idle_timer_disabled and the stop rules.
                            if awakeGeneration == generation { markPulsesOff() }
                            guard awakeGeneration == generation else { return }
                            try? await Task.sleep(nanoseconds: awakeTick)
                            continue
                        }
                        if awakeGeneration == generation { awakeInfo["pulse_via"] = legacyPulse ? "xctest_device_event" : "hid" }
                        let box = legacyPulse ? await xctPulse(order) : await offPulse(order)
                        switch box {
                        case .skipped(let why):
                            skipped += 1
                            if awakeGeneration == generation { awakeInfo["skip_reason"] = why }
                        case .sent(let r):
                            // Only a pulse the bridge answered ok counts as sent: one it refused
                            // (e.g. no CoreDevice HID button service on this system) is failed,
                            // with last_error (the mirror of the 2accd53 skipped-count bug).
                            if (r["ok"] as? Bool) == true {
                                sent += 1
                                if awakeGeneration == generation {
                                    awakeInfo["last_sent_s_ago"] = 0
                                    lastPulseAt = Date()
                                    awakeInfo.removeValue(forKey: "last_error")
                                }
                            } else {
                                failed += 1
                                if awakeGeneration == generation {
                                    awakeInfo["last_error"] = r["error"] ?? "failed"
                                    if legacyPulse, legacyPulsesOff != nil { markPulsesOff() }
                                }
                            }
                        }
                    }
                }
                guard awakeGeneration == generation else { return }
                if let at = lastPulseAt { awakeInfo["last_sent_s_ago"] = Int(Date().timeIntervalSince(at)) }
                awakeInfo["sent"] = sent
                awakeInfo["skipped"] = skipped
                awakeInfo["failed"] = failed
                if mode == "manual" { awakeInfo["skipped_idle"] = idle }
                try? await Task.sleep(nanoseconds: awakeTick)
            }
            // Only the current loop clears it (a newer one owns the state now).
            if awakeGeneration == generation {
                UIApplication.shared.isIdleTimerDisabled = false
                awakeUntil = nil
                awakeMode = nil
                awakeTask = nil
                if !why.isEmpty { EventLog.add(why) }
            }
        }
    }

    /// Below 27 with pulses stopped: say so in the keep_awake report (pulse_via none).
    static func markPulsesOff() {
        awakeInfo["pulse_via"] = "none"
        awakeInfo["pulses_off_reason"] = legacyPulsesOff ?? "failed"
        if let at = legacyPulsesOffAt { awakeInfo["pulses_off_s_ago"] = Int(Date().timeIntervalSince(at)) }
        awakeInfo["awake_only_in_front"] = true
        awakeInfo["note"] = pulsesOffNote
        awakeInfo.removeValue(forKey: "skip_reason")
    }

    /// Muse commands running now (Accounts.run), by when each started.
    static var runningCommands: [UUID: Date] = [:]
    /// How long the newest running command has run (nil = none running).
    static var newestCommandRunningFor: TimeInterval? {
        runningCommands.values.max().map { Date().timeIntervalSince($0) }
    }

    /// When keep-awake last sent a pulse (the loop reports last_sent_s_ago).
    static var lastPulseAt: Date?

    /// A keep-awake pulse on the bridge's work queue (Bridge.pulse blocks).
    static func offPulse(_ order: [String]) async -> AwakeGate.Pulse {
        await Bridge.run { Bridge.pulse(order) }
    }

    /// HID consumer usages of the keep-awake keys (the bridge's BUTTONS table: page 0x0C).
    static let pulseUsage: [String: (UInt32, Double)] = [
        "brightness-up": (0x6F, 0.03), "brightness-down": (0x70, 0.03),
        "volume-up": (0xE9, 0.08), "volume-down": (0xEA, 0.08),
    ]

    /// Below 27: a keep-awake pulse as XCTest device events (MGXCT.deviceEventPage:
    /// testmanagerd's _XCT_performDeviceEvent:, else XCUIDevice.performDeviceEvent:, as
    /// WebDriverAgent's fb_performIOHIDEventWithPage). Needs automation on: it is turned on
    /// first when off (below 27 every touch needs it anyway); if that fails the pulse is
    /// failed (last_error), nothing else is tried.
    static func xctPulse(_ order: [String]) async -> AwakeGate.Pulse {
        let keys: [(String, UInt32, Double)] = order.compactMap { n in pulseUsage[n].map { (n, $0.0, $0.1) } }
        guard keys.count == order.count else { return .sent(["ok": false, "error": "no usage for \(order)"]) }
        // Automation that cannot be turned on counts as a refusal too (3 in a row stop the
        // pulses): it was tried again every interval_s for as long as keep_awake ran.
        let box: AwakeGate.Pulse
        if !(await XCTSession.shared.writing), let e = await XCTSession.shared.ready(.write) {
            box = .sent(["ok": false, "error": "XCTest automation for the keep-awake pulse: \(e)"])
        } else {
            box = await xctPulseEvents(keys)
        }
        // Stop for the app's lifetime after one pulse with no answer or 3 refusals in a row
        // (LegacyRules.stopPulses): keep_awake then leans on isIdleTimerDisabled alone.
        if case .sent(let r) = box {
            if (r["ok"] as? Bool) == true {
                legacyPulseRefused = 0
            } else {
                legacyPulseRefused += 1
                if LegacyRules.stopPulses(consecutiveRefused: legacyPulseRefused, noAnswer: (r["no_answer"] as? Bool) == true) {
                    legacyPulsesOff = (r["error"] as? String) ?? "failed"
                    legacyPulsesOffAt = Date()
                    EventLog.add("保持亮屏：XCTest 设备事件没有回应（\(legacyPulsesOff ?? "")），本次运行不再发送；只在 Muse Gadget 在前台时靠 idle_timer_disabled 保持亮屏")
                }
            }
        }
        return box
    }

    /// The device events of one legacy pulse (XCUIDevice on the main thread, see xctPulse).
    static func xctPulseEvents(_ keys: [(String, UInt32, Double)]) async -> AwakeGate.Pulse {
        await Bridge.run {
            AwakeGate.shared.pulse {
                // One deadline for the whole pulse (audit item 6): the gate (which holds HID
                // buttons / keys back) is released after at most LegacyRules.pulseDeadline s,
                // not 2 x (hold + 5) s; a key whose wait ran out is not followed by the next.
                let start = Date()
                for (name, usage, hold) in keys {
                    guard let timeout = LegacyRules.pulseKeyTimeout(hold: hold, elapsed: Date().timeIntervalSince(start)) else {
                        return ["ok": false, "error": "XCTest device event \(name): the pulse's \(LegacyRules.pulseDeadline) s were used up, not sent"]
                    }
                    // XCUIDevice.performDeviceEvent:error: on the main thread (WebDriverAgent's
                    // route). The raw daemon proxy (MGXCT.deviceEventPage's first way) never
                    // answered on iPadOS 26.7.3, and its "unknown" kept this second way from
                    // ever being tried (6a1a55a: sent 0, failed 13).
                    if let e = MGXCT.deviceEventViaXCUIDevicePage(0x0C, usage: usage, duration: hold, timeout: timeout) {
                        return ["ok": false, "error": "XCTest device event \(name) (XCUIDevice): \(e)",
                                "no_answer": e.hasPrefix("unknown:")]
                    }
                }
                return ["ok": true]
            }
        }
    }

    /// Below 27: why keep-awake pulses stopped for this run of the app (nil = they go out),
    /// when, and the refusals in a row so far.
    static var legacyPulsesOff: String?
    static var legacyPulsesOffAt: Date?
    static var legacyPulseRefused = 0
    static let pulsesOffNote = "keep-awake pulses are off on this iOS: XCTest device events got no answer (pulses_off_reason). The screen stays on only while Muse Gadget itself is in front (idle_timer_disabled); with another app in front Auto-Lock applies: set Auto-Lock to Never, or bring Muse Gadget to the front while waiting"

    /// One volume read for keep_awake's pulse order: level (nil = unknown), where it came
    /// from, which volume the buttons change now, how old the value is, and why a read
    /// failed. VolumeWatch.swift has the reasoning and the Apple doc basis.
    struct VolumeRead {
        var level: Double?
        var source: String
        var target: String
        var ageS: Int?
        var error: String?
    }

    static func awakeVolume() async -> VolumeRead {
        await VolumeWatch.shared.read()
    }

    // MARK: 10. action budget

    static var actionTimes: [Date] = []

    /// Refused (not sent) when this action would go over the owner's budget: at most
    /// max_actions in window_s (guard.json; default 200 in 600 s; 0 = no limit).
    static func budgetRefusal(_ command: String) -> [String: Any]? {
        let rules = MuseGuard.shared.rules
        let most = rules.maxActions ?? 200
        let window = Double(rules.windowS ?? 600)
        guard most > 0 else { return nil }
        let now = Date()
        actionTimes.removeAll { now.timeIntervalSince($0) > window }
        if actionTimes.count >= most {
            let wait = Int(window - now.timeIntervalSince(actionTimes.first ?? now)) + 1
            EventLog.add("\(command) 被拒：\(Int(window)) 秒内已做 \(most) 个动作（拦截规则 max_actions）")
            var r = fail("refused: the owner's action budget is \(most) actions per \(Int(window)) s and it is used up; try again in \(wait) s, or ask the owner to raise max_actions")
            r["reason"] = "budget"
            return r
        }
        actionTimes.append(now)
        return nil
    }

    static func budgetReport() -> [String: Any] {
        let rules = MuseGuard.shared.rules
        let window = Double(rules.windowS ?? 600)
        let now = Date()
        let used = actionTimes.filter { now.timeIntervalSince($0) <= window }.count
        return ["max_actions": rules.maxActions ?? 200, "window_s": Int(window), "used": used]
    }

    // MARK: specs and dispatch

    static var agentSpecs: [String: Any] {
        var d: [String: Any] = [:]
        d["ui.app_switcher"] = appSwitcherSpec
        d["ui.scroll_to"] = [
            "description": "Scroll until an element (text/desc/id/class_name) or a text on screen (ocr_text) shows, then return it with its ref/center. Stops at the end of the list (end_of_list) instead of swiping on.",
            "required": [String: Any](),
            "optional": matchSpec.merging([
                "ocr_text": ["type": "string", "description": "Instead of an element: this text found by OCR (web views, games)."],
                "direction": ["type": "string", "description": "up (default: content moves up, shows what is below), down, left, right."],
                "max_swipes": ["type": "integer", "description": "Default 10, max 30."],
            ]) { a, _ in a },
            "timeout_ms": 120000,
        ] as [String: Any]
        d["device.selftest"] = [
            "description": "Check every layer step by step without touching anything: developer services, disk image, screenshot, XCTest session, app in front, tree, OCR, orientation, hit test, touch route. Each step ok/failed with ms and detail. Each step has its own budget and the whole run takes at most 45 s (55 s on iOS 27+, screenshot step 15 s there): a step over budget says timed_out (listed in timed_out), steps past the budget say skipped; slowest names the slowest step, elapsed_ms the total.",
            "required": [String: Any](), "optional": [String: Any](), "timeout_ms": 60000,
        ] as [String: Any]
        d["device.feedback"] = Notices.spec
        d["device.wait_auth"] = waitAuthSpec
        d["device.keep_awake"] = [
            "description": "Keeps the \(thisDevice) from auto-locking. Runs by itself while you act (auto: a no-net-change brightness tap only after 20 s with no input; stops after 2 min with no action (reads do not count), 30 min after the last action, or when the phone is locked). Call it to set minutes/event/hold yourself; on=false stops it and keeps auto off for 10 min. Never unlocks. Pulses go as CoreDevice HID buttons on iOS 27+ (pulse_via hid) and as XCTest device events below 27, where there is no HID button service (pulse_via xctest_device_event, through XCUIDevice; automation is turned on first when off). One pulse with no answer or 3 refused in a row stop them for this run of the app: pulse_via none, pulses_off_reason, awake_only_in_front true (not counted as failed again). While it runs idle_timer_disabled keeps the screen on whenever Muse Gadget itself is in front.",
            "required": [String: Any](),
            "optional": [
                "on": ["type": "boolean", "description": "Default true; false stops it (auto off 10 min)."],
                "minutes": ["type": "number", "description": "How long, 1-240. Default 30."],
                "interval_s": ["type": "number", "description": "Event after this many s with no input, 10-290. Default 50; keep it ~10 s under Auto-Lock."],
                "event": ["type": "string", "description": "brightness (default) or volume, pressed both ways: net change none, typing undisturbed. Order by level: at or below half up then down, above half down then up. Volume (AVAudioSession.outputVolume = media volume) is read through a brief ambient audio session that mixes with others (other audio keeps playing), taking the KVO update; a KVO observer runs from app launch. The ambient session is activated once and kept (re-activating reads stale on iOS 18+). After the app was in the background, an interruption or a recording, reads are stale until iOS reports a volume change (KVO); in the background iOS may refuse the session (volume_error, e.g. cannot_start_playing). Stale or unknown: volume null and that pulse uses brightness instead (volume_order brightness_instead), never an old value (keep_awake report: volume, volume_age_s, volume_source audio_session / recording_session / kvo / last_known / stale / unknown, volume_error, volume_order up_then_down / down_then_up / brightness_instead, volume_target media while another app's nonmixable audio plays or this app records, else ringer_or_media: with nothing playing the buttons change the ringer when Change with Buttons is on, which no API reads). The report also has sent, failed (the bridge refused the pulse: last_error), skipped, skip_reason (xctest_busy / button_in_flight / quiet_after_ai_key / pulse_in_flight), last_sent_s_ago, last_error."],
                "hold": ["type": "boolean", "description": "Keep going when you send no command for 2 min (a long wait). Default false."],
            ],
        ] as [String: Any]
        return d
    }

    /// Add the agent-layer options to the existing specs.
    static func patchSpecs(_ all: [String: Any]) -> [String: Any] {
        var out = all
        func add(_ name: String, _ extra: [String: Any], note: String? = nil) {
            guard var spec = out[name] as? [String: Any] else { return }
            var optional = spec["optional"] as? [String: Any] ?? [:]
            for (k, v) in extra { optional[k] = v }
            spec["optional"] = optional
            if let note, let d = spec["description"] as? String { spec["description"] = d + " " + note }
            out[name] = spec
        }
        add("input.touch", [
            "via": ["type": "string", "description": "auto (default: XCTest when automation is on, else WebDriverAgent, else HID), xctest, wda or hid."],
            "points": ["type": "array", "description": "drag / swipe: a path [[x, y], ...] (2-64 points, same unit) followed without lifting (XCTest)."],
            "feedback": ["type": "boolean", "description": "tap/double/long: report what the point hit (hit {class, text, ref, empty, hit_space}). Below iOS 27 the hit test is asked at the tap's own point, and when it names a different element than the last ui.tree shows there (different text, no overlap) the tap is refused (reason hit_mismatch, nothing touched); that ui.tree must be newer than the last input. When the point is empty now (a bare container) where the last ui.tree had a control or text, the tap still goes out with hit_note (\"screen changed since ui.tree\" when input came after that tree). feedback=false skips all of it. Default true."],
            "check_moved": ["type": "boolean", "description": "swipe with direction: report moved (did most of the screen change; moved_fraction, status bar left out). Default true."],
            "allow_unauthorized": ["type": "boolean", "description": "Testing only: send through XCTest even when testmanagerd refuses this app's UI requests (normally refused with reason xctest_unavailable)."],
        ], note: "Every result has route (xctest_direct / xctest_daemon / xctest_daemon_proxy / wda / hid / none), xctest_authorized and ui_access. Taps report hit (the control under the point; empty=true when nothing is there; {answered:false, why} when the hit test gave no answer); direction swipes report moved. When XCTest is the only route (iOS 18-26) and testmanagerd refuses this app, touches are not sent: ok=false, reason xctest_unavailable, hint (Settings › Developer › Enable UI Automation first). iOS 27+: after testmanagerd refuses UI actions (XCTDaemonErrorDomain 41) in an automation session, touches go HID (xctest_fallback refused_41, testmanagerd_refusal) until automation is turned on again; taps not sent through a proven XCTest session are checked against the screen (screen_changed, changed_fraction; outcome sent_unverified when nothing changed: check before tapping again; verify=false skips).")
        add("ui.tree", [
            "max_children": ["type": "integer", "description": "Most children kept per element (default 60, 0 = all): long lists read in well under a second."],
            "ocr_fallback": ["type": "boolean", "description": "When the tree has almost no text on screen, add ocr_items from OCR. Default true."],
            "ocr": ["type": "boolean", "description": "true: always add ocr_items (what OCR reads on screen), however much text the tree has."],
        ])
        add("ui.find", [
            "ocr_fallback": ["type": "boolean", "description": "No element matched text: look for it by OCR (ocr_matches with centers). Default true."],
        ])
        return out
    }

    static func runAgent(_ command: String, _ params: [String: Any], link: MuseLink) async -> [String: Any]? {
        switch command {
        case "ui.scroll_to": return await scrollTo(params)
        case "ui.app_switcher": return await appSwitcher(params)
        case "device.selftest": return await selftest(params, link: link)
        case "device.keep_awake": return await keepAwake(params)
        case "device.feedback": return Notices.shared.command(params)
        case "device.wait_auth": return await waitAuth(params)
        default: return nil
        }
    }
}

/// Keep-awake's view of input (any thread): when input last reached the phone, and a
/// lock so a keep-awake pulse (two quick presses) never interleaves with a button/key
/// command: a pulse is skipped while one is in flight, and one waits (up to 3 s) for
/// a pulse under way. After the AI's own brightness/volume key no pulse for 10 s.
final class AwakeGate: @unchecked Sendable {
    static let shared = AwakeGate()
    private let cond = NSCondition()
    private var last = Date()
    /// Like `last` but never moved by a keep-awake pulse: real input only.
    private var real = Date.distantPast
    private var quietUntil = Date.distantPast
    private var inFlight = 0
    private var pulsing = false

    var lastInput: Date {
        cond.lock()
        defer { cond.unlock() }
        return last
    }

    var lastRealInput: Date {
        cond.lock()
        defer { cond.unlock() }
        return real
    }

    func noteInput() {
        cond.lock()
        last = Date()
        real = last
        cond.unlock()
    }

    /// A button / key / typing call over HID (blocking, on a work thread).
    func input(quiet: Bool = false, _ body: () -> [String: Any]) -> [String: Any] {
        cond.lock()
        let deadline = Date().addingTimeInterval(3)
        while pulsing, cond.wait(until: deadline) {}
        inFlight += 1
        cond.unlock()
        let r = body()
        cond.lock()
        inFlight -= 1
        last = Date()
        real = last
        if quiet { quietUntil = last.addingTimeInterval(10) }
        cond.broadcast()
        cond.unlock()
        return r
    }

    /// A keep-awake pulse's outcome: sent (the bridge's answer) or skipped and why.
    enum Pulse: @unchecked Sendable {
        case sent([String: Any])
        case skipped(String)
    }

    /// A keep-awake pulse; .skipped: pulse_in_flight, button_in_flight (a button/key
    /// command under way) or quiet_after_ai_key (10 s after the AI's own brightness/volume key).
    func pulse(_ body: () -> [String: Any]) -> Pulse {
        cond.lock()
        let why: String? = pulsing ? "pulse_in_flight" : inFlight > 0 ? "button_in_flight"
            : Date() < quietUntil ? "quiet_after_ai_key" : nil
        if let why {
            cond.unlock()
            return .skipped(why)
        }
        pulsing = true
        cond.unlock()
        let r = body()
        cond.lock()
        pulsing = false
        if (r["ok"] as? Bool) == true { last = Date() }
        cond.broadcast()
        cond.unlock()
        return .sent(r)
    }
}
