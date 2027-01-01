import Foundation
import Security
import SwiftUI

// Auto-unlock (自动解锁): the owner saves the iPhone's passcode in this app (Keychain
// only, this device only, readable after the first unlock since boot) and turns on
// 「允许 AI 解锁」. Muse can then call device.unlock (no passcode in its params, ever):
// wake the screen, bring up the passcode pad, type the saved passcode over the HID
// keyboard and check SpringBoard's lock state. Two failed attempts in a row turn the
// switch off and only the owner can turn it back on. The passcode never goes to
// UserDefaults, files, the event log, notices, command results or crash text.

/// The passcode in the Keychain (kSecClassGenericPassword, not synced).
enum UnlockVault {
    static let service = "MuseGadget.unlock"
    static let account = "lockscreen-passcode"

    enum ReadError: Error {
        case none
        /// The phone restarted and was not unlocked since (no Keychain access yet).
        case notYet
        case other(OSStatus)
    }

    private static var base: [String: Any] {
        [kSecClass as String: kSecClassGenericPassword,
         kSecAttrService as String: service,
         kSecAttrAccount as String: account,
         kSecAttrSynchronizable as String: kCFBooleanFalse as Any]
    }

    /// Replace the saved passcode. nil on success, else a short reason (never the code).
    static func save(_ code: String) -> String? {
        let data = Data(code.utf8)
        var add = base
        add[kSecValueData as String] = data
        add[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
        var st = SecItemAdd(add as CFDictionary, nil)
        if st == errSecDuplicateItem {
            let attrs: [String: Any] = [kSecValueData as String: data,
                                        kSecAttrAccessible as String: kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly]
            st = SecItemUpdate(base as CFDictionary, attrs as CFDictionary)
        }
        return st == errSecSuccess ? nil : "钥匙串保存失败（\(st)）"
    }

    static func read() -> Result<String, ReadError> {
        var q = base
        q[kSecReturnData as String] = true
        q[kSecMatchLimit as String] = kSecMatchLimitOne
        var out: CFTypeRef?
        let st = SecItemCopyMatching(q as CFDictionary, &out)
        switch st {
        case errSecSuccess:
            guard let d = out as? Data, let s = String(data: d, encoding: .utf8), !s.isEmpty else { return .failure(.none) }
            return .success(s)
        case errSecItemNotFound: return .failure(.none)
        case errSecInteractionNotAllowed: return .failure(.notYet)
        default: return .failure(.other(st))
        }
    }

    /// true / false, nil when the Keychain cannot be read now (before the first unlock).
    static func exists() -> Bool? {
        var q = base
        q[kSecReturnAttributes as String] = true
        q[kSecMatchLimit as String] = kSecMatchLimitOne
        var out: CFTypeRef?
        switch SecItemCopyMatching(q as CFDictionary, &out) {
        case errSecSuccess: return true
        case errSecItemNotFound: return false
        default: return nil
        }
    }

    static func delete() {
        SecItemDelete(base as CFDictionary)
    }
}

@MainActor
final class AutoUnlock: ObservableObject {
    static let shared = AutoUnlock()

    static let enabledKey = "auto_unlock_enabled"
    static let failuresKey = "auto_unlock_failures"
    static let unconfirmedKey = "auto_unlock_unconfirmed"
    static let lockedOutKey = "auto_unlock_locked_out"
    static let lastKey = "auto_unlock_last"
    /// Attempts in one device.unlock call, and failed attempts in a row before the switch goes off.
    static let maxAttempts = 2
    static let maxFailures = 2
    /// Failures of either kind in a row before the switch goes off: a try typed blind
    /// (pad not seen) may still have been a wrong entry, so it counts here, keeping
    /// every wrong entry Muse can cause under iOS's own 5 (after which it adds delays).
    static let maxTotalFailures = 4
    /// device.unlock answers within this (its timeout_ms is 60 s).
    static let deadline: TimeInterval = 45
    static let rejectedParams: Set<String> = ["passcode", "code", "password", "pin", "pwd", "pass", "secret"]

