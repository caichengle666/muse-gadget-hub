// Portions translated from the Muse Gadget SDK (linux/src/musegadget/muse_api.py and link_client.py, commit 6a1630e),
// Copyright (c) Meta Platforms, Inc. and affiliates. Licensed under the Apache License, Version 2.0.
// Adapted from MuseDive for iPhone's MuseBridge.swift (Copyright 2026 notef, Apache-2.0) for
// muse-gadget-hub: pairing kept in a file (imported from the hub's 导出配对), no voice or board.
// See ios/NOTICE.

import CryptoKit
import Foundation

/// "iPad" on an iPad, "iPhone" on an iPhone: the word every user-facing text uses
/// for this device (MuseLink.isPad, by the model identifier; readable off any thread).
let thisDevice: String = MuseLink.isPad ? "iPad" : "iPhone"

/// The iPhone as a Muse gadget: VM lookup, token refresh, Noise XX WebSocket,
/// link.register, link.invoke -> link.result, and /fs/upload for screenshots.
@MainActor
final class MuseLink: ObservableObject {
    /// The account this link belongs to (its folder under accounts/, its Keychain items).
    let account: String
    @Published private(set) var paired = false
    @Published private(set) var connected = false
    @Published private(set) var status = "未导入配对" {
        didSet { if status != oldValue { EventLog.add("Muse[\(account)]：\(status)") } }
    }
    @Published private(set) var lastCommand = ""
    /// The Muse's own name, as its VM said (/api/gadget/me); kept in muse.json.
    @Published private(set) var museName = ""
    /// Muse removed this device (link.unpaired) and the pairing was dropped here.
    var onUnpaired: (@MainActor (String) -> Void)?

    /// Runs a command Muse invoked; returns the link.result body ("ok", "payload" / "error").
    var onInvoke: (@MainActor (_ command: String, _ params: [String: Any]) async -> [String: Any])?

    private(set) var record: MusePairingRecord?
    private var runTask: Task<Void, Never>?
    /// Recent link.invoke ids and their results, kept across sessions: Muse sends an
    /// invoke again with the same id when its result got lost, and that must not run twice.
    private let invokeCache = InvokeCache()
    /// Token refreshes Muse refused (401) in a row, and when the first of them was.
    private var refusedRefreshes = 0
    private var firstRefusal = Date.distantPast
    private(set) var activeSession: LinkSession?
    static let userAgent = "musegadget-ios/0.1.9"
    /// The version Muse shows for this device: the app's own (Info.plist).
    static let appVersion: String = {
        let v = Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String
        return v ?? "0.0.0"
    }()
    /// The hardware model identifier, e.g. "iPad14,3" or "iPhone16,2" (uname machine;
    /// the simulator's is in SIMULATOR_MODEL_IDENTIFIER).
    nonisolated static let modelIdentifier: String = {
        if let sim = ProcessInfo.processInfo.environment["SIMULATOR_MODEL_IDENTIFIER"], !sim.isEmpty { return sim }
        var info = utsname()
        uname(&info)
        let raw = withUnsafeBytes(of: &info.machine) { Data($0) }
        return String(decoding: raw.prefix { $0 != 0 }, as: UTF8.self)
    }()
    /// An iPad by its model identifier: read off any thread (UIDevice's idiom is main-actor
    /// only, and this name is used from background work too); same answer as the idiom
    /// for this app, which runs natively on iPad.
    nonisolated static let isPad: Bool = modelIdentifier.hasPrefix("iPad")
    /// "Muse Gadget iPad" on an iPad, "Muse Gadget iPhone" on an iPhone (the name Muse shows).
    nonisolated static let displayName: String = isPad ? "Muse Gadget iPad" : "Muse Gadget iPhone"
    nonisolated static let systemVersion: String = {
        let v = ProcessInfo.processInfo.operatingSystemVersion
        return "\(isPad ? "iPadOS" : "iOS") \(v.majorVersion).\(v.minorVersion).\(v.patchVersion)"
    }()
    /// The platform link.register reports: "ios". Muse's server may accept only the
    /// desktop names; a registration it refuses as an invalid platform is retried once
    /// with "linux", and that choice is kept (UserDefaults muse_register_platform)
    /// so later connections go straight to it. Deleting the app's data resets it.
    static let platformKey = "muse_register_platform"
    static var registerPlatform: String {
        UserDefaults.standard.string(forKey: platformKey) ?? "ios"
    }

    /// Whether a link.register error reads like Muse refusing the platform value.
    nonisolated static func platformRejected(_ error: Any?) -> Bool {
        let text = String(describing: error ?? "").lowercased()
        return text.contains("platform")
    }

