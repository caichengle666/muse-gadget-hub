import CoreGraphics
import Foundation

/// ui.app_switcher: open the App Switcher (多任务界面) and read it in one command, so the
/// AI does not compose the swipe itself.
///
/// The gesture is the one 蔡总 proved on the iPhone (iOS 27.2.1, 2027-01-02): a slow drag
/// up from the bottom edge, ~2 s to mid-screen, held ~1 s (faster goes home). It is sent
/// as input.touch action=drag through agentTouch, the same code path Muse's own drags
/// take (XCTest while automation is on, else HID; no other event path, no new
/// testmanagerd message). What is in front afterwards is read as ui.windows reads it
/// (settledFront: SpringBoard's tree read now, re-read while a switch is under way).
/// Not on the switcher after the first drag (home screen, or still the app): one more,
/// slower drag with a longer hold. Already on the switcher: only read.
///
/// open=<bundle id>: tap that app's card (the card:<bundle> element in SpringBoard's tree)
/// and read what is in front then; opened says whether that app came to the front.
/// Nothing is tapped when the card is not in the tree, is off screen, or the tree's frame
/// space does not match the screen's orientation.
extension Commands {
    static let appSwitcherSpec: [String: Any] = [
        "description": "Open the App Switcher (多任务界面) and read it: a slow drag up from the bottom edge (~2 s to mid-screen, held ~1 s; once more slower when it did not open; none when it is already open), then what is in front as ui.windows reads it. Returns front_state (app_switcher when open), front_state_by, switcher_cards (bundle ids of the cards), note, package, attempts (drags sent), elapsed_ms. open=<bundle id> then taps that app's card: opened, front_state and package after the tap. Refused on the lock screen.",
        "required": [String: Any](),
        "optional": [
            "open": ["type": "string", "description": "Bundle id of a card to tap once the switcher is open (e.g. com.apple.calculator); nothing is tapped when that card is not there."],
        ],
        "timeout_ms": 40000,
    ]

    static func appSwitcher(_ params: [String: Any]) async -> [String: Any] {
        let start = Date()
        if let why = await MuseGuard.refuseFront("touch") { return guardFail(why) }
        if MGXCT.lockState() == 1 {
            var r = fail("the \(thisDevice) is locked: the App Switcher needs it unlocked (a drag up here would start unlocking); nothing was sent")
            r["reason"] = "locked"
            return r
        }
        if let e = await ensureInProcess() { return treeError(e, source: "ui.app_switcher") }
        var (bundle, front) = await settledFront(await frontmostBundle())
        var attempts = 0
        var lastTouch: [String: Any] = [:]
        // (move ms, end hold ms): the proven gesture, then slower with a longer hold.
        let plans: [(Double, Double)] = [(2000, 1000), (2800, 1500)]
        while (front["front_state"] as? String) != "app_switcher", attempts < plans.count {
            if (front["front_state"] as? String) == "lock_screen" || MGXCT.lockState() == 1 { break }
            let (move, hold) = plans[attempts]
            attempts += 1
            let r = await agentTouch(["action": "drag", "unit": "fraction",
                                      "x": 0.5, "y": 0.997, "end_x": 0.5, "end_y": 0.5,
                                      "hold_ms": 50, "duration_ms": move, "end_hold_ms": hold,
                                      "via": params["via"] ?? NSNull()])
            guard (r["ok"] as? Bool) == true else {
                var f = r
                f["attempts"] = attempts
                f["elapsed_ms"] = Int(Date().timeIntervalSince(start) * 1000)
                return f
            }
            lastTouch = (r["payload"] as? [String: Any]) ?? r
            (bundle, front) = await settledFront(await frontmostBundle())
        }
        var p: [String: Any] = ["package": bundle, "attempts": attempts]
        p.merge(front) { _, b in b }
        for k in ["route", "via"] where lastTouch[k] != nil { p[k] = lastTouch[k] }
        let opened = (front["front_state"] as? String) == "app_switcher"
        if !opened {
            p["note"] = (front["front_state"] as? String) == "lock_screen"
                ? "锁屏了，没有打开多任务界面"
                : "两次慢速上滑后多任务界面仍没有打开（现在：\(front["front_state"] ?? "unknown")）；可以先 screen.capture 看看"
        }
        if opened, let want = (params["open"] as? String)?.trimmingCharacters(in: .whitespaces), !want.isEmpty {
            p.merge(await openCard(want, via: params["via"] as? String)) { _, b in b }
        }
        p["elapsed_ms"] = Int(Date().timeIntervalSince(start) * 1000)
        if !opened {
            var f = fail("the App Switcher did not open after \(attempts) slow drag(s); in front: \(front["front_state"] ?? "unknown") (\(bundle))")
            f["reason"] = (front["front_state"] as? String) == "lock_screen" ? "locked" : "not_opened"
            f.merge(p) { a, _ in a }
            return f
        }
        return ok(p)
    }

    /// Tap the card of `bundle` in the open App Switcher; the keys to add to the result.
    static func openCard(_ bundle: String, via: String?) async -> [String: Any] {
        guard let nodes = await springboardNodes(), let root = nodes.first?.rect, root.width > 0, root.height > 0 else {
            return ["opened": false, "open_error": "SpringBoard's tree gave no answer; nothing was tapped"]
        }
        // Frames in the screen's own orientation only (a portrait-space tree in landscape
        // would put the tap somewhere else).
        if ScreenGeo.known, (root.width > root.height) != ScreenGeo.landscape {
            return ["opened": false, "open_error": "the tree's frames are not in the screen's orientation; nothing was tapped (tap the card from a screen.capture)"]
        }
        let card = nodes.first { n in
            [n.name, n.label].contains { $0 == "card:\(bundle)" || $0.hasPrefix("card:\(bundle):") }
        }
        guard let card else {
            return ["opened": false, "open_error": "no card for \(bundle) in the App Switcher; nothing was tapped"]
        }
        let visible = card.rect.intersection(root)
        guard !visible.isNull, visible.width >= 40, visible.height >= 40 else {
            return ["opened": false, "open_error": "the card of \(bundle) is off screen; swipe the cards sideways first; nothing was tapped"]
        }
        // Cards stack left to right, each one over the card left of it: the left part of
        // a card's visible area is its own.
        let pt = CGPoint(x: visible.minX + visible.width * 0.25, y: visible.midY)
        let fx = Double(pt.x / root.width), fy = Double(pt.y / root.height)
        if let e = await tapFraction(fx, fy, via: via) {
            return ["opened": false, "open_error": e["error"] ?? "tap failed"]
        }
        let (now, front) = await settledFront(await frontmostBundle())
        var out: [String: Any] = ["opened": now == bundle, "package": now, "tapped": [fx, fy]]
        out.merge(front) { _, b in b }
        if (front["front_state"] as? String) != "app_switcher" {
            // The switcher is gone: its cards and note no longer describe the screen.
            out["switcher_cards"] = NSNull()
            out["note"] = NSNull()
        }
        if now != bundle { out["open_error"] = "tapped the card of \(bundle) but \(now) is in front" }
        return out
    }
}