    /// 允许 AI 解锁 (default off).
    @Published private(set) var enabled = UserDefaults.standard.bool(forKey: AutoUnlock.enabledKey)
    /// Failed attempts in a row (any call), reset by a success or by the owner turning it on.
    @Published private(set) var failures = UserDefaults.standard.integer(forKey: AutoUnlock.failuresKey)
    /// Tries in a row typed with the pad not seen (OCR missed it) that left the phone
    /// locked: maybe nothing reached the pad, maybe a wrong entry.
    @Published private(set) var unconfirmed = UserDefaults.standard.integer(forKey: AutoUnlock.unconfirmedKey)
    /// Turned off after too many failures: only the owner (in the app) turns it on again.
    @Published private(set) var lockedOut = UserDefaults.standard.bool(forKey: AutoUnlock.lockedOutKey)
    /// The last unlock: t (epoch s), ok, note. Never the passcode.
    @Published private(set) var last: [String: Any] = UserDefaults.standard.dictionary(forKey: AutoUnlock.lastKey) ?? [:]
    /// Saved / not saved / unknown (nil: Keychain not readable before the first unlock).
    @Published private(set) var saved: Bool? = UnlockVault.exists()

    private var running = false

    private init() {}

    func refresh() { saved = UnlockVault.exists() }

    private func setEnabled(_ on: Bool) {
        enabled = on
        UserDefaults.standard.set(on, forKey: Self.enabledKey)
    }

    private func setFailures(_ n: Int) {
        failures = n
        UserDefaults.standard.set(n, forKey: Self.failuresKey)
    }

    private func setUnconfirmed(_ n: Int) {
        unconfirmed = n
        UserDefaults.standard.set(n, forKey: Self.unconfirmedKey)
    }

    private func setLockedOut(_ on: Bool) {
        lockedOut = on
        UserDefaults.standard.set(on, forKey: Self.lockedOutKey)
    }

    private func record(ok: Bool, note: String) {
        let d: [String: Any] = ["t": Date().timeIntervalSince1970, "ok": ok, "note": note]
        last = d
        UserDefaults.standard.set(d, forKey: Self.lastKey)
    }

    // MARK: owner (settings)

    /// The owner's switch. On needs a saved passcode; it also clears the failure lockout.
    func ownerSet(_ on: Bool) -> String? {
        if on {
            refresh()
            if saved == false { return "先保存密码再打开" }
            setFailures(0)
            setUnconfirmed(0)
            setLockedOut(false)
        }
        setEnabled(on)
        EventLog.add(on ? "自动解锁：机主打开了「允许 AI 解锁」" : "自动解锁：机主关闭了「允许 AI 解锁」")
        return nil
    }

    func ownerSave(_ code: String) -> String? {
        let c = code.trimmingCharacters(in: .newlines)
        if c.isEmpty { return "密码为空" }
        if c.count > 64 { return "密码太长" }
        // The HID keyboard types ASCII only; anything else would be skipped.
        guard c.allSatisfy({ $0.isASCII && !$0.isNewline && ($0.isLetter || $0.isNumber || $0.isPunctuation || $0.isSymbol || $0 == " ") }) else {
            return "只支持数字、英文字母和英文符号"
        }
        if let e = UnlockVault.save(c) { return e }
        refresh()
        EventLog.add("自动解锁：机主保存了锁屏密码（只存在本机钥匙串）")
        return nil
    }

    func ownerDelete() {
        UnlockVault.delete()
        refresh()
        if enabled { setEnabled(false) }
        EventLog.add("自动解锁：机主删除了保存的密码，「允许 AI 解锁」已关闭")
    }

    // MARK: telling the owner

    private func tell(_ event: String, _ text: String) {
        let account = AccountContext.current ?? (Accounts.shared.primary.isEmpty ? Accounts.main : Accounts.shared.primary)
        Notices.shared.post(["event": event, "source": "device"], text: text, account: account,
                            session: ChatContext.current, link: Accounts.shared.link(account))
    }

