import Foundation

// device.wait_auth on the iPhone, the same command as on Windows, Linux and Android:
// Muse hands the phone to the person for something only they can do (the passcode
// after a restart, an Apple ID password, Face ID, a permission alert, a 2FA code) and
// waits. While it waits the person's touches are expected, not interference (no
// human_input_started, nothing refused), and for 3 s after. It sends no input.
//
// What it watches, every ~0.25 s (each probe at most 3 s; OCR at most every 1.5 s): the lock screen (SpringBoard's lock state), a system
// alert (the same reader as ui.alert), and, with text=, that text on screen (OCR).
// resolved: gone (one of those was there and went away for 1 s), done (a sign of the
// person (unlock, this app touched) and then quiet_s quiet with nothing showing),
// timeout, never_appeared (until=gone and nothing showed within appear_s).
// iOS sees no touches in other apps, so for a sheet or page pass text= (e.g. 密码).
extension Commands {
    static let waitAuthSpec: [String: Any] = [
        "description": "Hand the phone to the person for something only they can do (passcode, Apple ID password, Face ID, a permission alert, a 2FA code) and wait until they are done. Their touches are expected meanwhile (not interference). Watches the lock screen, a system alert, and text= on screen (OCR). Returns resolved: gone (it went away), done (they acted, then quiet_s quiet), timeout, never_appeared. Sends no input. Ask the user in the chat too; take a screenshot after it returns.",
        "required": [String: Any](),
        "optional": [
            "reason": ["type": "string", "description": "What they need to do, short, e.g. 输入锁屏密码 / 点允许."],
            "text": ["type": "string", "description": "Wait until this text is no longer on screen (OCR), e.g. the sheet's title. iOS cannot see touches in other apps, so use this for a password sheet or page."],
            "until": ["type": "string", "description": "auto (default: gone or done, whichever first), gone, or done."],
            "timeout_s": ["type": "number", "description": "Give up after this many seconds. Default 180, max 600."],
            "quiet_s": ["type": "number", "description": "done = a sign of the person, then this many quiet seconds. Default 3."],
            "appear_s": ["type": "number", "description": "until=gone: give up when nothing showed within this. Default 10."],
        ],
        "timeout_ms": 605000,
    ]

    private static func waitNumber(_ params: [String: Any], _ key: String, _ fallback: Double,
                                   _ low: Double, _ high: Double) -> Double? {
        guard let raw = params[key] else { return fallback }
        // JSON true/false arrive as NSNumber and would pass as 1/0 (Python refuses bools).
        if isJSONBool(raw) { return nil }
        let v: Double
        switch raw {
        case let n as Int: v = Double(n)
        case let n as Double: v = n
        case let n as NSNumber: v = n.doubleValue
        default: return nil
        }
        guard v.isFinite else { return nil }
        return min(high, max(low, v))
    }

    /// The probes of one wait: each is bounded, a probe still running from an earlier
    /// round is not started again, and OCR runs at most every 1.5 s (its last verdict
    /// stands in between), as Python polls.
    @MainActor final class AuthProbe {
        let text: String
        var alertTask: Task<[String: Any], Never>?
        var sessionKick: Task<Void, Never>?
        var ocrTask: Task<Bool?, Never>?
        var ocrAt = Date.distantPast
        var ocrVerdict: Bool?
        init(text: String) { self.text = text }

        /// Something only the person clears is showing: true / false, nil when unknown.
        /// No probe waits past `limit` seconds.
        func showing(limit: Double) async -> (showing: Bool?, kind: String) {
            let lock = MGXCT.lockState()
            if lock == 1 { return (true, "lock_screen") }
            var known = lock == 0
            let budget = max(0.1, min(3, limit))
            // The alert reader needs the XCTest session: never open one from here (DDI
            // download, authorize, 30 s session start); only read when it is already open.
            if !(await XCTSession.shared.isOpen), sessionKick == nil {
                // Open the session in the background (as uiAlert did before), never waiting on it.
                sessionKick = Task { @MainActor in _ = await XCTSession.shared.ready(.read) }
            }
            if await XCTSession.shared.isOpen {
                if alertTask == nil {
                    alertTask = Task { @MainActor () -> [String: Any] in await Commands.uiAlert(["action": "get"]) }
                }
                if let t = alertTask, let alert = await withDeadline(budget, { await t.value }) {
                    alertTask = nil
                    if (alert["ok"] as? Bool) == true {
                        known = true
                        if let a = (alert["payload"] as? [String: Any])?["alert"], !(a is NSNull) { return (true, "alert") }
                    }
                }
            }
            if !text.isEmpty {
                if ocrTask == nil, Date().timeIntervalSince(ocrAt) >= 1.5 {
                    let want = Commands.squash(text)
                    ocrTask = Task { @MainActor () -> Bool? in
                        let (lines, error) = await Commands.ocr(area: nil, fast: false)
                        if error != nil { return nil }
                        return lines.contains(where: { Commands.squash($0.text).contains(want) })
                    }
                }
                if let t = ocrTask, let verdict = await withDeadline(budget, { await t.value }) {
                    ocrTask = nil
                    ocrAt = Date()
                    ocrVerdict = verdict
                }
                if let v = ocrVerdict {
                    known = true
                    if v { return (true, "text") }
                }
            }
            return (known ? false : nil, "")
        }

