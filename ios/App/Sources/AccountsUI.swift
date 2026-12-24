import SwiftUI
import UIKit
import UniformTypeIdentifiers

/// A stable colour per account id (the same on every launch), for avatars and bubbles.
enum AccountColor {
    /// Same eight colours and the same rule as Android (Chat.kt) and Windows, so an
    /// account looks the same on every device: Java's String.hashCode over UTF-16.
    private static let rgb: [UInt32] = [0x6366F1, 0xEC4899, 0x22C55E, 0xF97316,
                                        0x06B6D4, 0xA855F7, 0xEAB308, 0xEF4444]

    private static func color(_ v: UInt32) -> Color {
        let r = Double((v >> 16) & 0xFF) / 255.0
        let g = Double((v >> 8) & 0xFF) / 255.0
        let b = Double(v & 0xFF) / 255.0
        return Color(red: r, green: g, blue: b)
    }

    static let palette: [Color] = AccountColor.rgb.map { AccountColor.color($0) }

    static func of(_ id: String) -> Color {
        var h: Int32 = 0
        for u in id.utf16 { h = h &* 31 &+ Int32(u) }
        return palette[Int(h & 0x7FFFFFFF) % palette.count]
    }
}

/// A round avatar: the first character of the shown name on the account's colour.
struct AccountAvatar: View {
    let id: String
    let name: String
    var size: CGFloat = 36

    var body: some View {
        ZStack {
            Circle().fill(AccountColor.of(id))
            Text(String(name.first ?? "?").uppercased())
                .font(.system(size: size * 0.45, weight: .bold))
                .foregroundStyle(.white)
        }
        .frame(width: size, height: size)
    }
}

/// 主账号 / 辅助账号 as a small tag.
struct RoleTag: View {
    let primary: Bool
    var body: some View {
        Text(primary ? "主账号" : "辅助账号")
            .font(.system(size: 10, weight: .semibold))
            .foregroundStyle(primary ? Color.white : Color.secondary)
            .padding(.horizontal, 6).padding(.vertical, 2)
            .background(Capsule().fill(primary ? AnyShapeStyle(Color.orange) : AnyShapeStyle(Color.secondary.opacity(0.15))))
    }
}

extension Accounts {
    /// How a chat entry's account is shown: its current name here, else what the entry kept, else the id.
    func shown(_ id: String, stored: String = "") -> String {
        if names.contains(id) { return label(id) }
        return stored.isEmpty ? (id.isEmpty ? "?" : id) : stored
    }
}

// MARK: - Home: accounts list

/// The accounts on this iPhone, like the Android 账号 card: shown name (and note),
/// 主账号 / 辅助账号 under it, 在线 / 离线 pill; tap to make an account the primary;
/// every other action in its ⋯ menu.
struct AccountsSection: View {
    @ObservedObject var accounts: Accounts
    @ObservedObject var chat: ChatLog
    let openChat: () -> Void
    let pair: (String) -> Void

    @State private var notice: String?
    @State private var noteFor: String?
    @State private var noteText = ""
    @State private var tokenFor: String?
    @State private var tokenText = ""
    @State private var importFor: String?
    @State private var picking = false
    @State private var forceImport: (String, String)?
    @State private var confirmForget: String?
    @State private var confirmDelete: String?
    @State private var adding = false
    @State private var newName = ""
    @State private var newToken = ""

