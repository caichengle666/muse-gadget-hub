import Foundation

/// Swift side of the Rust bridge: each call blocks, so run them off the main thread.
enum Bridge {
    /// Errors raised before anything reached the phone: the developer tunnel
    /// is stale (VPN switched, phone slept, services re-registered). Safe to
    /// drop the tunnel and try again for every call.
    private static let beforeMarks = ["ServiceNotFound", "cannot reach 10.7.0.1", "pair-verify failed",
                                      "RSD connect", "RSD handshake", "TLS-PSK", "tunnel listener"]
    /// Errors that can come after the request went out. Retried only for calls
    /// that are harmless to repeat (reads, set-location), never for a tap or a launch.
    private static let duringMarks = ["Broken pipe", "BrokenPipe", "Connection reset", "ConnectionReset",
                                      "UnexpectedEof", "timed out"]

    static func staleKind(_ r: [String: Any]) -> (before: Bool, during: Bool) {
        guard (r["ok"] as? Bool) != true, let e = r["error"] as? String else { return (false, false) }
        return (beforeMarks.contains { e.contains($0) }, duringMarks.contains { e.contains($0) })
    }

    /// Plain call: no tunnel involved, or a call that must never run twice by itself.
    static func call(_ body: () -> UnsafeMutablePointer<CChar>?) -> [String: Any] { once(body) }

    /// A call that goes through the developer tunnel: on a stale-tunnel error,
    /// drop the tunnel, look up the phone's RemotePairing port again when it
    /// was unreachable, wait a moment, and try once more.
    static func tunnel(repeatable: Bool, _ body: () -> UnsafeMutablePointer<CChar>?) -> [String: Any] {
        let r = once(body)
        let kind = staleKind(r)
        guard kind.before || (repeatable && kind.during) else { return r }
        // 2027-01-02: dropping the tunnel ends testmanagerd's sessions for this app
        // (automation mode and its banner go; UI actions answer XCTDaemonErrorDomain 41
        // until XCTest is authorized again). A read that failed part way (a timed-out or
        // reset screenshot) is not a dead tunnel: while XCTest holds sessions on it, only
        // an error from before anything was sent (the tunnel really is stale) drops it.
        let e = (r["error"] as? String) ?? "?"
        if !kind.before, xctHeld() {
            _ = EventLog.add("开发者隧道：调用中途出错（\(e.prefix(120))），XCTest 会话在用这条隧道，没有重连")
            return r
        }
        _ = EventLog.add("开发者隧道重连（\(e.prefix(120))）\(xctHeld() ? "：XCTest 会话会失效，下次要用时重新授权" : "")")
        _ = once { mg_disconnect() }
        if let e = r["error"] as? String, e.contains("cannot reach 10.7.0.1") { refreshPort() }
        Thread.sleep(forTimeInterval: 1.5)
        var again = once(body)
        if (again["ok"] as? Bool) == true { again["reconnected"] = true }
        return again
    }

    /// An input call (never repeated after it may have gone out, as tunnel(repeatable: false)),
    /// noted on the running action's trace: sent, possibly sent, or certainly not.
    static func action(appCall: Bool = false, _ body: () -> UnsafeMutablePointer<CChar>?) -> [String: Any] {
        let r = tunnel(repeatable: false, body)
        ActionTrace.noteBridge(r, appCall: appCall)
        if !appCall, (r["ok"] as? Bool) == true { AwakeGate.shared.noteInput() }
        return r
    }

    /// The phone's RemotePairing port can change (Bonjour, dynamic): find it again.
    /// Blocks up to ~5 s; never called on the main thread.
    static func refreshPort() {
        guard !Thread.isMainThread else { return }
        let done = DispatchSemaphore(value: 0)
        var finder: PortFinder?
        DispatchQueue.main.async {
            let f = PortFinder()
            finder = f
            f.find(seconds: 3) { list in
                let mine = list.filter { $0.own }
                if let pick = mine.first(where: { $0.type.hasPrefix("_remotepairing._tcp") }) ?? mine.first {
                    _ = once { mg_set_rp_port(UInt16(pick.port)) }
                }
                finder = nil
                done.signal()
            }
        }
        _ = done.wait(timeout: .now() + 5)
        _ = finder
    }

