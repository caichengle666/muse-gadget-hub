import Foundation
import Security

/// How this copy of the app was signed, as seen from inside it: whether the process
/// has get-task-allow (the entitlement a development signature carries), the kind
/// of provisioning profile, and its team. testmanagerd authorizes UI testing only
/// for a runner with get-task-allow: an enterprise or distribution signature makes
/// every UI request fail with XCTDaemonErrorDomain 41 (github.com/assistd/go-ios
/// issues 31). 蔡总 changed the signing method after 2026-12-25 (2027-01-02), so
/// device.health and input.xctest report it on every system version.
enum Signing {
    /// What to do when the signature has no get-task-allow (shown with a 41).
    static let hint41 = "签名没有 get-task-allow（非开发证书），testmanagerd 不会授权，请用开发证书（个人 Apple ID 侧载）重签"

    /// Read once per launch (the signature cannot change while the app runs).
    static let report: [String: Any] = read()

    /// true / false / nil (could not tell).
    static var getTaskAllow: Bool? { report["get_task_allow"] as? Bool }
    /// The signature certainly lacks get-task-allow.
    static var noGetTaskAllow: Bool { getTaskAllow == false }

    private static func read() -> [String: Any] {
        var r: [String: Any] = [:]
        let profile = embeddedProfile()
        let fromTask = taskEntitlement("get-task-allow")
        let fromProfile = (profile?["Entitlements"] as? [String: Any])?["get-task-allow"] as? Bool
        if let v = fromTask {
            r["get_task_allow"] = v
            r["get_task_allow_source"] = "process"
        } else if let v = fromProfile {
            r["get_task_allow"] = v
            r["get_task_allow_source"] = "profile"
        } else if profile != nil {
            // A profile whose entitlements leave it out: not granted.
            r["get_task_allow"] = false
            r["get_task_allow_source"] = "profile"
        } else {
            r["get_task_allow"] = NSNull()
            r["get_task_allow_source"] = "unknown"
        }
        if let fromProfile { r["profile_get_task_allow"] = fromProfile }
        r["bundle_id"] = Bundle.main.bundleIdentifier ?? "?"
        guard let p = profile else {
            r["profile_type"] = "none"
            r["summary"] = summary(r)
            return r
        }
        r["profile_type"] = kind(p)
        if let t = p["TeamName"] as? String { r["team_name"] = t }
        if let ids = p["TeamIdentifier"] as? [String], let id = ids.first { r["team_id"] = id }
        if let n = p["Name"] as? String { r["profile_name"] = n }
        if let d = p["ExpirationDate"] as? Date {
            r["profile_expires"] = ISO8601DateFormatter().string(from: d)
            if d < Date() { r["profile_expired"] = true }
        }
        if let devices = p["ProvisionedDevices"] as? [Any] { r["provisioned_devices"] = devices.count }
        if let d = p["CreationDate"] as? Date { r["profile_created"] = ISO8601DateFormatter().string(from: d) }
        if let a = p["AppIDName"] as? String { r["app_id_name"] = a }
        if let e = p["Entitlements"] as? [String: Any], let a = e["application-identifier"] as? String { r["application_identifier"] = a }
        // The signing certificate's name tells the two ways apart: an on-device signer
        // (a p12 + profile imported into the phone) usually carries "iPhone
        // Distribution" / "Apple Distribution" (enterprise or ad-hoc), a computer
        // signer with a personal Apple ID (Sideloadly, AltStore) "Apple Development"
        // with an "iOS Team Provisioning Profile" / XC wildcard profile.
        if let certs = p["DeveloperCertificates"] as? [Data], let der = certs.first,
           let cert = SecCertificateCreateWithData(nil, der as CFData),
           let name = SecCertificateCopySubjectSummary(cert) as String? {
            r["certificate"] = name
            let l = name.lowercased()
            r["certificate_kind"] = l.contains("development") || l.contains("developer") ? "development"
                : (l.contains("distribution") ? "distribution" : "other")
        }
        if let n = p["Name"] as? String {
            r["free_apple_id_profile"] = n.hasPrefix("iOS Team Provisioning Profile") || n.hasPrefix("XC ")
        }
        r["summary"] = summary(r)
        return r
    }

