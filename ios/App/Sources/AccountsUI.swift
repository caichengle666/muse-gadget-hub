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
    @State private var replaceFor: String?
    @State private var confirmForget: String?
    @State private var confirmDelete: String?
    @State private var adding = false
    @State private var sharing: ExportItem?
    @State private var forgetAfterShare: String?

    var body: some View {
        Section {
            if accounts.names.isEmpty {
                Text("还没有账号。点「添加账号」：粘贴或选择另一台设备导出的配对，或者用蓝牙配对。")
                    .font(.footnote).foregroundStyle(.secondary)
            }
            ForEach(accounts.names, id: \.self) { name in
                AccountRow(accounts: accounts, name: name,
                           makePrimary: { makePrimary(name) },
                           menu: { menu(for: name) })
            }
            Button {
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
                 : "一台 \(thisDevice) 可以放多个 Muse 账号，各自配对、同时在线。")
        }
        .alert("提示", isPresented: Binding(get: { notice != nil }, set: { if !$0 { notice = nil } })) {
            Button("好", role: .cancel) {}
        } message: { Text(notice ?? "") }
        .alert("写备注", isPresented: Binding(get: { noteFor != nil }, set: { if !$0 { noteFor = nil } })) {
            TextField("最多 32 个字，留空删除", text: $noteText)
            Button("保存") { if let n = noteFor { say(accounts.setNote(n, noteText)) } }
            Button("取消", role: .cancel) {}
        } message: { Text("备注只在这台 \(thisDevice) 上显示，方便区分账号。") }
        .sheet(isPresented: $adding) {
            AddAccountSheet(accounts: accounts, pair: { name in
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) { pair(name) }
            }, done: { say($0) })
        }
        .sheet(isPresented: Binding(get: { tokenFor != nil }, set: { if !$0 { tokenFor = nil } })) {
            if let name = tokenFor {
                TokenSheet(title: "\(accounts.hasToken(name) ? "更换" : "保存") \(accounts.label(name)) 的 SDK 令牌") { token in
                    if let e = accounts.saveToken(name, token) { return e }
                    say("已保存。现在可以给这个账号蓝牙配对")
                    return nil
                }
            }
        }
        .sheet(isPresented: Binding(get: { replaceFor != nil }, set: { if !$0 { replaceFor = nil } })) {
            if let name = replaceFor {
                ReplacePairingSheet(accounts: accounts, name: name, done: { say($0) })
            }
        }
        .sheet(item: $sharing) { item in
            ShareSheet(url: item.url) { completed in
                try? FileManager.default.removeItem(at: item.url.deletingLastPathComponent())
                if completed && item.kind == "pairing" && accounts.link(item.name)?.paired == true {
                    DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) { forgetAfterShare = item.name }
                }
            }
        }
        .confirmationDialog("在这台 \(thisDevice) 忘记这个配对？", isPresented: Binding(get: { forgetAfterShare != nil }, set: { if !$0 { forgetAfterShare = nil } }), titleVisibility: .visible) {
            Button("忘记配对", role: .destructive) {
                if let n = forgetAfterShare {
                    let heir = accounts.forget(n)
                    say(heir.isEmpty ? "已忘记" : "已忘记，主账号换成 \(accounts.label(heir))")
                }
            }
            Button("先不", role: .cancel) {}
        } message: {
            Text("配对文件导入到另一台设备后，两边不能同时在线。现在就在这里忘记它吗？令牌保留。")
        }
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

    private func makePrimary(_ name: String) {
        guard accounts.primary != name else { return }
        if let e = accounts.setPrimary(name) { notice = e } else { notice = "已切换，\(accounts.label(name)) 是主账号" }
    }

    /// What an account already here can do: its own upkeep. Importing is not here: it is
    /// how an account comes onto this iPhone (添加账号), and never lands on this one.
    @ViewBuilder private func menu(for name: String) -> some View {
        let paired = accounts.link(name)?.paired == true
        if paired && accounts.primary != name {
            Button { makePrimary(name) } label: { Label("设为主账号", systemImage: "star") }
        }
        Button { noteText = accounts.notes[name] ?? ""; noteFor = name } label: { Label("写备注", systemImage: "pencil") }
        Section("连接") {
            Button { tokenFor = name } label: { Label(accounts.hasToken(name) ? "更换 SDK 令牌…" : "保存 SDK 令牌…", systemImage: "key") }
            Button { pair(name) } label: { Label(paired ? "重新蓝牙配对" : "蓝牙配对", systemImage: "dot.radiowaves.left.and.right") }
            Button { replaceFor = name } label: {
                Label(paired ? "替换配对…" : "导入配对…", systemImage: "arrow.triangle.2.circlepath")
            }
        }
        if paired || accounts.hasToken(name) {
            Section("迁移到别的设备") {
                if paired {
                    Button { share(name, "pairing") } label: { Label("分享配对文件…", systemImage: "square.and.arrow.up") }
                }
                if accounts.hasToken(name) {
                    Button { share(name, "token") } label: { Label("分享令牌文件…", systemImage: "square.and.arrow.up") }
                }
            }
        }
        if paired {
            Button(role: .destructive) { confirmForget = name } label: { Label("忘记配对", systemImage: "link.badge.minus") }
        }
        Button(role: .destructive) { confirmDelete = name } label: { Label("删除这个账号", systemImage: "trash") }
    }

    private func share(_ name: String, _ kind: String) {
        switch accounts.export(name, kind: kind) {
        case .success(let url): sharing = ExportItem(url: url, name: name, kind: kind)
        case .failure(let e): notice = e.message
        }
    }
}

