import SwiftUI
import UIKit
import UniformTypeIdentifiers

@main
struct MuseGadgetApp: App {
    init() {
        EventLog.startHeartbeat()
        Task.detached(priority: .utility) { FileDownloads.cleanStale() }
        // Below 27 only (legacy XCTest path): how the last test host ended; a process
        // DVT relaunched reconnects and sets XCTest up at once. Nothing on 27+.
        XCTSession.boot()
    }
    var body: some Scene {
        WindowGroup { ThemedRoot() }
    }
}

/// Applies the owner's accent and dark / light choice to the whole app.
struct ThemedRoot: View {
    @ObservedObject private var look = Look.shared
    var body: some View {
        ContentView()
            .tint(look.accent.a)
            .preferredColorScheme(Palette.scheme(look.mode))
    }
}

/// Step 1 of the iOS gadget: prove that this iPhone can see and touch itself
/// through its own developer services (pair, tunnel, Developer Disk Image,
/// screenshot, tap, keys). The Muse link comes next, on top of these calls.
@MainActor
final class Lab: ObservableObject {
    @Published var log: [String] = []
    @Published var busy = false
    @Published var needPin = false
    /// iOS 27 on-device pairing: the code to type in Settings.
    @Published var showPin = ""
    @Published var hostPairing = false
    private var advert: NetService?
    private var advertWatch: AdvertWatch?
    @Published var pin = ""
    @Published var shot: UIImage?
    @Published var paired = false
    /// Developer-services tunnel is open / the Developer Disk Image is mounted.
    @Published var connected = false
    @Published var ddiMounted = false
    /// The loopback VPN as the interfaces show it, checked every 2 s in front.
    @Published var vpn: LoopbackVPN.State = LoopbackVPN.state()
    private var vpnTimer: Timer?
    /// Services the phone did not offer at the last check (empty = all there).
    @Published var missing: [String] = []
    /// The imported pairing the tunnel uses: "rp" (Remote pairing / on-device), "lockdown", nil = none.
    @Published var pairingKind: String?
    /// Service lists already written to 记录 (each distinct one once, at most a few).
    private var loggedServiceLists: Set<String> = []
    /// The last DDI file import / delete, shown under step 3 and in 开发者镜像.
    @Published var ddiNote = ""


    init() {
        // A reinstall loses the app's folder but not the Keychain: put the pairing back first.
        let restored = PairingVault.restore(into: Bridge.supportDir)
        log = EventLog.recent(300)
        let r = Bridge.initialize()
        DDIProgress.shared.log = { [weak self] line in
            if let self { self.say(line) } else { EventLog.add(line) }
        }
        paired = (r["paired"] as? Bool) ?? false
        pairingKind = r["kind"] as? String
        if paired { PairingVault.save(from: Bridge.supportDir) }
        say(paired ? (restored.contains("rp_pairing.plist") || restored.contains("lockdown_pairing.plist") ? "已从钥匙串恢复配对，可以直接点「连接」" : "已配对过，可以直接点「连接」")
                   : "还没配对：先开好回环 VPN 和 Wi-Fi，再点「配对」")
        // The status rows must show what is true now, not what the last 连接 saw:
        // re-check each time the app comes to the front (VPN may have switched).
        NotificationCenter.default.addObserver(forName: UIApplication.didBecomeActiveNotification, object: nil, queue: .main) { [weak self] _ in
            Task { @MainActor in
                self?.watchVPN(true)
                self?.recheck()
            }
        }
        NotificationCenter.default.addObserver(forName: UIApplication.willResignActiveNotification, object: nil, queue: .main) { [weak self] _ in
            Task { @MainActor in self?.watchVPN(false) }
        }
        // XCTest reported a failure on the main thread (it would have ended the
        // app): write it down so it is seen and fixed, not just survived.
        NotificationCenter.default.addObserver(forName: Notification.Name("MGXCTFailure"), object: nil, queue: .main) { n in
            EventLog.add("XCTest 在主线程报了失败（已拦下，没有闪退，请把这行发给开发）：\(String(describing: n.object ?? "").prefix(300))")
        }
        NotificationCenter.default.addObserver(forName: UIApplication.didEnterBackgroundNotification, object: nil, queue: .main) { _ in
            EventLog.appState = "后台"
            EventLog.add("App 进入后台")
        }
        NotificationCenter.default.addObserver(forName: UIApplication.willEnterForegroundNotification, object: nil, queue: .main) { _ in
            EventLog.appState = "前台"
            EventLog.add("App 回到前台")
        }
        watchVPN(true)
        HumanInput.shared.start()
        // Below 27, once: a touch_rotation=record stored by a build before 6a1a55a is dropped.
        ScreenGeo.migrateStoredRotation()
        // keep_awake volume: one outputVolume KVO observer for the app's lifetime (VolumeWatch.swift).
        VolumeWatch.shared.start()
    }

    /// While the app is in front, look at the VPN every 2 s; when it comes up
    /// (or gets the right address), connect at once instead of waiting.
    func watchVPN(_ on: Bool) {
        vpnTimer?.invalidate(); vpnTimer = nil
        guard on else { return }
        vpnTimer = Timer.scheduledTimer(withTimeInterval: 2, repeats: true) { [weak self] _ in
            Task { @MainActor in
                guard let self else { return }
                let now = LoopbackVPN.state()
                guard now != self.vpn else { return }
                let was = self.vpn
                self.vpn = now
                self.say("VPN：\(LoopbackVPN.hint(now))")
                if now == .on || (was == .off && now == .otherVPN) { self.recheck() }
            }
        }
    }

    /// Quietly re-open the tunnel and refresh 连接 / 挂载 (no log line unless something changed).
    func recheck() {
        // Pick up what happened in the background; read the file off the main thread.
        Task.detached {
            let recent = EventLog.recent(300)
            await MainActor.run { self.log = recent }
        }
        guard paired, !busy else { return }
        Task.detached {
            let r = await Bridge.run { Bridge.status() }
            let ok = (r["ok"] as? Bool) == true
            let mounted = ok && (r["ddi_mounted"] as? Bool) == true
            let missing = (r["missing"] as? [String]) ?? []
            let error = r["error"] as? String
            await MainActor.run {
                if ok != self.connected || mounted != self.ddiMounted {
                    if !ok { self.say("开发者服务断开了：\(error ?? "")，点「连接」重试") }
                    else if !mounted, !missing.isEmpty { self.say("开发者服务不全：缺 \(missing.joined(separator: "、"))") }
                }
                if ok { self.noteServices(r) }
                self.connected = ok
                self.ddiMounted = mounted
                self.missing = missing
            }
        }
    }

    /// Developer services missing: write the full RSD service list to 记录 (names
    /// only, nothing secret), so a report shows what the device did offer. Each
    /// distinct list once, at most 3 per launch.
    func noteServices(_ r: [String: Any]) {
        guard let missing = r["missing"] as? [String], !missing.isEmpty,
              let names = r["names"] as? [String], !names.isEmpty else { return }
        let key = names.joined(separator: ",")
        guard loggedServiceLists.count < 3, loggedServiceLists.insert(key).inserted else { return }
        say("开发者服务清单（诊断用，缺 \(missing.joined(separator: "、"))；共 \(names.count) 个）：\(names.joined(separator: ", "))")
    }