    /// One line in the owner's words: what kind of signature this is.
    private static func summary(_ r: [String: Any]) -> String {
        let kind: String
        switch r["profile_type"] as? String ?? "none" {
        case "development": kind = "开发描述文件（development）"
        case "ad-hoc": kind = "Ad Hoc 分发描述文件"
        case "enterprise": kind = "企业描述文件（enterprise）"
        case "app-store": kind = "App Store 分发描述文件"
        default: kind = "没有描述文件"
        }
        var parts = [kind]
        if let c = r["certificate"] as? String { parts.append("证书 \(c)") }
        if let t = r["team_name"] as? String { parts.append("团队 \(t)") }
        if (r["free_apple_id_profile"] as? Bool) == true { parts.append("个人 Apple ID 自动生成的描述文件") }
        if let gta = r["get_task_allow"] as? Bool { parts.append(gta ? "有 get-task-allow" : "没有 get-task-allow") }
        else { parts.append("get-task-allow 读不到") }
        return parts.joined(separator: "，")
    }

    /// development (get-task-allow + device list), ad-hoc (device list, no
    /// get-task-allow), enterprise (ProvisionsAllDevices), app-store (neither).
    private static func kind(_ p: [String: Any]) -> String {
        if (p["ProvisionsAllDevices"] as? Bool) == true { return "enterprise" }
        let gta = (p["Entitlements"] as? [String: Any])?["get-task-allow"] as? Bool ?? false
        if p["ProvisionedDevices"] != nil { return gta ? "development" : "ad-hoc" }
        return gta ? "development" : "app-store"
    }

    /// embedded.mobileprovision is a CMS envelope around an XML plist: the plist is
    /// cut out by its markers (no CMS parsing needed to read it).
    private static func embeddedProfile() -> [String: Any]? {
        guard let url = Bundle.main.url(forResource: "embedded", withExtension: "mobileprovision"),
              let data = try? Data(contentsOf: url),
              let start = data.range(of: Data("<?xml".utf8)),
              let end = data.range(of: Data("</plist>".utf8), in: start.lowerBound..<data.endIndex) else { return nil }
        let xml = data.subdata(in: start.lowerBound..<end.upperBound)
        return (try? PropertyListSerialization.propertyList(from: xml, format: nil)) as? [String: Any]
    }

    /// The entitlement as the running process holds it (SecTaskCopyValueForEntitlement,
    /// looked up at run time: not in the public iOS headers). nil = not answerable.
    private static func taskEntitlement(_ name: String) -> Bool? {
        typealias CreateFn = @convention(c) (CFAllocator?) -> UnsafeMutableRawPointer?
        typealias CopyFn = @convention(c) (UnsafeMutableRawPointer, CFString, UnsafeMutablePointer<Unmanaged<CFError>?>?) -> UnsafeMutableRawPointer?
        // RTLD_DEFAULT: every image loaded (Security.framework is linked by `import Security`).
        let h = UnsafeMutableRawPointer(bitPattern: -2)
        guard let c = dlsym(h, "SecTaskCreateFromSelf"),
              let v = dlsym(h, "SecTaskCopyValueForEntitlement") else { return nil }
        let create = unsafeBitCast(c, to: CreateFn.self)
        let copy = unsafeBitCast(v, to: CopyFn.self)
        guard let task = create(nil) else { return nil }
        defer { Unmanaged<AnyObject>.fromOpaque(task).release() }
        var error: Unmanaged<CFError>?
        guard let raw = copy(task, name as CFString, &error) else {
            if let e = error { e.release(); return nil }   // could not ask: unknown
            return false                                    // answered: not held
        }
        let value = Unmanaged<AnyObject>.fromOpaque(raw).takeRetainedValue()
        return (value as? NSNumber)?.boolValue ?? false
    }
}

/// Which commit this app was built from, stamped into Info.plist by ios.yml
/// (MGBuildCommit, MGBuildDate, MGBuildRun, MGBuildVariant): device.health "build",
/// like the Python platforms' build.json. {"commit": "unknown"} for a local build.
enum Build {
    static let info: [String: Any] = {
        let b = Bundle.main.infoDictionary ?? [:]
        var r: [String: Any] = ["commit": (b["MGBuildCommit"] as? String).flatMap { $0.isEmpty ? nil : $0 } ?? "unknown"]
        if let d = b["MGBuildDate"] as? String, !d.isEmpty { r["date"] = d }
        if let run = b["MGBuildRun"] as? String, !run.isEmpty { r["run_id"] = run }
        // standard (with PlugIns/MuseGadgetRunner.xctest, for iOS 26 and older) or
        // ios27 (no PlugIns: MuseGadget-ios27.ipa).
        if let v = b["MGBuildVariant"] as? String, !v.isEmpty { r["variant"] = v }
        r["plugin_present"] = FileManager.default.fileExists(atPath: Bundle.main.bundlePath + "/PlugIns/MuseGadgetRunner.xctest")
        if (r["commit"] as? String) != "unknown" { r["source"] = "ios.yml" }
        return r
    }()
}
