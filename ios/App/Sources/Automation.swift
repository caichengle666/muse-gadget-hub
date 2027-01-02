import Foundation
import UIKit

// This app's own XCTest automation, with no WebDriverAgent: the bridge is the
// IDE side (testmanagerd's control and test sessions for our pid, held on the
// developer tunnel) and the app is the runner (XCTest from the Developer Disk
// Image). Reading the screen's controls needs only the sessions; typing needs
// automation mode on top, which makes iOS show "Automation Running" and may
// ask for the passcode the first time after a restart.

/// Where the automation stands, for the 首页 step and device.health.
@MainActor final class AutomationStatus: ObservableObject {
    static let shared = AutomationStatus()
    enum Phase: String { case off, starting, reading, ready, failed }
    @Published var phase: Phase = .off
    /// What happened, in the person's words.
    @Published var detail = ""
    /// What the person should do about it ("" when nothing).
    @Published var hint = ""
}

/// The Developer Disk Image, mounted on demand so nobody has to remember the button.
enum DDI {
    enum Method: String { case cryptex, personalized }
    struct Plan { let method: Method; let tag: String }

    /// How the Developer Disk Image goes on, by system version (major, minor), and
    /// which doronz88/DeveloperDiskImage tag, pinned so an upstream update never
    /// changes what a device gets. First row whose `from` the version reaches wins:
    ///
    ///   version            method                              tag
    ///   27.0 and later     Personalized through image mounter  ddi-27C47 (Xcode_iOS_DDI_Personalized)
    ///   26.4 – 26.x        cryptex through cryptexd            ddi-27C47 (Xcode_iOS_DDI_Cryptex)
    ///   17.0 – 26.3.x      Personalized through image mounter  ddi-27C47 (Xcode_iOS_DDI_Personalized)
    ///
    /// 27 and later: the Personalized 27C47 image, the same files the iOS 27 iPhone
    /// was device-tested with (2026-12-25, taps/tree/typing; 12-26 typing). Every
    /// XCTDaemonErrorDomain 41 so far came after the cryptex route (4589b9c), so 27+
    /// is back on its last device-verified image (蔡总, 2027-01-02). A DDI cryptex an
    /// earlier build left on a 27+ device is uninstalled first (logged).
    ///
    /// From 26.4 iOS installs the DDI as a cryptex (pymobiledevice3 #1991 and
    /// services/cryptexd.py, StikDebug: major > 26 || 26.4+). There a Personalized
    /// mount "succeeds" but the phone starts no com.apple.coredevice.* service and no
    /// testmanagerd (iPadOS 26.7.3, with the 27C47 and the 17A324 image alike).
    /// Below 26.4 the Personalized mount, with the Xcode 27 image: newer images give
    /// more CoreDevice services (pymobiledevice3 #1744), and only Xcode 27 images ship
    /// the universalhidservice / screencapture daemons (#2197).
    /// A failed cryptex install falls back once to the Personalized mount (iOS 27
    /// iPhones were device-tested with it, December 2026), so nothing regresses.
    static let table: [(from: (Int, Int), plan: Plan)] = [
        ((27, 0), Plan(method: .personalized, tag: "ddi-27C47")),
        ((26, 4), Plan(method: .cryptex, tag: "ddi-27C47")),
        ((17, 0), Plan(method: .personalized, tag: "ddi-27C47")),
    ]
    static func plan(major: Int, minor: Int) -> Plan {
        table.first(where: { (major, minor) >= $0.from })?.plan ?? table[table.count - 1].plan
    }
    static var current: Plan {
        let v = ProcessInfo.processInfo.operatingSystemVersion
        return plan(major: v.majorVersion, minor: v.minorVersion)
    }

    static let files: [Method: [String]] = [
        .cryptex: ["BuildManifest.plist", "Image.dmg", "Image.dmg.trustcache", "Image.dmg.cryptex_info", "Image.dmg.root_hash"],
        .personalized: ["BuildManifest.plist", "Image.dmg", "Image.dmg.trustcache"],
    ]
    /// The same pinned files from GitHub and from jsDelivr's mirrors (which serve
    /// GitHub tags unchanged), tried in order: raw.githubusercontent.com often times
    /// out where GitHub is slow, and LocalDevVPN takes the VPN slot a proxy would use.
    static func bases(_ method: Method, _ tag: String) -> [(host: String, url: String)] {
        let path = "PersonalizedImages/\(method == .cryptex ? "Xcode_iOS_DDI_Cryptex" : "Xcode_iOS_DDI_Personalized")/"
        return [
            ("GitHub", "https://raw.githubusercontent.com/doronz88/DeveloperDiskImage/\(tag)/\(path)"),
            ("jsDelivr", "https://cdn.jsdelivr.net/gh/doronz88/DeveloperDiskImage@\(tag)/\(path)"),
            ("jsDelivr fastly", "https://fastly.jsdelivr.net/gh/doronz88/DeveloperDiskImage@\(tag)/\(path)"),
            ("jsDelivr gcore", "https://gcore.jsdelivr.net/gh/doronz88/DeveloperDiskImage@\(tag)/\(path)"),
        ]
    }
    /// One folder per image and method, so switching never mixes files.
    static func folder(_ method: Method, _ tag: String) -> String {
        method == .cryptex ? "DDI-cryptex-\(tag)" : "DDI-\(tag)"
    }

    /// Download (once per image, kept in the app's folder) and mount, the way the
    /// system version needs. Blocking. Result keys: image (tag), method, and on a
    /// fallback cryptex_error (why the cryptex install failed); services_ready after
    /// a success (the developer services answered with the image's services).
    /// DDIProgress shows each phase while it runs and is cleared when it returns.
    static func mount() -> [String: Any] {
        DDIProgress.set("检查镜像文件…")
        defer { DDIProgress.end(); forgetMounted() }
        var r = mountImage()
        guard (r["ok"] as? Bool) == true else { return r }
        DDIProgress.set("等开发者服务启动…")
        let s = Bridge.status()
        r["services_ready"] = (s["ddi_mounted"] as? Bool) == true
        if r["missing"] == nil, let m = s["missing"] as? [String], !m.isEmpty {
            r["missing"] = m
            if let names = s["names"] { r["names"] = names }
        }
        return r
    }

    /// What is mounted now (the phone's answer, mg_ddi_mounted), kept 20 s so
    /// device.health stays quick; mount/unmount forget it.
    private static let mountedLock = NSLock()
    private static var mountedCache: (at: Date, r: [String: Any])?
    static func mountedNow() -> [String: Any] {
        mountedLock.lock()
        if let c = mountedCache, Date().timeIntervalSince(c.at) < 20 { mountedLock.unlock(); return c.r }
        mountedLock.unlock()
        let r = Bridge.ddiMounted()
        mountedLock.lock(); mountedCache = (Date(), r); mountedLock.unlock()
        return r
    }
    static func forgetMounted() { mountedLock.lock(); mountedCache = nil; mountedLock.unlock() }