    func say(_ line: String) {
        log.insert(EventLog.add(line), at: 0)
        if log.count > 300 { log.removeLast() }
    }

    private func describe(_ r: [String: Any]) -> String {
        if (r["ok"] as? Bool) == true {
            var copy = r
            copy.removeValue(forKey: "ok")
            copy.removeValue(forKey: "names")
            if copy.isEmpty { return "成功" }
            return "成功 " + copy.map { "\($0.key)=\($0.value)" }.sorted().joined(separator: " ")
        }
        return "失败：\(r["error"] ?? "未知错误")"
    }

    /// Run a blocking bridge call off the main thread and log what it said.
    func run(_ title: String, _ work: @escaping @Sendable () -> [String: Any], then: (([String: Any]) -> Void)? = nil) {
        guard !busy else { return }
        busy = true
        say("\(title)…")
        // Keep running for a while after the user switches to another app.
        var bg = UIBackgroundTaskIdentifier.invalid
        bg = UIApplication.shared.beginBackgroundTask(withName: title) {
            UIApplication.shared.endBackgroundTask(bg)
        }
        Task.detached {
            let r = await Bridge.run(work)
            await MainActor.run {
                UIApplication.shared.endBackgroundTask(bg)
                self.busy = false
                self.say("\(title)：\(self.describe(r))")
                then?(r)
            }
        }
    }

    // MARK: pairing

    private var finder: PortFinder?

    func clearLog() { log.removeAll(); EventLog.clear() }

    func unmount() {
        run("卸载 DDI", { let r = Bridge.unmountDDI(); DDI.forgetMounted(); return r }) { r in
            if (r["ok"] as? Bool) == true { self.ddiMounted = false; self.recheck() }
        }
    }

    /// iOS 27+: we advertise ourselves as a computer; the user taps
    /// "Pair with Muse Gadget" in Settings › Privacy & Security › Developer Mode
    /// and types the code we show.
    func pairOnDevice() {
        guard !busy else { return }
        let r = Bridge.hostPairBegin("Muse Gadget")
        guard (r["ok"] as? Bool) == true, let port = r["port"] as? Int, let service = r["service"] as? String else {
            say("配对：启动失败 \(r["error"] ?? "")")
            return
        }
        let txt = (r["txt"] as? [String: String]) ?? [:]
        let svc = NetService(domain: "local.", type: "_remotepairing-pairable-host._tcp.", name: service, port: Int32(port))
        svc.setTXTRecord(NetService.data(fromTXTRecord: txt.mapValues { Data($0.utf8) }))
        let watch = AdvertWatch { [weak self] text in self?.say(text) }
        svc.delegate = watch
        advertWatch = watch
        svc.publish()
        advert = svc
        say("配对：已在本机广播「Muse Gadget」（端口 \(port)）")
        busy = true
        hostPairing = true
        KeepAlive.shared.start()   // stay alive while the user is in Settings
        say("配对：去「设置 › 隐私与安全性 › 开发者模式」，往下拉点「与 Muse Gadget 配对」，再回来看配对码")
        Task {
            var last = ""
            var seen = 0
            while true {
                try? await Task.sleep(nanoseconds: 500_000_000)
                let s = await Bridge.run { Bridge.pairState() }
                let steps = s["steps"] as? [String] ?? []
                if steps.count > seen {
                    for line in steps[seen...] { say("配对过程：\(line)") }
                    seen = steps.count
                }
                let state = s["state"] as? String ?? ""
                if state == last { continue }
                last = state
                switch state {
                case "waiting":
                    if let e = s["error"] as? String { say("配对这次没成：\(e)。还在等，可以在设置里再点一次配对") }
                case "connected": say("配对：\(thisDevice) 已连上，等待配对码…")
                case "show_pin":
                    showPin = s["pin"] as? String ?? ""
                    say("配对码：\(showPin)（在设置里输入）")
                case "paired", "failed":
                    advert?.stop(); advert = nil
                    busy = false; hostPairing = false; showPin = ""
                    if !UserDefaults.standard.bool(forKey: "muse_online") { KeepAlive.shared.stop() }
                    if state == "paired" {
                        paired = true
                        PairingVault.save(from: Bridge.supportDir)
                        say("配对成功，已存进钥匙串（删 App 重装也在）。点「连接」")
                    } else {
                        say("配对失败：\(s["error"] ?? "")")
                    }
                    return
                default: break
                }
            }
        }
    }

    /// iOS / iPadOS 27 lists pairable hosts in Settings (on-device pairing); older
    /// systems need a pairing file made on a computer.
    static var onDevicePairing: Bool { ProcessInfo.processInfo.operatingSystemVersion.majorVersion >= 27 }
    static var systemVersion: String {
        let v = ProcessInfo.processInfo.operatingSystemVersion
        return "\(UIDevice.current.systemName) \(v.majorVersion).\(v.minorVersion)"
    }

    /// 导入配对文件: the file a computer made for this device (idevice_pair's
    /// 「Remote pairing」 recommended; lockdown files from iloader / jitterbugpair too).
    func importPairing(_ url: URL) {
        let scoped = url.startAccessingSecurityScopedResource()
        defer { if scoped { url.stopAccessingSecurityScopedResource() } }
        guard let data = try? Data(contentsOf: url) else {
            say("导入配对：读不了这个文件"); return
        }
        importPairing(data: data)
    }

    /// 从剪贴板导入: the pairing file's text copied on the Mac (Universal Clipboard),
    /// as the plist itself or base64. The clipboard is emptied once it is imported.
    func importPairingFromClipboard() {
        let board = UIPasteboard.general
        var data: Data?
        if let text = board.string?.trimmingCharacters(in: .whitespacesAndNewlines), !text.isEmpty {
            if text.hasPrefix("<") {
                data = Data(text.utf8)
            } else {
                let compact = text.components(separatedBy: .whitespacesAndNewlines).joined()
                data = Data(base64Encoded: compact)
            }
        } else if let raw = board.data(forPasteboardType: UTType.propertyList.identifier)
                    ?? board.data(forPasteboardType: UTType.xmlPropertyList.identifier) {
            data = raw
        }
        guard let data else {
            say("剪贴板里没有配对文件：在 Mac 上用文本编辑打开配对文件，全选复制（或终端 pbcopy < 文件），再点一次"); return
        }
        importPairing(data: data) { ok in if ok { UIPasteboard.general.items = [] } }
    }

    /// Off the main thread: the bridge may ask the device for its UDID (3 s at most)
    /// to refuse a lockdown file made for another device.
    private func importPairing(data: Data, done: ((Bool) -> Void)? = nil) {
        guard !busy else { say("导入配对：上一个操作还没完成，稍后再导入"); done?(false); return }
        let tmp = FileManager.default.temporaryDirectory.appendingPathComponent("import-pairing-\(UUID().uuidString).plist")
        guard (try? data.write(to: tmp, options: .completeFileProtection)) != nil else {
            say("导入配对：存不了临时文件"); done?(false); return
        }
        busy = true
        let path = tmp.path
        Task {
            let r = await Bridge.run { Bridge.importPairing(path) }
            try? FileManager.default.removeItem(at: tmp)
            busy = false
            let ok = (r["ok"] as? Bool) == true
            if ok { importDone(r) } else { say("导入配对失败：\(r["error"] ?? "")") }
            done?(ok)
        }
    }

