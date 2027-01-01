import Foundation

/// AI 对话: messages between the accounts on this iPhone (message.send), as the hubs keep
/// them in msglog.py: who sent to whom, when, whether it was delivered (and why not) and the
/// text. Kept in Application Support/ai-chat.json ({"messages": [...]}, newest first, the
/// same shape as the hubs' file), at most 200 (older ones dropped), so it survives restarts.
@MainActor
final class ChatLog: ObservableObject {
    static let shared = ChatLog()
    static let cap = 200
    static let healthCount = 10
    private static let seenKey = "ai_chat_seen_seq"
    private static let seenPairsKey = "ai_chat_seen_pairs"
    nonisolated static let allThread = "*"

    /// Newest first.
    @Published private(set) var entries: [[String: Any]] = []
    /// Messages that arrived since the 对话 tab was last looked at.
    @Published private(set) var unread = 0

    private var url: URL { Bridge.supportDir.appendingPathComponent("ai-chat.json") }
    private var nextSeq = 1

    private init() {
        if let data = try? Data(contentsOf: url),
           let obj = try? JSONSerialization.jsonObject(with: data) {
            let list = ((obj as? [String: Any])?["messages"] as? [Any]) ?? (obj as? [Any]) ?? []
            entries = Array(list.compactMap { $0 as? [String: Any] }.prefix(Self.cap))
        }
        nextSeq = (entries.compactMap { $0["seq"] as? Int }.max() ?? 0) + 1
        countUnread()
    }

    private static let stamp: ISO8601DateFormatter = {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime]
        f.timeZone = .current
        return f
    }()

    private static func short(_ s: String?, _ limit: Int) -> String {
        let t = (s ?? "").split(whereSeparator: { $0.isWhitespace }).joined(separator: " ")
        return t.count <= limit ? t : String(t.prefix(limit - 1)) + "…"
    }

    /// Keep one delivery attempt, newest first, with its text.
    func record(from: String?, to: String?, ok: Bool, error: String = "", fromLabel: String = "",
                toLabel: String = "", via: String = "message.send", text: String?) {
        let body = (text ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        var entry: [String: Any] = [
            "from_account": Self.short(from, 80),
            "from_label": Self.short(fromLabel.isEmpty ? from : fromLabel, 80),
            "to_account": Self.short(to, 80),
            "to_label": Self.short(toLabel.isEmpty ? to : toLabel, 80),
            "time": Self.stamp.string(from: Date()),
            "ok": ok,
            "via": via,
            "text": body.count <= 1000 ? body : String(body.prefix(999)) + "…",
            "seq": nextSeq,
        ]
        nextSeq += 1
        if !ok {
            var why = error.isEmpty ? "failed" : error
            if body.count >= 3 { why = why.replacingOccurrences(of: body, with: "…") }
            entry["error"] = Self.short(why, 200)
        }
        entries.insert(entry, at: 0)
        if entries.count > Self.cap { entries.removeLast(entries.count - Self.cap) }
        save()
        countUnread()
    }

    private func save() {
        guard let data = try? JSONSerialization.data(withJSONObject: ["messages": entries]) else { return }
        try? data.write(to: url, options: .atomic)     // a full disk never breaks a delivery
    }

    /// The newest `count`, newest first; `text: false` leaves the text out (device.health).
    func recent(_ count: Int, text: Bool = true) -> [[String: Any]] {
        entries.prefix(max(0, count)).map { e in
            var copy = e
            copy["seq"] = nil
            if !text { copy["text"] = nil }
            return copy
        }
    }

    func clear() -> Int {
        let n = entries.count
        entries.removeAll()
        try? FileManager.default.removeItem(at: url)
        markSeen()
        return n
    }

    /// The thread an entry belongs to: the two accounts, in a fixed order.
    nonisolated static func pairKey(_ a: String, _ b: String) -> String {
        a < b ? "\(a)\u{1}\(b)" : "\(b)\u{1}\(a)"
    }

    /// Mark a thread read (allThread: everything).
    func markSeen(_ thread: String = ChatLog.allThread) {
        let newest = nextSeq - 1
        if thread == Self.allThread {
            UserDefaults.standard.set(newest, forKey: Self.seenKey)
        } else {
            var pairs = (UserDefaults.standard.dictionary(forKey: Self.seenPairsKey) as? [String: Int]) ?? [:]
            pairs[thread] = newest
            UserDefaults.standard.set(pairs, forKey: Self.seenPairsKey)
        }
        countUnread()
    }

    /// Unread messages in a thread (allThread: every thread).
    func unread(in thread: String) -> Int {
        items.filter { isUnread($0) && (thread == Self.allThread || $0.thread == thread) }.count
    }

    private func isUnread(_ item: ChatItem) -> Bool {
        guard item.id > 0 else { return false }
        let seenAll = UserDefaults.standard.integer(forKey: Self.seenKey)
        let pairs = (UserDefaults.standard.dictionary(forKey: Self.seenPairsKey) as? [String: Int]) ?? [:]
        return item.id > seenAll && item.id > (pairs[item.thread] ?? 0)
    }

    private func countUnread() {
        unread = items.filter(isUnread).count
    }

    /// The entries for screens, newest first.
    var items: [ChatItem] {
        entries.enumerated().map { index, e in
            ChatItem(id: (e["seq"] as? Int) ?? -(index + 1),
                     from: e["from_account"] as? String ?? "", fromLabel: e["from_label"] as? String ?? "",
                     to: e["to_account"] as? String ?? "", toLabel: e["to_label"] as? String ?? "",
                     time: e["time"] as? String ?? "", ok: e["ok"] as? Bool ?? false,
                     error: e["error"] as? String ?? "", text: e["text"] as? String ?? "", via: e["via"] as? String ?? "")
        }
    }

    /// "12-24 21:05" from the stored ISO time.
    static func shortTime(_ iso: String) -> String {
        guard let d = stamp.date(from: iso) else { return iso }
        let f = DateFormatter()
        f.dateFormat = Calendar.current.isDateInToday(d) ? "HH:mm:ss" : "MM-dd HH:mm"
        return f.string(from: d)
    }
}