    func health() -> [String: Any] {
        var r: [String: Any] = ["enabled": enabled, "passcode_saved": saved.map { $0 as Any } ?? NSNull(),
                                "failures_in_a_row": failures, "unconfirmed_in_a_row": unconfirmed, "locked_out": lockedOut]
        if let t = last["t"] as? Double {
            r["last"] = ["at": Notices.stamp(Date(timeIntervalSince1970: t)), "ok": last["ok"] ?? false,
                         "note": last["note"] ?? ""] as [String: Any]
        }
        return r
    }

    // MARK: device.unlock_enable

    static let enableSpec: [String: Any] = [
        "description": "Turn auto-unlock (device.unlock) on or off. On needs a passcode the owner saved in the app; after 2 failed unlocks only the owner can turn it on again. The owner is told of every change.",
        "required": ["on": ["type": "boolean", "description": "true: allow device.unlock; false: forbid it."]],
        "optional": [String: Any](),
    ]

    func enableCommand(_ params: [String: Any]) -> [String: Any] {
        guard let on = jsonBool(params["on"]) else { return Commands.fail("on must be true or false") }
        if let over = Commands.budgetRefusal("device.unlock_enable") { return over }
        if on {
            if lockedOut {
                var r = Commands.fail("auto-unlock was turned off after \(Self.maxFailures) failed unlocks; only the owner can turn it on again in the app")
                r["reason"] = "locked_out"
                return r
            }
            refresh()
            switch saved {
            case .some(false): return Commands.fail("no passcode saved in the app")
            case .none: return Commands.fail("the passcode cannot be read until the phone has been unlocked once since it restarted")
            default: break
            }
        }
        let was = enabled
        setEnabled(on)
        EventLog.add(on ? "自动解锁：AI 打开了「允许 AI 解锁」" : "自动解锁：AI 关闭了「允许 AI 解锁」")
        tell(on ? "auto_unlock_enabled" : "auto_unlock_disabled",
             on ? "[自动解锁] AI 打开了「允许 AI 解锁」：之后 AI 可以用 App 里保存的密码解锁这台 \(thisDevice)。不需要的话到 App › 设置 › 自动解锁 关掉。"
                : "[自动解锁] AI 关闭了「允许 AI 解锁」。")
        return Commands.ok(["enabled": on, "changed": was != on, "passcode_saved": true])
    }

    // MARK: device.unlock

    static let unlockSpec: [String: Any] = [
        "description": "Unlock the \(thisDevice)'s lock screen with the passcode the owner saved in the app (never pass a passcode). Needs auto-unlock on (owner, or device.unlock_enable). Wakes the screen, opens the passcode pad, types it, checks the lock state; at most 2 tries; 2 wrong passcodes in a row with the pad seen (or 4 failures of any kind) turn auto-unlock off. Not locked: already_unlocked.",
        "required": [String: Any](),
        "optional": [String: Any](),
        "timeout_ms": 60000,
    ]

