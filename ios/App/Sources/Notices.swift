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

    /// Send operation feedback to the chat (default off).
    @Published var chat: Bool = UserDefaults.standard.bool(forKey: Notices.chatKey) {
        didSet { UserDefaults.standard.set(chat, forKey: Self.chatKey) }
    }

    private var queues: [String: [[String: Any]]] = [:]
    private var recent: [[String: Any]] = []

    /// Hand one notice to `account`: to its chat when feedback goes to the chat, else
    /// into its queue. The same event and source in a row is kept once (count, last_at).
    func post(_ notice: [String: Any], text: String, account: String, link: MuseLink?) {
        var n = notice
        n["at"] = ISO8601DateFormatter().string(from: Date())
        recent.append(n.merging(["account": account]) { a, _ in a })
        if recent.count > Self.keep { recent.removeFirst(recent.count - Self.keep) }
        if chat, let link, link.connected {
            Task { @MainActor in
                if let e = await link.sendChat(text, chat: nil) { EventLog.add("\(n["event"] ?? "通知") 没发到 Muse：\(e)") }
            }
            return
        }
        var q = prune(queues[account] ?? [])
        if var last = q.last, last["event"] as? String == n["event"] as? String,
           last["source"] as? String == n["source"] as? String {
            last["count"] = ((last["count"] as? Int) ?? 1) + 1
            last["last_at"] = n["at"]
            q[q.count - 1] = last
        } else {
            q.append(n)
        }
        if q.count > Self.keep { q.removeFirst(q.count - Self.keep) }
        queues[account] = q
    }

    private func prune(_ q: [[String: Any]]) -> [[String: Any]] {
        let f = ISO8601DateFormatter()
        let now = Date()
        return q.filter { n in
            guard let s = (n["last_at"] ?? n["at"]) as? String, let d = f.date(from: s) else { return false }
            return now.timeIntervalSince(d) < Self.maxAge
        }
    }

    /// Take what waits for `account` (empties its queue).
    func take(_ account: String) -> [[String: Any]] {
        let q = prune(queues[account] ?? [])
        queues[account] = nil
        return q
    }

    /// A command reply with the waiting notices added (in the payload of a success, at
    /// the top level of a failure). Nothing waits: the reply as it was.
    func attach(_ r: [String: Any], account: String) -> [String: Any] {
        let q = take(account)
        guard !q.isEmpty else { return r }
        var out = r
        if (r["ok"] as? Bool) == true {
            var p = r["payload"] as? [String: Any] ?? [:]
            p["notices"] = q
            out["payload"] = p
        } else {
            out["notices"] = q
        }
        return out
    }

    func health() -> [String: Any] {
        ["chat": chat, "waiting": queues.values.reduce(0) { $0 + $1.count }, "recent": Array(recent.suffix(5))]
    }

    // MARK: device.feedback

    static let spec: [String: Any] = [
        "description": "Operation feedback such as human_input_started: by default it is not posted to the owner's chat but added as notices to your next command reply. chat=true posts it to the chat as messages (only when the user asks), chat=false back to replies only. Without chat: the current setting.",
        "required": [String: Any](),
        "optional": ["chat": ["type": "boolean", "description": "true: post feedback to the chat; false: only in replies (default)."]],
    ]

    func command(_ params: [String: Any]) -> [String: Any] {
        if let c = params["chat"] as? Bool {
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
            Text("如「有人正在操作这台 iPhone」这类提示。默认关：不出现在聊天里，只附在 Muse 下一条命令的回复里给它自己看。要排查问题时再打开。")
        }
    }
}