    /// 27 and later: the Personalized image only (the device-verified one).
    static var modernSystem: Bool { ProcessInfo.processInfo.operatingSystemVersion.majorVersion >= 27 }

    private static func mountImage() -> [String: Any] {
        let plan = current
        removeOldFolders(keep: [folder(.cryptex, plan.tag), folder(.personalized, plan.tag)])
        if plan.method == .personalized, modernSystem {
            // A DDI cryptex from an earlier build sits at the same /System/Developer:
            // uninstall it first, then the Personalized mount (as on 2026-12-25).
            var removed: [String: Any] = [:]
            let m = Bridge.ddiMounted()
            if (m["method"] as? String) == Method.cryptex.rawValue {
                DDIProgress.set("卸载旧版留下的 DDI cryptex，改回 Personalized…")
                let u = Bridge.uninstallDDICryptex()
                guard (u["ok"] as? Bool) == true else {
                    DDIProgress.note("iOS 27+：卸载 DDI cryptex 失败：\(u["error"] as? String ?? "?")")
                    return ["ok": false, "image": plan.tag, "method": Method.personalized.rawValue,
                            "error": "iOS 27+ 要用 Personalized 镜像，但卸载旧版留下的 DDI cryptex 失败（\(u["error"] as? String ?? "?")）：重启这台 \(thisDevice) 后再挂载"]
                }
                removed = ["uninstalled_cryptex": true]
                if let v = u["cryptex_version"] { removed["uninstalled_cryptex_version"] = v }
                DDIProgress.note("iOS 27+：已卸载旧版留下的 DDI cryptex（\(u["cryptex_version"] as? String ?? "?")），改挂 Personalized（和 12-25 验证过的一样）")
            }
            var r = personalized(plan.tag)
            for (k, v) in removed { r[k] = v }
            return r
        }
        if plan.method == .personalized { return personalized(plan.tag) }
        var r = cryptex(plan.tag)
        if (r["ok"] as? Bool) == true { return r }
        // Could not download: the Personalized image would fail the same way.
        if (r["download_failed"] as? Bool) == true { return r }
        // Once, the Personalized mount: nothing that worked before stops working.
        let cryptexError = r["error"] as? String ?? "?"
        DDIProgress.set("cryptex 没装上，改用 Personalized 挂载…")
        var p = personalized(plan.tag)
        p["cryptex_error"] = cryptexError
        if (p["ok"] as? Bool) == true {
            p["fallback"] = true
            return p
        }
        r["error"] = "cryptex 安装失败：\(cryptexError)；改用 Personalized 挂载也失败：\(p["error"] as? String ?? "?")"
        return r
    }

    private static func cryptex(_ tag: String) -> [String: Any] {
        let dir: URL
        switch fetch(.cryptex, tag) {
        case .success(let d): dir = d
        case .failure(let e): return ["ok": false, "error": e.text, "image": tag, "method": Method.cryptex.rawValue, "download_failed": true]
        }
        DDIProgress.set("Apple 签名并安装（cryptex）…")
        var r = Bridge.installDDICryptex(dir: dir)
        r["image"] = tag
        r["method"] = Method.cryptex.rawValue
        return r
    }

    private static func personalized(_ tag: String) -> [String: Any] {
        let dir: URL
        switch fetch(.personalized, tag) {
        case .success(let d): dir = d
        case .failure(let e): return ["ok": false, "error": e.text, "image": tag, "method": Method.personalized.rawValue]
        }
        DDIProgress.set("挂载（Personalized）…")
        var r = Bridge.mountDDI(image: dir.appendingPathComponent("Image.dmg"),
                                trustCache: dir.appendingPathComponent("Image.dmg.trustcache"),
                                manifest: dir.appendingPathComponent("BuildManifest.plist"))
        r["image"] = tag
        r["method"] = Method.personalized.rawValue
        return r
    }

    struct FetchError: Error { let text: String }

    /// The image's files in their folder, downloading what is not there yet from the
    /// sources the owner chose (工具 › 开发者镜像 › 下载地址), with progress; one
    /// 运行记录 line says where each downloaded file came from.
    private static func fetch(_ method: Method, _ tag: String) -> Result<URL, FetchError> {
        let dir = Bridge.supportDir.appendingPathComponent(folder(method, tag), isDirectory: true)
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        let needed = (files[method] ?? []).filter { !FileManager.default.fileExists(atPath: dir.appendingPathComponent($0).path) }
        if needed.isEmpty { return .success(dir) }
        let choice = DDISource.chosen
        var candidates = sources(method, tag)
        var fastest: String?
        let help = "可以在「工具 › 开发者镜像」换下载地址，或在电脑上下载这些文件后点「导入镜像文件…」"
        guard !candidates.isEmpty else {
            return .failure(FetchError(text: "下载地址选了「自定义」但没填网址：\(help)"))
        }
        // 自动: the fastest mirror first (one speed test, only when something is downloaded).
        if choice == .auto {
            let ranked = rankBySpeed(candidates)
            candidates = ranked.ordered
            fastest = ranked.fastest
        }
        var from: [String] = []
        defer { if !from.isEmpty { DDIProgress.note("DDI 下载来源（\(folderName(method))）：\(from.joined(separator: "、"))") } }
        for (index, name) in needed.enumerated() {
            let target = dir.appendingPathComponent(name)
            let count = "第 \(index + 1)/\(needed.count) 个文件"
            var errors: [String] = []
            var got: URL?
            for source in candidates {
                guard let url = URL(string: source.url + name) else { errors.append("\(source.host) 网址不对"); continue }
                let label = source.host == fastest ? "\(source.host)，最快" : source.host
                DDIProgress.set("下载 \(name)（\(label)）· \(count)")
                switch download(url, report: { written, total in
                    if total > 0 {
                        DDIProgress.set("下载 \(name)（\(label)）\(megabytes(written)) / \(megabytes(total)) MB · \(count)",
                                        Double(written) / Double(total))
                    } else {
                        DDIProgress.set("下载 \(name)（\(label)）\(megabytes(written)) MB · \(count)")
                    }
                }) {
                case .success(let temp):
                    got = temp
                    from.append("\(name)←\(source.host)")
                case .failure(let e): errors.append("\(source.host) \(e.text)")
                }
                if got != nil { break }
            }
            guard let temp = got else {
                let tried = choice == .auto ? "GitHub 和 jsDelivr 镜像都试过（按测速快慢）" : "下载地址：\(choice.label)"
                return .failure(FetchError(text: "下载 \(name) 失败（需要联网；\(tried)）：\(errors.joined(separator: "；"))。\(help)"))
            }
            do {
                try? FileManager.default.removeItem(at: target)
                try FileManager.default.moveItem(at: temp, to: target)
            } catch {
                try? FileManager.default.removeItem(at: temp)
                return .failure(FetchError(text: "保存 \(name) 失败：\(error.localizedDescription)"))
            }
        }
        return .success(dir)
    }

