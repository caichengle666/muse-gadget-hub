import Foundation
import Network

/// The owner's network proxy for the Muse connection (API requests and the
/// Noise WebSocket), written like the desktop hub's proxy.txt:
/// `http://[user:pass@]host:port`, `https://...`, `socks5://[user:pass@]host:port`
/// (`socks5h://` too; names are resolved by the proxy) or `direct`. Several
/// lines (or commas) may be given; the first usable one is used. The
/// developer-services tunnel on the phone itself never goes through it.
enum MuseProxy {
    static let key = "proxy"

    struct Spec: Equatable {
        var scheme: String      // http, https, socks5
        var host: String
        var port: Int
        var user: String?
        var password: String?

        /// For health and the screen: the password never shown.
        var shown: String {
            let auth = user.map { "\($0):***@" } ?? ""
            let h = host.contains(":") ? "[\(host)]" : host
            return "\(scheme)://\(auth)\(h):\(port)"
        }
    }

    struct ParseError: Error { let message: String }

    static let defaultPorts: [String: Int] = ["http": 8080, "https": 443, "socks5": 1080, "socks5h": 1080]

    /// The proxy in one line; nil for `direct` or an empty line.
    static func parseLine(_ raw: String) throws -> Spec? {
        let line = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        if line.isEmpty || line.hasPrefix("#") || line.lowercased() == "direct" { return nil }
        let shownLine = line.replacingOccurrences(of: #":[^:@/]*@"#, with: ":***@", options: .regularExpression)
        guard let comps = URLComponents(string: line), let s = comps.scheme?.lowercased(), defaultPorts[s] != nil else {
            throw ParseError(message: "代理「\(shownLine)」只支持 http://、https://、socks5:// 或 direct")
        }
        guard let host = comps.host, !host.isEmpty else { throw ParseError(message: "代理「\(shownLine)」没有主机名") }
        if !(comps.path.isEmpty || comps.path == "/") || comps.query != nil {
            throw ParseError(message: "代理「\(shownLine)」只写 协议://主机:端口，不要路径")
        }
        let port = comps.port ?? defaultPorts[s] ?? 8080
        guard (1...65535).contains(port) else { throw ParseError(message: "代理「\(shownLine)」端口要在 1-65535") }
        let user = comps.user?.removingPercentEncoding ?? comps.user
        let pass = comps.password?.removingPercentEncoding ?? comps.password
        return Spec(scheme: s == "socks5h" ? "socks5" : s, host: host, port: port,
                    user: (user?.isEmpty ?? true) ? nil : user, password: pass)
    }

    /// Every line checked; the first proxy (nil = direct).
    static func parse(_ text: String) throws -> Spec? {
        var first: Spec?
        let lines = text.split(whereSeparator: { $0 == "\n" || $0 == "\r" || $0 == "," })
        for l in lines {
            let spec = try parseLine(String(l))
            if first == nil, let spec { first = spec }
        }
        return first
    }

    static var text: String { UserDefaults.standard.string(forKey: key) ?? "" }

    /// The proxy in force (nil = direct, or a saved text that no longer parses).
    static var current: Spec? { (try? parse(text)) ?? nil }

    static var shown: String { current?.shown ?? "direct" }

    /// Route a session's connections through the proxy (no change for direct).
    static func apply(_ cfg: URLSessionConfiguration) {
        guard let spec = current, let port = NWEndpoint.Port(rawValue: UInt16(spec.port)) else { return }
        let endpoint = NWEndpoint.hostPort(host: NWEndpoint.Host(spec.host), port: port)
        var pc: ProxyConfiguration
        switch spec.scheme {
        case "socks5":
            pc = ProxyConfiguration(socksv5Proxy: endpoint)
        case "https":
            pc = ProxyConfiguration(httpCONNECTProxy: endpoint, tlsOptions: NWProtocolTLS.Options())
        default:
            pc = ProxyConfiguration(httpCONNECTProxy: endpoint, tlsOptions: nil)
        }
        if let u = spec.user {
            pc.applyCredential(username: u, password: spec.password ?? "")
        }
        cfg.proxyConfigurations = [pc]
    }

    /// An ephemeral session that goes through the proxy, for one-off requests.
    static func session(timeout: Double = 20) -> URLSession {
        let cfg = URLSessionConfiguration.ephemeral
        cfg.timeoutIntervalForRequest = timeout
        apply(cfg)
        return URLSession(configuration: cfg)
    }
}