    /// The device's UDID the bridge saved (device_udid.txt) belongs to this device
    /// only: never in a backup, or a restore onto another device would refuse its
    /// own pairing file at import.
    static func keepUDIDLocal() {
        var url = Bridge.supportDir.appendingPathComponent("device_udid.txt")
        guard FileManager.default.fileExists(atPath: url.path) else { return }
        var values = URLResourceValues()
        values.isExcludedFromBackup = true
        try? url.setResourceValues(values)
    }

    private func importDone(_ r: [String: Any]) {
        Lab.keepUDIDLocal()
        paired = true
        let kind = r["kind"] as? String
        pairingKind = kind
        // The other kind's file is gone from the folder: take it out of the Keychain
        // too, or the next launch's restore would bring it back.
        var removed = ""
        if let name = r["removed"] as? String {
            PairingVault.remove(name)
            removed = name == "rp_pairing.plist" ? "；之前导入的 Remote pairing 文件已删掉（钥匙串里的也删了）"
                                                 : "；之前导入的 Lockdown 文件已删掉（钥匙串里的也删了）"
        }
        PairingVault.save(from: Bridge.supportDir)
        if kind == "lockdown" {
            let udid = (r["udid"] as? String).map { "，设备 \($0)" } ?? ""
            let unchecked = (r["device_udid_source"] as? String) == "unknown" ? "（这台的 UDID 暂时读不到，连接时第 3 步再核对）" : ""
            say("配对文件已导入：Lockdown 类型\(udid)，已存进钥匙串\(removed)\(unchecked)。iOS/iPadOS 17–26 推荐用 idevice_pair 生成的「Remote pairing」文件：有些设备会在第 2 步拒绝 Lockdown 文件。开好回环 VPN 后点「连接」")
        } else {
            say("配对文件已导入：Remote pairing 文件，已存进钥匙串\(removed)。开好回环 VPN 后点「连接」")
        }
        if connected { connect() }
    }

    /// Find this phone's RemotePairing port over Bonjour, then pair on it.
    func pair() {
        guard !busy else { return }
        busy = true
        say("配对：查找本机配对端口…")
        let f = PortFinder()
        finder = f
        f.find { [weak self] list in
            guard let self else { return }
            self.finder = nil
            let mine = list.filter { $0.own }
            let pick = mine.first { $0.type.hasPrefix("_remotepairing._tcp") } ?? mine.first
            if let pick {
                _ = Bridge.setRpPort(UInt16(pick.port))
                self.say("配对：本机端口 \(pick.port)（\(pick.type)）")
            } else {
                let seen = list.map { "\($0.name):\($0.port)" }.joined(separator: ", ")
                self.say("配对：没找到本机的配对服务\(seen.isEmpty ? "" : "（看到 \(seen)）")，先试默认端口。没有就先打开「设置 › 隐私与安全性 › 开发者模式」的配对页面再点配对")
            }
            self.busy = false
            self.startPair()
        }
    }

    private func startPair() {
        guard !busy else { return }
        _ = Bridge.pairBegin()
        say("配对：连接 10.7.0.1…")
        busy = true
        Task {
            var last = ""
            while true {
                try? await Task.sleep(nanoseconds: 500_000_000)
                let s = await Bridge.run { Bridge.pairState() }
                let state = s["state"] as? String ?? ""
                if state != last {
                    last = state
                    switch state {
                    case "need_pin":
                        needPin = true
                        say("去「设置 › 隐私与安全性 › 开发者模式」点「与 Muse Gadget 配对」（或看弹出的配对码），把码填到下面")
                    case "verifying": say("配对：校验中…")
                    case "paired":
                        needPin = false; busy = false; paired = true
                        PairingVault.save(from: Bridge.supportDir)
                        say("配对成功，已存进钥匙串（删 App 重装也在）。点「连接」")
                        return
                    case "failed":
                        needPin = false; busy = false
                        say("配对失败：\(s["error"] ?? "")")
                        return
                    default: break
                    }
                }
            }
        }
    }

    func submitPin() {
        let code = pin.trimmingCharacters(in: .whitespaces)
        guard !code.isEmpty else { return }
        say(describe(Bridge.pairPin(code)) == "成功" ? "已提交配对码" : "提交配对码失败")
        needPin = false
        pin = ""
    }

    // MARK: developer services

    func connect() {
        // The port can change after a restart: look it up again first.
        let f = PortFinder()
        finder = f
        f.find(seconds: 3) { [weak self] list in
            guard let self else { return }
            self.finder = nil
            let mine = list.filter { $0.own }
            let seen = list.map { "\($0.type.replacingOccurrences(of: "._tcp.", with: ""))=\($0.port)\($0.own ? "（本机）" : "")" }
            if let pick = mine.first(where: { $0.type.hasPrefix("_remotepairing._tcp") }) ?? mine.first {
                _ = Bridge.setRpPort(UInt16(pick.port))
                self.say("RemotePairing 端口：用 \(pick.port)；Bonjour 看到 \(seen.joined(separator: "，"))")
            } else {
                let kept = Bridge.setRpPort(0)["port"] as? Int ?? 0
                self.say("RemotePairing 端口：Bonjour 没找到本机的，沿用 \(kept)\(seen.isEmpty ? "" : "；看到 " + seen.joined(separator: "，"))")
            }
            self.connectNow()
        }
    }

    private func connectNow() {
        run("连接", { Bridge.connect() }) { r in
            self.connected = (r["ok"] as? Bool) == true
            self.ddiMounted = self.connected && (r["ddi_mounted"] as? Bool) == true
            self.missing = (r["missing"] as? [String]) ?? []
            if self.connected { self.noteServices(r); Lab.keepUDIDLocal() }
            if (r["ok"] as? Bool) == true, (r["ddi_mounted"] as? Bool) != true {
                self.say("开发者磁盘镜像还没挂载：点「挂载 DDI」（需要联网，约 20 MB）")
            }
        }
    }

    /// The disk image itself is missing (not just a service that has not come up yet).
    /// Any developer service missing: mounting again is the remedy (a tunnel
    /// re-open was tried first by recheck). Missing HID/appservice after a
    /// fresh tunnel means the phone did not start the image's services.
    var needsMount: Bool { connected && !ddiMounted }

    /// The owner's own DDI files (Files / AirDrop), copied into this device's image folder.
    func importDDI(_ urls: [URL]) {
        guard !busy else { ddiNote = "正在挂载，等它完成再导入"; return }
        busy = true
        ddiNote = "正在导入…"
        Task.detached {
            let r = DDI.importFiles(urls)
            await MainActor.run {
                self.busy = false
                self.ddiNote = r.text
                self.say(r.text)
            }
        }
    }

    /// Delete the downloaded / imported image (e.g. after a broken download); 挂载 fetches it again.
    func deleteDDIFiles() {
        guard !busy else { return }
        let n = DDI.removeDownloaded()
        ddiNote = n > 0 ? "已删除 \(n) 个镜像文件，下次「挂载」会重新下载" : "没有已下载的镜像文件"
        say("删除已下载的镜像：\(ddiNote)")
    }