    /// One file from one source into a temp file, reporting bytes as they come: gives
    /// up after 20 s with no data or 5 minutes in all (Image.dmg is ~20 MB); anything
    /// but HTTP 200 is a failure (never saved).
    private static func download(_ url: URL, report: @escaping (Int64, Int64) -> Void) -> Result<URL, FetchError> {
        var request = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 20)
        request.httpMethod = "GET"
        let config = URLSessionConfiguration.ephemeral
        config.timeoutIntervalForRequest = 20
        config.timeoutIntervalForResource = 300
        let delegate = Downloader(report: report)
        let session = URLSession(configuration: config, delegate: delegate, delegateQueue: nil)
        session.downloadTask(with: request).resume()
        if delegate.done.wait(timeout: .now() + 310) == .timedOut {
            session.invalidateAndCancel()
            return .failure(FetchError(text: "超时"))
        }
        session.finishTasksAndInvalidate()
        return delegate.result
    }

    /// Images this app no longer uses (an older pin) take ~20 MB each.
    private static func removeOldFolders(keep: Set<String>) {
        let fm = FileManager.default
        guard let names = try? fm.contentsOfDirectory(atPath: Bridge.supportDir.path) else { return }
        for name in names where name.hasPrefix("DDI-") && !keep.contains(name) {
            try? fm.removeItem(at: Bridge.supportDir.appendingPathComponent(name))
        }
    }

    /// nil = mounted (now or already), else why not. Blocking.
    static func ensureMounted() -> String? {
        let s = Bridge.status()
        guard (s["ok"] as? Bool) == true else { return "tunnel: \(s["error"] as? String ?? "developer services not connected")" }
        if (s["ddi_mounted"] as? Bool) == true {
            // 27+: services up on a DDI cryptex an earlier build installed still
            // counts as not mounted the way 27 needs: mount() swaps it (logged).
            guard modernSystem, (Bridge.ddiMounted()["method"] as? String) == Method.cryptex.rawValue else { return nil }
            DDIProgress.note("iOS 27+：发现挂着 DDI cryptex，改回 Personalized")
        }
        let r = mount()
        if (r["ok"] as? Bool) != true { return "DDI: \(r["error"] as? String ?? "mount failed")" }
        let again = Bridge.status()
        return (again["ddi_mounted"] as? Bool) == true ? nil : "DDI: mounted, but the services are still missing (restart the \(thisDevice), then try again)"
    }
}

/// Whether testmanagerd lets this app read and drive the screen ("UI testing"):
/// proven by an answer only (a tree read, a hit test, the orientation), never by a
/// call returning. On iPadOS 26.7.3 (2027-01-02, Remote pairing file, 启用 UI 自动化
/// on) automation mode turned on and every tap and type "sent" while nothing reached
/// the screen and every read said "Not authorized for performing UI testing
/// actions": without this check it all failed silently.
final class UIAccess: @unchecked Sendable {
    enum State: String { case unknown, ok, denied, silent }
    private static let lock = NSLock()
    private static var state = State.unknown
    private static var why = ""
    private static var via = ""
    private static var at = Date.distantPast

    static let settingPath = "设置 › 开发者 › 启用 UI 自动化"
    /// What to do, setting first; with a signature that has no get-task-allow
    /// (XCTDaemonErrorDomain 41's known cause), the re-signing advice comes first.
    /// 27+ after testmanagerd answered 41: XCTRefusal's hint (signing and DDI are fine,
    /// toggle the setting and restart).
    static var hint: String {
        if XCTSession.path == .modern, XCTRefusal.everRefused { return XCTRefusal.hint }
        return Signing.noGetTaskAllow ? "\(Signing.hint41)。\(baseHint)" : baseHint
    }
    static let baseHint = "打开「设置 › 开发者 › 启用 UI 自动化」，再到首页第 5 步点「开启」；开关已经开着还被拒，就把 Muse Gadget 划掉重开后再点「开启」，并把「记录」页（XCTest 授权那几行）截图发给开发者"

    /// Lets one input.touch / input.keyboard go out anyway (allow_unauthorized=true), for testing.
    @TaskLocal static var sendAnyway = false
    /// input.xctest diagnostics=true for this call: XCTSession.report() also reads the
    /// runner's session object (MGXCT.sessionDiagnostics), which 27+ does not do by itself.
    @TaskLocal static var wantDiagnostics = false

    static func isDenial(_ e: String) -> Bool {
        let l = e.lowercased()
        return l.contains("not authorized") || l.contains("ui testing") || l.contains("uitesting")
            || l.contains("code=41") || l.contains("xctdaemonerrordomain 41")
    }

    static func ok(_ how: String) { set(.ok, "", how); XCTRefusal.answered(how) }
    /// An answer about `pid` as proof. On the legacy path (below 27) an answer about
    /// this app itself proves nothing (testmanagerd answers the caller's own app
    /// without authorization, iPadOS 26.7.3) and is ignored; on 27+ it is ok(how).
    static func okAbout(pid: Int, _ how: String) {
        if XCTSession.path == .legacy, pid == Int(getpid()) { return }
        ok(how)
    }
    /// A refusal; on 27+ it also marks the automation session actions_refused (XCTRefusal).
    static func denied(_ e: String, source: String = "read") { set(.denied, e, "refused"); XCTRefusal.note(e, source: source) }
    static func silent(_ e: String) { set(.silent, e, "no_answer") }
    /// A read's error: a refusal marks it, anything else says nothing.
    static func note(_ error: String, source: String = "read") { if isDenial(error) { denied(error, source: source) } }
    /// Automation was turned on again (27+): earlier answers belong to the old session.
    static func clear() { set(.unknown, "", "") }

    private static func set(_ s: State, _ w: String, _ v: String) {
        lock.lock(); state = s; why = w; via = v; at = Date(); lock.unlock()
    }

    static var current: (state: State, why: String, via: String, age: TimeInterval) {
        lock.lock(); defer { lock.unlock() }
        return (state, why, via, Date().timeIntervalSince(at))
    }

    /// true / false / NSNull (not checked yet or no answer). 27+: one answer per
    /// automation session (XCTRefusal: a 41 this session = false until automation reopens).
    static var authorized: Any {
        if XCTSession.path == .modern { return XCTRefusal.authorized }
        switch current.state {
        case .ok: return true
        case .denied: return false
        default: return NSNull()
        }
    }

    static var report: [String: Any] {
        let c = current
        var r: [String: Any] = ["ui_access": c.state.rawValue, "xctest_authorized": authorized]
        if !c.why.isEmpty { r["ui_access_detail"] = c.why }
        if XCTSession.path == .modern, XCTRefusal.actionsRefused {
            // Sticky for the session: a later answer to a read does not undo a refused action.
            r["ui_access"] = State.denied.rawValue
            r["ui_access_detail"] = XCTRefusal.lastRefusal
            r["actions_refused"] = true
        }
        if c.state != .unknown { r["ui_access_via"] = c.via; r["ui_access_age_s"] = Int(c.age) }
        if c.state == .denied, Signing.noGetTaskAllow { r["signing_hint"] = Signing.hint41 }
        return r
    }

