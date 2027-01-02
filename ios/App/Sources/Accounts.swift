import Combine
import Foundation

/// The account a Muse command runs for: set around each command a link runs, so
/// message.send knows who sends, and triggers started by it act as it.
enum AccountContext {
    @TaskLocal static var current: String?
}

/// The Muse chat (session id) the running command came from, when Muse names it:
/// operation feedback goes back to that chat.
enum ChatContext {
    @TaskLocal static var current: String?
    static let param = "_session_id"
    /// Also accepted in params (taken out): "_chat" is the name message.send's chat= uses.
    static let params = ["_chat", "_session_id", "_chat_id"]
    static let frameKeys = ["session_id", "chat_session_id", "chat_id", "chat"]
    /// Internal: the chat the link.invoke frame named, put in params by MuseLink and
    /// read first, so the frame wins over params (Python control.invoke_session).
    static let frameParam = "_mg_frame_session"
    /// Every key Accounts.run takes out of params, in the order it believes them.
    static let readOrder = [frameParam] + params

    static func clean(_ value: Any?) -> String? {
        var text: String
        // A JSON true/false is an NSNumber and would read as 1/0.
        if isJSONBool(value) { return nil }
        switch value {
        case let s as String: text = s
        case let n as Int: text = String(n)
        default: return nil
        }
        text = text.trimmingCharacters(in: .whitespaces)
        guard !text.isEmpty, text.count <= 200,
              text.unicodeScalars.allSatisfy({ !CharacterSet.whitespacesAndNewlines.contains($0) && !CharacterSet.controlCharacters.contains($0) })
        else { return nil }
        return text
    }

    /// The chat a link.invoke frame names (top level, or in meta / context), else nil.
    static func fromFrame(_ message: [String: Any]) -> String? {
        for k in frameKeys { if let s = clean(message[k]) { return s } }
        for box in ["meta", "context"] {
            if let inner = message[box] as? [String: Any] {
                for k in frameKeys { if let s = clean(inner[k]) { return s } }
            }
        }
        return nil
    }
}

/// Several Muse accounts on one iPhone, as on the PC and Android hubs: each with its own
/// folder (Application Support/accounts/<name>: pairing.json, sdk_token, rotation.json,
/// inbox.json, muse.json) and Keychain items, and its own MuseLink, all online at once.
/// One is the primary (primary.txt); the owner's notes are in notes.json. Only one
/// account drives touch and keys at a time (claim): it holds control until HOLD_S
/// after its last action, the primary takes it at once.
@MainActor
final class Accounts: ObservableObject {
    static let shared = Accounts()

    static let main = "main"
    static let maxNote = 32
    static let holdSeconds: TimeInterval = 60
    /// Commands that touch, type or change what is on screen: they need control.
    static let actions: Set<String> = [
        "input.touch", "input.keyboard", "input.sequence", "ui.act", "ui.scroll_to", "ui.app_switcher", "app.start", "app.stop",
        "app.install", "app.uninstall", "clipboard.set", "location.set", "location.clear",
        "device.lock", "device.unlock",
    ]

    /// Accounts on this phone (a pairing or an SDK token): main first, then by name.
    @Published private(set) var names: [String] = []
    @Published private(set) var primary = ""
    @Published private(set) var notes: [String: String] = [:]
    @Published private(set) var holder: String?
    private(set) var holdUntil = Date.distantPast
    /// The account a Bluetooth pairing on the Muse tab goes to.
    @Published var pairTarget = Accounts.main

    private(set) var links: [String: MuseLink] = [:]
    private var watchers: [String: AnyCancellable] = [:]
    /// Whether the accounts should be online (the 上线 switch).
    private(set) var online = false

    private init() {
        migrate()
        reload()
    }

    // MARK: files

    nonisolated static var root: URL { Bridge.supportDir.appendingPathComponent("accounts", isDirectory: true) }
    nonisolated static func dir(_ name: String) -> URL { root.appendingPathComponent(name, isDirectory: true) }
    private static var primaryFile: URL { Bridge.supportDir.appendingPathComponent("primary.txt") }
    private static var notesFile: URL { Bridge.supportDir.appendingPathComponent("notes.json") }