    func mount() {
        ddiNote = ""
        run("挂载 DDI", { DDI.mount() }) { r in
            guard (r["ok"] as? Bool) == true else { return }
            if r["missing"] != nil {
                self.missing = (r["missing"] as? [String]) ?? []
                self.noteServices(r)
            }
            self.recheck()
        }
    }

    /// Turn on this app's own XCTest automation now (首页 step 5), so the
    /// passcode prompt and the banner come while the person is looking.
    func startTyping() {
        Task {
            if await XCTSession.shared.ready(.write, force: true) == nil {
                // On: now prove testmanagerd lets it drive the screen (iPadOS 26 turned it
                // "on" while every tap and read was refused).
                if let e = await XCTSession.shared.checkUIAccess(force: true), UIAccess.current.state == .denied {
                    say("UI 自动化开着，但系统不让本 App 操作界面（\(e)）：\(UIAccess.hint)")
                } else {
                    say("UI 自动化已开启（点按、读界面、打中文）")
                }
            }
            else { say("UI 自动化没开成：\(AutomationStatus.shared.hint)") }
            recheck()
        }
    }

    /// Stop it now (首页 step 5's 停止): the banner goes; Muse turns it on again when it needs it.
    func stopTyping() {
        Task {
            if await XCTSession.shared.close("手动停止") { say("UI 自动化已停止，Muse 需要时会自动重新开启") }
            else { say("正在打字，没有停止；稍后再点") }
            recheck()
        }
    }

    /// Delete the screenshots this app saved and hide the preview.
    func clearShots() {
        for name in ["screen.png", "muse-screen.png"] {
            try? FileManager.default.removeItem(at: Bridge.supportDir.appendingPathComponent(name))
        }
        shot = nil
        say("截图已清空")
    }

    func screenshot() {
        let url = Bridge.supportDir.appendingPathComponent("screen.png")
        run("截图", { Bridge.screenshot(to: url) }) { r in
            if (r["ok"] as? Bool) == true { self.shot = UIImage(contentsOfFile: url.path) }
        }
    }

    @Published var wdaBundle = UserDefaults.standard.string(forKey: Commands.wdaBundleKey) ?? ""

    /// Experiment: read the tree inside this app and log each step.
    func tryInProcess() {
        busy = true
        say("内置读取：5 秒后开始，先切到要读的 App（比如设置）")
        Task {
            try? await Task.sleep(nanoseconds: 5_000_000_000)
            _ = await Commands.ensureInProcess(force: true)
            let (nodes, error) = await Commands.readTreeInProcess()
            for line in Commands.xctLog { say("内置读取：\(line)") }
            Commands.xctLog.removeAll()
            if let error {
                say("内置读取失败：\(error)")
            } else {
                let app = Commands.activeApp["bundle_id"] as? String ?? ""
                let sample = nodes.filter { !$0.label.isEmpty }.prefix(5).map { "\($0.cls) \($0.label)" }.joined(separator: "、")
                say("内置读取成功：\(app) 共 \(nodes.count) 个元素，例如 \(sample)")
            }
            busy = false
        }
    }

    /// Start WebDriverAgent (if needed) and count the elements on screen.
    func startWDA() {
        UserDefaults.standard.set(wdaBundle.trimmingCharacters(in: .whitespaces), forKey: Commands.wdaBundleKey)
        busy = true
        say("WDA：启动中（最多 45 秒）…")
        Task {
            if let e = await Commands.ensureWDA() {
                say("WDA：\(e)")
            } else {
                let (nodes, error) = await Commands.readTree()
                if let error { say("WDA：读树失败 \(error)") } else { say("WDA：已运行，当前界面 \(nodes.count) 个元素") }
                wdaBundle = UserDefaults.standard.string(forKey: Commands.wdaBundleKey) ?? wdaBundle
            }
            busy = false
        }
    }

    /// Wait a few seconds so the user can switch to the Home Screen first.
    func delayed(_ title: String, _ work: @escaping @Sendable () -> [String: Any]) {
        run(title + "（3 秒后，先切到桌面）", {
            Thread.sleep(forTimeInterval: 3)
            return work()
        })
    }
}

/// The Muse side: every paired account goes online together, runs what its Muse sends.
@MainActor
final class Online: ObservableObject {
    let accounts = Accounts.shared
    @Published var on = false
    @Published var relayText = UserDefaults.standard.string(forKey: MuseServerHosts.relayKey) ?? ""
    @Published var relayNote = ""
    @Published var proxyText = MuseProxy.text
    @Published var proxyNote = ""

    init() {
        on = UserDefaults.standard.bool(forKey: "muse_online") && accounts.anyPaired
        KeepAlive.shared.boot()
        if on { start() }
    }

    /// Keep showing as a paired computer (Settings › Developer › 配对的电脑) while online.
    private var advert: NetService?
    private func advertise(_ on: Bool) {
        advert?.stop(); advert = nil
        // Off unless turned on (UserDefaults "host_advert"): the advert carries the
        // pairable-host TXT (flags=1), so the phone keeps listing it under 其他设备 as
        // "Pair with Muse Gadget" instead of as a paired computer, and when the user
        // pairs again the phone can reach this listener (which hangs up at once)
        // instead of the pairing one, so no code ever shows.
        guard on, UserDefaults.standard.bool(forKey: "host_advert") else { return }
        Task.detached {
            let r = await Bridge.run { Bridge.hostAdvert("Muse Gadget") }
            guard (r["ok"] as? Bool) == true, let port = r["port"] as? Int, let service = r["service"] as? String else { return }
            let txt = (r["txt"] as? [String: String]) ?? [:]
            await MainActor.run {
                guard self.on, self.advert == nil else { return }
                let svc = NetService(domain: "local.", type: "_remotepairing-pairable-host._tcp.", name: service, port: Int32(port))
                svc.setTXTRecord(NetService.data(fromTXTRecord: txt.mapValues { Data($0.utf8) }))
                svc.publish()
                self.advert = svc
            }
        }
    }

    func start() {
        advertise(true)
        KeepAlive.shared.start()
        // Open the developer-services tunnel early so the first command is quick.
        Task.detached { _ = await Bridge.run { Bridge.connect() } }
        accounts.setOnline(true)
    }

    func set(_ value: Bool) {
        on = value && accounts.anyPaired
        UserDefaults.standard.set(on, forKey: "muse_online")
        if on { start() } else {
            advertise(false); accounts.setOnline(false); KeepAlive.shared.stop()
            // Going offline ends automation mode and its "自动化正在运行" banner.
            Task { await XCTSession.shared.close("下线", evenIfBusy: true) }
        }
    }

    /// Save the proxy (网络代理) and reconnect so it takes effect now.
    func saveProxy() {
        do {
            let spec = try MuseProxy.parse(proxyText)
            let value = proxyText.trimmingCharacters(in: .whitespacesAndNewlines)
            UserDefaults.standard.set(value, forKey: MuseProxy.key)
            proxyText = value
            proxyNote = spec.map { "已保存：API 和 Noise 经 \($0.shown) 连接" } ?? "已清空：直连"
            if on { accounts.reconnectAll() }
        } catch let e as MuseProxy.ParseError {
            proxyNote = e.message
        } catch {
            proxyNote = "\(error)"
        }
    }

