import Foundation

// Action outcomes (动作结果三态), as on the desktop and Android hubs. Every action
// command's reply carries
//
//   outcome         done | not_sent | unknown
//   outcome_reason  a short code (sent, confirmed, guard, busy, ref_stale, human_interference, ...)
//   outcome_detail  one readable line (failures and unknown only)
//
// done      sent, and either confirmed by a check the command already makes (the XCTest
//           read-back of a typed field, SpringBoard's lock state, the clipboard's change
//           count) or of a kind with no check here (reason "sent").
// not_sent  certainly not sent: a check before sending refused it, nothing reached the phone.
// unknown   it may have reached the phone but could not be confirmed (an error part way, no
//           answer in time, a read-back that did not see it). Never repeated by itself.
// sent_unverified  (iOS 27+ taps) sent, but a screen check before and after showed no
//           change: it may not have landed. Never repeated by itself.
//
// Nothing here waits, captures the screen or reads the UI to confirm an action: the
// outcome comes only from what the command already knew (input.touch on 27+ checks a
// tap against the screen itself and sets sent_unverified, AgentOps.agentTouch).

/// What one action command did on the way: whether anything may have reached the
/// phone. Set around each action (ActionOutcome.wrap, each input.sequence step); the send
/// points mark it: the bridge's input calls (Bridge.action, on the work thread through
/// the thread dictionary), WebDriverAgent's action POSTs and XCTest presses.
final class ActionTrace: @unchecked Sendable {
    @TaskLocal static var current: ActionTrace?

    private let lock = NSLock()
    private var sentFlag = false

    var sent: Bool {
        lock.lock()
        defer { lock.unlock() }
        return sentFlag
    }

    func markSent() {
        lock.lock()
        sentFlag = true
        lock.unlock()
        AwakeGate.shared.noteInput() // input reached the phone (keep-awake waits on it)
    }

    static let threadKey = "MuseGadget.ActionTrace"

    /// The trace of the command whose blocking bridge call runs on this thread (Bridge.run sets it).
    static var onThread: ActionTrace? {
        Thread.current.threadDictionary[threadKey] as? ActionTrace
    }

    /// Mark the running action as possibly sent (from async code).
    static func mark() {
        current?.markSent()
    }

    /// Errors from the bridge's input calls raised while reports were going out (after
    /// the first one may have reached the phone). Every other input error comes from
    /// setting up the connection, the screen session or the HID service, before any report.
    static let sendStageMarks = ["touch:", "button:", "key:"]

    /// After a bridge input call (on its work thread): mark the trace when the call went
    /// out or may have. `appCall`: launch / kill / install / uninstall, whose errors come
    /// from the phone's own service after the request was sent.
    static func noteBridge(_ r: [String: Any], appCall: Bool) {
        guard let trace = onThread else { return }
        if (r["ok"] as? Bool) == true {
            trace.markSent()
            return
        }
        if Bridge.staleKind(r).before { return }
        let e = (r["error"] as? String) ?? ""
        if appCall || e.contains("panic") || sendStageMarks.contains(where: { e.hasPrefix($0) }) {
            trace.markSent()
        }
    }
}

enum ActionOutcome {
    static let done = "done"
    static let notSent = "not_sent"
    static let unknown = "unknown"
    static let sentUnverified = "sent_unverified"

    /// Reasons the commands already give, as outcomes.
    static let byReason: [String: String] = [
        "guard": notSent,
        "busy": notSent,
        "budget": notSent,
        "no_focus": notSent,
        "stale": notSent,
        "human_interference": notSent,
        "cancelled": notSent,
        "control_held": notSent,
        "automation_needs_user": notSent,
        "typing_timeout": unknown,
        "partial": unknown,
        "field_dropped_focus": unknown,
        "phone_timeout": unknown,
        "not_locked": unknown,
        "replay_refused": unknown,
        "typing_not_verified": unknown,
    ]

    /// Reason codes renamed to the names every platform uses.
    static let renamed: [String: String] = ["stale": "ref_stale"]

    static func rank(_ o: String) -> Int {
        (o == unknown || o == sentUnverified) ? 2 : (o == notSent ? 1 : 0)
    }

