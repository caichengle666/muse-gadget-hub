import Foundation

/// iOS/iPadOS 27+: testmanagerd refusing this app's UI actions (XCTDaemonErrorDomain 41,
/// "Not authorized for performing UI testing actions").
///
/// Device report 2027-01-02 (iPhone 13 Pro, iOS 27.2.1, 6cb3dec, phone-signed with a
/// development profile, get-task-allow true, Personalized DDI mounted): with automation
/// on, the hit test, the typing field check and ui.windows answered 41 while every
/// XCTest tap, swipe and type still returned "done" and nothing landed; ui.tree kept
/// working, and xctest_authorized flipped true / false / null within one session.
///
/// So: the first 41 in an automation session marks the session actions_refused, sticky
/// until automation is turned on again (XCTSession.readyModern). While it holds, taps,
/// swipes and ASCII keys go HID (xctest_fallback "refused_41"), Chinese typing answers
/// ok:false, and xctest_authorized is false everywhere (touch results, input.xctest,
/// device.health): one answer per session, derived here.
final class XCTRefusal: @unchecked Sendable {
    private static let lock = NSLock()
    private static var count = 0
    private static var firstAt: Date?
    private static var lastAt: Date?
    private static var lastError = ""
    private static var lastSource = ""
    private static var bySource: [String: Int] = [:]
    /// The current automation session (since it was last turned on).
    private static var refusedInSession = false
    private static var sessionRefusals = 0
    private static var provenInSession = false
    private static var sessionStartedAt: Date?

    static let baseHint = "testmanagerd 拒绝 UI 操作（41）：签名和镜像都正常，请试：设置 › 开发者 › 启用 UI 自动化 关掉再开并重启"

    /// The hint: re-signing first when the signature has no get-task-allow (then the
    /// signature is not "normal"), else the setting toggle and a restart.
    static var hint: String { Signing.noGetTaskAllow ? "\(Signing.hint41)。\(baseHint)" : baseHint }

    /// testmanagerd's UI-testing refusal, in any of the ways it is worded.
    static func is41(_ e: String) -> Bool {
        let l = e.lowercased()
        return l.contains("code=41") || l.contains("xctdaemonerrordomain 41") || l.contains("xctdaemonerrordomain code=41")
            || l.contains("not authorized for performing ui testing")
    }

    /// A refusal seen by `source` (hit_test, field_check, field_check_after, ui.windows,
    /// tree, probe, gesture). true when it was one.
    @discardableResult
    static func note(_ e: String, source: String) -> Bool {
        guard is41(e) || UIAccess.isDenial(e) else { return false }
        let first: Bool
        lock.lock()
        count += 1
        if firstAt == nil { firstAt = Date() }
        lastAt = Date()
        lastError = String(e.prefix(300))
        lastSource = source
        bySource[source, default: 0] += 1
        sessionRefusals += 1
        first = XCTSession.path == .modern && !refusedInSession
        if XCTSession.path == .modern { refusedInSession = true }
        lock.unlock()
        if first {
            _ = EventLog.add("XCTest：testmanagerd 拒绝 UI 操作（41，\(source)）：本次自动化会话里点按、滑动、英文按键改走 HID，中文打字如实报失败，直到重新开启自动化")
        }
        return true
    }

    /// An answer in this session. Only a hit test answer counts as proof for actions:
    /// on the iPhone 27.2.1 ui.tree kept answering while the hit test, the field check
    /// and every action were refused (41), so a tree read proves nothing here.
    static func answered(_ how: String) {
        guard how.hasPrefix("hit_test") else { return }
        lock.lock(); if !refusedInSession { provenInSession = true }; lock.unlock()
    }

    /// Automation was turned on (again): a new session, nothing refused or proven yet.
    static func automationOpened() {
        lock.lock()
        refusedInSession = false
        provenInSession = false
        sessionRefusals = 0
        sessionStartedAt = Date()
        lock.unlock()
    }

    /// 27+: testmanagerd refused UI actions in the current automation session.
    static var actionsRefused: Bool {
        lock.lock(); defer { lock.unlock() }
        return XCTSession.path == .modern && refusedInSession
    }

    /// 27+: true (an authorized answer this session, no refusal), false (refused this
    /// session), NSNull (nothing either way yet).
    static var authorized: Any {
        lock.lock(); defer { lock.unlock() }
        if refusedInSession { return false }
        return provenInSession ? true : NSNull()
    }

    static var lastRefusal: String {
        lock.lock(); defer { lock.unlock() }
        return lastError
    }

    static var everRefused: Bool {
        lock.lock(); defer { lock.unlock() }
        return count > 0
    }

    /// input.xctest / device.health: testmanagerd_refusal.
    static var report: [String: Any] {
        lock.lock(); defer { lock.unlock() }
        let f = ISO8601DateFormatter()
        var r: [String: Any] = ["count": count, "actions_refused": XCTSession.path == .modern && refusedInSession,
                                "session_count": sessionRefusals]
        if let a = firstAt { r["first_at"] = f.string(from: a) }
        if let a = lastAt { r["last_at"] = f.string(from: a) }
        if !lastError.isEmpty { r["last_error"] = lastError; r["last_source"] = lastSource; r["by_source"] = bySource }
        if let s = sessionStartedAt { r["session_started_at"] = f.string(from: s) }
        if count > 0 { r["hint"] = Signing.noGetTaskAllow ? "\(Signing.hint41)。\(baseHint)" : baseHint }
        return r
    }
}
