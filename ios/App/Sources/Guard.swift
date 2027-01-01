import Foundation
import SwiftUI
import UIKit

// The owner's interception rules (拦截规则) on this iPhone, in the same
// guard.json shape as the desktop hub where it makes sense:
//
//   {"commands": ["app.uninstall"],                 refused outright ("*" = every command)
//    "block_apps": ["com.example.bank", "com.example.pay.*"],
//    "block_urls": ["alipay:", "https://pay.example.com"],
//    "strict": false}
//
// The desktop runs a program ("exec") for each listed command; an iPhone
// cannot run one, so a listed command is always refused here (the desktop
// refuses too when its program cannot run). "exec" and "timeout_ms" are
// accepted, so a desktop file can be pasted, and otherwise ignored.
// A blocked app is never opened, installed, uninstalled, touched or typed into
// (while it is in front) by Muse; Home, lock and volume keys still work.
// strict: refuse touches and typing when the app in front cannot be read.
// Set only on the phone (the 设置 tab); Muse can read but never change them.

struct GuardRules: Equatable {
    var commands: [String] = []
    var blockApps: [String] = []
    var blockURLs: [String] = []
    var strict = false
    /// Desktop keys kept as they were (not used on iPhone).
    var exec: [String] = []
    var timeoutMs: Int?
    /// Action budget: at most maxActions actions in windowS seconds (nil = 200 in 600; 0 = no limit).
    var maxActions: Int?
    var windowS: Int?

    var isEmpty: Bool { commands.isEmpty && blockApps.isEmpty && blockURLs.isEmpty }

    struct ParseError: Error { let message: String }

    static let keys: Set<String> = ["commands", "block_apps", "block_urls", "strict", "exec", "timeout_ms", "max_actions", "window_s"]

    static func parse(_ data: Data) throws -> GuardRules {
        guard let obj = try? JSONSerialization.jsonObject(with: data), let d = obj as? [String: Any] else {
            throw ParseError(message: "要是一个 JSON 对象，如 {\"block_apps\": [\"com.example.bank\"]}")
        }
        let unknown = Set(d.keys).subtracting(keys)
        if !unknown.isEmpty { throw ParseError(message: "不认识的键：\(unknown.sorted().joined(separator: ", "))") }
        func list(_ key: String) throws -> [String] {
            guard let v = d[key] else { return [] }
            guard let a = v as? [Any], a.allSatisfy({ $0 is String }) else { throw ParseError(message: "\(key) 要是文字列表") }
            return clean(a.compactMap { $0 as? String })
        }
        var r = GuardRules()
        r.commands = try list("commands")
        r.blockApps = try list("block_apps")
        r.blockURLs = try list("block_urls")
        r.exec = try list("exec")
        if let s = d["strict"] {
            guard let b = s as? Bool else { throw ParseError(message: "strict 要是 true 或 false") }
            r.strict = b
        }
        if let m = d["max_actions"] {
            guard let n = m as? Int, n >= 0, n <= 100_000 else { throw ParseError(message: "max_actions 要是 0 到 100000 的整数（0 = 不限）") }
            r.maxActions = n
        }
        if let w = d["window_s"] {
            guard let n = w as? Int, n >= 10, n <= 86_400 else { throw ParseError(message: "window_s 要是 10 到 86400 的整数（秒）") }
            r.windowS = n
        }
        if let t = d["timeout_ms"] {
            guard let n = t as? Int, n > 0, n <= 60_000 else { throw ParseError(message: "timeout_ms 要是 1 到 60000 的整数") }
            r.timeoutMs = n
        }
        return r
    }

    static func clean(_ items: [String]) -> [String] {
        var seen = Set<String>()
        var out: [String] = []
        for raw in items {
            let s = raw.trimmingCharacters(in: .whitespacesAndNewlines)
            if s.isEmpty || seen.contains(s.lowercased()) { continue }
            seen.insert(s.lowercased())
            out.append(s)
        }
        return out
    }

    var json: [String: Any] {
        var d: [String: Any] = ["commands": commands, "block_apps": blockApps, "block_urls": blockURLs, "strict": strict]
        if !exec.isEmpty { d["exec"] = exec }
        if let t = timeoutMs { d["timeout_ms"] = t }
        if let m = maxActions { d["max_actions"] = m }
        if let w = windowS { d["window_s"] = w }
        return d
    }

    var text: String {
        let data = (try? JSONSerialization.data(withJSONObject: json, options: [.prettyPrinted, .sortedKeys])) ?? Data("{}".utf8)
        return String(decoding: data, as: UTF8.self)
    }

    /// `bundle` matches an entry: exactly, or by a trailing ".*" / "*".
    static func matches(_ entry: String, _ bundle: String) -> Bool {
        let e = entry.lowercased(), b = bundle.lowercased()
        if e.hasSuffix("*") { return b.hasPrefix(String(e.dropLast())) }
        return e == b
    }

