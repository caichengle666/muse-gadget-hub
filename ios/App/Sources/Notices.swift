import Foundation
import SwiftUI

/// Operation feedback (操作反馈) for Muse, such as human_input_started. By default it is
/// not sent as a chat message (it would show in the owner's chat): it waits per account
/// and rides on that account's next command reply as `notices`, which only Muse reads.
/// With feedback_chat on (the setting, or device.feedback chat=true) it goes to the chat
/// as before. Messages the owner asked for (trigger notify, message.send) are not this.
@MainActor
final class Notices: ObservableObject {
    static let shared = Notices()

    static let chatKey = "feedback_chat"
    static let keep = 10
    static let maxAge: TimeInterval = 300
    static let sessionAsk = "operation feedback to the chat is on, but this command did not say which chat it came from (it was still carried out), so operation feedback is kept in replies instead of posted: pass _chat=<this chat's session id, the same id message.send chat= takes; \"main\" for the main chat> in params of your next commands and it goes to this chat only"

    /// Send operation feedback to the chat (default off).
    @Published var chat: Bool = UserDefaults.standard.bool(forKey: Notices.chatKey) {
        didSet { UserDefaults.standard.set(chat, forKey: Self.chatKey) }
    }

    /// Keyed by account and the Muse chat (session id) that was acting, "" when Muse
    /// did not name one.
    private var queues: [QueueKey: [[String: Any]]] = [:]

    struct QueueKey: Hashable {
        let account: String
        let session: String
    }
    private var recent: [[String: Any]] = []

    /// Hand one notice to `account`: to its chat when feedback goes to the chat, else
    /// into its queue. The same event and source in a row is kept once (count, last_at).
    /// `session`: the Muse chat the acting command came from, when Muse named it; the
    /// notice goes back there (its next reply, or that chat when feedback goes to the chat).
    func post(_ notice: [String: Any], text: String, account: String, session: String? = nil, link: MuseLink?) {
        var n = notice
        let now = Date()
        n["at"] = Self.stamp(now)
        var shown = n.merging(["account": account]) { a, _ in a }
        if let session { shown["session"] = session }
        recent.append(shown)
        if recent.count > Self.keep { recent.removeFirst(recent.count - Self.keep) }
        // Chat on: only to the chat the action came from, when Muse named it ("main" is
        // the main chat); an unnamed one stays in replies, never the main chat by guess.
        if chat, let session, !session.isEmpty, let link, link.connected {
            let target: String? = ["main", "default", "primary"].contains(session.lowercased()) ? nil : session
            Task { @MainActor in
                if let e = await link.sendChat(text, chat: target) { EventLog.add("\(n["event"] ?? "通知") 没发到 Muse：\(e)") }
            }
            return
        }
        let key = QueueKey(account: account, session: session ?? "")
        var q = prune(queues[key] ?? [])
        // _t: when it was last updated (kept out of replies), for age and order, as Python.
        if var last = q.last, last["event"] as? String == n["event"] as? String,
           last["source"] as? String == n["source"] as? String {
            last["count"] = ((last["count"] as? Int) ?? 1) + 1
            last["last_at"] = n["at"]
            last["_t"] = now.timeIntervalSince1970
            q[q.count - 1] = last
        } else {
            n["_t"] = now.timeIntervalSince1970
            q.append(n)
        }
        if q.count > Self.keep { q.removeFirst(q.count - Self.keep) }
        queues[key] = q
    }

    /// Local time without a zone, as the Python hubs write it ("2026-12-28T11:52:03").
    private static let stampFormat: DateFormatter = {
        let f = DateFormatter()
        f.locale = Locale(identifier: "en_US_POSIX")
        f.timeZone = .current
        f.dateFormat = "yyyy-MM-dd'T'HH:mm:ss"
        return f
    }()
    static func stamp(_ d: Date) -> String { stampFormat.string(from: d) }