    /// API requests, through the owner's proxy when one is set (a new session
    /// when the proxy setting changes).
    private var httpSession: URLSession?
    private var httpProxy = ""
    private var http: URLSession {
        let proxy = MuseProxy.text
        if let s = httpSession, httpProxy == proxy { return s }
        httpSession?.finishTasksAndInvalidate()
        let cfg = URLSessionConfiguration.ephemeral
        cfg.timeoutIntervalForRequest = 15
        cfg.timeoutIntervalForResource = 25
        cfg.httpShouldSetCookies = false
        cfg.requestCachePolicy = .reloadIgnoringLocalCacheData
        cfg.urlCache = nil
        MuseProxy.apply(cfg)
        let s = URLSession(configuration: cfg)
        httpSession = s
        httpProxy = proxy
        return s
    }

    private var dir: URL { Accounts.dir(account) }
    private var pairingFile: URL { dir.appendingPathComponent("pairing.json") }
    /// Journal of a token refresh under way (hash of its refresh token and when it went),
    /// so one cut short (network drop, app killed) is not sent again at once.
    private var rotationFile: URL { dir.appendingPathComponent("rotation.json") }
    private var museFile: URL { dir.appendingPathComponent("muse.json") }
    /// The server takes a refresh token one rotation behind, never two: after a refresh
    /// that got no answer, wait this long before the same token goes again.
    static let tokenRetry: TimeInterval = 300

