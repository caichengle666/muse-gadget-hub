import Foundation

/// What is in front, for ui.windows and ui.tree: app, home_screen, lock_screen or
/// app_switcher (多任务界面). Built only from reads already done: frontmostBundle's
/// active apps (lastFrontHow), the tree just read (or a SpringBoard tree read a few
/// moment ago) and SpringBoard's lock-state notification. No testmanagerd call, no
/// XCTest open, nothing on the capture path; same on 27+ and below.
extension Commands {
    static let switcherNote = "多任务界面（App 切换器）在前台，不是某个 App；点卡片或上滑回到 App"

    /// The last SpringBoard tree ui.tree / ui.find read in-process: when, and the
    /// switcher markers in it (for ui.windows, which reads no tree).
    static var lastSpringboardTree: (at: Date, switcher: Bool, cards: [String])?
    /// The bundle the last in-process tree read was of (nil: WebDriverAgent or none).
    static var lastTreeBundle: String?

    /// Switcher markers in a tree: the SBSwitcherWindow window and card:<bundle>[:sceneID…]
    /// elements (one per app card, identifier or label).
    static func switcherMarkers(_ nodes: [Node]) -> (switcher: Bool, cards: [String]) {
        var cards: [String] = []
        var window = false
        for n in nodes {
            for s in [n.name, n.label] where !s.isEmpty {
                if s.contains("SBSwitcherWindow") || s.contains("AppSwitcher") { window = true }
                if s.hasPrefix("card:") {
                    let rest = s.dropFirst("card:".count)
                    let b = String(rest.split(separator: ":", maxSplits: 1).first ?? "")
                    if !b.isEmpty, !cards.contains(b) { cards.append(b) }
                }
            }
        }
        return (window || !cards.isEmpty, cards)
    }

    /// The other apps frontmostBundle saw as active (SpringBoard and unnamed pids left out).
    static func otherActiveApps() -> [String] {
        let active = lastFrontHow["active"] as? [String] ?? []
        var out: [String] = []
        for a in active where a != "com.apple.springboard" && !a.hasPrefix("pid ") && !out.contains(a) { out.append(a) }
        return out
    }

    /// front_state (+ switcher_cards, note, front_state_by) for `bundle`, the app
    /// frontmostBundle named. `nodes` = the tree just read of that app, if any.
    /// Empty when the app in front is unknown.
    static func frontState(bundle: String, nodes: [Node]? = nil) -> [String: Any] {
        guard !bundle.isEmpty, (lastFrontHow["confidence"] as? String) != "none" else { return [:] }
        guard bundle == "com.apple.springboard" else {
            // Muse Gadget itself in front (frontmostBundle's selfInFront).
            if (lastFrontHow["how"] as? String) == "self" { return ["front_state": "app", "front_state_by": "self"] }
            return ["front_state": "app"]
        }
        func switcher(_ cards: [String], by: String) -> [String: Any] {
            ["front_state": "app_switcher", "switcher_cards": cards.isEmpty ? otherActiveApps() : cards,
             "front_state_by": by, "note": switcherNote]
        }
        // 1. The SpringBoard tree itself (just read, or read in the last 1.5 s: ui.windows reads
        //    it fresh, FrontCheck.swift; this cache is only its fallback when that read fails).
        var treeSeen = nodes != nil
        if let nodes {
            let m = switcherMarkers(nodes)
            if m.switcher { return switcher(m.cards, by: "tree") }
        } else if let t = lastSpringboardTree, Date().timeIntervalSince(t.at) < 1.5 {
            if t.switcher { return switcher(t.cards, by: "recent_tree") }
            treeSeen = true
        }
        // 2. Locked (SpringBoard's lock-state notification, no XCTest).
        if MGXCT.lockState() == 1 { return ["front_state": "lock_screen", "front_state_by": "lock_state"] }
        // 3. SpringBoard drawn on screen while another app is still active: the switcher
        //    (a tree read that found no cards says otherwise).
        let others = otherActiveApps()
        if !others.isEmpty {
            if !treeSeen { return switcher(others, by: "active_apps") }
            return ["front_state": "springboard", "front_state_by": "tree",
                    "note": "SpringBoard 在前台（没有多任务卡片：控制中心、通知中心或其他系统界面），\(others.joined(separator: ", ")) 仍在活动"]
        }
        return ["front_state": "home_screen", "front_state_by": treeSeen ? "tree" : "active_apps"]
    }
}