    var body: some View {
        Section {
            if accounts.names.isEmpty {
                Text("还没有账号。点「添加账号」：填一个账号名，再导入配对文件，或者保存令牌后用蓝牙配对。")
                    .font(.footnote).foregroundStyle(.secondary)
            }
            ForEach(accounts.names, id: \.self) { name in
                AccountRow(accounts: accounts, name: name,
                           makePrimary: { makePrimary(name) },
                           menu: { menu(for: name) })
            }
            Button {
                newName = accounts.names.isEmpty ? Accounts.main : ""
                newToken = ""
                adding = true
            } label: {
                Label("添加账号", systemImage: "plus.circle.fill")
            }
            if let latest = chat.items.first {
                Button(action: openChat) {
                    HStack(spacing: 8) {
                        Image(systemName: "bubble.left.and.bubble.right.fill").foregroundStyle(.secondary)
                        Text("\(accounts.shown(latest.from, stored: latest.fromLabel)) → \(accounts.shown(latest.to, stored: latest.toLabel))：\(latest.text)")
                            .lineLimit(1).font(.footnote).foregroundStyle(.primary)
                        Spacer(minLength: 4)
                        if chat.unread > 0 {
                            Text("\(chat.unread)").font(.caption2.bold()).foregroundStyle(.white)
                                .padding(.horizontal, 6).padding(.vertical, 2).background(Capsule().fill(Color.red))
                        }
                        Image(systemName: "chevron.right").font(.caption).foregroundStyle(.tertiary)
                    }
                }
            }
        } header: {
            Text("账号")
        } footer: {
            Text(accounts.names.count > 1
                 ? "点账号设为主账号。同一时间只有一个账号能点按和打字：用过的账号保持控制 60 秒，主账号可以直接接过来。"
                 : "一台 iPhone 可以放多个 Muse 账号，各自配对、同时在线。")
        }
        .fileImporter(isPresented: $picking, allowedContentTypes: [.json, .plainText, .data]) { result in
            guard let name = importFor else { return }
            switch result {
            case .success(let url): importFile(url, into: name)
            case .failure(let e): notice = "没选到文件：\(e.localizedDescription)"
            }
        }
        .alert("提示", isPresented: Binding(get: { notice != nil }, set: { if !$0 { notice = nil } })) {
            Button("好", role: .cancel) {}
        } message: { Text(notice ?? "") }
        .alert("写备注", isPresented: Binding(get: { noteFor != nil }, set: { if !$0 { noteFor = nil } })) {
            TextField("最多 32 个字，留空删除", text: $noteText)
            Button("保存") { if let n = noteFor { say(accounts.setNote(n, noteText)) } }
            Button("取消", role: .cancel) {}
        } message: { Text("备注只在这台 iPhone 上显示，方便区分账号。") }
        .alert("保存 SDK 令牌", isPresented: Binding(get: { tokenFor != nil }, set: { if !$0 { tokenFor = nil } })) {
            SecureField("mgst_ 开头的令牌", text: $tokenText)
            Button("保存") {
                if let n = tokenFor {
                    say(accounts.saveToken(n, tokenText) ?? "已保存。现在可以给这个账号蓝牙配对")
                }
                tokenText = ""
            }
            Button("取消", role: .cancel) { tokenText = "" }
        } message: { Text("在 Muse App 的开发者设置里生成。蓝牙配对要用它。") }
        .alert("添加账号", isPresented: $adding) {
            TextField("账号名，如 dev1", text: $newName)
                .textInputAutocapitalization(.never).autocorrectionDisabled()
            SecureField("SDK 令牌（蓝牙配对时要，可先不填）", text: $newToken)
            Button("导入配对文件…") { startAdd { importFor = $0; picking = true } }
            Button("保存令牌，再蓝牙配对") {
                startAdd { name in
                    if let e = accounts.saveToken(name, newToken) { notice = e } else { pair(name) }
                    newToken = ""
                }
            }
            Button("取消", role: .cancel) {}
        } message: {
            Text("账号名只用英文字母、数字、- 或 _。有电脑或安卓导出的 pairing.json 就选「导入配对文件」；没有就填令牌后用蓝牙配对。")
        }
        .alert("导入旧的配对文件？", isPresented: Binding(get: { forceImport != nil }, set: { if !$0 { forceImport = nil } })) {
            Button("仍然导入", role: .destructive) {
                if let pending = forceImport {
                    let r = accounts.importText(pending.1, into: pending.0, force: true)
                    DispatchQueue.main.asyncAfter(deadline: .now() + 0.4) { report(r, pending.0) }
                }
            }
            Button("取消", role: .cancel) {}
        } message: { Text(MuseLink.olderTokens + "。一般不需要这样做。") }
        .confirmationDialog("忘记配对？", isPresented: Binding(get: { confirmForget != nil }, set: { if !$0 { confirmForget = nil } }), titleVisibility: .visible) {
            Button("忘记配对", role: .destructive) {
                if let n = confirmForget {
                    let heir = accounts.forget(n)
                    say(heir.isEmpty ? "已忘记，可以重新配对或导入" : "已忘记，主账号换成 \(accounts.label(heir))")
                }
            }
        } message: {
            Text(forgetMessage)
        }
        .confirmationDialog("删除这个账号？", isPresented: Binding(get: { confirmDelete != nil }, set: { if !$0 { confirmDelete = nil } }), titleVisibility: .visible) {
            Button("删除", role: .destructive) {
                if let n = confirmDelete {
                    let shown = accounts.label(n)
                    let heir = accounts.delete(n)
                    say(heir.isEmpty ? "已删除 \(shown)" : "已删除，主账号换成 \(accounts.label(heir))")
                }
            }
        } message: {
            Text(deleteMessage)
        }
    }