    init(account: String) {
        self.account = account
        if let data = try? Data(contentsOf: pairingFile),
           let parsed = try? JSONDecoder().decode(MusePairingRecord.self, from: data) {
            record = parsed
            paired = true
            status = "已配对（未连接）"
        }
        if let data = try? Data(contentsOf: museFile),
           let obj = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any],
           let name = obj["muse_name"] as? String {
            museName = Self.cleanName(name)
        }
    }

    nonisolated static func cleanName(_ raw: String) -> String {
        String(String(raw.unicodeScalars.filter { $0.value >= 32 && $0.value != 127 }).trimmingCharacters(in: .whitespaces).prefix(64))
    }

    /// The pairing as a file for another device (the hubs' pairing.json), newest tokens.
    func exportText() -> String? {
        guard var rec = record else { return nil }
        if rec.access_token_saved_at == nil { rec.access_token_saved_at = Date().timeIntervalSince1970 }
        let enc = JSONEncoder()
        enc.outputFormatting = [.prettyPrinted, .sortedKeys, .withoutEscapingSlashes]
        guard let data = try? enc.encode(rec) else { return nil }
        return String(decoding: data, as: UTF8.self) + "\n"
    }

    // MARK: pairing (pairing.json exported by the PC or Android hub)

    /// Text that is a pairing.json (from a hub's 导出配对, or this app's), parsed.
    nonisolated static func parse(_ text: String) -> MusePairingRecord? {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines.union(CharacterSet(charactersIn: "\u{feff}")))
        guard let data = trimmed.data(using: .utf8),
              let parsed = try? JSONDecoder().decode(MusePairingRecord.self, from: data),
              !parsed.node_id.isEmpty, !parsed.access_token.isEmpty, !parsed.refresh_token.isEmpty else { return nil }
        return parsed
    }

    static let olderTokens = "这台 \(thisDevice) 上这个配对的令牌更新，导入旧文件会让它失效"
    static let otherPairing = "这个账号已经有另一份配对；要换，先「忘记配对」或换一个账号名"

    /// nil when imported, else why not. `force`: take it even when the tokens here are newer
    /// (the owner chose to); `replace`: take another pairing over this one (a new Bluetooth pairing).
    func importPairing(_ text: String, force: Bool = false, replace: Bool = false) -> String? {
        guard var parsed = Self.parse(text) else {
            return "不是配对文件（要电脑或安卓「导出配对」得到的 pairing.json）"
        }
        if let current = record, !replace {
            if current.node_id != parsed.node_id { return Self.otherPairing }
            if !force, (current.access_token_saved_at ?? 0) > (parsed.access_token_saved_at ?? 0) {
                return Self.olderTokens
            }
        }
        if parsed.access_token_saved_at == nil { parsed.access_token_saved_at = Date().timeIntervalSince1970 }
        let otherOwner = record.map { $0.node_id != parsed.node_id } ?? true
        guard save(parsed) else { return "保存失败" }
        try? FileManager.default.removeItem(at: rotationFile)
        if otherOwner {
            // Another pairing (maybe another Muse): its old inbox chat and name are stray.
            try? FileManager.default.removeItem(at: dir.appendingPathComponent("inbox.json"))
            try? FileManager.default.removeItem(at: museFile)
            museName = ""
        }
        disconnect()
        record = parsed
        paired = true
        status = "已配对（未连接）"
        return nil
    }

    /// A pairing made here over Bluetooth (MuseBLEPeripheral).
    func importRecord(_ parsed: MusePairingRecord) -> String? {
        guard let data = try? JSONEncoder().encode(parsed), let text = String(data: data, encoding: .utf8) else {
            return "保存失败"
        }
        return importPairing(text, force: true, replace: true)
    }

    /// Drop this account's pairing here (its SDK token stays): files and Keychain.
    func forget() {
        disconnect()
        for name in ["pairing.json", "rotation.json", "muse.json", "inbox.json"] {
            try? FileManager.default.removeItem(at: dir.appendingPathComponent(name))
        }
        AccountVault.remove(account, "pairing.json")
        museName = ""
        record = nil
        paired = false
        status = "未导入配对"
    }

    @discardableResult
    private func save(_ value: MusePairingRecord) -> Bool {
        guard let data = try? JSONEncoder().encode(value) else { return false }
        AccountVault.write(account, "pairing.json", data)
        do {
            try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
            try data.write(to: pairingFile, options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication])
            return true
        } catch {
            return false
        }
    }

    // MARK: connection

    func connect() {
        guard paired, runTask == nil else { return }
        runTask = Task { [weak self] in await self?.connectionLoop() }
    }

    func disconnect() {
        runTask?.cancel()
        runTask = nil
        activeSession?.close()
        activeSession = nil
        connected = false
        if paired { status = "已配对（未连接）" }
    }

    func uploadFile(path: String, data: Data, filename: String, mimeType: String) async -> Bool {
        guard let session = activeSession else { return false }
        return await session.uploadFile(path: path, data: data, filename: filename, mimeType: mimeType)
    }

    private func connectionLoop() async {
        var backoff: Double = 2
        while !Task.isCancelled {
            guard var current = record else {
                status = "未导入配对"
                connected = false
                runTask = nil
                return
            }
            status = "查找 Muse VM…"
            let (vms, httpStatus) = await fetchVMs(for: current)
            if Task.isCancelled { break }
            if httpStatus == 401 {
                if let wait = rotationHold(for: current) {
                    status = "上次刷新令牌没收到回答，\(Int(wait / 60) + 1) 分钟后再试"
                    connected = false
                    try? await Task.sleep(nanoseconds: UInt64(wait * 1e9))
                    continue
                }
                status = "刷新令牌…"
                switch await refreshToken(for: current) {
                case .rotated(let newAccess, let newRefresh):
                    current.access_token = newAccess
                    current.refresh_token = newRefresh
                    current.access_token_saved_at = Date().timeIntervalSince1970
                    record = current
                    refusedRefreshes = 0
                    if !save(current) { EventLog.add("新令牌没保存成功，先用内存里的") }
                    endRotation()
                    continue
                case .refused:
                    // One refusal can be a server hiccup: give up only after 3 in a row over 10 min.
                    if refusedRefreshes == 0 { firstRefusal = Date() }
                    refusedRefreshes += 1
                    if refusedRefreshes >= 3 && Date().timeIntervalSince(firstRefusal) >= 600 {
                        status = "令牌失效，请重新导入配对"
                        connected = false
                        break
                    }
                    status = "令牌被拒（第 \(refusedRefreshes) 次），稍后重试"
                    connected = false
                    try? await Task.sleep(nanoseconds: UInt64(Self.tokenRetry * 1e9))
                    continue
                case .unanswered:
                    status = "刷新令牌没收到回答，5 分钟后再试"
                    connected = false
                    try? await Task.sleep(nanoseconds: UInt64(Self.tokenRetry * 1e9))
                    continue
                case .notUsed:
                    status = "刷新令牌失败（网络），稍后重试"
                    connected = false
                    try? await Task.sleep(nanoseconds: UInt64(backoff * 1e9))
                    backoff = min(backoff * 2, 30)
                    continue
                }
                break
            }
            guard let selected = MuseVMSelector.select(from: vms, preferred: current.preferred_vm_id) else {
                status = "连不上 Muse VM（\(httpStatus.map { "HTTP \($0)" } ?? "网络")），稍后重试"
                connected = false
                try? await Task.sleep(nanoseconds: UInt64(backoff * 1e9))
                backoff = min(backoff * 2, 30)
                continue
            }
            status = "连接 Muse…"
            let session = LinkSession(
                noiseHost: MuseServerHosts.noiseHost(current.noise_host),
                vmId: selected.sessionId,
                vmAuthToken: selected.vm.vmAuthToken,
                nodeId: current.node_id,
                commands: Commands.specs,
                guide: Commands.guide,
                invokeCache: invokeCache,
                onRegistered: { [weak self] in
                    self?.connected = true
                    self?.status = "已连接 Muse，等待指令"
                    Task { @MainActor [weak self] in await self?.readMuseName() }
                },
                onInvoke: { [weak self] command, params in
                    guard let self else { return ["ok": false, "error": "session closed"] }
                    self.lastCommand = command
                    EventLog.add("Muse 指令：\(command)")
                    if let handler = self.onInvoke {
                        let r = await handler(command, params)
                        if (r["ok"] as? Bool) != true {
                            EventLog.add("  \(command) 失败：\(String(describing: r["error"] ?? r["reason"] ?? "?").prefix(160))")
                        }
                        return r
                    }
                    return ["ok": false, "error": "no command handler"]
                }
            )
            activeSession = session
            let outcome = await session.run()
            activeSession = nil
            connected = false
            if Task.isCancelled { break }
            switch outcome {
            case .registered:
                backoff = 2
                status = "连接断开，重连中…"
                try? await Task.sleep(nanoseconds: 1_000_000_000)
            case .unpaired:
                forget()
                status = "Muse 已移除这台设备"
                runTask = nil
                onUnpaired?(account)
                return
            case .platformRejected:
                UserDefaults.standard.set("linux", forKey: MuseLink.platformKey)
                EventLog.add("Muse 不接受 platform=ios，改用 linux 重新注册（已记住）")
                status = "重新注册…"
            case .authRejected:
                backoff = 2
                status = "重新登录…"
            case .forbidden:
                status = "Muse 拒绝连接，稍后重试"
                try? await Task.sleep(nanoseconds: UInt64(backoff * 1e9))
                backoff = min(backoff * 2, 30)
            case .closed(let reason):
                status = "断开（\(reason)），重连中…"
                try? await Task.sleep(nanoseconds: UInt64(backoff * 1e9))
                backoff = min(backoff * 2, 30)
            }
        }
        runTask = nil
    }

    // MARK: chat (messages between accounts) and the Muse's name

    /// Post `message` to this account's Muse as a chat message from this device (the hubs'
    /// LinkSession.send_chat): nil when Muse took it, else why not.
    func sendChat(_ message: String, chat: String?) async -> String? {
        guard let session = activeSession, connected, let rec = record else { return "not connected" }
        var body: [String: Any] = ["message": message, "output_modality": "text", "device_id": rec.node_id]
        if let chat, !chat.isEmpty { body["session_id"] = chat }
        guard let data = try? JSONSerialization.data(withJSONObject: body) else { return "could not encode the message" }
        let (code, _) = await session.request(method: "POST", path: "/chat/stream", body: data, service: .daemon,
                                              headers: [MuseHeader(key: "content-type", value: "application/json")],
                                              timeout: 30)
        if (200..<300).contains(code) { return nil }
        return code == 0 ? "notify failed: no answer from Muse" : "notify failed: Muse answered HTTP \(code)"
    }

    /// Ask the VM what this Muse is called (shown instead of the account id), once per session.
    private func readMuseName() async {
        guard let session = activeSession else { return }
        let (code, data) = await session.request(method: "GET", path: "/api/gadget/me", body: Data(), service: .gadget,
                                                 headers: [], timeout: 20)
        guard (200..<300).contains(code),
              let obj = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] else { return }
        let result = (obj["result"] as? [String: Any]) ?? obj
        guard let raw = result["muse_name"] as? String else { return }
        let name = Self.cleanName(raw)
        guard !name.isEmpty, name != museName else { return }
        museName = name
        if let d = try? JSONSerialization.data(withJSONObject: ["muse_name": name]) {
            try? d.write(to: museFile, options: .atomic)
        }
    }

    // MARK: Muse REST API

    func fetchVMs(for rec: MusePairingRecord) async -> ([MuseVM], Int?) {
        let root = MuseServerHosts.apiConnectRoot(MuseServerHosts.apiRoot(rec.api_url_v2))
        guard let url = URL(string: root + "/fetch_vms") else { return ([], nil) }
        var req = URLRequest(url: url)
        req.httpMethod = "GET"
        req.setValue("Bearer \(rec.access_token)", forHTTPHeaderField: "Authorization")
        req.setValue("1.0.0", forHTTPHeaderField: "X-API-Version")
        req.setValue(Self.userAgent, forHTTPHeaderField: "User-Agent")
        do {
            let (data, resp) = try await http.data(for: req)
            let code = (resp as? HTTPURLResponse)?.statusCode
            guard code == 200,
                  let json = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any],
                  let list = json["vm_list"] as? [[String: Any]] else {
                return ([], code)
            }
            let vms: [MuseVM] = list.compactMap { entry in
                let vmURL = (entry["vm_ws_url"] as? String) ?? (entry["vm_url"] as? String) ?? ""
                let token = (entry["vm_auth_token"] as? String) ?? ""
                guard !vmURL.isEmpty, !token.isEmpty else { return nil }
                return MuseVM(vmId: (entry["vm_id"] as? String) ?? "", vmName: (entry["vm_name"] as? String) ?? "",
                              vmURL: vmURL, vmAuthToken: token, isDefault: (entry["default"] as? Bool) ?? false)
            }
            return (vms, code)
        } catch {
            return ([], nil)
        }
    }

    enum Refresh {
        case rotated(accessToken: String, refreshToken: String)
        case refused        // 401: Muse refused this refresh token
        case unanswered     // it may have rotated the pair with no answer kept: wait before sending it again
        case notUsed        // never reached Muse whole, or Muse says it did not use it
    }

    /// Failures before the request could reach Muse: the refresh token was not used.
    private static let neverSent: [URLError.Code] = [
        .cannotFindHost, .cannotConnectToHost, .dnsLookupFailed, .notConnectedToInternet,
        .secureConnectionFailed, .serverCertificateUntrusted, .appTransportSecurityRequiresSecureConnection,
    ]

    private func refreshToken(for rec: MusePairingRecord) async -> Refresh {
        let root = MuseServerHosts.apiConnectRoot(MuseServerHosts.apiRoot(rec.api_url_v2))
        guard let url = URL(string: root + "/device_token/refresh") else { return .notUsed }
        let rawRefresh = rec.refresh_token.split(separator: ":").last.map(String.init) ?? rec.refresh_token
        var body: [String: Any] = ["device_id": rec.node_id]
        if let token = rec.sdk_token, !token.isEmpty { body["sdk_token"] = token }
        else if let token = Accounts.sdkToken(account) { body["sdk_token"] = token }
        guard let bodyData = try? JSONSerialization.data(withJSONObject: body) else { return .notUsed }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.httpBody = bodyData
        req.setValue("Bearer hatch_refresh:\(rawRefresh)", forHTTPHeaderField: "Authorization")
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.setValue(Self.userAgent, forHTTPHeaderField: "User-Agent")
        beginRotation(for: rec)
        let data: Data
        let code: Int
        do {
            let (d, resp) = try await http.data(for: req)
            data = d
            code = (resp as? HTTPURLResponse)?.statusCode ?? 0
        } catch {
            if let urlError = error as? URLError, Self.neverSent.contains(urlError.code) {
                endRotation()   // it never reached Muse: the token can go again
                return .notUsed
            }
            return .unanswered
        }
        if code == 401 { endRotation(); return .refused }
        if code != 200 {
            if (300..<500).contains(code) || code == 503 { endRotation(); return .notUsed }
            return .unanswered
        }
        guard var obj = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] else { return .unanswered }
        if let payload = obj["payload"] as? [String: Any] { obj = payload }
        guard let access = obj["access_token"] as? String, !access.isEmpty,
              let refresh = obj["refresh_token"] as? String, !refresh.isEmpty else { return .unanswered }
        return .rotated(accessToken: access, refreshToken: refresh)
    }

    // MARK: token rotation journal

    private static func tokenHash(_ token: String) -> String {
        SHA256.hash(data: Data(token.utf8)).prefix(16).map { String(format: "%02x", $0) }.joined()
    }

    private func beginRotation(for rec: MusePairingRecord) {
        let journal: [String: Any] = ["refresh_token_hash": Self.tokenHash(rec.refresh_token),
                                      "started_at": Date().timeIntervalSince1970]
        if let data = try? JSONSerialization.data(withJSONObject: journal) {
            try? data.write(to: rotationFile, options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication])
        }
    }

    private func endRotation() {
        try? FileManager.default.removeItem(at: rotationFile)
    }

    /// How long to wait before this pairing's refresh token may go again: a refresh of it
    /// that got no answer (or was cut short by the app being killed) less than tokenRetry ago.
    private func rotationHold(for rec: MusePairingRecord) -> TimeInterval? {
        guard let data = try? Data(contentsOf: rotationFile),
              let journal = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any],
              (journal["refresh_token_hash"] as? String) == Self.tokenHash(rec.refresh_token),
              let started = journal["started_at"] as? Double else { return nil }
        let left = Self.tokenRetry - (Date().timeIntervalSince1970 - started)
        return left > 0 ? left : nil
    }
}