    /// Blocking work (FFI calls, XCTest waits) runs here, never on Swift's
    /// cooperative pool: that pool has only as many threads as CPU cores, and a
    /// few blocked calls would stall every async task in the app, the Muse link
    /// included. GCD adds threads when these block.
    static let workQueue = DispatchQueue(label: "MuseGadget.work", qos: .userInitiated, attributes: .concurrent)

    static func run<T>(_ work: @escaping @Sendable () -> T) async -> T {
        // The running action's trace goes with the work to its thread, so the input
        // calls below can mark it (task-local values do not cross into GCD).
        let trace = ActionTrace.current
        return await withCheckedContinuation { (c: CheckedContinuation<T, Never>) in
            workQueue.async {
                let dict = Thread.current.threadDictionary
                if let trace { dict[ActionTrace.threadKey] = trace }
                let value = work()
                if trace != nil { dict.removeObject(forKey: ActionTrace.threadKey) }
                c.resume(returning: value)
            }
        }
    }

    static func once(_ body: () -> UnsafeMutablePointer<CChar>?) -> [String: Any] {
        guard let p = body() else { return ["ok": false, "error": "no answer"] }
        defer { mg_free(p) }
        let text = String(cString: p)
        guard let data = text.data(using: .utf8),
              let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else {
            return ["ok": false, "error": text]
        }
        return obj
    }

    static var supportDir: URL {
        let dir = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        return dir
    }

    static func initialize() -> [String: Any] { call { mg_init(supportDir.path) } }
    static func pairBegin() -> [String: Any] { call { mg_pair_begin() } }
    static func pairPin(_ pin: String) -> [String: Any] { call { mg_pair_pin(pin) } }
    static func pairState() -> [String: Any] { call { mg_pair_state() } }
    static func setRpPort(_ port: UInt16) -> [String: Any] { call { mg_set_rp_port(port) } }
    static func hostPairBegin(_ name: String) -> [String: Any] { call { mg_host_pair_begin(name) } }
    static func hostAdvert(_ name: String) -> [String: Any] { call { mg_host_advert(name) } }
    /// iOS 17–26: a pairing file a computer made (lockdown .mobiledevicepairing / .plist, or an RP pairing).
    static func importPairing(_ path: String) -> [String: Any] { call { mg_import_pairing(path) } }
    static func connect() -> [String: Any] { tunnel(repeatable: true) { mg_connect() } }
    static func status() -> [String: Any] { tunnel(repeatable: true) { mg_status() } }
    static func unmountDDI() -> [String: Any] { call { mg_unmount_ddi() } }
    static func mountDDI(image: URL, trustCache: URL, manifest: URL) -> [String: Any] {
        tunnel(repeatable: false) { mg_mount_ddi(image.path, trustCache.path, manifest.path) }
    }
    /// iOS/iPadOS 26.4+: the DDI as a cryptex (dir holds the five Xcode_iOS_DDI_Cryptex files).
    static func installDDICryptex(dir: URL) -> [String: Any] {
        tunnel(repeatable: false) { mg_install_ddi_cryptex(dir.path) }
    }
    /// What is mounted now (method cryptex / personalized / none / unknown), not the plan.
    static func ddiMounted() -> [String: Any] { tunnel(repeatable: true) { mg_ddi_mounted() } }
    static func uninstallDDICryptex() -> [String: Any] { tunnel(repeatable: false) { mg_uninstall_ddi_cryptex() } }
    static func screenshot(to url: URL) -> [String: Any] { tunnel(repeatable: true) { mg_screenshot(url.path) } }
    // The HID touchscreen takes the panel's own portrait coordinates; callers give
    // fractions of the upright screen (UI orientation, see ScreenGeo), turned here.
    private static let orientationLock = NSLock()
    private static var _hidOrientation = 1
    /// The interface orientation now (1-4), set by ScreenGeo.
    static var hidOrientation: Int {
        get { orientationLock.lock(); defer { orientationLock.unlock() }; return _hidOrientation }
        set { orientationLock.lock(); _hidOrientation = (1...4).contains(newValue) ? newValue : 1; orientationLock.unlock() }
    }
    /// A fraction of the upright screen -> the panel's portrait fraction.
    static func panel(_ x: Double, _ y: Double) -> (UInt16, UInt16) {
        let (px, py): (Double, Double)
        switch hidOrientation {
        case 2: (px, py) = (1 - x, 1 - y)
        case 3: (px, py) = (1 - y, x)       // landscape right: the UI's top is the panel's right edge
        case 4: (px, py) = (y, 1 - x)
        default: (px, py) = (x, y)
        }
        return (unit(px), unit(py))
    }

