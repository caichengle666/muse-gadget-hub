import Foundation
import CoreGraphics

/// ui.windows: front_state checked against a fresh SpringBoard read (the same
/// in-process accessibility snapshot ui.tree uses; no other testmanagerd call, nothing
/// on the capture path), so ui.windows and ui.tree agree.
///
/// Why ui.windows missed the App Switcher (device reports 2027-01-02, iPhone 27.2.1,
/// 7b100a5: ui.tree said app_switcher by tree, ui.windows home_screen by active_apps, even
/// long after): ui.windows read no tree; it judged from frontmostBundle's active
/// applications plus a SpringBoard tree read in the last 5 s (only ui.tree wrote one).
/// Active applications say which processes are active, not what is drawn: in the App
/// Switcher the app that was in front is already deactivated, so only SpringBoard is
/// active, exactly as on the home screen; right after a card is tapped the app is active
/// again while SpringBoard still draws the closing switcher. Apple documents the same for
/// XCUIApplication.state: "the system updates the value of this property asynchronously"
/// (developer.apple.com/documentation/xcuiautomation/xcuiapplication/state-swift.property).
/// Now: SpringBoard in front -> read its tree now; while a switch is under way (an app
/// active under a drawn switcher) or, with SpringBoard in front, input landed under 1.2 s
/// ago (the switcher opens and closes with an animation), read again every 350 ms until two reads agree, at
/// most 2 s.
extension Commands {
    /// SpringBoard's tree now, bounded (60 children per element as ui.tree, 4 s; ui.tree read it in ~1 s on the iPhone), for the switcher markers.
    /// nil = no answer (the caller falls back to the reads it has).
    static func springboardNodes() async -> [Node]? {
        let pid = Int32(lastFrontPid)
        let r = await off {
            var err: NSString?
            if let root = MGXCT.tree(ofPid: pid, timeout: 4, depth: -1, maxChildren: 60, error: &err) { return ["root": root] }
            return ["error": (err as String?) ?? "?"]
        }
        guard let root = r["root"] as? [String: Any] else { return nil }
        var nodes: [Node] = []
        func walk(_ d: [String: Any]) {
            let t = Int(number(d["type"]) ?? 0)
            let cls = t >= 0 && t < xcTypes.count ? xcTypes[t] : "Other"
            let label = d["label"] as? String ?? ""
            let title = d["title"] as? String ?? ""
            let r = rect(d["frame"])
            nodes.append(Node(ref: nodes.count + 1, cls: cls, label: label.isEmpty ? title : label, name: d["identifier"] as? String ?? "",
                              value: d["value"] as? String ?? "", rect: r, enabled: true,
                              visible: r.width > 0 && r.height > 0, actions: []))
            for c in d["children"] as? [[String: Any]] ?? [] { walk(c) }
        }
        walk(root)
        let m = switcherMarkers(nodes)
        lastSpringboardTree = (at: Date(), switcher: m.switcher, cards: m.cards, overlay: systemOverlay(nodes))
        return nodes
    }

    /// front_state for `bundle` with SpringBoard read now (not locked, app known).
    static func frontStateNow(_ bundle: String) async -> [String: Any] {
        guard bundle == "com.apple.springboard", (lastFrontHow["confidence"] as? String) != "none",
              MGXCT.lockState() != 1 else { return frontState(bundle: bundle) }
        return frontState(bundle: bundle, nodes: await springboardNodes())
    }

    /// The app in front and its front_state, settled: (bundle, front_state keys).
    static func settledFront(_ first: String) async -> (String, [String: Any]) {
        var bundle = first
        var state = await frontStateNow(bundle)
        let start = Date()
        func switching(_ s: [String: Any]) -> Bool {
            (s["front_state"] as? String) == "app_switcher" && !otherActiveApps().isEmpty
        }
        func recentInput() -> Bool { Date().timeIntervalSince(AwakeGate.shared.lastRealInput) < 1.2 }
        // SpringBoard just after input: the switcher may still be opening or closing.
        func unsettled() -> Bool { switching(state) || (bundle == "com.apple.springboard" && recentInput()) }
        guard unsettled() else { return (bundle, state) }
        while Date().timeIntervalSince(start) < 2 {
            try? await Task.sleep(nanoseconds: 350_000_000)
            let b = await frontmostBundle()
            let s = await frontStateNow(b)
            let agreed = b == bundle && (s["front_state"] as? String) == (state["front_state"] as? String)
            bundle = b
            state = s
            if agreed && !unsettled() { break }
        }
        return (bundle, state)
    }
}