    func unlockCommand(_ params: [String: Any]) async -> [String: Any] {
        if params.keys.contains(where: { Self.rejectedParams.contains($0.lowercased()) }) {
            return Commands.fail("device.unlock takes no passcode: it uses the one the owner saved in the app; call it with no params")
        }
        guard enabled else {
            var r = Commands.fail(lockedOut
                ? "auto-unlock is off after \(Self.maxFailures) failed unlocks; only the owner can turn it on again in the app"
                : "auto-unlock is off (owner enables it in the app or device.unlock_enable)")
            r["reason"] = lockedOut ? "locked_out" : "auto_unlock_off"
            return r
        }
        let state = MGXCT.lockState()
        if state == 0 { return Commands.ok(["already_unlocked": true, "locked": false]) }
        if state < 0 { return Commands.fail("cannot read the lock state (SpringBoard), so nothing was typed; check with screen.capture") }
        guard !running else {
            var r = Commands.fail("busy: another device.unlock is running")
            r["reason"] = "busy"
            return r
        }
        let code: String
        switch UnlockVault.read() {
        case .success(let c): code = c
        case .failure(.none):
            return Commands.fail("no passcode saved in the app")
        case .failure(.notYet):
            return Commands.fail("the \(thisDevice) restarted and has not been unlocked since: iOS keeps the saved passcode unreadable until the owner unlocks it once by hand")
        case .failure(.other(let st)):
            return Commands.fail("could not read the saved passcode from the Keychain (\(st))")
        }
        running = true
        defer { running = false }
        // 4 or 6 digits submit themselves; anything else needs return.
        let needsReturn = !(code.allSatisfy { $0.isASCII && $0.isNumber } && (code.count == 4 || code.count == 6))
        let started = Date()
        var steps: [String] = []
        var attempt = 0
        var outOfTime = false
        while attempt < Self.maxAttempts && failures < Self.maxFailures && failures + unconfirmed < Self.maxTotalFailures {
            if Task.isCancelled { break }
            // One try takes up to about 15 s: start another only with time for it.
            if attempt > 0 && Date().timeIntervalSince(started) > Self.deadline - 16 { outOfTime = true; break }
            attempt += 1
            let r = await oneAttempt(code, needsReturn: needsReturn, steps: &steps)
            switch r {
            case .unlocked:
                setFailures(0)
                setUnconfirmed(0)
                record(ok: true, note: "第 \(attempt) 次成功")
                EventLog.add("自动解锁：成功（第 \(attempt) 次）")
                // Let SpringBoard settle (and HumanInput see the unlock as ours).
                await Commands.steadySleep(1_000_000_000)
                return Commands.ok(["unlocked": true, "locked": false, "attempts": attempt, "steps": steps,
                                    "outcome": ActionOutcome.done, "outcome_reason": "confirmed"])
            case .error(let e):
                // Nothing typed (a wake or pad step failed): not a wrong passcode.
                record(ok: false, note: "出错：\(e)")
                EventLog.add("自动解锁：失败（出错，未计入失败次数）：\(e)")
                var f = Commands.fail("unlock failed before the passcode was typed: \(e)")
                f["steps"] = steps
                return f
            case .stillLocked(let why, let padSeen):
                if padSeen { setFailures(failures + 1) } else { setUnconfirmed(unconfirmed + 1) }
                let kind = padSeen ? "密码盘已确认" : "没看到密码盘，盲打"
                record(ok: false, note: "第 \(attempt) 次失败：\(why)")
                EventLog.add("自动解锁：第 \(attempt) 次失败（\(why)，\(kind)），确认打错 \(failures) 次、未确认 \(unconfirmed) 次")
                steps.append("attempt \(attempt): still locked (\(why))")
                if failures >= Self.maxFailures || failures + unconfirmed >= Self.maxTotalFailures {
                    setEnabled(false)
                    setLockedOut(true)
                    EventLog.add("自动解锁：连续失败（确认打错 \(failures) 次、未确认 \(unconfirmed) 次），已自动关闭「允许 AI 解锁」，需要机主在 App 里重新打开")
                    tell("auto_unlock_locked_out", "[自动解锁] 连续多次没能解锁这台 \(thisDevice)（确认打错 \(failures) 次、没看到密码盘 \(unconfirmed) 次），已自动关闭「允许 AI 解锁」。请检查 App 里保存的密码是否正确，再到 App › 设置 › 自动解锁 重新打开。")
                    var f = Commands.fail("the phone stayed locked after \(attempt) attempt(s) (\(failures) wrong with the pad seen, \(unconfirmed) typed without seeing the pad, in a row), so auto-unlock was turned off: the owner must check the saved passcode and turn it on again in the app")
                    f["reason"] = "locked_out"
                    f["steps"] = steps
                    f["outcome"] = ActionOutcome.done
                    f["outcome_reason"] = "unlock_failed"
                    return f
                }
                // Wait out the wrong-passcode shake before the next try.
                await Commands.steadySleep(1_500_000_000)
            }
        }
        var f = Commands.fail("the phone is still locked after \(attempt) attempt(s)\(outOfTime ? " (stopped to answer in time)" : "") (in a row: \(failures) wrong with the pad seen, \(unconfirmed) typed without seeing the pad; auto-unlock turns off at \(Self.maxFailures) wrong or \(Self.maxTotalFailures) in all). Check with screen.capture")
        f["reason"] = "still_locked"
        f["steps"] = steps
        f["outcome"] = ActionOutcome.done
        f["outcome_reason"] = "unlock_failed"
        return f
    }