    private var forgetMessage: String {
        guard let n = confirmForget else { return "" }
        var s = "删掉本机这份配对，令牌保留；之后可重新配对或导入配对文件。Muse 云端的设备记录不受影响。"
        if accounts.link(n)?.connected == true { s += "\n\(accounts.label(n)) 正在线上，忘记后会立即断开。" }
        return s
    }

    private var deleteMessage: String {
        guard let n = confirmDelete else { return "" }
        var s = "删掉这个账号在本机的配对、令牌、备注（钥匙串里的也删）。要再用需重新配对。Muse 云端仍会列出这台设备，需在 Muse App 里另外移除。只想换主账号请点账号本身，不会删除任何东西。"
        if accounts.link(n)?.connected == true { s += "\n\(accounts.label(n)) 正在线上，删除后会立即断开。" }
        return s
    }

    /// Show a notice after the alert or dialog that led to it has gone (two at once drop one).
    private func say(_ text: String?) {
        guard let text else { return }
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.4) { notice = text }
    }

    private func startAdd(_ next: @escaping (String) -> Void) {
        let name = newName.trimmingCharacters(in: .whitespaces)
        guard Accounts.validName(name) else { notice = "账号名只能是 1–32 个英文字母、数字、- 或 _"; return }
        // Alerts cannot open another sheet while they close: wait a moment.
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.4) { next(name) }
    }

    private func makePrimary(_ name: String) {
        guard accounts.primary != name else { return }
        if let e = accounts.setPrimary(name) { notice = e } else { notice = "已切换，\(accounts.label(name)) 是主账号" }
    }

    @ViewBuilder private func menu(for name: String) -> some View {
        let paired = accounts.link(name)?.paired == true
        if paired && accounts.primary != name {
            Button { makePrimary(name) } label: { Label("设为主账号", systemImage: "star") }
        }
        Button { noteText = accounts.notes[name] ?? ""; noteFor = name } label: { Label("写备注", systemImage: "pencil") }
        Button { tokenText = ""; tokenFor = name } label: { Label(accounts.hasToken(name) ? "更换 SDK 令牌" : "保存 SDK 令牌", systemImage: "key") }
        Button { pair(name) } label: { Label(paired ? "重新配对（蓝牙）" : "蓝牙配对", systemImage: "dot.radiowaves.left.and.right") }
        Section("文件（文件 App › 我的 iPhone › Muse Gadget）") {
            Button { importFor = name; picking = true } label: { Label("导入配对或令牌文件", systemImage: "square.and.arrow.down") }
            Button {
                report(accounts.importText(UIPasteboard.general.string ?? "", into: name), name, text: UIPasteboard.general.string ?? "")
            } label: { Label("从剪贴板导入", systemImage: "doc.on.clipboard") }
            if paired {
                Button { export(name, "pairing") } label: { Label("导出配对文件", systemImage: "square.and.arrow.up") }
            }
            if accounts.hasToken(name) {
                Button { export(name, "token") } label: { Label("导出令牌文件", systemImage: "square.and.arrow.up") }
            }
        }
        if paired {
            Button(role: .destructive) { confirmForget = name } label: { Label("忘记配对", systemImage: "link.badge.plus") }
        }
        Button(role: .destructive) { confirmDelete = name } label: { Label("删除这个账号", systemImage: "trash") }
    }

    private func export(_ name: String, _ kind: String) {
        switch accounts.export(name, kind: kind) {
        case .success(let path): notice = "已导出到：\(path)\n里面是登录凭据，只发给自己的设备。配对文件导入到别的设备后，这里的要「忘记配对」，两边不能同时用。"
        case .failure(let e): notice = e.message
        }
    }

    private func importFile(_ url: URL, into name: String) {
        let scoped = url.startAccessingSecurityScopedResource()
        defer { if scoped { url.stopAccessingSecurityScopedResource() } }
        guard let data = try? Data(contentsOf: url), let text = String(data: data, encoding: .utf8) else {
            notice = "读不了这个文件"
            return
        }
        report(accounts.importText(text, into: name), name, text: text)
    }

    private func report(_ r: Accounts.ImportResult, _ name: String, text: String = "") {
        switch r {
        case .token: notice = "已保存 \(name) 的 SDK 令牌。下一步：蓝牙配对或导入配对文件"
        case .pairing: notice = "已导入 \(name) 的配对。打开「上线」就能用（已上线的会自动连）"
        case .olderTokens:
            let t = text
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.4) { forceImport = (name, t) }
        case .failed(let e): notice = e
        }
    }
}

