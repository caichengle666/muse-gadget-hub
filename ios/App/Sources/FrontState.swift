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
    static var lastSpringboardTree: (at: Date, switcher: Bool, cards: [String], overlay: String?)?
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

    /// The other apps frontmostBundle saw as active (SpringBoard, view services and
    /// unnamed pids left out).
    static func otherActiveApps() -> [String] {
        let active = lastFrontHow["active"] as? [String] ?? []
        var out: [String] = []
        for a in active where a != "com.apple.springboard" && !a.hasPrefix("pid ") && !isViewService(a) && !out.contains(a) { out.append(a) }
        return out
    }

    /// A system view-service process (DockFolderViewService, a share sheet, a picker):
    /// it draws inside SpringBoard or an app and is never "the app in front". Device report
    /// 2027-01-02 (iPadOS 26.7.3): locked, with the Dock folder view service still active,
    /// ui.windows said front_state app (DockFolderViewService).
    static func isViewService(_ bundle: String) -> Bool {
        let b = bundle.lowercased()
        return b.contains("viewservice") || b.hasSuffix(".remoteviewservice") || b.contains("uiservice")
    }

    /// System panels SpringBoard draws over the home screen or an app, from its tree:
    /// "control_center" (ControlCenterView and its module buttons, as XCUITest scripts
    /// check for) or "notification_center" (the cover sheet pulled down while unlocked).
    static func systemOverlay(_ nodes: [Node]) -> String? {
        let cc = ["controlcenter", "control-center", "control center"]
        let ccIds: Set<String> = ["wifi-button", "bluetooth-button", "airplane-mode-button", "cellular-data-button", "hotspot-button"]
        var sawCoverSheet = false
        for n in nodes {
            for s in [n.name, n.label] where !s.isEmpty {
                let l = s.lowercased()
                if cc.contains(where: { l.contains($0) }) || ccIds.contains(l) { return "control_center" }
                if l.contains("coversheet") || l.contains("notificationcenter") || l.contains("notification center") { sawCoverSheet = true }
            }
        }
        return sawCoverSheet ? "notification_center" : nil
    }

    static let controlCenterNote = "控制中心在前台（SpringBoard 画在上面，不是某个 App）；向上轻扫或点空白处关闭"
    static let notificationCenterNote = "通知中心在前台（SpringBoard 画在上面，不是某个 App）；向上轻扫关闭"

    /// front_state (+ switcher_cards, note, front_state_by) for `bundle`, the app
    /// frontmostBundle named. `nodes` = the tree just read of that app, if any.
    /// Empty when the app in front is unknown.
    static func frontState(bundle: String, nodes: [Node]? = nil) -> [String: Any] {
        // Locked beats any app XCTest still lists as active (SpringBoard's lock-state
        // notification, the same source device.lock waits on; no XCTest). Checked first,
        // also when XCTest named no app at all.
        if MGXCT.lockState() == 1 {
            var r: [String: Any] = ["front_state": "lock_screen", "front_state_by": "lock_state"]
            let others = otherActiveApps()
            if !others.isEmpty { r["note"] = "锁屏中（\(others.joined(separator: ", ")) 仍在活动，不在前台）" }
            return r
        }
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
        var overlay: String?
        if let nodes {
            let m = switcherMarkers(nodes)
            if m.switcher { return switcher(m.cards, by: "tree") }
            overlay = systemOverlay(nodes)
        } else if let t = lastSpringboardTree, Date().timeIntervalSince(t.at) < 1.5 {
            if t.switcher { return switcher(t.cards, by: "recent_tree") }
            overlay = t.overlay
            treeSeen = true
        }
        // 2. Control Center / Notification Center drawn by SpringBoard (its tree).
        if let overlay {
            return ["front_state": "springboard", "front_state_by": treeSeen && nodes == nil ? "recent_tree" : "tree",
                    "note": overlay == "control_center" ? controlCenterNote : notificationCenterNote]
        }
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
