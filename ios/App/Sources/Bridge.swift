import Foundation

/// Swift side of the Rust bridge: each call blocks, so run them off the main thread.
enum Bridge {
    static func call(_ body: () -> UnsafeMutablePointer<CChar>?) -> [String: Any] {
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
    static func connect() -> [String: Any] { call { mg_connect() } }
    static func mountDDI(image: URL, trustCache: URL, manifest: URL) -> [String: Any] {
        call { mg_mount_ddi(image.path, trustCache.path, manifest.path) }
    }
    static func screenshot(to url: URL) -> [String: Any] { call { mg_screenshot(url.path) } }
    /// x, y as fractions of the screen (0...1).
    static func tap(_ x: Double, _ y: Double) -> [String: Any] { call { mg_tap(unit(x), unit(y)) } }
    static func drag(_ x1: Double, _ y1: Double, _ x2: Double, _ y2: Double, ms: UInt32 = 400) -> [String: Any] {
        call { mg_drag(unit(x1), unit(y1), unit(x2), unit(y2), ms) }
    }
    static func button(_ name: String) -> [String: Any] { call { mg_button(name) } }
    static func type(_ text: String) -> [String: Any] { call { mg_type(text) } }
    static func key(_ name: String) -> [String: Any] { call { mg_key(name) } }

    static func unit(_ v: Double) -> UInt16 { UInt16(max(0, min(1, v)) * 65535) }
}