/// One account, like the Android card's row.
struct AccountRow<M: View>: View {
    @ObservedObject var accounts: Accounts
    let name: String
    let makePrimary: () -> Void
    @ViewBuilder let menu: () -> M

    var body: some View {
        let link = accounts.link(name)
        let paired = link?.paired == true
        let online = link?.connected == true
        let shown = accounts.label(name)
        let note = accounts.notes[name] ?? ""
        let isPrimary = accounts.primary == name
        HStack(spacing: 12) {
            Button(action: makePrimary) {
                HStack(spacing: 12) {
                    AccountAvatar(id: name, name: shown, size: 40)
                    VStack(alignment: .leading, spacing: 3) {
                        Text(note.isEmpty ? shown : "\(shown) · \(note)")
                            .font(.body.weight(.semibold)).foregroundStyle(.primary).lineLimit(1)
                        TimelineView(.periodic(from: .now, by: 1)) { context in
                            Text(detail(paired: paired, isPrimary: isPrimary, at: context.date))
                                .font(.caption).foregroundStyle(.secondary).lineLimit(2)
                        }
                        if let link, paired, online || !link.lastCommand.isEmpty || accounts.online {
                            Text(link.lastCommand.isEmpty ? link.status : "\(link.status) · 最近命令 \(link.lastCommand)")
                                .font(.caption2).foregroundStyle(.tertiary).lineLimit(1)
                        }
                    }
                    Spacer(minLength: 4)
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.borderless)
            Text(online ? "在线" : "离线")
                .font(.caption.weight(.bold))
                .foregroundStyle(online ? Color.white : Color.secondary)
                .padding(.horizontal, 10).padding(.vertical, 4)
                .background(Capsule().fill(online ? AnyShapeStyle(Palette.ok) : AnyShapeStyle(Color.secondary.opacity(0.15))))
            Menu { menu() } label: {
                Image(systemName: "ellipsis.circle").font(.title3)
            }
            .buttonStyle(.borderless)
        }
        .padding(.vertical, 2)
    }

    private func detail(paired: Bool, isPrimary: Bool, at date: Date) -> String {
        var parts: [String] = [paired ? (isPrimary ? "主账号" : "辅助账号") : "未配对"]
        if let held = accounts.controlNow(date), held.holder == name { parts.append("控制中 \(held.left)s") }
        parts.append(paired ? "已配对" : "未配对")
        parts.append(accounts.hasToken(name) ? "有令牌" : "缺令牌")
        if !paired { parts.removeFirst() }
        if name != accounts.label(name) { parts.append("ID \(name)") }
        return parts.joined(separator: " · ")
    }
}

// MARK: - 对话 tab

/// AI 对话 like a group chat app: the conversations first (全部, then one per pair of
/// accounts, newest first, with the last message and unread count); tap one to read it.
struct ChatPage: View {
    @ObservedObject var chat: ChatLog
    @ObservedObject var accounts: Accounts
    @Environment(\.colorScheme) private var scheme
    @State private var confirmClear = false