// MARK: - One Noise WebSocket session

@MainActor
final class LinkSession {
    enum Outcome {
        case registered      // was online, then the socket closed
        case closed(String)
        case authRejected
        case forbidden
        case unpaired
        case platformRejected    // link.register refused "ios": connect again as "linux"
    }

    private let noiseHost: String
    private let vmId: String
    private let vmAuthToken: String
    private let nodeId: String
    private let commands: [String: Any]
    private let guide: String
    private let onRegistered: @MainActor () -> Void
    private let onInvoke: @MainActor (String, [String: Any]) async -> [String: Any]
    private let invokeCache: InvokeCache

    private var ws: URLSessionWebSocketTask?
    private var platform = "ios"       // what this session's link.register sent
    private var transport: MuseNoiseTransport?
    private var controlStreamId: Int64 = 0
    private var registerId = ""
    private var registered = false
    private var controlDecoder = MuseControlDecoder()
    private var pingTask: Task<Void, Never>?
    private var lastSend = Date()

    private final class Response {
        let waiter: CheckedContinuation<(Int32, Data), Never>
        var status: Int32 = 0
        var data = Data()
        var timer: Task<Void, Never>?
        init(_ waiter: CheckedContinuation<(Int32, Data), Never>) { self.waiter = waiter }
    }
    private var responses = [Int64: Response]()