    private enum Attempt { case unlocked, stillLocked(String, padSeen: Bool), error(String) }

    /// Whether the passcode pad is on screen (OCR); nil when OCR cannot tell.
    private func padShown() async -> Bool? {
        let (lines, e) = await Commands.ocr(area: nil, fast: false)
        if e != nil { return nil }
        let squashed = lines.map { Commands.squash($0.text) }
        let text = squashed.joined(separator: "|")
        if text.contains("输入密码") || text.contains("輸入密碼") || text.contains("enterpasscode") || text.contains("输入密 码") { return true }
        if (text.contains("紧急") || text.contains("emergency")) && (text.contains("取消") || text.contains("cancel") || text.contains("删除") || text.contains("delete")) { return true }
        // The keypad: its letter rows, or its digit keys read one per line.
        let letters = ["abc", "def", "ghi", "jkl", "mno", "pqrs", "tuv", "wxyz"].filter { text.contains($0) }.count
        if letters >= 3 { return true }
        let digits = Set(squashed.filter { $0.count == 1 && $0.first!.isNumber })
        if digits.count >= 6 { return true }
        return false
    }

    /// Up to `seconds` for the pad to show (it slides in and blurs the lock screen first).
    private func waitPad(_ seconds: Double) async -> Bool? {
        let until = Date().addingTimeInterval(seconds)
        var seen: Bool? = nil
        repeat {
            if MGXCT.lockState() == 0 { return true }
            let p = await padShown()
            if p == true { return true }
            if p == false { seen = false }
            if Date() >= until { break }
            await Commands.steadySleep(300_000_000)
        } while Date() < until
        return seen
    }

    private func oneAttempt(_ code: String, needsReturn: Bool, steps: inout [String]) async -> Attempt {
        var pad = await padShown()
        if pad != true {
            // Wake (the same press as input.keyboard keys=wake); on a lit lock screen it
            // already opens the pad.
            let r = await Commands.off { Bridge.button("home") }
            if let e = Commands.bridgeError(r) { return .error("wake: \((e["error"] as? String) ?? "failed")") }
            steps.append("wake")
            await Commands.steadySleep(800_000_000)
            pad = await waitPad(2)
            if pad != true {
                if MGXCT.lockState() == 0 { return .unlocked }   // Face ID / Touch ID did it
                // Home again: from the lit lock screen to the passcode pad.
                let r2 = await Commands.off { Bridge.button("home") }
                if let e = Commands.bridgeError(r2) { return .error("open passcode pad: \((e["error"] as? String) ?? "failed")") }
                steps.append("open_pad")
                await Commands.steadySleep(800_000_000)
                pad = await waitPad(3)
            }
        }
        if MGXCT.lockState() == 0 { return .unlocked }
        steps.append(pad == true ? "pad_seen" : (pad == nil ? "pad_unchecked (no OCR)" : "pad_not_seen"))
        // Clear anything left in the pad first (a half-typed code from before).
        if pad == true { await clearTyped(code.count, steps: &steps, label: "cleared_before") }
        let t = await Commands.off { Bridge.type(code) }
        if (t["ok"] as? Bool) != true {
            // Part may have gone in: counts as a failed attempt, never retyped blindly.
            steps.append("type failed")
            if await waitUnlocked() { return .unlocked }
            await clearTyped(code.count + 1, steps: &steps, label: "cleared")
            return .stillLocked("typing failed: \((t["error"] as? String) ?? "failed")", padSeen: pad == true)
        }
        if let skipped = t["skipped"] as? Int, skipped > 0 {
            steps.append("typed (some keys skipped)")
        } else {
            steps.append("typed")
        }
        if needsReturn {
            _ = await Commands.off { Bridge.key("return") }
            steps.append("return")
        }
        if await waitUnlocked() { return .unlocked }
        // Still locked: take back what was typed (backspace), so no digit stays in the
        // pad or in whatever field took a blind try.
        await clearTyped(code.count + 1, steps: &steps, label: "cleared")
        if pad != true {
            return .stillLocked(pad == false ? "passcode pad not seen on screen (typed blind)" : "not accepted (pad not checked, no OCR)", padSeen: false)
        }
        return .stillLocked("wrong passcode or not accepted", padSeen: true)
    }