    /// The text of a refusal: what was not sent, why, the setting first.
    static func text(_ what: String, _ e: String) -> String {
        "xctest_unavailable: \(what)没有发出。testmanagerd 不让本 App 操作界面（\(e)），点按、滑动、打字、读界面都会落空。\(hint)"
    }

    /// input.touch's refusal.
    static func failure(_ what: String, _ e: String) -> [String: Any] {
        var r: [String: Any] = ["ok": false, "error": text(what, e), "reason": "xctest_unavailable", "hint": hint,
                                "setting": settingPath, "route": "none"]
        for (k, v) in report { r[k] = v }
        return r
    }
}

actor XCTSession {
    static let shared = XCTSession()

    enum Level: Int { case read = 0, write = 1 }
    enum Typed { case typed(verified: Bool?), unknown(String), failed(String) }

    var loaded = false
    var configured = false
    /// testmanagerd's sessions are held on the tunnel in use.
    var authorized = false
    var automation = false
    /// A type went through since automation was turned on: "ready" is proven, not assumed.
    var typedOnce = false
    var failure: (level: Level, at: Date, error: String)?
    /// ready() is setting things up (it awaits, so others could come in).
    var starting = false
    var lastUse = Date.distantPast
    var idleWatch: Task<Void, Never>?
    /// close() is releasing the sessions (it awaits): ready() waits for it.
    var closing = false
    /// The last stop was the idle one (health: idle_stopped).
    var idleStopped = false
    /// When the idle stop happened (input.xctest idle_stopped_s_ago).
    var idleStoppedAt = Date.distantPast
    /// A command is reopening automation after the idle stop (others wait on ready()).
    var reopening = false
    /// What the bridge's authorize said (service, testmanagerd's reply, RSD names).
    var authorizeInfo: [String: Any] = [:]
    /// What only the legacy path (iOS/iPadOS < 27) keeps: runner mode in use, the
    /// test host, stage 1, relaunch notes (XCTPathLegacy.swift). Never read on the
    /// modern path.
    var legacy = XCTLegacyState()

    /// Close automation (and its banner) after this many idle seconds; 0 = never.
    /// The next command that needs it turns it on again by itself.
    static let idleKey = "xct_idle_close_s"
    static let idleDefault = 90
    static var idleClose: Int { UserDefaults.standard.object(forKey: idleKey) as? Int ?? idleDefault }

    // MARK: which path (chosen once at launch)

    /// iOS/iPadOS 27 and later run the modern path: exactly the in-process runner
    /// proven on an iPhone with iOS 27 (XCTPathModern.swift). Below 27 the legacy
    /// path (XCTPathLegacy.swift): runner_mode auto/inprocess/test_host, stage 1,
    /// stage 2 relaunch. The two share only the code both used unchanged.
    static let path: XCTPath = XCTPath.forSystem(major: ProcessInfo.processInfo.operatingSystemVersion.majorVersion)

    /// At app launch: only the legacy path has anything to do (a process DVT
    /// relaunched, how the last test host ended).
    static func boot() {
        MGXCT.setModernPath(path == .modern)
        if path == .legacy { bootIfRelaunched() }
    }

    // MARK: getting ready

    /// nil = ready for `level`, else why not. A failure is retried after 15 s,
    /// or at once with `force` (the 开启 button, a retry after a dead session).
    func ready(_ level: Level, force: Bool = false) async -> String? {
        switch Self.path {
        case .modern: return await readyModern(level, force: force)
        case .legacy: return await readyLegacy(level, force: force)
        }
    }

    /// Something XCTest is under way (typing, an event, starting, stopping):
    /// the sessions must not be released under it.
    var inUse: Bool { typing || starting || closing || MGXCT.synthesizing() }

    /// End the sessions (and with them automation mode and its banner): the
    /// bridge drops testmanagerd's test session for this app. The next command
    /// that needs XCTest builds a new session and turns automation on again
    /// (no passcode unless iOS asks for it, normally once after a restart).
    /// Refused (false) while XCTest is in use, unless `evenIfBusy` (going offline).
    @discardableResult
    func close(_ why: String, idle: Bool = false, evenIfBusy: Bool = false) async -> Bool {
        if !evenIfBusy, inUse { return false }
        idleWatch?.cancel(); idleWatch = nil
        guard authorized else {
            if idle { idleStopped = true; idleStoppedAt = Date() }
            return true
        }
        if Self.path == .legacy, legacy.modeInUse == "test_host" {
            // Releasing the IDE side would end the test run, and XCTest ends the app
            // with it: automation stays on (and its banner) until the app is closed.
            note("没有停止（\(why)）：test host 模式下停止会结束 App，自动化和横幅会一直在，直到 App 被划掉")
            return true
        }
        // Marked closed before the release awaits, so nothing starts on the old
        // sessions meanwhile; ready() waits for `closing`.
        closing = true
        authorized = false
        automation = false
        typedOnce = false
        _ = await Commands.off { Bridge.xctRelease() }
        closing = false
        idleStopped = idle
        if idle { idleStoppedAt = Date() }
        note(idle ? "空闲 \(Self.idleClose) 秒已停止自动化" : "已停止自动化：\(why)")
        await show(.off, idle ? "空闲 \(Self.idleClose) 秒，已自动停止" : "已停止（\(why)）", "Muse 需要时会自动重新开启")
        return true
    }

    var pendingWatch: Task<Void, Never>?

    /// An enable left waiting on the owner (passcode prompt) may still turn
    /// automation on later, banner and all: when it answers, take it up (or
    /// stop it), so the idle stop covers it too.
    func watchPending() {
        guard pendingWatch == nil else { return }
        pendingWatch = Task {
            var n = 0
            while MGXCT.automationPending() && n < 300 {
                try? await Task.sleep(nanoseconds: 2_000_000_000)
                n += 1
            }
            await self.pendingDone()
        }
    }

    func pendingDone() async {
        pendingWatch = nil
        if MGXCT.automationPending() || automation || !authorized { return }
        note("开启自动化的确认后来有了回应")
        _ = await ready(.write, force: true)
    }

    /// The idle stop setting changed: watch with the new limit.
    func rewatch() { watchIdle() }

    func watchIdle() {
        idleWatch?.cancel(); idleWatch = nil
        let limit = Self.idleClose
        guard limit > 0, automation, !(Self.path == .legacy && legacy.modeInUse == "test_host") else { return }
        idleWatch = Task {
            while !Task.isCancelled {
                try? await Task.sleep(nanoseconds: 5_000_000_000)
                if Task.isCancelled { return }
                let idle = await self.idleFor()
                if idle < Double(limit) { continue }
                // Never under a typing call or an event still on its way: look again later.
                if await self.close("空闲 \(limit) 秒", idle: true) { return }
            }
        }
    }

    func idleFor() -> Double { Date().timeIntervalSince(lastUse) }

    /// A UI command (screen.capture, input.touch, input.keyboard) while automation is on:
    /// counts as use, so the idle stop does not end automation while Muse works with
    /// taps and captures that never call ready() (2027-01-02: the banner went away
    /// mid-run, right after a capture).
    func noteUse() { if automation { lastUse = Date() } }

    /// For screen.capture's check: automation on, and testmanagerd's sessions held on this tunnel.
    func automationSnapshot() -> (automation: Bool, authorized: Bool) { (automation, authorized) }

    // MARK: reopening after the idle stop (27+)

    /// 27+: automation was on and the idle stop ended it (banner gone, the XCTest
    /// session released). A command that needs XCTest (Chinese typing, ui.tree /
    /// find / act / windows, lock, a background link) reopens it first
    /// (reopenAfterIdle); touches and ASCII typing go HID instead (no reopen just for
    /// them, as on the iOS 27 iPhone). Below 27 the commands start XCTest by
    /// themselves (no HID there), so nothing changes there.
    var reopenDue: Bool { Self.path == .modern && idleStopped && !automation }

    /// Reopen automation the way 开启 does (authorize, rebuild the session, automation
    /// on) when the idle stop ended it. nil = nothing to do or reopened (noted on the
    /// command's XCTReopen record: automation_reopened / reopen_ms); else why not.
    func reopenAfterIdle() async -> String? {
        guard reopenDue else { return nil }
        if reopening {
            // Another command is reopening: wait for it (ready() waits on `starting`).
            return await ready(.write)
        }
        reopening = true
        defer { reopening = false }
        let t = Date()
        if let e = await ready(.write) {
            note("收到命令，自动重新开启自动化失败：\(e)")
            XCTReopen.current?.failed(e)
            return e
        }
        let ms = Int(Date().timeIntervalSince(t) * 1000)
        note("收到命令，自动重新开启自动化（\(ms)ms）")
        XCTReopen.current?.done(ms)
        return nil
    }

    // MARK: UI testing authorization

    /// nil = testmanagerd answers this app's UI requests (checked within 2 minutes),
    /// else why not. A refusal is asked again after 5 s at most.
    func checkUIAccess(force: Bool = false) async -> String? {
        switch Self.path {
        case .modern: return await checkUIAccessModern(force: force)
        case .legacy: return await checkUIAccessLegacy(force: force)
        }
    }

    static func oneLine(_ d: [AnyHashable: Any]) -> String {
        d.map { "\($0.key)=\($0.value)" }.sorted().joined(separator: "; ")
            .replacingOccurrences(of: "\n", with: " ")
    }

    // MARK: typing

    /// Automation is on now (typing through XCTest costs nothing more).
    var writing: Bool { authorized && automation }
    /// testmanagerd's sessions are held (reads work without starting anything).
    var isOpen: Bool { authorized && !starting && !closing }

    /// What the last type() saw: the field's text before, the keyboard before
    /// and after (an app that ends editing when the keyboard hides drops text).
    private(set) var lastTypeInfo: [String: Any] = [:]
    func typeInfo() -> [String: Any] { lastTypeInfo }

    /// Characters per second after the first one (60 dropped characters in some
    /// apps; about 12 did not). UserDefaults type_cps changes it; input.keyboard cps for one call.
    static var typingSpeed: Int { max(1, min(UserDefaults.standard.object(forKey: "type_cps") as? Int ?? 12, 60)) }

    /// How one type() goes: cps after the first character, the first character
    /// alone and slowly (slow), and whether a field that dropped its focus may
    /// get ASCII through the on-screen keys (softKeys).
    struct TypeOptions: Sendable {
        var cps = XCTSession.typingSpeed
        var slow = true
        var softKeys = true
    }

    /// A type() still under way (one abandoned at its deadline may still be
    /// waiting on XCTest): the next one is refused instead of stacking up.
    var typing = false
    var typingSince = Date.distantPast

    /// Longest a type() may take once automation is on: reading the field,
    /// the first character, the rest at `cps`, the read-back. Getting ready
    /// (the first start) has its own limits inside ready().
    static func typingBudget(_ text: String, _ opts: TypeOptions) -> Double {
        let chars = Double(text.count)
        // field check (front app + tree reads), first character and pause, the
        // rest, read-back, margin
        var t = 10 + 5 + chars / Double(max(1, opts.cps)) * 1.5 + 10 + 3
        if opts.softKeys, softKeysFit(text) { t += 4 + chars * 0.8 }
        return t
    }

    /// Short plain ASCII: what the on-screen keys may retype.
    static func softKeysFit(_ text: String) -> Bool {
        text.count <= 40 && text.unicodeScalars.allSatisfy { $0.isASCII && $0.value >= 32 && $0.value < 127 }
    }

    /// Type into the focused field. A sent event that got no answer is never
    /// sent again (it may have been typed); one that was refused is retried
    /// once on a fresh session. The first character goes alone and slowly, then
    /// a 0.5 s pause (the field and its input method settle), then the rest.
    /// Every XCTest wait is short: a call that does not come back is reported
    /// ("unknown:" / "busy:"), never waited on for minutes.
    func type(_ text: String, _ opts: TypeOptions = TypeOptions()) async -> Typed {
        if typing {
            let s = Int(Date().timeIntervalSince(typingSince))
            return .failed("busy: 上一次打字（\(s) 秒前开始）还没从 XCTest 返回，为免重复没有再发；稍后再试，或用 input.xctest action=stop 后重来")
        }
        if MGXCT.synthesizing() {
            return .failed("busy: 上一次打字还没从 XCTest 返回，为免重复没有再发；稍后再试")
        }
        typing = true
        typingSince = Date()
        defer { typing = false }
        lastTypeInfo = [:]
        // 27+: automation the idle stop ended is reopened first (automation_reopened).
        if reopenDue, let e = await reopenAfterIdle() {
            lastTypeInfo = ["automation_reopened": false, "automation_reopen_error": e]
            return .failed(e.hasPrefix("automation_needs_user") ? e : "xctest_unavailable: 自动化空闲停止后重新开启失败，没有打字（\(e)）")
        }
        if let e = await ready(.write) { return .failed(e) }
        // 27+: testmanagerd refused UI actions in this automation session (41): XCTest
        // typing would "succeed" with nothing typed (iPhone 27.2.1, 2027-01-02).
        if Self.path == .modern, XCTRefusal.actionsRefused, !UIAccess.sendAnyway {
            lastTypeInfo = UIAccess.report
            lastTypeInfo["testmanagerd_refusal"] = XCTRefusal.report
            return .failed("xctest_unavailable: testmanagerd 在本次自动化会话里拒绝了 UI 操作（XCTDaemonErrorDomain 41：\(XCTRefusal.lastRefusal)），XCTest 打字不会落地，没有用 XCTest 打字。\(XCTRefusal.hint)")
        }
        // Nothing typed "successfully" into nowhere: a refused runner is told so (below
        // 27; on 27+ the probe is diagnostics only and typing goes ahead as on 12-26).
        if Self.path == .legacy, let e = await checkUIAccess(), UIAccess.current.state == .denied, !UIAccess.sendAnyway {
            lastTypeInfo = UIAccess.report
            return .failed(UIAccess.text("打字", e))
        }
        lastTypeInfo.merge(UIAccess.report) { _, b in b }
        let before = await fieldState()
        lastTypeInfo["cps"] = opts.cps
        if before == nil {
            // Could not see the screen's controls in time: type anyway, and say so.
            lastTypeInfo["field_check"] = "unread: \(lastFieldError)"
            // 27+: unread because testmanagerd refused (41): typing would go nowhere.
            if Self.path == .modern, XCTRefusal.actionsRefused, !UIAccess.sendAnyway {
                lastTypeInfo.merge(UIAccess.report) { _, b in b }
                lastTypeInfo["testmanagerd_refusal"] = XCTRefusal.report
                note("打字前读输入框被 testmanagerd 拒绝（41），没有用 XCTest 打字")
                return .failed("xctest_unavailable: 打字前读输入框被 testmanagerd 拒绝（XCTDaemonErrorDomain 41：\(lastFieldError)），XCTest 打字不会落地，没有用 XCTest 打字。\(XCTRefusal.hint)")
            }
        }
        if let b = before {
            lastTypeInfo["keyboard_before"] = b.keyboard
            if let v = b.value { lastTypeInfo["field_before"] = v }
            if let v = b.value, !v.isEmpty {
                lastTypeInfo["append_warning"] = "输入框里原来已有文字，新文字接在后面（要替换先 keys=select_all,backspace）"
            }
            lastTypeInfo["editable_fields"] = b.editable
            if !b.keyboard && !b.focused {
                if b.editable == 0 {
                    note("打字前没看到键盘、选中的输入框，也没有任何输入框，没有发送")
                    return .failed("no_focus: 屏幕上没有键盘也没有输入框，先点一下输入框再打字")
                }
                // The tree does not always show the keyboard or the focus (iOS 27
                // read by pid): with a field on screen, type and check afterwards.
                lastTypeInfo["field_check"] = "keyboard not seen in the tree; typed anyway (\(b.editable) field(s) on screen)"
            }
        }
        let speed = max(1, min(opts.cps, 60))
        let slow = opts.slow
        for attempt in 0..<2 {
            if let e = await ready(.write, force: attempt > 0) { return .failed(e) }
            let started = Date()
            note("开始打字 \(text.count) 字（\(slow ? "首字单发，其余 " : "")\(speed) 字/秒）")
            MainWatch.begin()
            let r = await Commands.offText {
                if !slow {
                    return MGXCT.typeText(text, speed: speed, timeout: 4 + 1.5 * Double(text.count) / Double(speed))
                }
                let first = String(text.prefix(1))
                let rest = String(text.dropFirst())
                if let e = MGXCT.typeText(first, speed: 6, timeout: 4) { return e }
                if rest.isEmpty { return nil }
                Thread.sleep(forTimeInterval: 0.5)
                if let e = MGXCT.typeText(rest, speed: speed, timeout: 4 + 1.5 * Double(rest.count) / Double(speed)) {
                    return e.hasPrefix("unknown:") ? e : "partial: 第一个字已打出，其余失败：\(e)"
                }
                return nil
            }
            MainWatch.end()
            lastUse = Date()
            note("打字返回（\(MGXCT.lastPath())，\(String(format: "%.1f", Date().timeIntervalSince(started))) 秒）：\(r ?? "ok")")
            guard let r else {
                if !typedOnce {
                    typedOnce = true
                    await show(.ready, "已开启并实际打过字：可以在任何 App 里打中文。屏幕上的「自动化正在运行」是系统提示，属正常", "")
                }
                let (verified, after) = await verifyAfter(text, before: before)
                let dropped = before?.keyboard == true && after != nil && after?.keyboard == false
                if dropped && verified != true {
                    lastTypeInfo["field_dropped_focus"] = true
                    if opts.softKeys, Self.softKeysFit(text), let b = before, b.focusFrame.width > 0 {
                        note("输入框失去焦点、键盘收起，改点屏幕键盘")
                        let until = typingSince.addingTimeInterval(Self.typingBudget(text, opts) - 3)
                        let soft = await SoftKeys.type(text, field: b.focusFrame, until: until)
                        lastTypeInfo["soft_keys"] = soft ?? "typed"
                        if soft == nil {
                            let (v2, _) = await verifyAfter(text, before: nil)
                            return .typed(verified: v2)
                        }
                    }
                    var extra = ""
                    if let sk = lastTypeInfo["soft_keys"] as? String { extra = "；屏幕键盘：" + sk }
                    return .failed("field_dropped_focus: 打字时输入框失去焦点、键盘收起了（有的 App 把 XCTest 的虚拟硬件键盘当成结束编辑），文字可能没进去\(extra)。没有重打，请截图确认，点一下输入框再试；英文可用 method=keys")
                }
                return .typed(verified: verified)
            }
            if r.hasPrefix("unknown:") { return .unknown(r) }
            // Nothing was sent: an earlier event is still on its way.
            if r.hasPrefix("busy:") { return .failed(r) }
            // Part of it is in already: typing it all again would double it.
            if r.hasPrefix("partial:") { return .failed(r) }
            note("打字失败：\(r)")
            // Keep the daemon session (it opens once per process); turn automation
            // mode on again on the retry.
            automation = false
            typedOnce = false
            if attempt == 0 { note("重开会话后再试一次") } else { return .failed(r) }
        }
        return .failed("typing failed")
    }

    struct FieldState {
        var keyboard = false
        var focused = false
        var value: String?
        var editable = 0
        /// The focused field's frame in screen points (zero when unknown).
        var focusFrame = CGRect.zero
    }

    /// Why the last fieldState() could not read the tree.
    var lastFieldError = ""

    /// The keyboard and the focused field of the app in front, nil when the
    /// tree could not be read in time (at most 3 s, SpringBoard 2 s more).
    func fieldState(source: String = "field_check") async -> FieldState? {
        MainWatch.begin()
        defer { MainWatch.end() }
        let bundle = await Commands.frontmostBundle()
        let frontPid = await Commands.lastFrontPid
        let pid = Int32(frontPid)
        let read = await Commands.off {
            var err: NSString?
            if let root = MGXCT.tree(ofPid: pid, timeout: 3, error: &err) { return ["root": root] }
            return ["error": (err as String?) ?? "?"]
        }
        guard let root = read["root"] as? [String: Any] else {
            lastFieldError = "\(bundle): \(read["error"] as? String ?? "?")"
            UIAccess.note(read["error"] as? String ?? "", source: source)
            return nil
        }
        UIAccess.okAbout(pid: frontPid, "tree_read")
        var st = FieldState()
        func walk(_ d: [String: Any], _ own: Bool) {
            let t = (d["type"] as? NSNumber)?.intValue ?? 0
            if t == 19 || t == 20 { st.keyboard = true }        // Keyboard, Key
            if own, [45, 49, 50, 52].contains(t) { st.editable += 1 }   // SearchField, TextField, SecureTextField, TextView
            if own, !st.focused, t != 19, t != 20, (d["focused"] as? Bool) == true {
                st.focused = true
                st.value = Self.realValue(d)
                st.focusFrame = SoftKeys.rect(d["frame"])
            }
            for c in d["children"] as? [[String: Any]] ?? [] { walk(c, own) }
        }
        walk(root, true)
        if !st.focused, let f = root["keyboard_focus"] as? [String: Any] {
            st.focused = true
            st.value = Self.realValue(f)
            st.focusFrame = SoftKeys.rect(f["frame"])
        }
        if !st.keyboard && !st.focused && pid > 0 {
            // The keyboard may be drawn by SpringBoard's side rather than the app.
            let sys = await Commands.off {
                var err: NSString?
                if let r = MGXCT.tree(ofPid: 0, timeout: 2, error: &err) { return ["root": r] }
                return [:]
            }
            if let r = sys["root"] as? [String: Any] { walk(r, false) }
        }
        return st
    }

    /// A field's text, "" when it only shows its placeholder (iCTRL's check).
    static func realValue(_ d: [String: Any]) -> String? {
        guard let v = d["value"] as? String else { return nil }
        if let p = d["placeholder"] as? String, !p.isEmpty, v == p { return "" }
        return v
    }

    /// Read the field back after typing: true = the text is in it, false = it is
    /// not, nil = cannot tell (no focused field, a secure field, a slow app).
    /// Also notes whether the keyboard went away while typing.
    func verifyAfter(_ text: String, before: FieldState?) async -> (Bool?, FieldState?) {
        try? await Task.sleep(nanoseconds: 400_000_000)
        guard let after = await fieldState(source: "field_check_after") else {
            lastTypeInfo["field_check_after"] = "unread: \(lastFieldError)"
            return (nil, nil)
        }
        lastTypeInfo["keyboard_after"] = after.keyboard
        if before?.keyboard == true && !after.keyboard {
            lastTypeInfo["keyboard_dismissed"] = true
            note("打字后键盘收起了：有的聊天框会当成编辑结束")
        }
        if let v = after.value { lastTypeInfo["field_after"] = String(v.suffix(200)) }
        guard let v = after.value, !v.isEmpty, !v.allSatisfy({ $0 == "•" || $0 == "●" }) else { return (nil, after) }
        return (v.contains(String(text.suffix(20))), after)
    }

    // MARK: report

    func report() async -> [String: Any] {
        let s = await MainActor.run { (AutomationStatus.shared.phase.rawValue, AutomationStatus.shared.detail, AutomationStatus.shared.hint) }
        let automationState = automation ? "on" : (idleStopped ? "idle_stopped" : "off")
        var r: [String: Any] = ["state": s.0, "automation": automation, "automation_state": automationState,
                                "typing_confirmed": typedOnce, "enable_waiting_for_user": MGXCT.automationPending(),
                                // A session the idle stop released is not open, whatever XCTest still holds.
                                "session_opened": MGXCT.sessionOpened() && (Self.path == .legacy || authorized), "session_rebuilds": Int(MGXCT.rebuilds()), "idle_close_s": Self.idleClose,
                                "event_path": MGXCT.lastPath(), "idle_waits_skipped": Int(MGXCT.idleWaitsSkipped()),
                                "main_thread_failure": MGXCT.lastSwallowedFailure(),
                                "type_cps": Self.typingSpeed, "typing_now": typing, "xctest_event_stuck": MGXCT.synthesizing(),
                                "main_thread_stalls": MainWatch.report()]
        if !s.1.isEmpty { r["detail"] = s.1 }
        if !s.2.isEmpty { r["hint"] = s.2 }
        if let f = failure { r["last_error"] = f.error }
        r["authorized_by_bridge"] = authorized
        if !authorizeInfo.isEmpty { r["authorize"] = authorizeInfo }
        r.merge(UIAccess.report) { _, b in b }
        r["actions_refused"] = XCTRefusal.actionsRefused
        r["testmanagerd_refusal"] = XCTRefusal.report
        if XCTRefusal.actionsRefused {
            r["hint"] = XCTRefusal.hint
            r["routing_note"] = "testmanagerd refused UI actions (41) in this automation session: taps, swipes and ASCII keys go HID (xctest_fallback refused_41), Chinese typing answers ok:false, until automation is turned on again"
        }
        r["event_path_setting"] = MGXCT.eventPathSetting()
        // 27+: not read by itself (it touches XCTest's daemon session object; rc2 never
        // did): input.xctest diagnostics=true reads it (UIAccess.wantDiagnostics).
        if Self.path == .legacy || UIAccess.wantDiagnostics { r["runner"] = MGXCT.sessionDiagnostics() }
        else { r["runner"] = "not read on 27+ unless input.xctest diagnostics=true" }
        r["xct_path"] = Self.path.rawValue
        r["signing"] = Signing.report
        r["build"] = Build.info
        if Self.path == .legacy { await legacyReport(into: &r) }
        if lastUse != Date.distantPast { r["idle_s"] = Int(idleFor()) }
        if automation, Self.idleClose > 0 { r["stops_in_s"] = max(0, Self.idleClose - Int(idleFor())) }
        if !automation, idleStopped, idleStoppedAt != Date.distantPast {
            r["idle_stopped_s_ago"] = Int(Date().timeIntervalSince(idleStoppedAt))
            if Self.path == .modern { r["note"] = "touches and ASCII typing go HID now; Chinese typing and ui.tree / ui.find / ui.act / ui.windows reopen automation first" }
        }
        return r
    }

    // MARK: helpers

    func note(_ line: String) {
        Task { @MainActor in Commands.xctNote(line) }
        _ = EventLog.add("XCTest：\(line)")
    }

    func fail(_ level: Level, _ error: String) async -> String {
        failure = (level, Date(), error)
        let (detail, hint) = Self.explain(error)
        note("失败：\(error)")
        await show(.failed, detail, hint)
        return "\(error) — \(hint)"
    }

    func show(_ phase: AutomationStatus.Phase, _ detail: String, _ hint: String) async {
        await MainActor.run {
            let s = AutomationStatus.shared
            s.phase = phase
            s.detail = detail
            s.hint = hint
        }
    }

    static var iosMajor: Int { ProcessInfo.processInfo.operatingSystemVersion.majorVersion }

    /// What went wrong and what to do, for someone who has never heard of XCTest.
    static func explain(_ e: String) -> (String, String) {
        let l = e.lowercased()
        if l.hasPrefix("automation_needs_user") {
            return ("开启自动化在等你确认", "解锁手机，弹出密码框就输入锁屏密码（重启手机后第一次会要）；之后 Muse 会自动开启")
        }
        if l.hasPrefix("relaunching") {
            return ("App 正在以 test host 方式重启", "等约 30 秒，App 回来后会自动连上并开启；不用手动操作。记录页会写重启的每一步")
        }
        if l.hasPrefix("runner_bundle_missing") {
            return ("App 里缺测试插件", "用 Sideloadly / iloader 重新签名安装时保留插件（PlugIns/MuseGadgetRunner.xctest），或在 input.xctest 里设 runner_mode=inprocess")
        }
        if l.hasPrefix("needs_fresh_process") || l.hasPrefix("test_host") {
            return ("test host 方式没有开起来", "把 Muse Gadget 从后台划掉重新打开，再点「开启」；还不行就把记录页「test host」那几行截图发给开发者（也可用 input.xctest runner_mode=inprocess 换回旧方式）")
        }
        if l.hasPrefix("session_dead") || l.contains("more than once") {
            return ("自动化会话断了", "重建会话也失败了：把 Muse Gadget 从后台划掉重新打开")
        }
        if l.hasPrefix("tunnel") || l.contains("lockdown") || l.contains("authorize timed out") {
            return ("开发者服务没连上", "首页第 2 步点「连接」；先确认回环 VPN 和 Wi-Fi 都开着")
        }
        if l.hasPrefix("ddi") || l.contains("developer disk image") || l.contains("no xctest under") {
            return ("开发者镜像（DDI）没挂上", "首页第 3 步点「挂载」（要联网）；还不行就重启这台 \(thisDevice)，重启后再挂载（要联网）")
        }
        if l.contains("unknown:") || l.contains("no answer within") {
            return ("手机没回应开启自动化", "解锁手机看一眼：重启后第一次开启时 iOS 会要你输入锁屏密码，输入后再点「开启」")
        }
        if l.hasPrefix("xctest_unavailable") || l.contains("not authorized") || l.contains("ui testing") {
            return ("testmanagerd 不让本 App 操作界面", UIAccess.hint)
        }
        if l.contains("automation") || l.contains("disabled") {
            let setting = "打开「设置 › 开发者 › 启用 UI 自动化」（找不到「开发者」就先在「设置 › 隐私与安全性」里打开开发者模式）"
            return ("iOS 没允许自动化", iosMajor < 27 ? "\(setting)，再回来点「开启」"
                                                    : "\(setting)；没有这个开关就把 Muse Gadget 从后台划掉重新打开，再点「开启」")
        }
        return ("开启失败", "把 Muse Gadget 从后台划掉重新打开，再点「开启」；还不行把「记录」页截图发给开发者")
    }
}