    private func prune(_ q: [[String: Any]]) -> [[String: Any]] {
        let now = Date().timeIntervalSince1970
        return q.filter { n in
            guard let t = n["_t"] as? Double else { return false }
            return now - t < Self.maxAge
        }
    }

    /// Take what waits for a reply to `account` from chat `session` (empties those
    /// queues): that chat's notices and ones with no chat named. A reply with no chat
    /// named takes all of the account's, so nothing is stranded; a named chat never
    /// gets another chat's notices.
    func take(_ account: String, session: String? = nil) -> [[String: Any]] {
        let keys: [QueueKey]
        if let session, !session.isEmpty {
            keys = [QueueKey(account: account, session: ""), QueueKey(account: account, session: session)]
        } else {
            keys = queues.keys.filter { $0.account == account }
        }
        var q: [[String: Any]] = []
        for k in keys {
            if let found = queues.removeValue(forKey: k) { q += prune(found) }
        }
        // Oldest last update first (Python sorts by _t), then without _t.
        return q.sorted { (($0["_t"] as? Double) ?? 0) < (($1["_t"] as? Double) ?? 0) }
            .map { $0.filter { $0.key != "_t" } }
    }

    /// A command reply with the waiting notices added (in the payload of a success, at
    /// the top level of a failure). Nothing waits: the reply as it was.
    func attach(_ r: [String: Any], account: String, session: String? = nil) -> [String: Any] {
        let q = take(account, session: session)
        var extra: [String: Any] = [:]
        if !q.isEmpty { extra["notices"] = q }
        // Feedback to the chat is on but this chat is unnamed: ask Muse for it on every
        // reply (the command itself is still carried out).
        if chat, (session ?? "").isEmpty { extra["session_id_needed"] = Self.sessionAsk }
        guard !extra.isEmpty else { return r }
        var out = r
        if (r["ok"] as? Bool) == true {
            var p = r["payload"] as? [String: Any] ?? [:]
            for (k, v) in extra { p[k] = v }
            out["payload"] = p
        } else {
            for (k, v) in extra { out[k] = v }
        }
        return out
    }

    func health() -> [String: Any] {
        ["chat": chat, "waiting": queues.values.reduce(0) { $0 + $1.count }, "recent": Array(recent.suffix(5))]
    }

    // MARK: device.feedback

    static let spec: [String: Any] = [
        "description": "Operation feedback such as human_input_started: by default it is not posted to the owner's chat but added as notices to your next command reply (from the same chat when the command names it with _chat=<chat session id>). chat=true posts it as a message to the chat the command came from (only when it names that chat with _chat; \"main\" = the main chat; only when the user asks), chat=false back to replies only. Without chat: the current setting.",
        "required": [String: Any](),
        "optional": ["chat": ["type": "boolean", "description": "true: post feedback to the chat the action came from (needs _chat); false: only in replies (default)."]],
    ]

    func command(_ params: [String: Any]) -> [String: Any] {
        if let raw = params["chat"], !(raw is NSNull) {
            // Only a real true / false (Python refuses anything else; 1 / 0 included).
            guard let c = jsonBool(raw) else { return Commands.fail("chat must be true or false") }
            chat = c
            EventLog.add(c ? "操作反馈改为发到聊天（Muse 要求）" : "操作反馈改为只给 Muse（Muse 要求）")
        }
        return Commands.ok(health())
    }
}

/// The settings row for it.
struct FeedbackToggle: View {
    @ObservedObject var notices = Notices.shared
    var body: some View {
        Section {
            Toggle("操作反馈发到聊天", isOn: $notices.chat)
        } header: {
            Text("操作反馈")
        } footer: {
            Text("如「有人正在操作这台 \(thisDevice)」这类提示。默认关：不出现在聊天里，只附在 Muse 下一条命令的回复里给它自己看。打开后只发到发起操作的那个聊天（Muse 注明了是哪个聊天时），不会落到别的聊天。")
        }
    }
}