struct ChatItem: Identifiable, Equatable {
    let id: Int
    let from: String
    let fromLabel: String
    let to: String
    let toLabel: String
    let time: String
    let ok: Bool
    let error: String
    let text: String
    let via: String
    var thread: String { ChatLog.pairKey(from, to) }
}

/// message.send and message.inbox, as the hubs have them (triggers.py send_message /
/// message_inbox, notify.py limits): a chat message now from the account running the
/// command to another account's Muse on this iPhone, marked with who sent it, at most
/// one every 5 s and 60 an hour to the same account.
@MainActor
enum Messages {
    static let maxChars = 3500
    static let maxComposed = 4000
    static let minGap: TimeInterval = 5
    static let hourlyCap = 60
    static let maxChatId = 200

    /// (from, to) -> when message.send last sent / every send in the last hour.
    private static var lastSent: [String: Date] = [:]
    private static var hour: [String: [Date]] = [:]

    static let specs: [String: Any] = [
        "message.send": [
            "description": "Send a chat message now to another account's Muse paired on this \(thisDevice) (to_account: its id or the name it is shown as), marked with who sent it. At most one every 5 s and 60 an hour to the same account.",
            "required": [
                "to_account": ["type": "string", "description": "Account id (e.g. dev1) or shown name (e.g. 小马哥)."],
                "text": ["type": "string", "description": "What to say."],
            ],
            "optional": [
                "chat": ["type": "string", "description": "That account's chat session id. Default: its message.inbox chat, else its main chat."],
            ],
            "timeout_ms": 45000,
        ] as [String: Any],
        "message.inbox": [
            "description": "The default chat message.send lands in for an account on this \(thisDevice) (a device setting). chat = set it, clear = back to the main chat, neither = show. No params at all: every account's. You may set or clear only your own; any account's can be shown.",
            "required": [String: Any](),
            "optional": [
                "account": ["type": "string", "description": "Whose inbox to show: id or shown name. Default: yours. chat/clear: only your own."],
                "chat": ["type": "string", "description": "Chat session id (in that account's Muse) to land in."],
                "clear": ["type": "boolean", "description": "Forget it: messages land in the main chat."],
            ],
            "timeout_ms": 10000,
        ] as [String: Any],
    ]