        func cancel() {
            alertTask?.cancel()
            ocrTask?.cancel()
        }
    }

    static func waitAuth(_ params: [String: Any]) async -> [String: Any] {
        let until = ((params["until"] as? String) ?? "auto").lowercased()
        guard ["auto", "gone", "done"].contains(until) else { return fail("until must be auto, gone or done") }
        guard let timeout = waitNumber(params, "timeout_s", 180, 1, 600),
              let quiet = waitNumber(params, "quiet_s", 3, 1, 60),
              let appear = waitNumber(params, "appear_s", 10, 1, 600) else {
            return fail("timeout_s, quiet_s and appear_s must be numbers")
        }
        let text = ((params["text"] as? String) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        var reason = ((params["reason"] as? String) ?? "").split(whereSeparator: \.isWhitespace).joined(separator: " ")
        if reason.isEmpty { reason = "需要你来操作" }
        if reason.count > 40 { reason = String(reason.prefix(39)) + "…" }

        let human = HumanInput.shared
        let start = Date()
        human.beginExempt("wait_auth: \(reason)")
        EventLog.add("Muse 在等你：\(reason)")
        var resolved = "timeout"
        var seen = false, seenKinds: Set<String> = [], absentSince: Date?
        var humanSeen = false
        let probe = AuthProbe(text: text)
        while true {
            let now = Date()
            let remaining = timeout - now.timeIntervalSince(start)
            if remaining <= 0 { break }
            if Task.isCancelled { resolved = "cancelled"; break }
            let (showing, kind) = await probe.showing(limit: remaining)
            let present = showing == true
            if present { seen = true; seenKinds.insert(kind); absentSince = nil }
            else if seen, showing == false { absentSince = absentSince ?? Date() }
            if let t = human.lastInput, t > start { humanSeen = true }
            let now2 = Date()
            if until != "done", seen, let a = absentSince, now2.timeIntervalSince(a) >= 1 { resolved = "gone"; break }
            if until != "gone", humanSeen, !present, let t = human.lastInput, now2.timeIntervalSince(t) >= quiet {
                resolved = "done"; break
            }
            if until == "gone", !seen, now2.timeIntervalSince(start) >= appear { resolved = "never_appeared"; break }
            do { try await Task.sleep(nanoseconds: 250_000_000) } catch { resolved = "cancelled"; break }
        }
        probe.cancel()
        human.endExempt(grace: 3)
        let waited = Int(Date().timeIntervalSince(start) * 1000)
        EventLog.add("等你操作结束：\(resolved)（\(waited / 1000) 秒）")
        var out: [String: Any] = ["resolved": resolved, "waited_ms": waited, "human_seen": humanSeen,
                                  "reason": reason, "until": until]
        if !text.isEmpty { out["text"] = text; out["text_seen"] = seenKinds.contains("text") }
        if seenKinds.contains("lock_screen") { out["lock_screen_seen"] = true }
        if seenKinds.contains("alert") { out["alert_seen"] = true }
        // The name the other hubs use (Windows UAC / lock screen, Android a system dialog).
        if seenKinds.contains("lock_screen") || seenKinds.contains("alert") { out["secure_desktop_seen"] = true }
        switch resolved {
        case "timeout": out["hint"] = "the person did not finish in time: take a screenshot to see where it stands, then wait again or tell the user what is needed"
        case "never_appeared": out["hint"] = "nothing to wait for showed up: check the screen before going on"
        default: out["hint"] = "take a screenshot to check the result before going on"
        }
        return ok(out)
    }
}