    /// x, y as fractions of the upright screen (0...1).
    static func tap(_ x: Double, _ y: Double) -> [String: Any] {
        let p = panel(x, y)
        return action() { mg_tap(p.0, p.1) }
    }
    static func drag(_ x1: Double, _ y1: Double, _ x2: Double, _ y2: Double, ms: UInt32 = 400) -> [String: Any] {
        let a = panel(x1, y1), b = panel(x2, y2)
        return action() { mg_drag(a.0, a.1, b.0, b.1, ms) }
    }
    static func holdDrag(_ x1: Double, _ y1: Double, _ x2: Double, _ y2: Double, moveMs: UInt32, holdMs: UInt32, endMs: UInt32) -> [String: Any] {
        let a = panel(x1, y1), b = panel(x2, y2)
        return action() { mg_hold_drag(a.0, a.1, b.0, b.1, moveMs, holdMs, endMs) }
    }
    static func doubleTap(_ x: Double, _ y: Double, gapMs: UInt32 = 80) -> [String: Any] {
        let p = panel(x, y)
        return action() { mg_double_tap(p.0, p.1, gapMs) }
    }
    /// Several fingers: each stroke is [(t_ms, x 0-1, y 0-1)], one finger each.
    static func strokes(_ strokes: [[(Double, Double, Double)]]) -> [String: Any] {
        // t clamped before Int(): a huge or non-finite time would trap (the bridge caps 30 s).
        let list = strokes.map { $0.map { p -> [Int] in let q = panel(p.1, p.2); return [strokeMs(p.0), Int(q.0), Int(q.1)] } }
        let data = (try? JSONSerialization.data(withJSONObject: ["strokes": list])) ?? Data()
        let json = String(decoding: data, as: UTF8.self)
        return action() { mg_touch_strokes(json) }
    }
    static func hidConfig(_ json: String) -> [String: Any] { call { mg_hid_config(json) } }
    static func hidSurfaces() -> [String: Any] { tunnel(repeatable: true) { mg_hid_surfaces() } }
    static func button(_ name: String) -> [String: Any] {
        let own = name.hasPrefix("brightness-") || name.hasPrefix("volume-")
        return AwakeGate.shared.input(quiet: own) { action() { mg_button(name) } }
    }
    static func type(_ text: String) -> [String: Any] { AwakeGate.shared.input { action() { mg_type(text) } } }
    static func key(_ name: String) -> [String: Any] { AwakeGate.shared.input { action() { mg_key(name) } } }
    /// Keep-awake: these buttons in a row, never between a button/key command's presses.
    /// .skipped(reason) = nothing sent; .sent(result) = the bridge's answer. (A sent
    /// button's answer carries the keyboard path's "skipped": 0 count, so a dictionary
    /// key can never mean "not sent": device report 2027-01-02, every pulse counted
    /// as skipped.) Not an action (no trace, never repeated).
    static func pulse(_ names: [String]) -> AwakeGate.Pulse {
        AwakeGate.shared.pulse {
            var r: [String: Any] = ["ok": false, "error": "no buttons"]
            for name in names {
                r = tunnel(repeatable: false) { mg_button(name) }
                if (r["ok"] as? Bool) != true { break }
            }
            return r
        }
    }