    // MARK: inbox (per account inbox.json, {"chat": id})

    private static func inboxFile(_ account: String) -> URL { Accounts.dir(account).appendingPathComponent("inbox.json") }

    static func inbox(_ account: String) -> String? {
        guard let data = try? Data(contentsOf: inboxFile(account)),
              let obj = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any],
              let chat = (obj["chat"] as? String)?.trimmingCharacters(in: .whitespaces), !chat.isEmpty else { return nil }
        return chat
    }

    static func setInbox(_ account: String, _ chat: String?) throws {
        if let chat, !chat.isEmpty {
            let data = try JSONSerialization.data(withJSONObject: ["chat": chat])
            try data.write(to: inboxFile(account), options: .atomic)
        } else if FileManager.default.fileExists(atPath: inboxFile(account).path) {
            try FileManager.default.removeItem(at: inboxFile(account))
        }
    }

    private static func inboxEntry(_ account: String) -> [String: Any] {
        ["account": account, "label": Accounts.shared.label(account), "chat": inbox(account) ?? "main"]
    }

    static func inboxCommand(_ params: [String: Any]) -> [String: Any] {
        let chatText: String?
        if let raw = params["chat"] {
            guard let given = (raw as? String)?.trimmingCharacters(in: .whitespaces), !given.isEmpty, given.count <= maxChatId else {
                return Commands.fail("chat must be a chat session id")
            }
            chatText = given
        } else {
            chatText = nil
        }
        if let clear = params["clear"], !(clear is Bool) { return Commands.fail("clear must be true or false") }
        let clearing = jsonBool(params["clear"]) == true
        if chatText != nil, clearing { return Commands.fail("give chat or clear, not both") }
        let accounts = Accounts.shared
        let source = AccountContext.current ?? (accounts.primary.isEmpty ? Accounts.main : accounts.primary)
        let target: String
        if let name = params["account"] as? String, !name.trimmingCharacters(in: .whitespaces).isEmpty {
            switch accounts.find(name) {
            case .success(let n): target = n
            case .failure(.missing(let e)), .failure(.ambiguous(let e)): return Commands.fail(e)
            }
        } else {
            if chatText == nil, !clearing {
                let names = accounts.pairedNames.isEmpty ? [source] : accounts.pairedNames
                return Commands.ok(["inboxes": names.map(inboxEntry)])
            }
            target = source
        }
        if chatText != nil || clearing, target != source {
            // A chat id belongs to the Muse of the account that set it: one account must
            // not point (or reset) another account's messages elsewhere.
            return Commands.fail("account \(source) can only change its own inbox, not account \(target)'s (\(accounts.label(target))); showing it is fine (account=\(target) alone)")
        }
        do {
            if let chatText { try setInbox(target, chatText) } else if clearing { try setInbox(target, nil) }
        } catch {
            return Commands.fail("could not save the inbox of account \(target): \(error.localizedDescription)")
        }
        var out = inboxEntry(target)
        if chatText != nil { out["set"] = true } else if clearing { out["cleared"] = true }
        return Commands.ok(out)
    }

    // MARK: send

    private static func key(_ a: String, _ b: String) -> String { "\(a)\u{1}\(b)" }

    /// Why a message may not go now (5 s apart, 60 an hour); nil when it may (and it is counted).
    private static func room(_ source: String, _ target: String) -> String? {
        let now = Date()
        let k = key(source, target)
        if let last = lastSent[k], now.timeIntervalSince(last) < minGap {
            return "too soon: one message to account \(target) every \(Int(minGap)) s; try again in \(Int(ceil(minGap - now.timeIntervalSince(last)))) s"
        }
        var sent = (hour[k] ?? []).filter { now.timeIntervalSince($0) < 3600 }
        if sent.count >= hourlyCap {
            hour[k] = sent
            return "hourly cap to account \(target) reached (\(hourlyCap) an hour)"
        }
        sent.append(now)
        hour[k] = sent
        lastSent[k] = now
        return nil
    }

    /// Not delivered: give back its place in the limits.
    private static func unsent(_ source: String, _ target: String) {
        let k = key(source, target)
        lastSent[k] = nil
        if var sent = hour[k], !sent.isEmpty { sent.removeLast(); hour[k] = sent }
    }

    static func send(_ params: [String: Any]) async -> [String: Any] {
        let accounts = Accounts.shared
        guard let text = params["text"] as? String, !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
            return Commands.fail("text must be what to say")
        }
        let chatParam = params["chat"]
        if let chatParam, (chatParam as? String)?.trimmingCharacters(in: .whitespaces).isEmpty ?? true {
            return Commands.fail("chat must be a chat session id")
        }
        guard let source = AccountContext.current else { return Commands.fail("message.send must come from a paired account") }
        guard let asked = (params["to_account"] as? String)?.trimmingCharacters(in: .whitespaces), !asked.isEmpty else {
            return Commands.fail("to_account must be an account name")
        }

        func refused(_ error: String, _ to: String?) -> [String: Any] {
            // A named target that could not be sent to is still a failed message (recent_messages).
            if let to {
                ChatLog.shared.record(from: source, to: to, ok: false, error: error, fromLabel: accounts.label(source),
                                      toLabel: accounts.label(to), text: text)
            }
            return Commands.fail(error)
        }

        if accounts.pairedNames.count < 2 {
            return Commands.fail("to_account needs another account paired on this \(thisDevice); there is only one")
        }
        let target: String
        switch accounts.find(asked) {
        case .success(let n): target = n
        case .failure(.missing(let e)), .failure(.ambiguous(let e)): return refused(e.replacingOccurrences(of: "notify_account", with: "to_account"), asked)
        }
        if target == source { return Commands.fail("to_account is this account itself; name another one") }
        guard let link = accounts.link(target), link.connected else {
            return refused("account \(target) (\(accounts.label(target))) is not connected now. Accounts: \(accounts.choices())", target)
        }
        if text.count > maxChars { return refused("text is \(text.count) characters; at most \(maxChars)", target) }
        if let wait = room(source, target) { return refused(wait, target) }

        let detail: [String: Any] = ["from_account": source, "from": accounts.label(source),
                                     "device": MuseLink.displayName, "reply_with": "message.send to_account=\(source)"]
        var message = text.trimmingCharacters(in: .whitespacesAndNewlines)
        if let d = try? JSONSerialization.data(withJSONObject: detail, options: [.sortedKeys, .withoutEscapingSlashes]) {
            message += "\n" + String(decoding: d, as: UTF8.self)
        }
        if message.count > maxComposed { message = String(message.prefix(maxComposed - 1)) + "…" }
        let chat: String?
        let chatFrom: String
        if let given = (chatParam as? String)?.trimmingCharacters(in: .whitespaces) {
            chat = given; chatFrom = "given"
        } else {
            chat = inbox(target); chatFrom = chat == nil ? "main" : "inbox"
        }
        if let error = await link.sendChat(message, chat: chat) {
            unsent(source, target)
            return refused("account \(target) (\(accounts.label(target))): \(error)", target)
        }
        ChatLog.shared.record(from: source, to: target, ok: true, fromLabel: accounts.label(source),
                              toLabel: accounts.label(target), text: text)
        EventLog.add("账号 \(source) 给 \(target) 发了一条消息")
        return Commands.ok(["sent": true, "to_account": target, "to": accounts.label(target),
                            "chat": chat ?? "main", "chat_from": chatFrom])
    }
}