    /// Backspace `n` times (the 退回 key), unless the phone unlocked meanwhile.
    private func clearTyped(_ n: Int, steps: inout [String], label: String) async {
        if MGXCT.lockState() == 0 { return }
        for _ in 0..<max(1, n) {
            if Commands.bridgeError(await Commands.off { Bridge.key("backspace") }) != nil {
                steps.append("\(label) (backspace failed)")
                return
            }
        }
        steps.append(label)
    }

    /// Up to 3 s for SpringBoard to say unlocked.
    private func waitUnlocked() async -> Bool {
        for _ in 0..<15 {
            await Commands.steadySleep(200_000_000)
            if MGXCT.lockState() == 0 { return true }
        }
        return false
    }
}

// MARK: settings (设置 › 自动解锁)

struct AutoUnlockSection: View {
    @ObservedObject var unlock = AutoUnlock.shared
    @State private var draft = ""
    @State private var note = ""

    private var savedText: String {
        switch unlock.saved {
        case .some(true): return "密码已保存"
        case .some(false): return "密码未保存"
        case .none: return "暂时读不到（重启后还没解锁过）"
        }
    }

    private var lastText: String {
        guard let t = unlock.last["t"] as? Double else { return "还没有解锁过" }
        let f = DateFormatter()
        f.dateFormat = "MM-dd HH:mm:ss"
        let ok = (unlock.last["ok"] as? Bool) == true
        return "\(f.string(from: Date(timeIntervalSince1970: t))) \(ok ? "成功" : "失败")：\(unlock.last["note"] as? String ?? "")"
    }

    var body: some View {
        Section {
            Toggle("允许 AI 解锁", isOn: Binding(
                get: { unlock.enabled },
                set: { on in note = unlock.ownerSet(on) ?? "" }
            ))
            .disabled(!unlock.enabled && unlock.saved == false)
            HStack {
                Text("状态")
                Spacer()
                Text(savedText).foregroundStyle(unlock.saved == true ? Color.green : Color.secondary)
            }
            HStack(alignment: .top) {
                Text("上次解锁")
                Spacer()
                Text(lastText).font(.footnote).foregroundStyle(.secondary).multilineTextAlignment(.trailing)
            }
            if unlock.lockedOut {
                Text("连续多次没解开，已自动关闭。请确认密码后重新打开。").font(.footnote).foregroundStyle(.red)
            }
            SecureField(unlock.saved == true ? "输入新密码可替换" : "锁屏密码", text: $draft)
                .textInputAutocapitalization(.never).autocorrectionDisabled()
            HStack {
                Button("保存密码") {
                    note = unlock.ownerSave(draft) ?? "已保存到本机钥匙串"
                    draft = ""
                }
                .disabled(draft.isEmpty)
                Spacer()
                Button("删除密码", role: .destructive) {
                    unlock.ownerDelete()
                    draft = ""
                    note = "已删除，「允许 AI 解锁」已关闭"
                }
                .disabled(unlock.saved == false)
            }
            .buttonStyle(.borderless)
            if !note.isEmpty { Text(note).font(.footnote).foregroundStyle(.secondary) }
        } header: {
            Text("自动解锁")
        } footer: {
            Text("打开后 Muse 可以用这里保存的锁屏密码解开这台 \(thisDevice)（device.unlock）。密码只存在本机钥匙串（不同步 iCloud），不会发给 Muse，也不写进记录。看到密码盘连续 2 次打错（或加上盲打共 4 次没解开）会自动关闭，需要你在这里重新打开。手机重启后要先手动解锁一次才能用。")
        }
        .onAppear { unlock.refresh() }
    }
}