    static func apps(all: Bool) -> [String: Any] { tunnel(repeatable: true) { mg_apps(all ? 1 : 0) } }
    static func appNames() -> [String: Any] { tunnel(repeatable: true) { mg_app_names() } }
    /// SpringBoard's interface orientation (SpringBoard services, no XCTest): {orientation 0-4}.
    static func interfaceOrientation() -> [String: Any] { call { mg_interface_orientation() } }
    static func xctAuthorize(_ pid: UInt64) -> [String: Any] { tunnel(repeatable: false) { mg_xct_authorize(pid) } }
    /// 27+: authorize_test exactly as 7bf36ac (device-tested on iOS 27).
    static func xctAuthorizeModern(_ pid: UInt64) -> [String: Any] { tunnel(repeatable: false) { mg_xct_authorize_modern(pid) } }
    static func xctState() -> [String: Any] { call { mg_xct_state() } }
    /// testmanagerd's sessions for this app are held on the current tunnel (no phone I/O).
    static func xctHeld() -> Bool { (xctState()["current"] as? Bool) == true }
    static func xctRelease() -> [String: Any] { call { mg_xct_release() } }
    /// runner_mode test_host: the IDE side for this app as its own UI test host.
    static func xctHostStart(_ pid: UInt64, bundleURL: String, module: String, ctrlCaps: Bool, session: String) -> [String: Any] {
        tunnel(repeatable: false) { mg_xct_host_start(pid, bundleURL, module, ctrlCaps ? 1 : 0, session) }
    }
    static func xctHostState() -> [String: Any] { call { mg_xct_host_state() } }
    /// Launch this app again through DVT as a test host (this process ends).
    static func xctRelaunch(_ bundle: String, env: [String: String]) -> [String: Any] {
        let json = (try? JSONSerialization.data(withJSONObject: env)).flatMap { String(data: $0, encoding: .utf8) } ?? "{}"
        return tunnel(repeatable: false) { mg_xct_relaunch(bundle, json) }
    }
    static func processes() -> [String: Any] { tunnel(repeatable: true) { mg_processes() } }
    static func appLaunch(_ bundle: String, restart: Bool) -> [String: Any] { action(appCall: true) { mg_app_launch(bundle, restart ? 1 : 0) } }
    static func appKill(_ bundle: String) -> [String: Any] { action(appCall: true) { mg_app_kill(bundle) } }
    static func appState(_ bundle: String) -> [String: Any] { tunnel(repeatable: true) { mg_app_state(bundle) } }
    static func appUninstall(_ bundle: String) -> [String: Any] { action(appCall: true) { mg_app_uninstall(bundle) } }
    static func install(_ path: String) -> [String: Any] { action(appCall: true) { mg_install(path) } }
    static func locationSet(_ lat: Double, _ lon: Double) -> [String: Any] { tunnel(repeatable: true) { mg_location_set(lat, lon) } }
    static func locationClear() -> [String: Any] { tunnel(repeatable: true) { mg_location_clear() } }
    static func syslog(seconds: Int, filter: String, max: Int) -> [String: Any] {
        tunnel(repeatable: true) { mg_syslog(UInt32(Swift.max(0, Swift.min(seconds, 3600))), filter, UInt32(Swift.max(0, Swift.min(max, 100_000)))) }
    }
    static func wdaStart(_ bundle: String, port: UInt16) -> [String: Any] { tunnel(repeatable: false) { mg_wda_start(bundle, port) } }
    static func wdaState() -> [String: Any] { call { mg_wda_state() } }
    static func wdaStop() -> [String: Any] { call { mg_wda_stop() } }

    static func unit(_ v: Double) -> UInt16 { v.isFinite ? UInt16(max(0, min(1, v)) * 65535) : 0 }
    static func strokeMs(_ t: Double) -> Int { t.isFinite ? Int(max(0, min(t, 30_000)).rounded()) : 0 }
}