    func blocksApp(_ bundle: String) -> Bool {
        !bundle.isEmpty && blockApps.contains { Self.matches($0, bundle) }
    }

    /// A link is blocked when it starts with an entry (case-insensitive); an
    /// entry without ":" or "/" is a scheme ("alipay" = "alipay:").
    func blocksURL(_ uri: String) -> String? {
        let u = uri.trimmingCharacters(in: .whitespaces).lowercased()
        for entry in blockURLs {
            let e = entry.lowercased()
            if !e.contains(":") && !e.contains("/") {
                if u.hasPrefix(e + ":") { return entry }
            } else if u.hasPrefix(e) {
                return entry
            }
        }
        return nil
    }

    func blocksCommand(_ command: String) -> Bool {
        commands.contains("*") || commands.contains { $0.caseInsensitiveCompare(command) == .orderedSame }
    }
}

/// The rules in force, kept in the app's own folder (guard.json).
@MainActor final class MuseGuard: ObservableObject {
    static let shared = MuseGuard()

    @Published private(set) var rules = GuardRules()
    /// The file could not be read: everything the rules would check is refused.
    @Published private(set) var problem = ""

    static var file: URL { Bridge.supportDir.appendingPathComponent("guard.json") }

    private init() { load() }

    func load() {
        guard let data = try? Data(contentsOf: Self.file) else { rules = GuardRules(); problem = ""; return }
        do {
            rules = try GuardRules.parse(data)
            problem = ""
        } catch let e as GuardRules.ParseError {
            problem = "guard.json 有误（\(e.message)）：先按规则拒绝所有操作，到「设置 › 拦截规则」改好"
        } catch {
            problem = "guard.json 读不了"
        }
    }

    func save(_ new: GuardRules) {
        var r = new
        r.commands = GuardRules.clean(r.commands)
        r.blockApps = GuardRules.clean(r.blockApps)
        r.blockURLs = GuardRules.clean(r.blockURLs)
        if r.isEmpty && r.exec.isEmpty && !r.strict && r.maxActions == nil && r.windowS == nil {
            try? FileManager.default.removeItem(at: Self.file)
        } else {
            try? Data(r.text.utf8).write(to: Self.file, options: .atomic)
        }
        rules = r
        problem = ""
        _ = EventLog.add("拦截规则已保存：\(r.blockApps.count) 个 App、\(r.blockURLs.count) 个链接、\(r.commands.count) 个命令")
    }

    // MARK: checks (nil = allowed, else the error for Muse)

    /// Commands refused outright (rules.commands), or everything that acts while
    /// the file is broken.
    static func refuseCommand(_ command: String) -> String? {
        let g = shared
        if !g.problem.isEmpty, Accounts.actions.contains(command) || command.hasPrefix("app.") {
            return "blocked by the owner's rules: \(g.problem)"
        }
        if g.rules.blocksCommand(command) {
            return "blocked by the owner's rules (拦截规则): \(command) is not allowed on this \(thisDevice)"
        }
        return nil
    }

    static func refuseApp(_ bundle: String, _ what: String) -> String? {
        guard shared.rules.blocksApp(bundle) else { return nil }
        return "blocked by the owner's rules (拦截规则): \(what) \(bundle) is not allowed"
    }

    static func refuseURL(_ uri: String) -> String? {
        guard let hit = shared.rules.blocksURL(uri) else { return nil }
        return "blocked by the owner's rules (拦截规则): links starting with \(hit) are not allowed"
    }

    /// Touch or type only when the app in front is not blocked. With no blocked
    /// apps nothing is read (no cost).
    static func refuseFront(_ what: String) async -> String? {
        let rules = shared.rules
        if !shared.problem.isEmpty { return "blocked by the owner's rules: \(shared.problem)" }
        guard !rules.blockApps.isEmpty else { return nil }
        if let e = await Commands.ensureInProcess() {
            if rules.strict {
                return "blocked by the owner's rules (拦截规则, strict): cannot tell which app is in front (\(e)), so \(what) is refused"
            }
            return nil
        }
        let front = await Commands.frontmostBundle()
        if rules.blocksApp(front) {
            return "blocked by the owner's rules (拦截规则): \(front) is in front, and Muse may not \(what) in it. Go home first (input.keyboard keys=home)"
        }
        return nil
    }

    func report() -> [String: Any] {
        var r: [String: Any] = ["block_apps": rules.blockApps.count, "block_urls": rules.blockURLs.count,
                                "commands": rules.commands, "strict": rules.strict]
        if !problem.isEmpty { r["problem"] = problem }
        return r
    }
}

// MARK: the bundle id inside an .ipa (to check an install against the rules)