    init(noiseHost: String, vmId: String, vmAuthToken: String, nodeId: String,
         commands: [String: Any], guide: String, invokeCache: InvokeCache,
         onRegistered: @escaping @MainActor () -> Void,
         onInvoke: @escaping @MainActor (String, [String: Any]) async -> [String: Any]) {
        self.invokeCache = invokeCache
        self.noiseHost = noiseHost
        self.vmId = vmId
        self.vmAuthToken = vmAuthToken
        self.nodeId = nodeId
        self.commands = commands
        self.guide = guide
        self.onRegistered = onRegistered
        self.onInvoke = onInvoke
    }

    func close() {
        pingTask?.cancel()
        pingTask = nil
        ws?.cancel(with: .normalClosure, reason: nil)
        ws = nil
        for id in Array(responses.keys) { finish(id, failed: true) }
    }

    func run() async -> Outcome {
        defer { close() }
        var comps = URLComponents()
        comps.scheme = "wss"
        let target = MuseServerHosts.noiseConnect(noiseHost)
        comps.host = target.host
        comps.port = target.port
        comps.path = "/v1/noise"
        comps.queryItems = [URLQueryItem(name: "vm_id", value: vmId)]
        guard let url = comps.url else { return .closed("bad url") }
        var req = URLRequest(url: url)
        req.setValue("Bearer \(vmAuthToken)", forHTTPHeaderField: "Authorization")
        req.setValue(MuseLink.userAgent, forHTTPHeaderField: "User-Agent")
        let cfg = URLSessionConfiguration.ephemeral
        cfg.timeoutIntervalForRequest = 20
        MuseProxy.apply(cfg)
        let task = URLSession(configuration: cfg).webSocketTask(with: req)
        task.maximumMessageSize = 4 * 1024 * 1024
        ws = task
        task.resume()

        let initiator = MuseNoiseXXInitiator()
        do {
            try initiator.initialize()
            try await task.send(.data(try initiator.writeMessage1()))
            _ = try initiator.readMessage2(try await receiveBinary(task))
            try await task.send(.data(try initiator.writeMessage3()))
            let (sendState, recvState) = try initiator.split()
            transport = MuseNoiseTransport(send: sendState, recv: recvState)
        } catch {
            let status = (task.response as? HTTPURLResponse)?.statusCode
            if status == 401 { return .authRejected }
            if status == 403 { return .forbidden }
            return .closed("handshake: \(status.map { "HTTP \($0) " } ?? "")\(error.localizedDescription)")
        }

        do {
            guard let transport else { return .closed("no transport") }
            let opened = try transport.startStreamRequest(method: "POST", path: "/api/gadget/control", service: .gadget)
            controlStreamId = opened.streamId
            for frame in opened.frames { try await task.send(.data(frame)) }
            registerId = UUID().uuidString.lowercased()
            platform = MuseLink.registerPlatform
            try await sendControl([
                "type": "req",
                "id": registerId,
                "method": "link.register",
                "params": [
                    "node_id": nodeId,
                    "display_name": MuseLink.displayName,
                    "platform": platform,
                    "version": MuseLink.appVersion,
                    "device_family": "gadget",
                    "model_id": "musegadget-iphone",
                    "metadata": ["model_name": MuseLink.displayName, "model_identifier": MuseLink.modelIdentifier,
                                 "system_version": MuseLink.systemVersion],
                    "is_wakeup_supported": false,
                    "commands_v2": commands,
                ] as [String: Any],
            ])
        } catch {
            return .closed("register: \(error.localizedDescription)")
        }

        // WebSocket pings every 20 s (direct connection, as MuseDive does).
        pingTask = Task { [weak task] in
            while !Task.isCancelled {
                try? await Task.sleep(nanoseconds: 20_000_000_000)
                guard !Task.isCancelled, let task else { return }
                task.sendPing { _ in }
            }
        }

        while !Task.isCancelled {
            let raw: Data
            do { raw = try await receiveBinary(task) } catch { return registered ? .registered : .closed(error.localizedDescription) }
            guard let transport else { return .closed("no transport") }
            let frame: MuseServiceFrame?
            do { frame = try transport.decryptFrame(raw) } catch { return .closed("decrypt: \(error.localizedDescription)") }
            guard let frame else { continue }
            if frame.streamId != controlStreamId {
                auxiliary(frame)
                continue
            }
            switch frame.payload {
            case .reset(let r):
                return .closed("stream reset: \(r.reason)")
            case .response(let resp):
                if !(200..<300).contains(resp.status) {
                    return resp.status == 403 ? .forbidden : .closed("control HTTP \(resp.status)")
                }
                if let outcome = try? processControl(resp.body) { return outcome }
                if resp.endBody { return .closed("control ended") }
            case .bodyChunk(let chunk):
                if let outcome = try? processControl(chunk.data) { return outcome }
                if chunk.endBody { return .closed("control ended") }
            case .request, nil:
                break
            }
        }
        return .closed("cancelled")
    }