    struct ChatThread: Identifiable {
        let id: String
        let a: String
        let b: String
        let last: ChatItem
        let count: Int
    }

    private var threads: [ChatThread] {
        var order: [String] = []
        var map: [String: (ChatItem, Int)] = [:]
        for item in chat.items {          // newest first: the first seen is the last message
            let key = item.thread
            if let seen = map[key] { map[key] = (seen.0, seen.1 + 1) } else { map[key] = (item, 1); order.append(key) }
        }
        return order.compactMap { key in
            guard let found = map[key] else { return nil }
            let pair = [found.0.from, found.0.to].sorted()
            return ChatThread(id: key, a: pair[0], b: pair[1], last: found.0, count: found.1)
        }
    }

    var body: some View {
        NavigationStack {
            List {
                if chat.items.isEmpty {
                    Section {
                        VStack(alignment: .leading, spacing: 6) {
                            Text("还没有消息").font(.headline)
                            Text("这台 iPhone 上有两个以上账号时，Muse 可以用 message.send 让一个账号给另一个账号的 Muse 发消息，记录会出现在这里（最多保留 200 条）。")
                                .font(.footnote).foregroundStyle(.secondary)
                        }
                        .padding(.vertical, 6)
                    }
                } else {
                    Section {
                        NavigationLink {
                            ThreadView(chat: chat, accounts: accounts, thread: ChatLog.allThread, title: "全部")
                        } label: {
                            allRow
                        }
                        ForEach(threads) { t in
                            NavigationLink {
                                ThreadView(chat: chat, accounts: accounts, thread: t.id, title: pairTitle(t))
                            } label: {
                                threadRow(t)
                            }
                        }
                    } footer: {
                        Text("账号之间互发的消息，只存在这台 iPhone 上，最多保留 200 条，旧的自动删除。")
                    }
                }
            }
            .scrollContentBackground(.hidden)
            .background(Palette.background(scheme).ignoresSafeArea())
            .navigationTitle("对话")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button("清空", role: .destructive) { confirmClear = true }.disabled(chat.items.isEmpty)
                }
            }
            .confirmationDialog("清空 AI 对话？", isPresented: $confirmClear, titleVisibility: .visible) {
                Button("清空", role: .destructive) { _ = chat.clear() }
            } message: {
                Text("删除本机保存的全部账号间消息记录，不影响账号和配对。")
            }
        }
    }

    private func pairTitle(_ t: ChatThread) -> String {
        let lastFromA = t.last.from == t.a
        let aLabel = accounts.shown(t.a, stored: lastFromA ? t.last.fromLabel : t.last.toLabel)
        let bLabel = accounts.shown(t.b, stored: lastFromA ? t.last.toLabel : t.last.fromLabel)
        return "\(aLabel) ⇄ \(bLabel)"
    }

    private var allRow: some View {
        let last = chat.items.first
        return HStack(spacing: 12) {
            ZStack {
                Circle().fill(Color.secondary.opacity(0.2))
                Image(systemName: "person.3.fill").font(.system(size: 15)).foregroundStyle(.secondary)
            }
            .frame(width: 46, height: 46)
            VStack(alignment: .leading, spacing: 3) {
                HStack {
                    Text("全部").font(.body.weight(.semibold))
                    Spacer()
                    if let last { Text(ChatLog.shortTime(last.time)).font(.caption).foregroundStyle(.secondary) }
                }
                HStack {
                    if let last {
                        Text("\(accounts.shown(last.from, stored: last.fromLabel)) → \(accounts.shown(last.to, stored: last.toLabel))：\(last.text)")
                            .font(.subheadline).foregroundStyle(.secondary).lineLimit(1)
                    }
                    Spacer()
                    unreadBadge(chat.unread(in: ChatLog.allThread))
                }
            }
        }
        .padding(.vertical, 4)
    }

    private func threadRow(_ t: ChatThread) -> some View {
        HStack(spacing: 12) {
            ZStack(alignment: .bottomTrailing) {
                AccountAvatar(id: t.a, name: accounts.shown(t.a, stored: t.last.from == t.a ? t.last.fromLabel : t.last.toLabel), size: 36)
                AccountAvatar(id: t.b, name: accounts.shown(t.b, stored: t.last.from == t.b ? t.last.fromLabel : t.last.toLabel), size: 26)
                    .overlay(Circle().stroke(Color(.systemBackground), lineWidth: 2))
                    .offset(x: 8, y: 6)
            }
            .frame(width: 46, height: 46, alignment: .topLeading)
            VStack(alignment: .leading, spacing: 3) {
                HStack {
                    Text(pairTitle(t)).font(.body.weight(.semibold)).lineLimit(1)
                    Spacer()
                    Text(ChatLog.shortTime(t.last.time)).font(.caption).foregroundStyle(.secondary)
                }
                HStack {
                    Text("\(accounts.shown(t.last.from, stored: t.last.fromLabel))：\(t.last.ok ? "" : "[未送达] ")\(t.last.text)")
                        .font(.subheadline).foregroundStyle(.secondary).lineLimit(1)
                    Spacer()
                    unreadBadge(chat.unread(in: t.id))
                }
            }
        }
        .padding(.vertical, 4)
    }

    @ViewBuilder private func unreadBadge(_ n: Int) -> some View {
        if n > 0 {
            Text(n > 99 ? "99+" : "\(n)").font(.caption2.bold()).foregroundStyle(.white)
                .padding(.horizontal, 7).padding(.vertical, 2)
                .background(Capsule().fill(Color.red))
        }
    }
}