    /// The result with outcome / outcome_reason / outcome_detail added (at the top level,
    /// and in the payload of a success). `sent`: the trace saw a send. An outcome the
    /// command set itself is kept.
    static func stamp(_ r: [String: Any], sent: Bool) -> [String: Any] {
        var out = r
        let okv = (r["ok"] as? Bool) == true
        var payload = r["payload"] as? [String: Any] ?? [:]
        var outcome = ""
        var reason = ""
        var detail = ""
        if let given = (r["outcome"] as? String) ?? (payload["outcome"] as? String) {
            outcome = given
            reason = (r["outcome_reason"] as? String) ?? (payload["outcome_reason"] as? String) ?? ""
            detail = (r["outcome_detail"] as? String) ?? (payload["outcome_detail"] as? String) ?? ""
        } else if okv {
            let verified = payload["verified"] as? Bool
            if verified == false {
                outcome = unknown
                reason = "not_verified"
                detail = "sent, but reading the field back did not show the text"
            } else if verified == true || (payload["locked"] as? Bool) == true {
                outcome = done
                reason = "confirmed"
            } else {
                outcome = done
                reason = "sent"
            }
        } else {
            let given = (r["reason"] as? String) ?? ""
            if let o = byReason[given] {
                // A refusal after an earlier part of the same command went out (ui.act
                // set_text: tapped, then typing refused) is not "nothing sent".
                outcome = (o == notSent && sent) ? unknown : o
                reason = renamed[given] ?? given
            } else if sent {
                outcome = unknown
                reason = given.isEmpty ? "send_error" : given
            } else {
                outcome = notSent
                reason = given.isEmpty ? "failed" : given
            }
            let e = (r["error"] as? String) ?? ""
            if outcome == unknown {
                detail = "may have reached the phone; not repeated: check with screen.capture. " + e
            } else {
                detail = "nothing was sent. " + e
            }
        }
        if reason.isEmpty { reason = outcome == done ? "sent" : "failed" }
        if detail.count > 300 { detail = String(detail.prefix(299)) + "…" }
        out["outcome"] = outcome
        out["outcome_reason"] = reason
        // Same as the desktop: a relay that passes only the error text still carries it.
        if !okv, let e = out["error"] as? String, !e.contains("[outcome ") {
            out["error"] = e + " [outcome \(outcome): \(reason)]"
        }
        if !detail.isEmpty { out["outcome_detail"] = detail }
        if okv {
            payload["outcome"] = outcome
            payload["outcome_reason"] = reason
            if !detail.isEmpty { payload["outcome_detail"] = detail }
            out["payload"] = payload
        }
        return out
    }

    /// Run one action command under a fresh trace and stamp its result. Every action
    /// command Muse sends goes through here (Accounts.run), so no path answers without
    /// an outcome.
    @MainActor
    static func wrap(_ command: String, _ params: [String: Any], account: String?,
                     _ body: () async -> [String: Any]) async -> [String: Any] {
        // Someone is using the phone: refused before anything is sent (an in-memory
        // timestamp, no read from the phone). force=true only when the user asked.
        if let refused = HumanInput.shared.refusal(params) {
            EventLog.add("\(command) 被拒：有人在用手机")
            return stamp(refused, sent: false)
        }
        // input.sequence marks each of its steps itself, so a person stepping in during
        // its waits is seen and stops the next step.
        let marks = command != "input.sequence"
        if marks { HumanInput.shared.actionBegan(account: account) }
        let trace = ActionTrace()
        let r = await ActionTrace.$current.withValue(trace) {
            await body()
        }
        if marks { HumanInput.shared.actionEnded() }
        return stamp(r, sent: trace.sent)
    }
}

/// Action invokes started in this or an earlier run of the app (10 minutes, at most
/// 64): when Muse sends one again after the app restarted (its result got lost with
/// the connection), it is answered unknown instead of done a second time. The
/// in-memory InvokeCache covers repeats while the app keeps running.
@MainActor
enum ActionLedger {
    static let key = "action_invokes"
    static let ttl: TimeInterval = 600
    static let limit = 64

    private static func load() -> [String: Double] {
        (UserDefaults.standard.dictionary(forKey: key) as? [String: Double]) ?? [:]
    }

    /// True when this invoke id already started an action (then it must not run again).
    static func seen(_ id: String) -> Bool {
        guard let at = load()[id] else { return false }
        return Date().timeIntervalSince1970 - at < ttl
    }

    static func record(_ id: String) {
        let now = Date().timeIntervalSince1970
        var all = load().filter { now - $0.value < ttl }
        all[id] = now
        if all.count > limit {
            let keep = all.sorted { $0.value > $1.value }.prefix(limit)
            var trimmed: [String: Double] = [:]
            for (k, v) in keep { trimmed[k] = v }
            all = trimmed
        }
        UserDefaults.standard.set(all, forKey: key)
    }
}
