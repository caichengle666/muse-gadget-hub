import Foundation

/// Swift side of the Rust bridge: each call blocks, so run them off the main thread.
enum Bridge {
    /// Errors that mean the developer tunnel went stale (VPN switched, phone
    /// slept, services re-registered): drop it, wait a moment, try once more.
    private static let staleMarks = ["ServiceNotFound", "cannot reach 10.7.0.1", "RSD", "TLS-PSK", "tunnel",
                                     "Broken pipe", "Connection reset", "connection reset", "BrokenPipe",
                                     "ConnectionReset", "UnexpectedEof", "Socket", "timed out"]
    static func isStale(_ r: [String: Any]) -> Bool {
        guard (r["ok"] as? Bool) != true, let e = r["error"] as? String else { return false }
        return staleMarks.contains { e.contains($0) }
    }

    static func call(_ body: () -> UnsafeMutablePointer<CChar>?) -> [String: Any] {
        let r = once(body)
        guard isStale(r) else { return r }
        _ = once { mg_disconnect() }
        Thread.sleep(forTimeInterval: 1.5)
        var again = once(body)
        if (again["ok"] as? Bool) == true { again["reconnected"] = true }
        return again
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
    static func connect() -> [String: Any] { call { mg_connect() } }
    static func status() -> [String: Any] { call { mg_status() } }
    static func mountDDI(image: URL, trustCache: URL, manifest: URL) -> [String: Any] {
        call { mg_mount_ddi(image.path, trustCache.path, manifest.path) }
    }
    static func screenshot(to url: URL) -> [String: Any] { call { mg_screenshot(url.path) } }
    /// x, y as fractions of the screen (0...1).
    static func tap(_ x: Double, _ y: Double) -> [String: Any] { call { mg_tap(unit(x), unit(y)) } }
    static func drag(_ x1: Double, _ y1: Double, _ x2: Double, _ y2: Double, ms: UInt32 = 400) -> [String: Any] {
        call { mg_drag(unit(x1), unit(y1), unit(x2), unit(y2), ms) }
    }
    static func hidConfig(_ json: String) -> [String: Any] { call { mg_hid_config(json) } }
    static func hidSurfaces() -> [String: Any] { call { mg_hid_surfaces() } }
    static func button(_ name: String) -> [String: Any] { call { mg_button(name) } }
    static func type(_ text: String) -> [String: Any] { call { mg_type(text) } }
    static func key(_ name: String) -> [String: Any] { call { mg_key(name) } }

    static func apps(all: Bool) -> [String: Any] { call { mg_apps(all ? 1 : 0) } }
    static func appNames() -> [String: Any] { call { mg_app_names() } }
    static func xctAuthorize(_ pid: UInt64) -> [String: Any] { call { mg_xct_authorize(pid) } }
    static func xctRelease() -> [String: Any] { call { mg_xct_release() } }
    static func processes() -> [String: Any] { call { mg_processes() } }
    static func appLaunch(_ bundle: String, restart: Bool) -> [String: Any] { call { mg_app_launch(bundle, restart ? 1 : 0) } }
    static func appKill(_ bundle: String) -> [String: Any] { call { mg_app_kill(bundle) } }
    static func appState(_ bundle: String) -> [String: Any] { call { mg_app_state(bundle) } }
    static func appUninstall(_ bundle: String) -> [String: Any] { call { mg_app_uninstall(bundle) } }
    static func install(_ path: String) -> [String: Any] { call { mg_install(path) } }
    static func locationSet(_ lat: Double, _ lon: Double) -> [String: Any] { call { mg_location_set(lat, lon) } }
    static func locationClear() -> [String: Any] { call { mg_location_clear() } }
    static func syslog(seconds: Int, filter: String, max: Int) -> [String: Any] {
        call { mg_syslog(UInt32(seconds), filter, UInt32(max)) }
    }
    static func wdaStart(_ bundle: String, port: UInt16) -> [String: Any] { call { mg_wda_start(bundle, port) } }
    static func wdaState() -> [String: Any] { call { mg_wda_state() } }
    static func wdaStop() -> [String: Any] { call { mg_wda_stop() } }

    static func unit(_ v: Double) -> UInt16 { UInt16(max(0, min(1, v)) * 65535) }
}