/// A credential file on its way out through the share sheet.
struct ExportItem: Identifiable {
    let url: URL
    let name: String
    let kind: String
    var id: URL { url }
}

/// The system share sheet (AirDrop, save to Files, …) for one file; `done(completed)` after.
struct ShareSheet: UIViewControllerRepresentable {
    let url: URL
    let done: (Bool) -> Void

    func makeUIViewController(context: Context) -> UIActivityViewController {
        let vc = UIActivityViewController(activityItems: [url], applicationActivities: nil)
        vc.completionWithItemsHandler = { _, completed, _, _ in done(completed) }
        return vc
    }

    func updateUIViewController(_ vc: UIActivityViewController, context: Context) {}
}

/// What a pasted or picked text holds: the import decides; this is only for the screen.
private func credentialKind(_ text: String) -> String? {
    let t = text.trimmingCharacters(in: .whitespacesAndNewlines.union(CharacterSet(charactersIn: "\u{feff}")))
    if Accounts.validToken(t) { return "token" }
    return MuseLink.parse(t) != nil ? "pairing" : nil
}

/// Read a file the document picker handed over (it lives outside the sandbox).
private func readPicked(_ url: URL) -> String? {
    let scoped = url.startAccessingSecurityScopedResource()
    defer { if scoped { url.stopAccessingSecurityScopedResource() } }
    guard let data = try? Data(contentsOf: url), data.count < 65536 else { return nil }
    return String(data: data, encoding: .utf8)
}

/// After a pasted credential was taken: it does not stay on the clipboard (Universal
/// Clipboard would hand it to the owner's Mac). Writing needs no paste permission.
/// `pastedAt` is the clipboard's change count when it was pasted (nil = typed or
/// from a file: nothing to clear); a clipboard that changed since holds something
/// else now and is left alone. The change count is read without a paste prompt.
@MainActor private func clearPasteboard(pastedAt: Int?) {
    guard let pastedAt, UIPasteboard.general.changeCount == pastedAt else { return }
    UIPasteboard.general.items = []
}

/// The clipboard's change count now (taken when a PasteButton delivers).
@MainActor private func pasteboardCount() -> Int {
    UIPasteboard.general.changeCount
}

/// 添加账号: a name (checked as it is typed), then where the account comes from: the
/// clipboard, a file, or Bluetooth pairing with a token. Importing happens only here.
struct AddAccountSheet: View {
    @ObservedObject var accounts: Accounts
    let pair: (String) -> Void
    let done: (String) -> Void

    @Environment(\.dismiss) private var dismiss
    @State private var name = ""
    @State private var bluetooth = false
    @State private var token = ""
    @State private var pastedToken: String?
    @State private var tokenPastedAt: Int?
    @State private var picking = false
    @State private var problem: String?

