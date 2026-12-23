import Foundation
import Security

/// Keeps the pairing (rp_pairing.plist, host_identity.json, host_alt_irk) in the
/// Keychain as well as in the app's folder. Keychain items outlive deleting
/// the app, so a reinstall signed by the same account comes back already
/// paired, with the same identity the phone knows. ThisDeviceOnly: never in a
/// backup or iCloud, since a pairing belongs to this phone.
enum PairingVault {
    static let files = ["rp_pairing.plist", "host_identity.json", "host_alt_irk"]
    private static let service = "MuseGadget.pairing"

    private static func query(_ name: String) -> [String: Any] {
        [kSecClass as String: kSecClassGenericPassword,
         kSecAttrService as String: service,
         kSecAttrAccount as String: name]
    }

    static func read(_ name: String) -> Data? {
        var q = query(name)
        q[kSecReturnData as String] = true
        q[kSecMatchLimit as String] = kSecMatchLimitOne
        var out: AnyObject?
        guard SecItemCopyMatching(q as CFDictionary, &out) == errSecSuccess else { return nil }
        return out as? Data
    }

    @discardableResult
    static func write(_ name: String, _ data: Data) -> Bool {
        let q = query(name)
        let attrs: [String: Any] = [kSecValueData as String: data,
                                    kSecAttrAccessible as String: kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly]
        if SecItemUpdate(q as CFDictionary, attrs as CFDictionary) == errSecSuccess { return true }
        var add = q
        attrs.forEach { add[$0.key] = $0.value }
        return SecItemAdd(add as CFDictionary, nil) == errSecSuccess
    }

    static func remove(_ name: String) {
        SecItemDelete(query(name) as CFDictionary)
    }

    /// Before the bridge starts: put back any file the folder lost (a reinstall).
    /// Returns the names restored.
    @discardableResult
    static func restore(into dir: URL) -> [String] {
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        var restored: [String] = []
        for name in files {
            let url = dir.appendingPathComponent(name)
            if FileManager.default.fileExists(atPath: url.path) { continue }
            if let d = read(name), (try? d.write(to: url, options: .atomic)) != nil { restored.append(name) }
        }
        return restored
    }

    /// After pairing (and at launch): copy the folder's files into the Keychain.
    /// A new pairing replaces the old one.
    static func save(from dir: URL) {
        for name in files {
            if let d = try? Data(contentsOf: dir.appendingPathComponent(name)) { write(name, d) }
        }
    }

    static var stored: Bool { read("rp_pairing.plist") != nil }
}