    /// Save the relay (中转) and reconnect so it takes effect now.
    func saveRelay() {
        do {
            let value = try MuseServerHosts.normalizeRelay(relayText)
            UserDefaults.standard.set(value, forKey: MuseServerHosts.relayKey)
            relayText = value
            relayNote = value.isEmpty ? "已清空：直连官方服务器" : "已保存：API 和 Noise 经 \(value) 转发（端到端加密不变）"
            if on { accounts.reconnectAll() }
        } catch let e as MuseServerHosts.RelayError {
            relayNote = e.message
        } catch {
            relayNote = "\(error)"
        }
    }
}

/// Pair this iPhone/iPad as a new Muse device over Bluetooth, for the account chosen
/// (Accounts.pairTarget): it advertises "MG-ios"; on another phone, the Muse app adds it.
struct BluetoothPairing: View {
    @ObservedObject var accounts: Accounts
    @StateObject private var peripheral = MuseBLEPeripheral()
    @State private var token = ""
    @State private var note = ""

    private var target: String { accounts.pairTarget.trimmingCharacters(in: .whitespaces) }
    private var savedToken: Bool { Accounts.validName(target) && accounts.hasToken(target) }

    var body: some View {
        Section {
            TextField("账号名（英文、数字、- 或 _，如 main、dev1）", text: $accounts.pairTarget)
                .textInputAutocapitalization(.never).autocorrectionDisabled()
                .disabled(peripheral.isRunning)
            SecureField(savedToken ? "已保存令牌，可留空（填写则替换）" : "SDK 令牌（mgst_ 开头）", text: $token)
                .textInputAutocapitalization(.never).autocorrectionDisabled()
                .disabled(peripheral.isRunning)
            if accounts.link(target)?.paired == true {
                Text("「\(target)」已经配对过：这次配对成功后会替换它原来的配对（Muse App 里旧的设备记录要自己删）。")
                    .font(.footnote).foregroundStyle(.orange)
            }
            if peripheral.isRunning {
                Button("停止蓝牙配对", role: .destructive) {
                    peripheral.stop()
                    accounts.discardIfMadeForPairing(target)
                }
            } else {
                Button("开始蓝牙配对") { begin() }
            }
            Text(phaseText).font(.footnote).foregroundStyle(.secondary)
            if !note.isEmpty { Text(note).font(.footnote).foregroundStyle(.secondary) }
        } header: {
            Text("蓝牙配对（新账号或重新配对）")
        } footer: {
            Text("每个账号要用它自己 Muse 的 SDK 令牌。配对成功后这个账号自动上线（已打开「上线」时）。")
        }
        .onChange(of: peripheral.phase) { _, phase in
            // A failed pairing removes the account folder made for it (same rule as the computers).
            if case .failed = phase { accounts.discardIfMadeForPairing(target) }
        }
    }

    private func begin() {
        note = ""
        let name = target
        guard Accounts.validName(name) else { note = "账号名只能是 1–32 个英文字母、数字、- 或 _"; return }
        let typed = token.trimmingCharacters(in: .whitespacesAndNewlines)
        if !typed.isEmpty {
            let fresh = !accounts.exists(name)
            if let e = accounts.saveToken(name, typed) { note = e; return }
            if fresh { accounts.madeForPairing.insert(name) }
            token = ""
        }
        guard let use = Accounts.sdkToken(name) else { note = "先填这个账号的 SDK 令牌（mgst_ 开头）"; return }
        peripheral.onPaired = { record in
            MainActor.assumeIsolated { Accounts.shared.importRecord(record, into: name) }
        }
        peripheral.start(sdkToken: use)
    }

    private var phaseText: String {
        switch peripheral.phase {
        case .idle: return "在另一台手机的 Muse App 里：设置 › 设备 › 开发者模式打开社区设备，添加「MG-ios」。配对时保持这个页面打开。"
        case .starting: return "正在打开蓝牙…"
        case .advertising: return "正在为账号「\(target)」广播 MG-ios，去另一台手机的 Muse App 添加它"
        case .connected: return "Muse App 已连上，按提示确认"
        case .paired(let node): return "配对成功（\(node)），已存进账号「\(target)」"
        case .failed(let why): return "失败：\(why)"
        }
    }
}

struct MuseSection: View {
    @ObservedObject var online: Online
    @ObservedObject var accounts: Accounts

    var body: some View {
        Section {
            HStack {
                Circle().fill(accounts.anyConnected ? Palette.ok : (online.on ? Palette.warn : Color.gray)).frame(width: 9, height: 9)
                Text(accounts.summary).font(.subheadline)
            }
            Toggle("上线（所有已配对账号一起上线）", isOn: Binding(get: { online.on }, set: { online.set($0) }))
                .disabled(!accounts.anyPaired)
            DisclosureGroup("中转（可选，自备）") {
                TextField("中转域名，如 muse.example.com", text: $online.relayText)
                    .textInputAutocapitalization(.never)
                    .autocorrectionDisabled()
                    .keyboardType(.URL)
                Text("只写域名（可带 :端口），留空直连官方。中转转发 API 和 Noise（Noise 端到端加密）；配对仍按官方地址校验。部署方法和电脑版「编辑网络代理与中转」里的说明一样。")
                    .font(.footnote).foregroundStyle(.secondary)
                Button("保存中转") { online.saveRelay() }
                if !online.relayNote.isEmpty {
                    Text(online.relayNote).font(.footnote).foregroundStyle(.secondary)
                }
            }
            DisclosureGroup("网络代理（可选）") {
                TextField("如 socks5://127.0.0.1:1080 或 http://user:pass@host:8080", text: $online.proxyText, axis: .vertical)
                    .textInputAutocapitalization(.never)
                    .autocorrectionDisabled()
                    .keyboardType(.URL)
                Text("写法和电脑版 proxy.txt 一样：http://、https://、socks5://（可带 用户:密码@），或 direct；可写几行，用第一个。只给 Muse 的连接（API 和 Noise）用；留空直连。")
                    .font(.footnote).foregroundStyle(.secondary)
                Button("保存代理") { online.saveProxy() }
                if !online.proxyNote.isEmpty {
                    Text(online.proxyNote).font(.footnote).foregroundStyle(.secondary)
                }
            }
        } header: {
            Text("Muse")
        } footer: {
            Text("账号的导入、导出、备注、主账号、删除都在「首页 › 账号」里。")
        }
    }
}

/// One step of the setup checklist: a status dot, what it is, and its button.
struct StepRow: View {
    @ObservedObject var look = Look.shared
    let number: Int
    let title: String
    let detail: String
    let done: Bool
    var button: String? = nil
    var disabled = false
    var action: () -> Void = {}