    /// 1-32 letters, digits, - or _ (the hubs' rule), so a name is also a safe folder name.
    nonisolated static func validName(_ name: String) -> Bool {
        !name.isEmpty && name.count <= 32 && name.unicodeScalars.allSatisfy {
            ($0.value < 128 && (CharacterSet.alphanumerics.contains($0))) || $0 == "-" || $0 == "_"
        }
    }

    /// mgst_ plus 43 base64url characters, as gadgets.muse.ai issues them.
    nonisolated static func validToken(_ token: String) -> Bool {
        guard token.hasPrefix("mgst_"), token.count == 48 else { return false }
        return token.dropFirst(5).unicodeScalars.allSatisfy {
            ($0.value < 128 && CharacterSet.alphanumerics.contains($0)) || $0 == "-" || $0 == "_"
        }
    }

    nonisolated static func sdkToken(_ name: String) -> String? {
        guard let data = try? Data(contentsOf: dir(name).appendingPathComponent("sdk_token")) else { return nil }
        let token = String(decoding: data, as: UTF8.self).trimmingCharacters(in: .whitespacesAndNewlines)
        return token.isEmpty ? nil : token
    }

    /// The single pairing of earlier versions (pairing.json in Application Support) becomes
    /// the account "main", with its rotation journal; it is also kept in the Keychain.
    private func migrate() {
        let fm = FileManager.default
        let old = Bridge.supportDir.appendingPathComponent("pairing.json")
        let mainDir = Self.dir(Self.main)
        let target = mainDir.appendingPathComponent("pairing.json")
        if fm.fileExists(atPath: old.path) {
            try? fm.createDirectory(at: mainDir, withIntermediateDirectories: true)
            if !fm.fileExists(atPath: target.path) {
                do {
                    try fm.moveItem(at: old, to: target)
                    let oldRotation = Bridge.supportDir.appendingPathComponent("rotation.json")
                    if fm.fileExists(atPath: oldRotation.path) {
                        try? fm.moveItem(at: oldRotation, to: mainDir.appendingPathComponent("rotation.json"))
                    }
                    if let d = try? Data(contentsOf: target) { AccountVault.write(Self.main, "pairing.json", d) }
                    if !fm.fileExists(atPath: Self.primaryFile.path) { writePrimary(Self.main) }
                    EventLog.add("原来的 Muse 配对已转成账号 main（主账号）")
                } catch {
                    EventLog.add("配对转成账号 main 失败：\(error.localizedDescription)，下次启动再试")
                }
            } else {
                try? fm.removeItem(at: old)     // already moved; a stray copy
            }
        }
        // A reinstall keeps the Keychain but not the folders: put each account back.
        for name in AccountVault.accounts() where Self.validName(name) {
            let restored = AccountVault.restore(name, into: Self.dir(name))
            if !restored.isEmpty { EventLog.add("已从钥匙串恢复账号 \(name)（\(restored.joined(separator: "、"))）") }
        }
    }

    private func scan() -> [String] {
        let fm = FileManager.default
        let found = ((try? fm.contentsOfDirectory(atPath: Self.root.path)) ?? []).filter { name in
            guard Self.validName(name) else { return false }
            let d = Self.dir(name)
            return fm.fileExists(atPath: d.appendingPathComponent("pairing.json").path)
                || fm.fileExists(atPath: d.appendingPathComponent("sdk_token").path)
        }
        return found.sorted { a, b in
            if a == Self.main { return b != Self.main }
            if b == Self.main { return false }
            return a.localizedStandardCompare(b) == .orderedAscending
        }
    }

    /// Read the folders again: make a link for each new account, drop the gone ones.
    func reload() {
        let now = scan()
        for gone in links.keys where !now.contains(gone) {
            links[gone]?.disconnect()
            links[gone] = nil
            watchers[gone] = nil
        }
        for name in now where links[name] == nil {
            let link = MuseLink(account: name)
            link.onInvoke = { [weak self, weak link] command, params in
                guard let self, let link else { return ["ok": false, "error": "gone"] }
                return await self.run(account: name, command: command, params: params, link: link)
            }
            link.onUnpaired = { [weak self] account in self?.lostPairing(account) }
            links[name] = link
            watchers[name] = link.objectWillChange.sink { [weak self] _ in self?.objectWillChange.send() }
        }
        names = now
        notes = readNotes().filter { now.contains($0.key) }
        primary = effectivePrimary()
        if online { for name in now { connectIfPaired(name) } }
    }

