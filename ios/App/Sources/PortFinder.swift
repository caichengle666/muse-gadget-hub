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