    func uploadFile(path: String, data: Data, filename: String, mimeType: String) async -> Bool {
        guard let ws, let transport else { return false }
        let boundary = "musegadget-\(UUID().uuidString.replacingOccurrences(of: "-", with: ""))"
        var body = Data(capacity: data.count + 1024)
        func field(_ name: String, _ value: String) {
            body.append(Data("--\(boundary)\r\nContent-Disposition: form-data; name=\"\(name)\"\r\n\r\n\(value)\r\n".utf8))
        }
        field("path", path)
        field("overwrite", "true")
        field("create_parent", "true")
        body.append(Data("--\(boundary)\r\nContent-Disposition: form-data; name=\"file\"; filename=\"\(filename)\"\r\nContent-Type: \(mimeType)\r\n\r\n".utf8))
        body.append(data)
        body.append(Data("\r\n--\(boundary)--\r\n".utf8))
        let headers = [MuseHeader(key: "content-type", value: "multipart/form-data; boundary=\(boundary)")]
        do {
            let sent = try transport.encryptHttpRequest(method: "POST", path: "/fs/upload", body: body, service: .daemon, headers: headers)
            let result = await exchange(sent, over: ws, timeout: 15)
            return (200..<300).contains(result.0)
        } catch {
            return false
        }
    }

    /// One small request on this session (any service); (0, empty) when it failed or timed out.
    /// A request whose 2xx status came but whose body was still running at the timeout
    /// (a chat reply streaming) counts as answered.
    func request(method: String, path: String, body: Data, service: MuseServiceType,
                 headers: [MuseHeader], timeout: Double) async -> (Int32, Data) {
        guard let ws, let transport else { return (0, Data()) }
        let all = headers + [MuseHeader(key: "x-request-id", value: UUID().uuidString.lowercased()),
                             MuseHeader(key: "x-app-id", value: "musegadget")]
        do {
            let sent = try transport.encryptHttpRequest(method: method, path: path, body: body, service: service, headers: all)
            return await exchange(sent, over: ws, timeout: timeout)
        } catch {
            return (0, Data())
        }
    }