    private func readPrimary() -> String {
        let s = (try? String(contentsOf: Self.primaryFile, encoding: .utf8))?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        return Self.validName(s) ? s : ""
    }

    private func writePrimary(_ name: String) {
        if name.isEmpty { try? FileManager.default.removeItem(at: Self.primaryFile) }
        else { try? (name + "\n").write(to: Self.primaryFile, atomically: true, encoding: .utf8) }
    }

    /// primary.txt when it names a paired account, else the first paired one.
    private func effectivePrimary() -> String {
        let paired = pairedNames
        let chosen = readPrimary()
        return paired.contains(chosen) ? chosen : (paired.first ?? "")
    }

    private func readNotes() -> [String: String] {
        guard let data = try? Data(contentsOf: Self.notesFile),
              let obj = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] else { return [:] }
        var out: [String: String] = [:]
        for (k, v) in obj { if let s = v as? String, Self.validName(k), !s.isEmpty, s.count <= Self.maxNote { out[k] = s } }
        return out
    }

    // MARK: what screens show

    var pairedNames: [String] { names.filter { links[$0]?.paired == true } }
    var anyPaired: Bool { !pairedNames.isEmpty }
    var onlineCount: Int { names.filter { links[$0]?.connected == true }.count }
    var anyConnected: Bool { onlineCount > 0 }
    func link(_ name: String) -> MuseLink? { links[name] }
    func hasToken(_ name: String) -> Bool { Self.sdkToken(name) != nil }

    /// How each account is shown: its Muse's name (numbered 1, 2... when several share
    /// one), else its id — the hubs' display_names rule.
    var labels: [String: String] {
        let base = names.map { n -> (String, String) in
            let m = links[n]?.museName ?? ""
            return (n, m.isEmpty ? n : m)
        }
        var counts: [String: Int] = [:]
        for (_, shown) in base { counts[shown, default: 0] += 1 }
        var seen: [String: Int] = [:]
        var out: [String: String] = [:]
        for (n, shown) in base {
            if counts[shown, default: 0] > 1 {
                seen[shown, default: 0] += 1
                out[n] = "\(shown)\(seen[shown]!)"
            } else {
                out[n] = shown
            }
        }
        return out
    }

    func label(_ name: String?) -> String {
        guard let name, !name.isEmpty else { return "" }
        return labels[name] ?? name
    }

    /// One line for status screens.
    var summary: String {
        if names.isEmpty { return "还没有账号：在下面添加账号，导入配对或蓝牙配对" }
        if pairedNames.count == 1, let only = pairedNames.first, let link = links[only] { return link.status }
        let up = onlineCount
        return up > 0 ? "\(up) 个账号在线（共 \(pairedNames.count) 个已配对）" : (online ? "正在连接 Muse…" : "\(pairedNames.count) 个账号已配对，未上线")
    }

    /// Who holds control now and the seconds left (nil when nobody, or the holder went offline).
    func controlNow(_ at: Date = Date()) -> (holder: String, left: Int)? {
        guard let holder, at < holdUntil, links[holder]?.connected == true else { return nil }
        return (holder, Int(ceil(holdUntil.timeIntervalSince(at))))
    }

    // MARK: going online

    func setOnline(_ on: Bool) {
        online = on
        for name in names {
            if on { connectIfPaired(name) } else { links[name]?.disconnect() }
        }
        if !on { holder = nil }
    }

    private func connectIfPaired(_ name: String) {
        guard let link = links[name], link.paired else { return }
        link.connect()
    }

    /// Reconnect every link (a new relay).
    func reconnectAll() {
        for name in names { links[name]?.disconnect() }
        if online { for name in names { connectIfPaired(name) } }
    }

    // MARK: commands

    /// Run one command for `account`: refused when another account holds control of
    /// touch and keys, otherwise run with the account in AccountContext.
    /// Action commands go through ActionOutcome.wrap, the one place their replies get
    /// outcome / outcome_reason / outcome_detail.
    func run(account: String, command: String, params: [String: Any], link: MuseLink) async -> [String: Any] {
        Commands.lastCommandAt = Date()
        // Below 27 keep_awake does not pulse into a command that just started (LegacyRules.pulseSkip).
        let running = UUID()
        Commands.runningCommands[running] = Date()
        defer { Commands.runningCommands.removeValue(forKey: running) }
        var params = params
        var session: String?
        for key in ChatContext.readOrder {
            let value = params.removeValue(forKey: key)
            if session == nil { session = ChatContext.clean(value) }
        }
        let inner = params
        let r = await ChatContext.$current.withValue(session) {
            await runInner(account: account, command: command, params: inner, link: link)
        }
        return Notices.shared.attach(r, account: account, session: session)
    }

    private func runInner(account: String, command: String, params: [String: Any], link: MuseLink) async -> [String: Any] {
        guard Self.actions.contains(command) else {
            return await AccountContext.$current.withValue(account) {
                await Commands.runBounded(command, params, link: link)
            }
        }
        return await ActionOutcome.wrap(command, params, account: account) {
            // Control first: a call refused for control must not use up the action budget.
            if let why = self.claim(account) {
                var r = Commands.fail(why)
                r["reason"] = "control_held"
                return r
            }
            if let over = Commands.budgetRefusal(command) { return over }
            // The AI is acting: keep the phone from auto-locking meanwhile (auto keep-awake).
            Commands.ensureAutoAwake(command)
            let r = await AccountContext.$current.withValue(account) {
                await Commands.runBounded(command, params, link: link)
            }
            // XCTest gestures and typing end here: count their end as input too.
            if ActionTrace.current?.sent == true { AwakeGate.shared.noteInput() }
            return r
        }
    }

    /// Take or renew control for `account`; why not when another account holds it.
    /// With fewer than two paired accounts nothing is checked.
    func claim(_ account: String?) -> String? {
        guard let account, pairedNames.count >= 2 else { return nil }
        let now = Date()
        if let held = controlNow(now), held.holder != account, account != primary {
            return "refused: account \(label(held.holder)) has control of touch and keyboard for \(held.left) more s"
        }
        if let held = controlNow(now), held.holder != account {
            EventLog.add("账号 \(account) 接过控制（原来是 \(held.holder)）")
        }
        holder = account
        holdUntil = now.addingTimeInterval(Self.holdSeconds)
        return nil
    }

    /// For device.health: accounts and who holds control (only with several).
    func health() -> [String: Any]? {
        guard pairedNames.count >= 2 else { return nil }
        let shown = labels
        var out: [String: Any] = [
            "accounts": pairedNames.map { n -> [String: Any] in
                ["name": n, "label": shown[n] ?? n, "muse_name": links[n]?.museName ?? "", "note": notes[n] ?? "",
                 "connected": links[n]?.connected == true, "primary": n == primary]
            },
        ]
        if let held = controlNow() { out["control"] = ["holder": held.holder, "left_s": held.left] as [String: Any] }
        else { out["control"] = NSNull() }
        return out
    }

    // MARK: the owner's changes

    /// Make a paired account the primary one; nil when done, else why not.
    func setPrimary(_ name: String) -> String? {
        guard names.contains(name) else { return "没有账号 \(name)" }
        guard links[name]?.paired == true else { return "这个账号还没配对" }
        writePrimary(name)
        primary = name
        EventLog.add("主账号改成 \(name)")
        return nil
    }

    func setNote(_ name: String, _ raw: String) -> String? {
        let note = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        if note.count > Self.maxNote { return "备注最多 \(Self.maxNote) 个字" }
        if note.unicodeScalars.contains(where: { $0.value < 32 || $0.value == 127 }) { return "备注里不能有换行等控制字符" }
        var all = readNotes()
        if note.isEmpty { all[name] = nil } else { all[name] = note }
        guard let data = try? JSONSerialization.data(withJSONObject: all, options: [.sortedKeys]) else { return "保存失败" }
        do { try data.write(to: Self.notesFile, options: .atomic) } catch { return "保存失败：\(error.localizedDescription)" }
        notes = all.filter { names.contains($0.key) }
        return nil
    }

    /// Save an account's SDK token (creates the account when new).
    func saveToken(_ name: String, _ raw: String) -> String? {
        let token = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard Self.validName(name) else { return "账号名只能是 1–32 个英文字母、数字、- 或 _" }
        guard Self.validToken(token) else { return "不是 SDK 令牌（mgst_ 开头，共 48 个字符）" }
        let d = Self.dir(name)
        do {
            try FileManager.default.createDirectory(at: d, withIntermediateDirectories: true)
            try Data((token + "\n").utf8).write(to: d.appendingPathComponent("sdk_token"),
                                                 options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication])
        } catch {
            return "保存失败：\(error.localizedDescription)"
        }
        AccountVault.write(name, "sdk_token", Data((token + "\n").utf8))
        reload()
        return nil
    }

    enum ImportResult {
        case token
        case pairing
        case olderTokens      // the owner may choose to import anyway (force)
        case failed(String)
    }

    /// An account is here once it has a folder, a pairing or a saved SDK token.
    func exists(_ name: String) -> Bool { names.contains(name) || hasToken(name) || links[name]?.paired == true }

    // One rule on every platform (musegadget/transfer.py account_state): an account's state
    // is decided by pairing.json alone. paired: it is there. unfinished: a token, no
    // pairing.json (添加账号 may take the name again and finish it). none: nothing.
    func paired(_ name: String) -> Bool {
        Self.validName(name) && FileManager.default.fileExists(atPath: Self.dir(name).appendingPathComponent("pairing.json").path)
    }
    func unfinished(_ name: String) -> Bool { !paired(name) && hasToken(name) }

    /// Accounts whose folder a Bluetooth pairing made (添加账号 saved their token just for it):
    /// a pairing that fails or is stopped removes them again, so the same name can be retried.
    var madeForPairing = Set<String>()

    func discardIfMadeForPairing(_ name: String) {
        guard madeForPairing.remove(name) != nil, !paired(name) else { return }
        delete(name)
    }

    /// The name 添加账号 offers: the main account for the first one here, else dev1, dev2, …
    func suggestName() -> String {
        if names.isEmpty && !hasToken(Self.main) { return Self.main }
        var n = 1
        while exists("dev\(n)") { n += 1 }
        return "dev\(n)"
    }

    /// 添加账号 › 导入: a new account from a pasted text or a file (pairing.json or token).
    /// Never lands on a paired account; an unfinished one (a token, no pairing.json) takes it.
    func addAccount(_ name: String, text: String, force: Bool = false) -> ImportResult {
        guard Self.validName(name) else { return .failed("账号名只能是 1–32 个英文字母、数字、- 或 _") }
        if paired(name) { return .failed("已经有叫 \(name) 的账号了。添加不会覆盖已有账号；要换它的令牌或配对，用它的 ⋯ 菜单") }
        return importText(text, into: name, force: force)
    }

    /// 替换配对 (the owner confirmed): only a pairing.json, over the one this account has.
    func replacePairing(_ name: String, text: String) -> ImportResult {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines.union(CharacterSet(charactersIn: "\u{feff}")))
        if Self.validToken(trimmed) { return .failed("这是 SDK 令牌，不是配对文件。换令牌请用「更换 SDK 令牌」") }
        return importText(trimmed, into: name, force: true, replace: true)
    }

    /// Take one file from another device (or this one): an SDK token or a pairing.json.
    func importText(_ text: String, into name: String, force: Bool = false, replace: Bool = false) -> ImportResult {
        guard Self.validName(name) else { return .failed("账号名只能是 1–32 个英文字母、数字、- 或 _") }
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines.union(CharacterSet(charactersIn: "\u{feff}")))
        if Self.validToken(trimmed) {
            if let e = saveToken(name, trimmed) { return .failed(e) }
            return .token
        }
        guard MuseLink.parse(trimmed) != nil else {
            return .failed("不是配对文件或 SDK 令牌（要电脑或安卓「导出配对 / 导出令牌」得到的 pairing.json 或 sdk_token）")
        }
        try? FileManager.default.createDirectory(at: Self.dir(name), withIntermediateDirectories: true)
        let link = links[name] ?? MuseLink(account: name)
        if let problem = link.importPairing(trimmed, force: force, replace: replace) {
            return problem == MuseLink.olderTokens ? .olderTokens : .failed(problem)
        }
        let firstPaired = pairedNames.isEmpty
        reload()
        if firstPaired || readPrimary().isEmpty { _ = setPrimary(name) }
        if online { connectIfPaired(name) }
        EventLog.add(replace ? "账号 \(name) 替换了配对" : "账号 \(name) 导入了配对")
        return .pairing
    }

    /// A pairing made here over Bluetooth for `name` (replaces any it had).
    func importRecord(_ record: MusePairingRecord, into name: String) -> String? {
        guard Self.validName(name) else { return "账号名只能是 1–32 个英文字母、数字、- 或 _" }
        try? FileManager.default.createDirectory(at: Self.dir(name), withIntermediateDirectories: true)
        let link = links[name] ?? MuseLink(account: name)
        if let e = link.importRecord(record) { return e }
        let firstPaired = pairedNames.isEmpty
        reload()
        if firstPaired || readPrimary().isEmpty { _ = setPrimary(name) }
        if online { connectIfPaired(name) }
        EventLog.add("账号 \(name) 蓝牙配对成功")
        return nil
    }

    /// A credential file written to a fresh temporary folder for the share sheet, which
    /// deletes it afterwards (nothing is left in Documents, visible in Files and Finder).
    func export(_ name: String, kind: String) -> Result<URL, ExportError> {
        let text: String
        let file: String
        if kind == "token" {
            guard let token = Self.sdkToken(name) else { return .failure(.init("这个账号没有保存 SDK 令牌")) }
            text = token + "\n"
            file = "sdk_token"
        } else {
            guard let t = links[name]?.exportText() else { return .failure(.init("这个账号没有有效的配对")) }
            text = t
            file = "pairing.json"
        }
        let folder = FileManager.default.temporaryDirectory
            .appendingPathComponent("export-" + UUID().uuidString, isDirectory: true)
        let url = folder.appendingPathComponent(file)
        do {
            try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
            try Data(text.utf8).write(to: url, options: [.atomic, .completeFileProtection])
        } catch {
            return .failure(.init("写入失败：\(error.localizedDescription)"))
        }
        EventLog.add("导出了账号 \(name) 的 \(file)")
        return .success(url)
    }

    struct ExportError: Error {
        let message: String
        init(_ m: String) { message = m }
    }

    /// Drop an account's pairing (its token stays). The new primary when it was the primary.
    @discardableResult
    func forget(_ name: String) -> String {
        let order = pairedNames
        let wasPrimary = primary == name
        links[name]?.forget()
        return afterLosing(name, order: order, wasPrimary: wasPrimary)
    }

    /// Remove an account from this phone: pairing, token, note, folder, Keychain.
    @discardableResult
    func delete(_ name: String) -> String {
        let order = pairedNames
        let wasPrimary = primary == name
        links[name]?.forget()
        AccountVault.removeAll(name)
        try? FileManager.default.removeItem(at: Self.dir(name))
        if notes[name] != nil { _ = setNote(name, "") }
        if holder == name { holder = nil }
        let heir = afterLosing(name, order: order, wasPrimary: wasPrimary)
        EventLog.add("账号 \(name) 已从本机删除")
        return heir
    }

    private func lostPairing(_ name: String) {
        let order = names
        _ = afterLosing(name, order: order, wasPrimary: primary == name)
    }

    /// After `name` lost its pairing: when it was the primary, the next paired account in
    /// order takes over (wrapping round), so nothing has to be chosen again.
    private func afterLosing(_ name: String, order: [String], wasPrimary: Bool) -> String {
        if holder == name { holder = nil }
        reload()
        let left = pairedNames
        var heir = ""
        if wasPrimary, !left.isEmpty {
            if let start = order.firstIndex(of: name) {
                let rotated = Array(order[(start + 1)...]) + Array(order[..<start])
                heir = rotated.first(where: { left.contains($0) }) ?? left[0]
            } else {
                heir = left[0]
            }
            writePrimary(heir)
            primary = heir
        } else if readPrimary() == name {
            writePrimary("")
            primary = effectivePrimary()
        }
        return heir
    }

    // MARK: finding an account by what Muse calls it

    enum FindError: Error { case missing(String), ambiguous(String) }

    /// The paired account `raw` means: its id, the name it is shown as, or its Muse's name.
    func find(_ raw: String) -> Result<String, FindError> {
        let name = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        let paired = pairedNames
        if paired.contains(name) { return .success(name) }
        let shown = labels
        var hits = paired.filter { shown[$0] == name }
        if hits.isEmpty { hits = paired.filter { (links[$0]?.museName ?? "") == name } }
        if hits.count > 1 { return .failure(.ambiguous("\"\(name)\" is shown for several accounts; use the id. Accounts: \(choices())")) }
        guard let hit = hits.first else { return .failure(.missing("no account \"\(name)\" on this device. Accounts: \(choices())")) }
        return .success(hit)
    }

    func choices() -> String {
        pairedNames.map { "\($0) (\(label($0))\(links[$0]?.connected == true ? "" : ", offline"))" }.joined(separator: ", ")
    }
}