/// Notices when the main thread stops answering (it runs the Muse link and the
/// screen) while an XCTest call is under way, and writes it to 记录 with how
/// long, so a stall can be traced to the step that caused it. Idle otherwise:
/// the watching thread sleeps until a call begins (no wake-ups, no battery).
final class MainWatch: @unchecked Sendable {
    private static let lock = NSLock()
    private static var started = false
    private static var active = 0
    private static let wake = DispatchSemaphore(value: 0)
    private static var stalls: [String] = []

    static func start() {
        lock.lock(); defer { lock.unlock() }
        guard !started else { return }
        started = true
        let t = Thread {
            while true {
                lock.lock(); let on = active > 0; lock.unlock()
                if !on { wake.wait(); continue }
                let answered = DispatchSemaphore(value: 0)
                let sent = Date()
                DispatchQueue.main.async { answered.signal() }
                if answered.wait(timeout: .now() + 3) == .timedOut {
                    _ = EventLog.add("主线程卡住了（3 秒没响应），在等它…")
                    answered.wait()
                    let line = "主线程卡了 \(String(format: "%.0f", Date().timeIntervalSince(sent))) 秒"
                    _ = EventLog.add(line)
                    lock.lock(); stalls.append(EventLog.line(line)); if stalls.count > 10 { stalls.removeFirst() }; lock.unlock()
                }
                Thread.sleep(forTimeInterval: 1)
            }
        }
        t.name = "MuseGadget.mainwatch"
        t.start()
    }