enum IPAInfo {
    /// CFBundleIdentifier of Payload/<name>.app/Info.plist, nil when unreadable.
    static func bundleId(_ file: URL) -> String? {
        guard let data = try? Data(contentsOf: file, options: .alwaysMapped), data.count > 22 else { return nil }
        func u16(_ o: Int) -> Int { o + 2 <= data.count ? Int(data[data.startIndex + o]) | Int(data[data.startIndex + o + 1]) << 8 : 0 }
        func u32(_ o: Int) -> Int { u16(o) | u16(o + 2) << 16 }
        // End of central directory: signature 0x06054b50 within the last 64 KB.
        var eocd = -1
        var i = data.count - 22
        let lowest = max(0, data.count - 65_557)
        while i >= lowest {
            if u32(i) == 0x0605_4b50 { eocd = i; break }
            i -= 1
        }
        guard eocd >= 0 else { return nil }
        let entries = u16(eocd + 10)
        var p = u32(eocd + 16)
        for _ in 0..<entries {
            guard p + 46 <= data.count, u32(p) == 0x0201_4b50 else { return nil }
            let method = u16(p + 10)
            let csize = u32(p + 20)
            let nameLen = u16(p + 28), extraLen = u16(p + 30), commentLen = u16(p + 32)
            let local = u32(p + 42)
            guard p + 46 + nameLen <= data.count else { return nil }
            let name = String(decoding: data[(data.startIndex + p + 46)..<(data.startIndex + p + 46 + nameLen)], as: UTF8.self)
            p += 46 + nameLen + extraLen + commentLen
            let parts = name.split(separator: "/", omittingEmptySubsequences: false)
            guard parts.count == 3, parts[0] == "Payload", parts[1].hasSuffix(".app"), parts[2] == "Info.plist" else { continue }
            guard local + 30 <= data.count, u32(local) == 0x0403_4b50 else { return nil }
            let start = local + 30 + u16(local + 26) + u16(local + 28)
            guard start + csize <= data.count, csize > 0 else { return nil }
            let raw = data[(data.startIndex + start)..<(data.startIndex + start + csize)]
            var plistData: Data?
            if method == 0 {
                plistData = Data(raw)
            } else if method == 8 {
                // Raw DEFLATE, which is what Apple's zlib decoder reads.
                plistData = try? (Data(raw) as NSData).decompressed(using: .zlib) as Data
            }
            guard let pd = plistData,
                  let plist = try? PropertyListSerialization.propertyList(from: pd, format: nil) as? [String: Any] else { return nil }
            return plist["CFBundleIdentifier"] as? String
        }
        return nil
    }
}

// MARK: the editor (设置 › 拦截规则)

struct GuardRulesView: View {
    @ObservedObject var guardian = MuseGuard.shared
    @State private var draft = GuardRules()
    @State private var newApp = ""
    @State private var newURL = ""
    @State private var newCommand = ""
    @State private var rawText = ""
    @State private var note = ""
    @State private var installed: [AppItem] = []
    @State private var loadingApps = false
    @State private var appFilter = ""

    var body: some View {
        List {
            problemSection
            appsSection
            urlsSection
            commandsSection
            saveSection
            jsonSection
        }
        .navigationTitle("拦截规则")
        .onAppear {
            draft = guardian.rules
            rawText = draft.text
        }
        .onChange(of: draft) { _, new in rawText = new.text }
    }


    @ViewBuilder private var problemSection: some View {
        if !guardian.problem.isEmpty {
            Section { Text(guardian.problem).font(.footnote).foregroundStyle(.red) }
        }
    }

    @ViewBuilder private var appsSection: some View {
        Section {
            ForEach(draft.blockApps, id: \.self) { item in Text(item).font(.callout.monospaced()) }
                .onDelete { draft.blockApps.remove(atOffsets: $0) }
            HStack {
                TextField("Bundle ID，如 com.example.bank", text: $newApp)
                    .textInputAutocapitalization(.never).autocorrectionDisabled()
                Button("添加") { add(&draft.blockApps, &newApp) }.disabled(newApp.trimmingCharacters(in: .whitespaces).isEmpty)
            }
            DisclosureGroup("从已安装的 App 里选") {
                if installed.isEmpty {
                    Button(loadingApps ? "读取中…" : "读取 App 列表") { loadApps() }.disabled(loadingApps)
                } else {
                    TextField("搜索", text: $appFilter).textInputAutocapitalization(.never).autocorrectionDisabled()
                    ForEach(filteredApps) { app in
                        Button {
                            if !draft.blockApps.contains(app.id) { draft.blockApps.append(app.id) }
                        } label: {
                            HStack {
                                VStack(alignment: .leading) {
                                    Text(app.label)
                                    Text(app.id).font(.caption.monospaced()).foregroundStyle(.secondary)
                                }
                                Spacer()
                                if draft.blockApps.contains(app.id) { Image(systemName: "checkmark") }
                            }
                        }
                    }
                }
            }
        } header: {
            Text("禁止的 App")
        } footer: {
            Text("Muse 不能打开、安装、卸载这些 App，它们在前台时也不能点按和打字（Home、锁屏、音量键仍可用）。结尾写 * 匹配一组，如 com.example.*。")
        }
    }