    private var trimmed: String { name.trimmingCharacters(in: .whitespaces) }
    private var nameProblem: String? {
        if trimmed.isEmpty { return "填一个账号名" }
        if !Accounts.validName(trimmed) { return "只用英文字母、数字、- 或 _，最多 32 个" }
        if accounts.paired(trimmed) { return "已经有这个账号了。要换它的令牌或配对，回到列表用它的 ⋯ 菜单" }
        return nil
    }

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    TextField("账号名", text: $name)
                        .textInputAutocapitalization(.never).autocorrectionDisabled()
                } header: { Text("账号名") } footer: {
                    if let p = nameProblem { Text(p).foregroundStyle(.red) }
                    else if accounts.unfinished(trimmed) { Text("这个账号还没配对完（只有 SDK 令牌），接着配对或导入。") }
                    else { Text("只在这台 \(thisDevice) 上区分账号用。") }
                }
                if !bluetooth {
                    Section {
                        PasteButton(payloadType: String.self) { strings in
                            let text = strings.first ?? ""
                            Task { @MainActor in take(text, pastedAt: pasteboardCount()) }
                        }
                        .disabled(nameProblem != nil)
                        Button { picking = true } label: {
                            Label("选择文件（pairing.json 或 sdk_token）", systemImage: "doc")
                        }
                        .disabled(nameProblem != nil)
                        Button { problem = nil; bluetooth = true } label: {
                            Label("用蓝牙配对", systemImage: "dot.radiowaves.left.and.right")
                        }
                        .disabled(nameProblem != nil)
                    } header: { Text("从哪里来") } footer: {
                        Text("电脑、安卓或另一台 iPhone/iPad 导出过这个账号，就粘贴或选择文件，不用重新配对；会自动识别是配对文件还是令牌。没有就用蓝牙配对。")
                    }
                } else {
                    Section {
                        TextField("mgst_ 开头的令牌", text: $token)
                            .textContentType(.oneTimeCode)
                            .textInputAutocapitalization(.never).autocorrectionDisabled()
                            .font(.system(.body, design: .monospaced))
                        PasteButton(payloadType: String.self) { strings in
                            let text = (strings.first ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
                            Task { @MainActor in tokenPasted(text) }
                        }
                        Button("保存令牌，开始配对") { startBluetooth() }
                            .disabled(nameProblem != nil || !Accounts.validToken(token.trimmingCharacters(in: .whitespacesAndNewlines)))
                    } header: { Text("SDK 令牌") } footer: {
                        Text("在这个账号的 Muse App 开发者设置里生成。保存后用那台手机的 Muse App 添加设备。")
                    }
                }
                if let problem {
                    Section { Text(problem).foregroundStyle(.red) }
                }
            }
            .navigationTitle("添加账号")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("取消") { dismiss() } }
                if bluetooth {
                    ToolbarItem(placement: .navigation) { Button("返回") { bluetooth = false } }
                }
            }
            .fileImporter(isPresented: $picking, allowedContentTypes: [.json, .plainText, .data]) { result in
                switch result {
                case .success(let url):
                    guard let text = readPicked(url) else { problem = "读不了这个文件"; return }
                    take(text, pastedAt: nil)
                case .failure(let e): problem = "没选到文件：\(e.localizedDescription)"
                }
            }
            .onAppear { if name.isEmpty { name = accounts.suggestName() } }
        }
    }

    @MainActor private func tokenPasted(_ text: String) {
        token = text
        pastedToken = text
        tokenPastedAt = pasteboardCount()
    }

    @MainActor private func take(_ text: String, pastedAt: Int?) {
        let account = trimmed
        guard credentialKind(text) != nil else {
            problem = "不是配对文件或 SDK 令牌（要电脑、安卓或 iPhone/iPad「导出 / 分享配对」得到的 pairing.json 或 sdk_token）"
            return
        }
        switch accounts.addAccount(account, text: text) {
        case .pairing:
            clearPasteboard(pastedAt: pastedAt)
            done("已添加 \(account)。打开「上线」就能用（已上线的会自动连）")
            dismiss()
        case .token:
            clearPasteboard(pastedAt: pastedAt)
            dismiss()
            pair(account)                 // a token alone: Bluetooth pairing is next
        case .olderTokens:
            problem = MuseLink.olderTokens
        case .failed(let e):
            problem = e
        }
    }

    @MainActor private func startBluetooth() {
        let account = trimmed
        let t = token.trimmingCharacters(in: .whitespacesAndNewlines)
        let fresh = !accounts.exists(account)
        if let e = accounts.saveToken(account, t) {
            problem = e
            return
        }
        if fresh { accounts.madeForPairing.insert(account) }
        // Only a token that was pasted and not edited since leaves the clipboard.
        if pastedToken == t { clearPasteboard(pastedAt: tokenPastedAt) }
        token = ""
        dismiss()
        pair(account)
    }
}

/// 保存 / 更换 SDK 令牌: only a token. `save` returns an error, or nil when saved.
struct TokenSheet: View {
    let title: String
    let save: (String) -> String?

    @Environment(\.dismiss) private var dismiss
    @State private var token = ""
    @State private var pastedToken: String?
    @State private var pastedAt: Int?
    @State private var problem: String?