    /// Watch from now until the matching end().
    static func begin() {
        lock.lock(); active += 1; let first = active == 1; lock.unlock()
        if first { wake.signal() }
    }

    static func end() {
        lock.lock(); active = max(0, active - 1); lock.unlock()
    }

    static func report() -> [String] {
        lock.lock(); defer { lock.unlock() }
        return stalls
    }
}

/// What one command's run did about automation the idle stop had ended: set by
/// Commands.runBounded around the command (task-local, so every await inside sees
/// it), filled by XCTSession.reopenAfterIdle, answered as automation_reopened /
/// reopen_ms (or an honest failure when the reopen did not work).
final class XCTReopen: @unchecked Sendable {
    @TaskLocal static var current: XCTReopen?

    private let lock = NSLock()
    private var ms: Int?
    private var error: String?

    func done(_ ms: Int) { lock.lock(); self.ms = ms; error = nil; lock.unlock() }
    func failed(_ e: String) { lock.lock(); if ms == nil { error = e }; lock.unlock() }

    var state: (ms: Int?, error: String?) { lock.lock(); defer { lock.unlock() }; return (ms, error) }

    /// The refusal of a command whose reopen failed: nothing was sent.
    static func failure(_ what: String, _ e: String) -> [String: Any] {
        let needsUser = e.hasPrefix("automation_needs_user")
        var r: [String: Any] = ["ok": false, "route": "none", "automation_state": "idle_stopped",
                                "reason": needsUser ? "automation_needs_user" : "xctest_unavailable",
                                "error": "\(needsUser ? "automation_needs_user" : "xctest_unavailable"): 自动化空闲停止后，收到命令自动重新开启没有成功，\(what)没有发出（\(e)）",
                                "hint": needsUser ? "解锁手机，弹出密码框就输入锁屏密码，然后再发一次" : UIAccess.hint,
                                "setting": UIAccess.settingPath, "automation_reopen_error": e]
        for (k, v) in UIAccess.report { r[k] = v }
        return r
    }

    /// The command's answer with what the reopen did.
    func annotate(_ r: [String: Any]) -> [String: Any] {
        let st = state
        var out = r
        if let ms = st.ms {
            if (out["ok"] as? Bool) == true {
                var p = out["payload"] as? [String: Any] ?? [:]
                p["automation_reopened"] = true
                p["reopen_ms"] = ms
                out["payload"] = p
            } else {
                out["automation_reopened"] = true
                out["reopen_ms"] = ms
            }
        } else if let e = st.error, (out["ok"] as? Bool) != true {
            out["automation_reopened"] = false
            if out["automation_reopen_error"] == nil { out["automation_reopen_error"] = e }
            if out["reason"] == nil {
                out["reason"] = e.hasPrefix("automation_needs_user") ? "automation_needs_user" : "xctest_unavailable"
                if out["hint"] == nil { out["hint"] = UIAccess.hint }
            }
        }
        return out
    }
}