    var body: some View {
        HStack(alignment: .center, spacing: 12) {
            ZStack {
                Circle().fill(done ? AnyShapeStyle(LinearGradient(colors: [look.accent.a, look.accent.b], startPoint: .topLeading, endPoint: .bottomTrailing))
                                   : AnyShapeStyle(Color.secondary.opacity(0.18)))
                    .frame(width: 28, height: 28)
                if done {
                    Image(systemName: "checkmark").font(.system(size: 13, weight: .bold)).foregroundStyle(.white)
                } else {
                    Text("\(number)").font(.system(size: 13, weight: .semibold)).foregroundStyle(.secondary)
                }
            }
            VStack(alignment: .leading, spacing: 2) {
                Text(title).font(.body.weight(.medium))
                Text(detail).font(.caption).foregroundStyle(.secondary)
            }
            Spacer(minLength: 8)
            if let button {
                Button(button, action: action)
                    .buttonStyle(.borderedProminent).controlSize(.small)
                    .disabled(disabled)
            }
        }
        .padding(.vertical, 4)
    }
}

/// Step 4 watches the Muse link itself so it updates when Muse connects.
struct MuseStepRow: View {
    @ObservedObject var accounts: Accounts
    var body: some View {
        StepRow(number: 4, title: "Muse 上线",
                detail: accounts.anyConnected ? "\(accounts.onlineCount) 个账号在线，Muse 可以控制这台 \(thisDevice)"
                    : (accounts.anyPaired ? "点上面的「上线」" : "先在下面「账号」里导入配对或蓝牙配对"),
                done: accounts.anyConnected)
    }
}

/// Step 5: this app's own XCTest automation, with what to switch on. On iOS 18-26 it
/// carries every tap, swipe, UI tree read and the orientation, not only Chinese typing.
struct TypingStepRow: View {
    @ObservedObject var status: AutomationStatus
    let busy: Bool
    let start: () -> Void
    let stop: () -> Void

    /// "空闲 90 秒自动停止，Muse 需要时会自动重新开启" (or that it stays on).
    private var idleLine: String {
        let n = XCTSession.idleClose
        return n > 0 ? "空闲 \(n) 秒自动停止，Muse 需要时会自动重新开启" : "不会自动停止"
    }

    private var detail: String {
        switch status.phase {
        case .ready: return "\(status.detail)。\(idleLine)"
        case .starting: return status.detail + "。如果弹出密码框，输入锁屏密码"
        case .failed: return "\(status.detail)：\(status.hint)"
        case .off, .reading:
            let below27 = ProcessInfo.processInfo.operatingSystemVersion.majorVersion < 27
            let setting = below27 ? "先打开「设置 › 开发者 › 启用 UI 自动化」，再点「开启」。" : "点「开启」。"
            let uses = below27 ? "这台设备上 Muse 的点按、滑动、读界面（控件树）和打中文都靠它，没有它全部不起作用。"
                               : "Muse 在微信等 App 里打中文、表情，以及读界面要用。"
            let lead = status.detail.hasPrefix("空闲") ? "\(status.detail)。" : ""
            return "\(lead)\(uses)\(setting)第一次会要你输入锁屏密码；开启后屏幕会显示「自动化正在运行」，属正常，同时按住两个音量键或点「停止」可以停止。\(idleLine)"
        }
    }

    private var on: Bool { status.phase == .ready }

    var body: some View {
        StepRow(number: 5, title: ProcessInfo.processInfo.operatingSystemVersion.majorVersion < 27
                    ? "开启 UI 自动化（点按、读界面、打中文都要）" : "开启 UI 自动化（打中文、读界面）",
                detail: detail, done: on,
                button: on ? "停止" : (status.phase == .starting ? "开启中" : "开启"),
                disabled: on ? false : (busy || status.phase == .starting),
                action: on ? stop : start)
    }
}

struct ContentView: View {
    @StateObject private var lab = Lab()
    @StateObject private var online = Online()
    @ObservedObject private var accounts = Accounts.shared
    @ObservedObject private var chat = ChatLog.shared
    @ObservedObject private var keep = KeepAlive.shared
    @ObservedObject private var look = Look.shared
    @Environment(\.colorScheme) private var scheme

    @State private var tab = 0
    @State private var importingPairing = false
    /// The file picker is for DDI files (several) rather than a pairing file.
    @State private var ddiImport = false
    @AppStorage(DDISource.key) private var ddiSource = DDISource.auto.rawValue
    @AppStorage(DDISource.customKey) private var ddiCustomBase = ""
    @ObservedObject private var ddiProgress = DDIProgress.shared
    @State private var choosingImport = false
    static let chatTab = 1
    static let museTab = 2

    var body: some View {
        TabView(selection: $tab) {
            page("Muse Gadget") {
                Section {
                    HeaderCard(online: online, accounts: accounts, lab: lab)
                        .listRowInsets(EdgeInsets())
                        .listRowBackground(Color.clear)
                }
                setupSection
                if lab.hostPairing || !lab.showPin.isEmpty || lab.needPin { pairingSection }
                AccountsSection(accounts: accounts, chat: chat,
                                openChat: { tab = Self.chatTab },
                                pair: { name in accounts.pairTarget = name; tab = Self.museTab })
            }
            .tabItem { Label("首页", systemImage: "house.fill") }.tag(0)

            ChatPage(chat: chat, accounts: accounts)
                .tabItem { Label("对话", systemImage: "bubble.left.and.bubble.right.fill") }
                .badge(chat.unread)
                .tag(Self.chatTab)

            page("Muse") {
                MuseSection(online: online, accounts: accounts)
                BluetoothPairing(accounts: accounts)
            }
            .tabItem { Label("Muse", systemImage: "antenna.radiowaves.left.and.right") }.tag(Self.museTab)

            page("工具") {
                Section {
                    NavigationLink {
                        List { logSection }
                            .scrollContentBackground(.hidden)
                            .background(Palette.background(scheme).ignoresSafeArea())
                            .navigationTitle("运行记录")
                    } label: {
                        Label("运行记录", systemImage: "list.bullet.rectangle")
                    }
                }
                toolSections
            }
            .tabItem { Label("工具", systemImage: "wrench.and.screwdriver.fill") }.tag(3)

            page("设置") {
                MediaToggles()
                backgroundSection
                Section {
                    NavigationLink {
                        GuardRulesView()
                            .scrollContentBackground(.hidden)
                            .background(Palette.background(scheme).ignoresSafeArea())
                    } label: {
                        Label("拦截规则", systemImage: "hand.raised.fill")
                    }
                } footer: {
                    Text("禁止 Muse 打开、操作的 App（如支付、银行）、链接和命令。")
                }
                AutoUnlockSection()
                FeedbackToggle()
                Section("外观") { LookPicker() }
            }
            .tabItem { Label("设置", systemImage: "gearshape.fill") }.tag(4)
        }
        // One picker for both (two .fileImporter on one view do not both work).
        .fileImporter(isPresented: $importingPairing,
                      allowedContentTypes: ddiImport ? [.data, .item] : [.propertyList, .xml, .data],
                      allowsMultipleSelection: ddiImport) { result in
            switch result {
            case .success(let urls):
                if ddiImport { lab.importDDI(urls) }
                else if let url = urls.first { lab.importPairing(url) }
            case .failure(let e):
                lab.say(ddiImport ? "导入镜像文件：没选到文件 \(e.localizedDescription)" : "导入配对：没选到文件 \(e.localizedDescription)")
            }
        }
    }