    private func exchange(_ request: (streamId: Int64, frames: [Data]), over socket: URLSessionWebSocketTask,
                          timeout: Double) async -> (Int32, Data) {
        let id = request.streamId
        return await withCheckedContinuation { waiter in
            let response = Response(waiter)
            responses[id] = response
            Task { @MainActor [weak self] in
                do {
                    for frame in request.frames { try await socket.send(.data(frame)) }
                    self?.lastSend = Date()
                } catch {
                    self?.finish(id, failed: true)
                    return
                }
                guard self?.responses[id] === response else { return }
                response.timer = Task { @MainActor [weak self] in
                    try? await Task.sleep(nanoseconds: UInt64(timeout * 1e9))
                    self?.finish(id, failed: true, timedOut: true)
                }
            }
        }
    }

    private func finish(_ id: Int64, failed: Bool = false, timedOut: Bool = false) {
        guard let response = responses.removeValue(forKey: id) else { return }
        response.timer?.cancel()
        let answered = timedOut && (200..<300).contains(response.status)
        response.waiter.resume(returning: failed && !answered ? (0, Data()) : (response.status, response.data))
    }

    private func auxiliary(_ frame: MuseServiceFrame) {
        let sid = frame.streamId
        guard let response = responses[sid] else { return }
        switch frame.payload {
        case .response(let resp):
            response.status = resp.status
            response.data.append(resp.body)
            if resp.endBody { finish(sid) }
        case .bodyChunk(let chunk):
            response.data.append(chunk.data)
            if chunk.endBody { finish(sid) }
        case .reset:
            finish(sid, failed: true)
        case .request, nil:
            break
        }
    }

    private func processControl(_ data: Data) throws -> Outcome? {
        for msg in try controlDecoder.feed(data) {
            if let id = msg["id"] as? String, id == registerId, msg["method"] == nil {
                if msg["error"] != nil || (msg["ok"] as? Bool) == false {
                    if platform == "ios" && MuseLink.platformRejected(msg["error"]) { return .platformRejected }
                    return .forbidden
                }
                registered = true
                onRegistered()
                continue
            }
            if let event = msg["event"] as? String, event == "link.unpaired" || event == "node.unpaired" {
                return .unpaired
            }
            if (msg["method"] as? String) == "link.invoke" { invoke(msg) }
        }
        return nil
    }