    @MainActor private func tokenPasted(_ text: String) {
        token = text
        pastedToken = text
        pastedAt = pasteboardCount()
    }

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    TextField("mgst_ 开头的令牌", text: $token)
                        .textContentType(.oneTimeCode)
                        .textInputAutocapitalization(.never).autocorrectionDisabled()
                        .font(.system(.body, design: .monospaced))
                    PasteButton(payloadType: String.self) { strings in
                        let text = (strings.first ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
                        Task { @MainActor in tokenPasted(text) }
                    }
                } footer: { Text("在 Muse App 的开发者设置里生成。蓝牙配对要用它；配对不受影响。") }
                if let problem { Section { Text(problem).foregroundStyle(.red) } }
            }
            .navigationTitle(title)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("取消") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) {
                    Button("保存") {
                        let t = token.trimmingCharacters(in: .whitespacesAndNewlines)
                        if credentialKind(t) == "pairing" { problem = "这是配对文件，不是令牌。要换配对请用「替换配对」"; return }
                        if let e = save(t) {
                            problem = e
                        } else {
                            // Only a token that was pasted and not edited since leaves the clipboard.
                            if pastedToken == t { clearPasteboard(pastedAt: pastedAt) }
                            dismiss()
                        }
                    }
                    .disabled(token.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                }
            }
        }
    }
}

/// 替换配对 / 导入配对 for an account already here: only a pairing.json, and a paired
/// account's pairing is replaced only after the owner confirms (it disconnects).
struct ReplacePairingSheet: View {
    @ObservedObject var accounts: Accounts
    let name: String
    let done: (String) -> Void

    @Environment(\.dismiss) private var dismiss
    @State private var pending: (text: String, pastedAt: Int?)?
    @State private var picking = false
    @State private var problem: String?

    private var paired: Bool { accounts.link(name)?.paired == true }

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    PasteButton(payloadType: String.self) { strings in
                        let text = strings.first ?? ""
                        Task { @MainActor in check(text, pastedAt: pasteboardCount()) }
                    }
                    Button { picking = true } label: { Label("选择 pairing.json", systemImage: "doc") }
                } footer: {
                    Text(paired
                         ? "用另一台设备导出的配对替换 \(accounts.label(name)) 现在的配对。它会先断开，原来的配对被覆盖；令牌保留。只想加一个新账号，请用「添加账号」。"
                         : "给 \(accounts.label(name)) 导入另一台设备导出的配对。")
                }
                if let problem { Section { Text(problem).foregroundStyle(.red) } }
            }
            .navigationTitle(paired ? "替换配对" : "导入配对")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar { ToolbarItem(placement: .cancellationAction) { Button("取消") { dismiss() } } }
            .fileImporter(isPresented: $picking, allowedContentTypes: [.json, .plainText, .data]) { result in
                switch result {
                case .success(let url):
                    guard let text = readPicked(url) else { problem = "读不了这个文件"; return }
                    check(text, pastedAt: nil)
                case .failure(let e): problem = "没选到文件：\(e.localizedDescription)"
                }
            }
            .confirmationDialog("替换 \(accounts.label(name)) 的配对？", isPresented: Binding(get: { pending != nil }, set: { if !$0 { pending = nil } }), titleVisibility: .visible) {
                Button("替换", role: .destructive) { if let p = pending { apply(p.text, pastedAt: p.pastedAt) } }
            } message: {
                Text(accounts.link(name)?.connected == true
                     ? "它正在线上，会立即断开。原来的配对被覆盖，无法撤销（除非之前导出过）。"
                     : "原来的配对被覆盖，无法撤销（除非之前导出过）。")
            }
        }
    }

    @MainActor private func check(_ text: String, pastedAt: Int?) {
        switch credentialKind(text) {
        case "pairing": if paired { pending = (text, pastedAt) } else { apply(text, pastedAt: pastedAt) }
        case "token": problem = "这是 SDK 令牌，不是配对文件。换令牌请用「更换 SDK 令牌」"
        default: problem = "不是配对文件（要另一台设备「导出 / 分享配对」得到的 pairing.json）"
        }
    }

    @MainActor private func apply(_ text: String, pastedAt: Int?) {
        switch accounts.replacePairing(name, text: text) {
        case .pairing:
            clearPasteboard(pastedAt: pastedAt)
            done(paired ? "已替换 \(accounts.label(name)) 的配对" : "已导入 \(accounts.label(name)) 的配对")
            dismiss()
        case .failed(let e): problem = e
        default: problem = "没有替换"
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
                            Text("这台 \(thisDevice) 上有两个以上账号时，Muse 可以用 message.send 让一个账号给另一个账号的 Muse 发消息，记录会出现在这里（最多保留 200 条）。")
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
                        Text("账号之间互发的消息，只存在这台 \(thisDevice) 上，最多保留 200 条，旧的自动删除。")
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