    /// One tab: a titled, themed list.
    private func page<C: View>(_ title: String, @ViewBuilder _ content: () -> C) -> some View {
        NavigationStack {
            List { content() }
                .scrollContentBackground(.hidden)
                .background(Palette.background(scheme).ignoresSafeArea())
                .navigationTitle(title)
                .navigationBarTitleDisplayMode(.inline)
        }
    }

    private var backgroundSection: some View {
        Section("后台") {
            HStack {
                Circle().fill(keep.alive ? Palette.ok : Palette.warn).frame(width: 9, height: 9)
                Text(keep.alive ? "定位保活中：切到别的 App、锁屏也会继续等 Muse 命令" : (keep.running ? "定位保活已开，但权限不是「始终」，锁屏会失效" : "没在保活（上线或配对时自动开启）")).font(.subheadline)
            }
            Text("定位权限：\(keep.locationStatus)").font(.footnote).foregroundStyle(.secondary)
            Toggle("离线也常驻", isOn: Binding(get: { keep.resident }, set: { keep.resident = $0 }))
            Text("默认只在上线、配对时保活，下线就停，省电。只用粗略定位，不存不传，不占声音和麦克风。上划关掉 App、重启手机后要重新打开一次。").font(.footnote).foregroundStyle(.secondary)
        }
    }

    @ViewBuilder private var toolSections: some View {
        Section {
            if lab.paired && Lab.onDevicePairing {
                Button(lab.hostPairing ? "等待配对中…" : "重新配对（本机）") { lab.pairOnDevice() }
                    .disabled(lab.busy)
            }
            Button(lab.paired ? "换一个配对文件（从剪贴板）" : "导入配对文件（从剪贴板）") { lab.importPairingFromClipboard() }
                .disabled(lab.busy)
            Button(lab.paired ? "换一个配对文件（选文件）" : "导入配对文件（选文件）") { ddiImport = false; importingPairing = true }
                .disabled(lab.busy)
        } header: {
            Text("配对")
        } footer: {
            Text(Lab.onDevicePairing
                 ? "配对丢了再用：点了 App 会重新广播，去「设置 › 隐私与安全性 › 开发者模式」点「与 Muse Gadget 配对」，配对码会显示在这里。也可以导入电脑生成的配对文件。"
                 : "\(Lab.systemVersion) 没有本机配对：在电脑上用 idevice_pair 为这台 \(thisDevice) 生成「Remote pairing」配对文件（推荐）；iloader、jitterbugpair 生成的 Lockdown 文件作备用（有些设备会在第 2 步拒绝）。Mac 上复制文件内容后点「从剪贴板」（同一 Apple ID 的通用剪贴板，导入后自动清空），或隔空投送后选文件。换一个文件会替换掉之前导入的。")
        }
        if lab.hostPairing || !lab.showPin.isEmpty || lab.needPin { pairingSection }
        Section {
            Button("挂载 DDI") { lab.mount() }.disabled(lab.busy || !lab.connected)
            if ddiProgress.active { DDIProgressRow(progress: ddiProgress) }
            Button("卸载 DDI", role: .destructive) { lab.unmount() }.disabled(lab.busy || !lab.connected)
            Text("卸载后截图、点按、打字都会停，要用时再挂载。").font(.footnote).foregroundStyle(.secondary)
            Picker("下载地址", selection: $ddiSource) {
                ForEach(DDISource.allCases, id: \.self) { Text($0.label).tag($0.rawValue) }
            }
            if ddiSource == DDISource.custom.rawValue {
                TextField("https://…/\(DDI.folderName(DDI.current.method))/", text: $ddiCustomBase)
                    .keyboardType(.URL).textInputAutocapitalization(.never).autocorrectionDisabled()
            }
            Button("导入镜像文件…") { ddiImport = true; importingPairing = true }.disabled(lab.busy)
            Button("删除已下载的镜像", role: .destructive) { lab.deleteDDIFiles() }.disabled(lab.busy)
            if !lab.ddiNote.isEmpty { Text(lab.ddiNote).font(.footnote) }
        } header: {
            Text("开发者镜像")
        } footer: {
            Text(ddiFooter)
        }
        Section("手动测试") {
            Button("截图") { lab.screenshot() }.disabled(lab.busy)
            Button("点屏幕正中") { lab.delayed("点屏幕正中") { Bridge.tap(0.5, 0.5) } }.disabled(lab.busy)
            Button("向上滑") { lab.delayed("向上滑") { Bridge.drag(0.5, 0.75, 0.5, 0.3) } }.disabled(lab.busy)
            Button("按 Home") { lab.delayed("按 Home") { Bridge.button("home") } }.disabled(lab.busy)
            Button("输入 hello") { lab.delayed("输入 hello") { Bridge.type("hello") } }.disabled(lab.busy)
            Button("旧方式配对（iOS 17–26）") { lab.pair() }.disabled(lab.busy)
        }
        if let shot = lab.shot {
            Section {
                Image(uiImage: shot).resizable().scaledToFit().frame(maxHeight: 360)
                    .clipShape(RoundedRectangle(cornerRadius: 10))
            } header: {
                HStack {
                    Text("截图")
                    Spacer()
                    Button("清空") { lab.clearShots() }.font(.footnote)
                }
            }
        }
        Section {
            DisclosureGroup("控件树、点按和中文打字（内置 XCTest）") {
                Text("App 自己加载开发者镜像里的 XCTest，不需要 WebDriverAgent。iOS 18–26 上点按、滑动、读控件树和打中文都要「设置 › 开发者 › 启用 UI 自动化」并在首页第 5 步开启；系统不让操作时 Muse 会直接报 xctest_unavailable，不会假装成功。")
                    .font(.footnote).foregroundStyle(.secondary)
                Button("试一次内置读取") { lab.tryInProcess() }.disabled(lab.busy)
            }
            DisclosureGroup("备用：WebDriverAgent（一般不用装）") {
                TextField("Runner 包名（留空自动找 .xctrunner）", text: $lab.wdaBundle)
                    .textInputAutocapitalization(.never).autocorrectionDisabled()
                Text("读控件树（ui.tree / ui.find / ui.act）要先用同一个 Apple ID 签名安装 WebDriverAgentRunner，并在 设置 › 通用 › VPN 与设备管理 里信任。Muse 第一次调用时会自动启动。")
                    .font(.footnote).foregroundStyle(.secondary)
                Button("启动 WDA 并读一次控件树") { lab.startWDA() }.disabled(lab.busy)
                Button("停止 WDA") { lab.run("停止 WDA", { Bridge.wdaStop() }) }.disabled(lab.busy)
            }
        }
    }

    private var logSection: some View {
        Section {
            HStack {
                Button("复制全部") { UIPasteboard.general.string = EventLog.all() }
                Spacer()
                Button("清空记录", role: .destructive) { lab.clearLog() }
            }
            .font(.footnote).buttonStyle(.borderless)
            if lab.log.isEmpty {
                Text("还没有记录").font(.footnote).foregroundStyle(.secondary)
            }
            ForEach(Array(lab.log.enumerated()), id: \.offset) { _, line in
                Text(line).font(.caption.monospaced()).textSelection(.enabled)
            }
        } footer: {
            Text("前台和后台发生的事都会存下来（连接、断开、Muse 指令、出错），App 被系统关掉后也还在，最多保留 3000 行。")
        }
    }