    private func invoke(_ message: [String: Any]) {
        guard let invokeId = message["id"] as? String, !invokeId.isEmpty else { return }
        guard let command = message["command"] as? String else {
            Task { try? await sendControl(["method": "link.result", "id": invokeId, "ok": false, "error": "command must be a string"]) }
            return
        }
        var framed = (message["params"] as? [String: Any]) ?? [:]
        // The Muse chat it came from, when Muse names it in the frame: carried in params
        // to Accounts.run, which takes it out and runs the command in ChatContext.
        // An internal key, never one Muse could send itself: the frame's chat is read first.
        framed.removeValue(forKey: ChatContext.frameParam)
        if let session = ChatContext.fromFrame(message) { framed[ChatContext.frameParam] = session }
        let params = framed
        if command == "device.guide" {
            Task { try? await sendControl(["method": "link.result", "id": invokeId, "ok": true,
                                           "payload": ["format": "markdown", "guide": guide]]) }
            return
        }
        // The same id again (its result got lost): answer with the earlier result, or wait
        // for the run still under way, instead of running the command a second time.
        switch invokeCache.begin(invokeId, command: command, waiter: { [weak self] result in
            Task { try? await self?.sendControl(result) }
        }) {
        case .done(let earlier):
            EventLog.add("Muse 重发了指令 \(command)，回上次的结果，不再执行")
            Task { try? await sendControl(earlier) }
            return
        case .running:
            EventLog.add("Muse 重发了指令 \(command)，等正在执行的那次")
            return
        case .new:
            break
        }
        // An action this app already started under this id in an earlier run (the app
        // restarted before its result got through): it may have happened, so it is
        // answered unknown and never run a second time.
        if Accounts.actions.contains(command) {
            if ActionLedger.seen(invokeId) {
                EventLog.add("Muse 重发了动作 \(command)，上次可能已执行，不再重放")
                var r = ActionOutcome.stamp(["ok": false, "reason": "replay_refused",
                                       "error": "\(command) with this id was already started before the app restarted; it may have happened, so it is not run again: check with screen.capture"], sent: true)
                r["method"] = "link.result"
                r["id"] = invokeId
                let reply = r
                invokeCache.finish(invokeId, command: command, result: reply)
                Task { try? await sendControl(reply) }
                return
            }
            ActionLedger.record(invokeId)
        }
        let cache = invokeCache
        let onInvoke = self.onInvoke
        // Not tied to this session: when it ends mid-command, the result still lands in the
        // cache for the repeat Muse sends on the next session.
        Task { @MainActor [weak self] in
            var result = await onInvoke(command, params)
            result["method"] = "link.result"
            result["id"] = invokeId
            let fits = (try? MuseControlFraming.encode(result)).map { $0.count <= MuseControlFraming.maxControlMessageBytes } ?? false
            if !fits, var payload = result["payload"] as? [String: Any] {
                payload.removeValue(forKey: "data_base64")
                payload.removeValue(forKey: "image_base64")
                payload["image_omitted"] = "too large for the reply; use the uploaded path"
                result["payload"] = payload
            }
            cache.finish(invokeId, command: command, result: result)
            try? await self?.sendControl(result)
        }
    }

    private func sendControl(_ object: [String: Any]) async throws {
        guard let ws, let transport else { throw MuseNoiseError.protocolError("not connected") }
        let framed = try MuseControlFraming.encode(object)
        guard framed.count <= MuseControlFraming.maxControlMessageBytes else { throw MuseNoiseError.payloadTooLarge(framed.count) }
        for frame in try transport.encryptBodyChunk(streamId: controlStreamId, data: framed, service: .gadget, endBody: false) {
            try await ws.send(.data(frame))
        }
        lastSend = Date()
    }

    private func receiveBinary(_ task: URLSessionWebSocketTask) async throws -> Data {
        while true {
            switch try await task.receive() {
            case .data(let d): return d
            case .string: continue
            @unknown default: continue
            }
        }
    }
}

// MARK: - Recent invokes

/// Results of the last 64 link.invoke ids (10 minutes), so a repeat after a lost result is
/// answered instead of run again (a tap, a key, an app launch must not happen twice).
@MainActor
final class InvokeCache {
    enum Lookup {
        case new
        case running
        case done([String: Any])
    }

    private enum Entry {
        case running(command: String, waiters: [@MainActor ([String: Any]) -> Void])
        case done(command: String, result: [String: Any], at: Date)
    }

    private var entries = [String: Entry]()
    private var order = [String]()
    private let limit = 64
    private let ttl: TimeInterval = 600

    /// A new invoke is marked running; a repeat gets the earlier result, or (while the first
    /// still runs) has ``waiter`` called with its result once it lands.
    func begin(_ id: String, command: String, waiter: @escaping @MainActor ([String: Any]) -> Void) -> Lookup {
        prune()
        switch entries[id] {
        case .done(let cmd, let result, _) where cmd == command:
            return .done(result)
        case .running(let cmd, let waiters) where cmd == command:
            entries[id] = .running(command: cmd, waiters: waiters + [waiter])
            return .running
        default:
            entries[id] = .running(command: command, waiters: [])
            order.removeAll { $0 == id }
            order.append(id)
            prune()
            return .new
        }
    }

    func finish(_ id: String, command: String, result: [String: Any]) {
        var waiters = [@MainActor ([String: Any]) -> Void]()
        if case .running(_, let w) = entries[id] { waiters = w }
        entries[id] = .done(command: command, result: result, at: Date())
        for waiter in waiters { waiter(result) }
    }

    private func prune() {
        let now = Date()
        for id in order {
            if case .done(_, _, let at) = entries[id], now.timeIntervalSince(at) > ttl {
                entries.removeValue(forKey: id)
            }
        }
        order.removeAll { entries[$0] == nil }
        while order.count > limit {
            entries.removeValue(forKey: order.removeFirst())
        }
    }
}
