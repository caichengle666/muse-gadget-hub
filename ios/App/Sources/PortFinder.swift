import Foundation
import Darwin

/// Finds this phone's own RemotePairing port. iOS advertises it over Bonjour
/// (`_remotepairing._tcp`, the port changes); we keep the service whose
/// address is one of this phone's own Wi-Fi addresses (other iPhones and iPads
/// on the same Wi-Fi advertise too).
final class PortFinder: NSObject, NetServiceBrowserDelegate, NetServiceDelegate {
    struct Found { let type: String; let name: String; let port: Int; let own: Bool }

    private var browsers: [NetServiceBrowser] = []
    private var services: [NetService] = []
    private var found: [Found] = []
    private var done: (([Found]) -> Void)?

    static let types = ["_remotepairing._tcp.", "_remotepairing-manual-pairing._tcp."]

    /// Calls back on the main thread after `seconds` with everything resolved.
    func find(seconds: Double = 4, _ completion: @escaping ([Found]) -> Void) {
        done = completion
        for type in Self.types {
            let b = NetServiceBrowser()
            b.delegate = self
            b.searchForServices(ofType: type, inDomain: "local.")
            browsers.append(b)
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + seconds) { [self] in
            browsers.forEach { $0.stop() }
            services.forEach { $0.stop() }
            let result = found
            done?(result)
            done = nil
        }
    }

    func netServiceBrowser(_ browser: NetServiceBrowser, didFind service: NetService, moreComing: Bool) {
        service.delegate = self
        services.append(service)
        service.resolve(withTimeout: 3)
    }

    func netServiceDidResolveAddress(_ sender: NetService) {
        let own = Self.ownAddresses()
        let addrs = (sender.addresses ?? []).compactMap(Self.ip)
        let isOwn = addrs.contains { own.contains($0) }
        found.append(Found(type: sender.type, name: sender.name, port: sender.port, own: isOwn))
    }

    private static func ip(_ data: Data) -> String? {
        data.withUnsafeBytes { raw -> String? in
            guard let sa = raw.baseAddress?.assumingMemoryBound(to: sockaddr.self) else { return nil }
            var host = [CChar](repeating: 0, count: Int(NI_MAXHOST))
            guard getnameinfo(sa, socklen_t(data.count), &host, socklen_t(host.count), nil, 0, NI_NUMERICHOST) == 0 else { return nil }
            return String(cString: host).components(separatedBy: "%").first
        }
    }

    static func ownAddresses() -> Set<String> {
        var out = Set<String>()
        var list: UnsafeMutablePointer<ifaddrs>?
        guard getifaddrs(&list) == 0, let first = list else { return out }
        defer { freeifaddrs(list) }
        var p: UnsafeMutablePointer<ifaddrs>? = first
        while let cur = p {
            if let sa = cur.pointee.ifa_addr, sa.pointee.sa_family == UInt8(AF_INET) || sa.pointee.sa_family == UInt8(AF_INET6) {
                let len = sa.pointee.sa_family == UInt8(AF_INET) ? MemoryLayout<sockaddr_in>.size : MemoryLayout<sockaddr_in6>.size
                var host = [CChar](repeating: 0, count: Int(NI_MAXHOST))
                if getnameinfo(sa, socklen_t(len), &host, socklen_t(host.count), nil, 0, NI_NUMERICHOST) == 0 {
                    if let a = String(cString: host).components(separatedBy: "%").first { out.insert(a) }
                }
            }
            p = cur.pointee.ifa_next
        }
        return out
    }
}

/// The loopback VPN that makes 10.7.0.1 reach this phone. LocalDevVPN must use
/// Tunnel IP 10.7.0.2/30 and Device IP 10.7.0.1/32 (its default 10.7.1.1 gets
/// no answer). Read from the interfaces, as Pinky does, so the app can tell
/// "VPN off" or "wrong address" before any connection times out.
enum LoopbackVPN {
    enum State: Equatable {
        case on                 // a tunnel with 10.7.0.2
        case wrongAddress(String) // a tunnel in 10.7.0.0/16 with another address
        case otherVPN           // some VPN is up (Shadowrocket / Loon route it their own way)
        case off
    }

    static func state() -> State {
        var list: UnsafeMutablePointer<ifaddrs>?
        guard getifaddrs(&list) == 0, let first = list else { return .off }
        defer { freeifaddrs(list) }
        var tunnels: [String] = []
        var anyTunnel = false
        var p: UnsafeMutablePointer<ifaddrs>? = first
        while let cur = p {
            let name = String(cString: cur.pointee.ifa_name)
            let up = (cur.pointee.ifa_flags & UInt32(IFF_UP)) != 0
            if up, name.hasPrefix("utun") || name.hasPrefix("ipsec") {
                if let sa = cur.pointee.ifa_addr, sa.pointee.sa_family == UInt8(AF_INET) {
                    var host = [CChar](repeating: 0, count: Int(NI_MAXHOST))
                    if getnameinfo(sa, socklen_t(MemoryLayout<sockaddr_in>.size), &host, socklen_t(host.count), nil, 0, NI_NUMERICHOST) == 0 {
                        let a = String(cString: host)
                        anyTunnel = true
                        if a.hasPrefix("10.7.") { tunnels.append(a) }
                    }
                }
            }
            p = cur.pointee.ifa_next
        }
        if tunnels.contains("10.7.0.2") { return .on }
        if let a = tunnels.first { return .wrongAddress(a) }
        return anyTunnel ? .otherVPN : .off
    }

    static func describe(_ s: State) -> String {
        switch s {
        case .on: return "on"
        case .wrongAddress(let a): return "wrong_address \(a)"
        case .otherVPN: return "other_vpn"
        case .off: return "off"
        }
    }

    static func hint(_ s: State) -> String {
        switch s {
        case .on: return "回环 VPN 已开（10.7.0.2）"
        case .wrongAddress(let a): return "VPN 地址是 \(a)：LocalDevVPN 里把 Tunnel IP 改成 10.7.0.2/30、Device IP 10.7.0.1/32"
        case .otherVPN: return "开着别的 VPN（小火箭 / Loon 需自己把 10.7.0.1 指向本机）"
        case .off: return "回环 VPN 没开：打开 LocalDevVPN 并连接"
        }
    }
}