    @ViewBuilder private var urlsSection: some View {
        Section {
            ForEach(draft.blockURLs, id: \.self) { item in Text(item).font(.callout.monospaced()) }
                .onDelete { draft.blockURLs.remove(atOffsets: $0) }
            HStack {
                TextField("链接开头，如 alipay: 或 https://pay.", text: $newURL)
                    .textInputAutocapitalization(.never).autocorrectionDisabled().keyboardType(.URL)
                Button("添加") { add(&draft.blockURLs, &newURL) }.disabled(newURL.trimmingCharacters(in: .whitespaces).isEmpty)
            }
        } header: {
            Text("禁止的链接")
        } footer: {
            Text("以这些开头的链接不让 Muse 打开（不分大小写）。只写协议名（如 alipay）表示这个协议的所有链接。")
        }
    }

    @ViewBuilder private var commandsSection: some View {
        Section {
            ForEach(draft.commands, id: \.self) { item in Text(item).font(.callout.monospaced()) }
                .onDelete { draft.commands.remove(atOffsets: $0) }
            HStack {
                TextField("命令名，如 app.uninstall；* 表示全部", text: $newCommand)
                    .textInputAutocapitalization(.never).autocorrectionDisabled()
                Button("添加") { add(&draft.commands, &newCommand) }.disabled(newCommand.trimmingCharacters(in: .whitespaces).isEmpty)
            }
            Toggle("读不到前台 App 时也拒绝点按和打字", isOn: $draft.strict)
        } header: {
            Text("禁止的命令")
        } footer: {
            Text("列出的命令一律拒绝（例如 app.install、app.uninstall、location.set）。格式和电脑版 guard.json 相同，但 \(thisDevice) 不能运行检查程序，所以列出即拒绝。")
        }
    }

    @ViewBuilder private var saveSection: some View {
        Section {
            Button("保存") { save() }.buttonStyle(.borderedProminent)
            if !note.isEmpty { Text(note).font(.footnote).foregroundStyle(.secondary) }
        }
    }

    @ViewBuilder private var jsonSection: some View {
        Section {
            TextEditor(text: $rawText)
                .font(.caption.monospaced())
                .frame(minHeight: 140)
                .textInputAutocapitalization(.never).autocorrectionDisabled()
            HStack {
                Button("用这段 JSON") { applyRaw() }
                Spacer()
                Button("复制") { UIPasteboard.general.string = draft.text }
            }
        } header: {
            Text("JSON（guard.json）")
        } footer: {
            Text("可以粘贴电脑版的 guard.json（exec、timeout_ms 会保留但不用）。点「用这段 JSON」后再点「保存」。")
        }
    }

    struct AppItem: Identifiable {
        let id: String      // bundle id
        let label: String
    }

    private var filteredApps: [AppItem] {
        let q = appFilter.trimmingCharacters(in: .whitespaces).lowercased()
        if q.isEmpty { return installed }
        return installed.filter { $0.id.lowercased().contains(q) || $0.label.lowercased().contains(q) }
    }

    private func add(_ list: inout [String], _ field: inout String) {
        let v = field.trimmingCharacters(in: .whitespacesAndNewlines)
        if !v.isEmpty, !list.contains(where: { $0.caseInsensitiveCompare(v) == .orderedSame }) { list.append(v) }
        field = ""
    }

    private func save() {
        guardian.save(draft)
        draft = guardian.rules
        note = draft.isEmpty ? "已保存：没有规则，Muse 的命令都照常执行" : "已保存，立即生效"
    }

    private func applyRaw() {
        do {
            draft = try GuardRules.parse(Data(rawText.utf8))
            note = "已读入，点「保存」生效"
        } catch let e as GuardRules.ParseError {
            note = "JSON 有误：\(e.message)"
        } catch {
            note = "JSON 有误"
        }
    }

    private func loadApps() {
        loadingApps = true
        Task { @MainActor in
            let (apps, err) = await Commands.appsWithLabels(all: false)
            loadingApps = false
            if let err {
                note = "读不到 App 列表：\(err["error"] as? String ?? "?")（先在首页连接开发者服务）"
                return
            }
            var list: [AppItem] = []
            for a in apps {
                guard let b = a["bundle_id"] as? String else { continue }
                let label = (a["label"] as? String) ?? (a["name"] as? String) ?? b
                list.append(AppItem(id: b, label: label))
            }
            installed = list.sorted { $0.label.localizedCompare($1.label) == .orderedAscending }
        }
    }
}