    /// Which folder and files this device needs, where the app downloads them, and how to bring them by hand.
    private var ddiFooter: String {
        let state = DDI.fileState()
        let folder = DDI.folderName(state.method)
        let names = (DDI.files[state.method] ?? []).joined(separator: "、")
        let how = state.method == .cryptex ? "cryptex（26.4 及以上）" : "Personalized（26.3 及以下）"
        let have = state.missing.isEmpty ? "镜像文件已齐" : "已有 \(state.present.count)/\(state.present.count + state.missing.count) 个文件"
        return "这台 \(thisDevice)（\(Lab.systemVersion)）用 \(how)，需要 \(folder) 里的 \(names)（\(have)）。"
            + "点「挂载」时 App 会自己下载（约 20 MB，上面有进度；「自动」先测速，挑最快的地址）；下不动就换个下载地址。自定义地址后面直接接文件名，例如 https://…/\(folder)/Image.dmg。"
            + "也可以在电脑上从 github.com/doronz88/DeveloperDiskImage 的 tag \(state.tag) 下载 PersonalizedImages/\(folder) 里的这几个文件（文件名不要改），隔空投送到 \(thisDevice) 后点「导入镜像文件…」。"
    }

    private var setupSection: some View {
        Section {
            if Lab.onDevicePairing {
                StepRow(number: 1, title: "本机配对",
                        detail: lab.paired ? "已配对，只需一次" : "在设置的开发者模式里选 Muse Gadget",
                        done: lab.paired,
                        button: lab.paired ? nil : (lab.hostPairing ? "等待中" : "配对"),
                        disabled: lab.busy) { lab.pairOnDevice() }
            } else {
                // iOS / iPadOS 26 and older: Settings has no on-device pairing.
                StepRow(number: 1, title: "导入配对文件",
                        detail: lab.paired ? (lab.pairingKind == "lockdown" ? "已配对（Lockdown 文件）。第 2 步不通就换 idevice_pair 的「Remote pairing」文件"
                                              : (lab.pairingKind == "rp" ? "已配对（Remote pairing 文件），只需一次" : "已配对，只需一次"))
                            : "\(Lab.systemVersion) 没有本机配对（要 27 以上）。在电脑上用 idevice_pair 为这台 \(thisDevice) 生成「Remote pairing」配对文件（推荐；iloader、jitterbugpair 的 Lockdown 文件也能用，但有些设备会在第 2 步拒绝），在 Mac 上复制文件内容（通用剪贴板）或隔空投送过来，点「导入」",
                        done: lab.paired,
                        button: lab.paired ? nil : "导入",
                        disabled: lab.busy) { choosingImport = true }
                    .confirmationDialog("导入配对文件", isPresented: $choosingImport, titleVisibility: .visible) {
                        Button("从剪贴板粘贴") { lab.importPairingFromClipboard() }
                        Button("选择文件") { ddiImport = false; importingPairing = true }
                        Button("取消", role: .cancel) {}
                    } message: {
                        Text("Mac 上用文本编辑打开配对文件全选复制，或终端 pbcopy < 文件；导入后剪贴板自动清空")
                    }
            }
            StepRow(number: 2, title: "连接开发者服务",
                    detail: lab.connected ? "已连接" : "需要回环 VPN 和 Wi-Fi",
                    done: lab.connected,
                    button: lab.paired ? (lab.connected ? "重连" : "连接") : nil,
                    disabled: lab.busy) { lab.connect() }
            StepRow(number: 3, title: "挂载 DDI",
                    detail: lab.ddiMounted ? "已挂载，重启 \(thisDevice) 后要再挂"
                        : (lab.connected && !lab.missing.isEmpty ? "缺服务：\(lab.missing.joined(separator: "、"))。点「挂载」重新挂载；仍缺就重启这台 \(thisDevice)，重启后重新挂载（要联网）。还不行把运行记录（工具 › 运行记录 ›「复制全部」）发给我们"
                            : "开启截图和点按，需联网"),
                    done: lab.ddiMounted,
                    button: lab.needsMount ? "挂载" : (lab.connected && !lab.ddiMounted ? "重连" : nil),
                    disabled: lab.busy) { lab.needsMount ? lab.mount() : lab.connect() }
            if ddiProgress.active { DDIProgressRow(progress: ddiProgress) }
            if !lab.ddiMounted {
                HStack {
                    Menu {
                        Picker("下载地址", selection: $ddiSource) {
                            ForEach(DDISource.allCases, id: \.self) { Text($0.label).tag($0.rawValue) }
                        }
                        Button("导入镜像文件…") { ddiImport = true; importingPairing = true }
                    } label: {
                        Text("下载地址：\(DDISource(rawValue: ddiSource)?.label ?? "自动")")
                    }
                    .disabled(lab.busy)
                    Spacer()
                }
                .font(.caption)
                if ddiSource == DDISource.custom.rawValue && ddiCustomBase.trimmingCharacters(in: .whitespaces).isEmpty {
                    Text("自定义地址在「工具 › 开发者镜像」里填").font(.caption).foregroundStyle(.secondary)
                }
                if !lab.ddiNote.isEmpty { Text(lab.ddiNote).font(.caption) }
            }
            MuseStepRow(accounts: accounts)
            TypingStepRow(status: AutomationStatus.shared, busy: lab.busy || !lab.connected,
                          start: { lab.startTyping() }, stop: { lab.stopTyping() })
        } header: {
            Text("设置进度")
        }
    }

    private var pairingSection: some View {
        Section("配对码") {
            if !lab.showPin.isEmpty {
                Text(lab.showPin).font(.system(size: 44, weight: .bold, design: .monospaced))
                    .tracking(6).frame(maxWidth: .infinity).textSelection(.enabled)
                Text("回到设置，输入这 6 位数字").font(.caption).foregroundStyle(.secondary)
                    .frame(maxWidth: .infinity)
            } else if lab.hostPairing {
                Text("去「设置 › 隐私与安全性 › 开发者模式」，往下拉点「与 Muse Gadget 配对」，再回来看码")
                    .font(.footnote).foregroundStyle(.secondary)
            }
            if lab.needPin {
                HStack {
                    TextField("配对码", text: $lab.pin).keyboardType(.numberPad)
                    Button("提交") { lab.submitPin() }
                }
            }
        }
    }
}


/// Reports whether the Bonjour advertisement went out.
final class AdvertWatch: NSObject, NetServiceDelegate {
    let report: (String) -> Void
    init(_ report: @escaping (String) -> Void) { self.report = report }
    func netServiceDidPublish(_ sender: NetService) {
        report("配对：广播成功，去设置里找「Muse Gadget」")
    }
    func netService(_ sender: NetService, didNotPublish errorDict: [String: NSNumber]) {
        report("配对：广播失败 \(errorDict)（检查 设置 › 隐私与安全性 › 本地网络 里 Muse Gadget 是否打开）")
    }
}
