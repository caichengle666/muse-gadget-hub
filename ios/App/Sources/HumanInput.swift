import Foundation
import UIKit
import UIKit.UIGestureRecognizerSubclass

// Someone using the iPhone while Muse drives it (人类干扰感知). iOS gives an app no
// global touch stream, so this only approximates from what an app can see:
//
//   app_ui_touch   a finger on Muse Gadget's own screens
//   app_activated  Muse Gadget came to the front (the owner opened it, or unlocked
//                  the phone with it in front)
//   unlock         the phone was unlocked (SpringBoard's lock state went locked →
//                  unlocked, or protected data became available)
//
// Each is ignored while a Muse action runs and for 0.8 s after it (Muse's own HID
// touches land in this app's windows too when it is in front, and Muse's home or
// lock keys change the lock state). Touches in other apps, volume buttons and
// Control Center are not seen. active = a signal in the last 3 s. Everything here is
// an in-memory timestamp: the check before an action reads nothing from the phone.
@MainActor
final class HumanInput {
    static let shared = HumanInput()

    static let activeWindow: TimeInterval = 3
    static let repeatEvery: TimeInterval = 10
    static let settle: TimeInterval = 0.8
    /// Muse is told only when it acted this recently (it is the one driving).
    static let tellWithin: TimeInterval = 60
    static let source = "approx:app_ui_touch,app_activated,unlock"

    private(set) var lastInput: Date?
    private(set) var lastSignal = ""
    private var running = 0
    private var quietUntil = Date.distantPast
    private var lastAnnounce = Date.distantPast
    private var lastLocked: Int32 = -1
    private var started = false
    private var events: [[String: Any]] = []
    private var lastActor: String?
    private var lastSession: String?
    private var lastActionAt = Date.distantPast
    // device.wait_auth: the person was asked to act, so their input is not interference.
    private var exemptDepth = 0
    private var exemptUntil = Date.distantPast
    private(set) var exemptReason = ""

    var exempt: Bool { exemptDepth > 0 || Date() < exemptUntil }

    func beginExempt(_ reason: String) {
        exemptDepth += 1
        exemptReason = reason
    }

    /// The wait ended: Muse may act at once for `grace` seconds after.
    func endExempt(grace: TimeInterval) {
        exemptDepth = max(0, exemptDepth - 1)
        exemptUntil = Date().addingTimeInterval(grace)
        if exemptDepth == 0 { exemptReason = "" }
    }

    /// A Muse action is running or just ended: what is seen now is Muse's own doing.
    var museActing: Bool { running > 0 || Date() < quietUntil }

    var active: Bool {
        guard let t = lastInput else { return false }
        return Date().timeIntervalSince(t) < Self.activeWindow
    }

    func ageMs() -> Int? {
        guard let t = lastInput else { return nil }
        return max(0, Int(Date().timeIntervalSince(t) * 1000))
    }

    // MARK: Muse's own actions

    func actionBegan(account: String?) {
        running += 1
        if let account { lastActor = account }
        lastSession = ChatContext.current
        lastActionAt = Date()
    }

    func actionEnded() {
        running = max(0, running - 1)
        quietUntil = Date().addingTimeInterval(Self.settle)
        lastActionAt = Date()
    }

    static func forced(_ params: [String: Any]) -> Bool {
        if let b = jsonBool(params["force"]) { return b }
        if let s = params["force"] as? String { return s.lowercased() == "true" || s == "1" }
        if let n = params["force"] as? Int { return n == 1 }
        return false
    }

    /// The age of the human input that should stop an action now (nil: go ahead).
    func blockingAge(force: Bool) -> Int? {
        if force || !active || exempt { return nil }
        return ageMs() ?? 0
    }

    /// The refusal for an action while someone uses the phone (nil: go ahead).
    func refusal(_ params: [String: Any]) -> [String: Any]? {
        guard let age = blockingAge(force: Self.forced(params)) else { return nil }
        var r = Commands.fail("refused: someone is using this \(thisDevice) (\(lastSignal), \(age) ms ago); try again once they have stopped for 3 s, or pass force=true only when the user asked for it")
        r["reason"] = "human_interference"
        r["last_input_age_ms"] = age
        r["human_input_source"] = lastSignal
        return r
    }

    // MARK: signals

    func note(_ signal: String) {
        if museActing { return }
        let now = Date()
        let wasActive = active
        lastInput = now
        lastSignal = signal
        if exempt { return }        // asked for (device.wait_auth): no human_input_started
        if !wasActive || now.timeIntervalSince(lastAnnounce) >= Self.repeatEvery {
            lastAnnounce = now
            announce(signal, repeated: wasActive)
        }
    }