/// One conversation: newest at the bottom; consecutive messages of one sender share
/// its avatar and name; each bubble says to whom, when, and whether it arrived.
struct ThreadView: View {
    @ObservedObject var chat: ChatLog
    @ObservedObject var accounts: Accounts
    let thread: String
    let title: String
    @Environment(\.colorScheme) private var scheme
    @State private var filter = ""

    private var messages: [ChatItem] {
        let all = chat.items.reversed().filter { thread == ChatLog.allThread || $0.thread == thread }
        guard !filter.isEmpty else { return Array(all) }
        return all.filter { $0.from == filter || $0.to == filter }
    }

    private var filterChoices: [String] {
        var seen: [String] = []
        for item in chat.items { for id in [item.from, item.to] where !id.isEmpty && !seen.contains(id) { seen.append(id) } }
        return seen
    }

    var body: some View {
        let list = messages
        ScrollViewReader { proxy in
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 0) {
                    if list.isEmpty {
                        Text("没有消息").font(.footnote).foregroundStyle(.secondary)
                            .frame(maxWidth: .infinity).padding(.top, 40)
                    }
                    ForEach(Array(list.enumerated()), id: \.element.id) { index, item in
                        let first = index == 0 || list[index - 1].from != item.from
                        MessageRow(accounts: accounts, item: item, showsSender: first)
                            .padding(.top, first ? 12 : 3)
                            .id(item.id)
                    }
                    Color.clear.frame(height: 12).id("bottom")
                }
                .padding(.horizontal, 12)
            }
            .background(Palette.background(scheme).ignoresSafeArea())
            .onAppear {
                proxy.scrollTo("bottom", anchor: .bottom)
                chat.markSeen(thread)
            }
            .onChange(of: chat.entries.count) { _, _ in
                withAnimation { proxy.scrollTo("bottom", anchor: .bottom) }
                chat.markSeen(thread)
            }
            .onChange(of: filter) { _, _ in proxy.scrollTo("bottom", anchor: .bottom) }
        }
        .navigationTitle(filter.isEmpty ? title : "\(title) · \(accounts.shown(filter))")
        .navigationBarTitleDisplayMode(.inline)
        .toolbar {
            ToolbarItem(placement: .topBarTrailing) {
                if thread == ChatLog.allThread {
                    Menu {
                        Picker("只看账号", selection: $filter) {
                            Text("全部账号").tag("")
                            ForEach(filterChoices, id: \.self) { id in
                                Text(accounts.shown(id)).tag(id)
                            }
                        }
                    } label: {
                        Image(systemName: filter.isEmpty ? "line.3.horizontal.decrease.circle" : "line.3.horizontal.decrease.circle.fill")
                    }
                }
            }
        }
    }
}

