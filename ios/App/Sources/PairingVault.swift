import Foundation
import Security

/// Keeps the pairing (rp_pairing.plist, host_identity.json, host_alt_irk) in the
/// Keychain as well as in the app's folder. Keychain items outlive deleting
/// the app, so a reinstall signed by the same account comes back already
/// paired, with the same identity the phone knows. ThisDeviceOnly: never in a
/// backup or iCloud, since a pairing belongs to this phone.
enum PairingVault {
    static let files = ["rp_pairing.plist", "lockdown_pairing.plist", "host_identity.json", "host_alt_irk"]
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

    static var stored: Bool { read("rp_pairing.plist") != nil || read("lockdown_pairing.plist") != nil }
}

/// The Muse accounts' credentials in the Keychain, one item per account and file
/// ("<account>/pairing.json", "<account>/sdk_token"), beside the copies in each
/// account's folder. Like PairingVault (the phone's own developer pairing, which
/// every account shares), the items outlive deleting the app, so a reinstall comes
/// back with every account. ThisDeviceOnly: never in a backup or iCloud.
enum AccountVault {
    static let files = ["pairing.json", "sdk_token"]
    private static let service = "MuseGadget.accounts"

    private static func query(_ account: String, _ file: String) -> [String: Any] {
        [kSecClass as String: kSecClassGenericPassword,
         kSecAttrService as String: service,
         kSecAttrAccount as String: "\(account)/\(file)"]
    }

    static func read(_ account: String, _ file: String) -> Data? {
        var q = query(account, file)
        q[kSecReturnData as String] = true
        q[kSecMatchLimit as String] = kSecMatchLimitOne
        var out: AnyObject?
        guard SecItemCopyMatching(q as CFDictionary, &out) == errSecSuccess else { return nil }
        return out as? Data
    }

    @discardableResult
    static func write(_ account: String, _ file: String, _ data: Data) -> Bool {
        let q = query(account, file)
        let attrs: [String: Any] = [kSecValueData as String: data,
                                    kSecAttrAccessible as String: kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly]
        if SecItemUpdate(q as CFDictionary, attrs as CFDictionary) == errSecSuccess { return true }
        var add = q
        attrs.forEach { add[$0.key] = $0.value }
        return SecItemAdd(add as CFDictionary, nil) == errSecSuccess
    }

    static func remove(_ account: String, _ file: String) {
        SecItemDelete(query(account, file) as CFDictionary)
    }

    static func removeAll(_ account: String) {
        for file in files { remove(account, file) }
    }

    /// Every account that has something in the Keychain.
    static func accounts() -> [String] {
        let q: [String: Any] = [kSecClass as String: kSecClassGenericPassword,
                                kSecAttrService as String: service,
                                kSecReturnAttributes as String: true,
                                kSecMatchLimit as String: kSecMatchLimitAll]
        var out: AnyObject?
        guard SecItemCopyMatching(q as CFDictionary, &out) == errSecSuccess,
              let items = out as? [[String: Any]] else { return [] }
        var names: [String] = []
        for item in items {
            guard let key = item[kSecAttrAccount as String] as? String,
                  let name = key.split(separator: "/").first.map(String.init),
                  !names.contains(name) else { continue }
            names.append(name)
        }
        return names
    }

    /// Put back any file an account's folder lost (a reinstall); the names restored.
    @discardableResult
    static func restore(_ account: String, into dir: URL) -> [String] {
        var restored: [String] = []
        for file in files {
            let url = dir.appendingPathComponent(file)
            if FileManager.default.fileExists(atPath: url.path) { continue }
            guard let d = read(account, file) else { continue }
            try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
            if (try? d.write(to: url, options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication])) != nil {
                restored.append(file)
            }
        }
        return restored
    }
}