    /// human_input_started, once on the edge into active and at most every 10 s while it
    /// lasts: in the phone's log and device.health, and to the Muse that was driving
    /// (acted in the last 60 s): as notices on its next reply, or as a chat message
    /// when operation feedback goes to the chat (Notices).
    private func announce(_ signal: String, repeated: Bool) {
        let at = ISO8601DateFormatter().string(from: Date())
        let event: [String: Any] = ["event": "human_input_started", "signal": signal, "at": at, "repeat": repeated]
        events.append(event)
        if events.count > 10 { events.removeFirst(events.count - 10) }
        EventLog.add("有人在用手机（\(signal)）：Muse 的动作暂停，停手 3 秒后恢复")
        guard let account = lastActor, Date().timeIntervalSince(lastActionAt) < Self.tellWithin else { return }
        let link = Accounts.shared.link(account)
        var message = "[human_input_started] 有人正在操作这台 \(thisDevice)（\(signal)）。Muse 接下来的动作会被拒绝（outcome=not_sent, human_interference），人停手 3 秒后恢复；只有用户明确要求时才用 force=true。"
        let detail: [String: Any] = ["event": "human_input_started", "source": signal, "device": MuseLink.displayName]
        if let d = try? JSONSerialization.data(withJSONObject: detail, options: [.sortedKeys]) {
            message += "\n" + String(decoding: d, as: UTF8.self)
        }
        Notices.shared.post(["event": "human_input_started", "source": signal, "pause_s": Int(Self.activeWindow)],
                            text: message, account: account, session: lastSession, link: link)
    }

    func appActivated() {
        attachTouchWatchers()
        note("app_activated")
    }

    func lockChanged() {
        let now = MGXCT.lockState()
        if lastLocked == 1 && now == 0 { note("unlock") }
        if now >= 0 { lastLocked = now }
    }

    // MARK: setup

    func start() {
        guard !started else { return }
        started = true
        lastLocked = MGXCT.lockState()
        let nc = NotificationCenter.default
        nc.addObserver(forName: UIApplication.didBecomeActiveNotification, object: nil, queue: .main) { _ in
            Task { @MainActor in HumanInput.shared.appActivated() }
        }
        nc.addObserver(forName: UIApplication.protectedDataDidBecomeAvailableNotification, object: nil, queue: .main) { _ in
            Task { @MainActor in HumanInput.shared.note("unlock") }
        }
        let center = CFNotificationCenterGetDarwinNotifyCenter()
        let name = CFNotificationName("com.apple.springboard.lockstate" as CFString)
        CFNotificationCenterAddObserver(center, nil, { _, _, _, _, _ in
            Task { @MainActor in HumanInput.shared.lockChanged() }
            return
        }, name.rawValue, nil, .deliverImmediately)
        attachTouchWatchers()
    }

    /// A watcher on each of this app's windows: it sees every touch that starts there and
    /// never takes part in gestures.
    func attachTouchWatchers() {
        for scene in UIApplication.shared.connectedScenes {
            guard let ws = scene as? UIWindowScene else { continue }
            for w in ws.windows {
                let has = (w.gestureRecognizers ?? []).contains { $0 is HumanTouchWatcher }
                if !has { w.addGestureRecognizer(HumanTouchWatcher(target: nil, action: nil)) }
            }
        }
    }

    // MARK: device.health

    func health() -> [String: Any] {
        var d: [String: Any] = ["active": active, "source": Self.source, "global_touch": false]
        if let age = ageMs() { d["last_input_age_ms"] = age } else { d["last_input_age_ms"] = NSNull() }
        if !lastSignal.isEmpty { d["last_signal"] = lastSignal }
        if !events.isEmpty { d["events"] = Array(events.suffix(3)) }
        if exempt { d["exempt"] = exemptReason.isEmpty ? true : exemptReason }
        return d
    }
}

/// Sees touches starting in a window and fails at once, so it never delays or cancels them.
final class HumanTouchWatcher: UIGestureRecognizer, UIGestureRecognizerDelegate {
    override init(target: Any?, action: Selector?) {
        super.init(target: target, action: action)
        cancelsTouchesInView = false
        delaysTouchesBegan = false
        delaysTouchesEnded = false
        delegate = self
    }

    override func touchesBegan(_ touches: Set<UITouch>, with event: UIEvent) {
        MainActor.assumeIsolated { HumanInput.shared.note("app_ui_touch") }
        state = .failed
    }

    func gestureRecognizer(_ gestureRecognizer: UIGestureRecognizer,
                           shouldRecognizeSimultaneouslyWith otherGestureRecognizer: UIGestureRecognizer) -> Bool {
        true
    }
}