struct MessageRow: View {
    @ObservedObject var accounts: Accounts
    let item: ChatItem
    let showsSender: Bool

    var body: some View {
        let sender = accounts.shown(item.from, stored: item.fromLabel)
        let receiver = accounts.shown(item.to, stored: item.toLabel)
        let color = AccountColor.of(item.from)
        HStack(alignment: .top, spacing: 8) {
            if showsSender {
                AccountAvatar(id: item.from, name: sender, size: 36)
            } else {
                Color.clear.frame(width: 36, height: 1)
            }
            VStack(alignment: .leading, spacing: 3) {
                if showsSender {
                    HStack(spacing: 6) {
                        Text(sender).font(.subheadline.weight(.semibold)).foregroundStyle(color)
                        if accounts.names.contains(item.from) { RoleTag(primary: accounts.primary == item.from) }
                        if let note = accounts.notes[item.from], !note.isEmpty {
                            Text(note).font(.caption2).foregroundStyle(.secondary).lineLimit(1)
                        }
                    }
                }
                Text(item.text.isEmpty ? "（没有文字）" : item.text)
                    .font(.body)
                    .textSelection(.enabled)
                    .padding(.horizontal, 12).padding(.vertical, 8)
                    .background(
                        RoundedRectangle(cornerRadius: 16, style: .continuous)
                            .fill(color.opacity(0.14))
                    )
                    .overlay(
                        RoundedRectangle(cornerRadius: 16, style: .continuous)
                            .stroke(item.ok ? Color.clear : Color.red.opacity(0.6), lineWidth: 1)
                    )
                HStack(spacing: 6) {
                    Text("→ \(receiver)").foregroundStyle(AccountColor.of(item.to))
                    if accounts.names.contains(item.to) {
                        Text(accounts.primary == item.to ? "主账号" : "辅助账号").foregroundStyle(.secondary)
                    }
                    Text(ChatLog.shortTime(item.time)).foregroundStyle(.secondary)
                    if item.ok {
                        Image(systemName: "checkmark").foregroundStyle(Palette.ok)
                    } else {
                        Image(systemName: "xmark").foregroundStyle(.red)
                    }
                }
                .font(.caption2)
                if !item.ok, !item.error.isEmpty {
                    Text("未送达：\(item.error)").font(.caption2).foregroundStyle(.red).lineLimit(3)
                }
            }
            Spacer(minLength: 40)
        }
    }
}
