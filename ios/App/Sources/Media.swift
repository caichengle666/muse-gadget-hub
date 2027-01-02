import AVFoundation
import SwiftUI
import UIKit

/// camera.list / camera.capture / camera.record / audio.record, the same commands, params and
/// result keys as musegadget/media.py on the computers and Android. Off until the owner turns
/// 「允许 Muse 使用」 on in 设置 › 权限 › 摄像头 / 麦克风 (iOS asks for the permission then if it never
/// has). iOS gives the camera only to the app in front, and shows its own camera / microphone dot
/// while they are in use.
@MainActor
final class MediaSettings: ObservableObject {
    static let shared = MediaSettings()
    static let cameraKey = "camera_enabled"
    static let microphoneKey = "microphone_enabled"

    @Published var camera: Bool = UserDefaults.standard.bool(forKey: MediaSettings.cameraKey) {
        didSet { UserDefaults.standard.set(camera, forKey: Self.cameraKey) }
    }
    @Published var microphone: Bool = UserDefaults.standard.bool(forKey: MediaSettings.microphoneKey) {
        didSet { UserDefaults.standard.set(microphone, forKey: Self.microphoneKey) }
    }
    @Published var note = ""
    /// Bumped after iOS answers and when the app comes back to the front, to redraw the permission rows.
    @Published var statusTick = 0

    nonisolated static func status(_ video: Bool) -> AVAuthorizationStatus {
        AVCaptureDevice.authorizationStatus(for: video ? .video : .audio)
    }

    /// iOS's own prompt; it shows only while the status is notDetermined (then only 设置 › Muse Gadget).
    func request(_ video: Bool) {
        let type: AVMediaType = video ? .video : .audio
        guard AVCaptureDevice.authorizationStatus(for: type) == .notDetermined else { return }
        AVCaptureDevice.requestAccess(for: type) { granted in
            Task { @MainActor in
                let s = MediaSettings.shared
                s.statusTick += 1
                s.note = granted ? "" : "没有授权：需要时到 设置 › Muse Gadget 里打开\(video ? "相机" : "麦克风")。"
            }
        }
    }

    /// The owner's switch 「允许 Muse 使用」: saved at once; turning it on asks iOS too when it never has.
    func set(_ video: Bool, _ on: Bool) {
        if video { camera = on } else { microphone = on }
        note = ""
        guard on else { return }
        switch Self.status(video) {
        case .authorized:
            break
        case .notDetermined:
            request(video)
        default:
            note = "已打开，但 iOS 不允许：点“打开设置”，在 Muse Gadget 里打开\(video ? "相机" : "麦克风")。"
        }
    }
}

/// 设置 › 权限: 摄像头 and 麦克风, each with iOS's permission, 请求, 打开设置 and 「允许 Muse 使用」.
struct MediaToggles: View {
    @ObservedObject var media = MediaSettings.shared
    @Environment(\.scenePhase) private var phase
    var body: some View {
        Section {
            MediaPermissionRow(video: true, title: "摄像头", what: "拍照、录像", tick: media.statusTick,
                               on: Binding(get: { media.camera }, set: { media.set(true, $0) }))
            MediaPermissionRow(video: false, title: "麦克风", what: "录音、录像的声音", tick: media.statusTick,
                               on: Binding(get: { media.microphone }, set: { media.set(false, $0) }))
        } header: {
            Text("权限")
        } footer: {
            Text((media.note.isEmpty ? "" : media.note + "\n") + "摄像头和麦克风默认关闭：打开「允许 Muse 使用」后 Muse 才能拍照、录像、录音，iOS 还没询问过时会同时请你授权；摄像头只在 Muse Gadget 开在前台时能用，使用时 iOS 会显示绿点 / 橙点。")
        }
        .onChange(of: phase) { _, now in
            if now == .active { media.statusTick += 1 }
        }
    }
}

private struct MediaPermissionRow: View {
    let video: Bool
    let title: String
    let what: String
    let tick: Int               // a new value redraws the row with iOS's current answer
    @Binding var on: Bool

    var body: some View {
        let status = MediaSettings.status(video)
        let look = Self.describe(status)
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                Circle().fill(look.1).frame(width: 9, height: 9)
                VStack(alignment: .leading, spacing: 2) {
                    Text(title).font(.subheadline.weight(.semibold))
                    Text(what).font(.footnote).foregroundStyle(.secondary)
                }
                Spacer()
                Text(look.0).font(.footnote.weight(.semibold)).foregroundStyle(look.1)
            }
            HStack {
                Button("请求") { MediaSettings.shared.request(video) }
                    .disabled(status != .notDetermined)
                Button("打开设置") {
                    if let url = URL(string: UIApplication.openSettingsURLString) { UIApplication.shared.open(url) }
                }
                Spacer()
            }
            .buttonStyle(.bordered)
            .font(.footnote)
            Toggle("允许 Muse 使用", isOn: $on)
                .accessibilityLabel("允许 Muse 使用\(title)")
        }
    }

    static func describe(_ status: AVAuthorizationStatus) -> (String, Color) {
        switch status {
        case .authorized: return ("已允许", Palette.ok)
        case .notDetermined: return ("未询问", Palette.warn)
        case .restricted: return ("受限制", Palette.bad)
        default: return ("未允许", Palette.bad)
        }
    }
}

/// Photos and frames held in memory, as on the computers (screen.capture's image_id).
@MainActor
enum HeldImages {
    static let keep = 8
    static let ttl: TimeInterval = 600
    private static var items: [(id: String, jpeg: Data, meta: [String: Any], at: Date)] = []
    private static var next = 0

    static func put(_ jpeg: Data, _ meta: [String: Any]) -> String {
        expire()
        next += 1
        let id = "cap-\(next)"
        items.append((id, jpeg, meta, Date()))
        while items.count > keep { items.removeFirst() }
        return id
    }

    static func take(_ id: String, keep: Bool) -> (Data, [String: Any])? {
        expire()
        guard let i = items.firstIndex(where: { $0.id == id }) else { return nil }
        let item = items[i]
        if !keep { items.remove(at: i) }
        return (item.jpeg, item.meta)
    }

    static var ids: [String] { expire(); return items.map(\.id) }

    private static func expire() {
        let now = Date()
        items.removeAll { now.timeIntervalSince($0.at) > ttl }
    }
}

@MainActor
enum MediaCommands {
    static let names: Set<String> = ["camera.list", "camera.capture", "camera.record", "audio.record"]
    static let uploadDir = "gadget-data/camera"
    static let maxUpload = 50 * 1024 * 1024
    static let keepFiles = 20
    static let maxVideo = 120
    static let maxAudio = 300
    private static var busy = false
    /// The camera or microphone is recording (its audio session is active).
    static var recording: Bool { busy }

    private static let cameraSpec: [String: Any] = ["type": "string", "description": "Which camera: its index from camera.list (0, 1...) or part of its name. Default: the first."]
    private static let micSpec: [String: Any] = ["type": "string", "description": "Which microphone: its index from camera.list or part of its name. Default: the first."]
    private static let uploadSpec: [String: Any] = ["type": "boolean", "description": "Upload the file to Muse's files as gadget-data/camera/<name> (default true; up to 50 MB)."]
    private static let saveSpec: [String: Any] = ["type": "string", "description": "Absolute path on this device to write the file to. Default: the state folder's media folder, which keeps the newest 20."]
    private static let offNote = "Off until the owner turns it on on the device (摄像头 / 麦克风 in the settings); refused with an error starting \"disabled:\" meanwhile."

    static let specs: [String: Any] = [
        "camera.list": [
            "description": "The device's cameras and microphones (index, name, facing), camera_available / microphone_available (one was found), and whether the owner has turned the camera and the microphone on (camera_enabled / microphone_enabled: the owner's switches only). None found: note says why (none attached, or the system's permission).",
            "required": [String: Any](), "optional": [String: Any](),
        ],
        "camera.capture": [
            "description": "Take a photo with the device's camera and return it like screen.capture: held as image_id by default, data_b64 with inline=true, or a file with save_path; camera.capture image_id=... returns a held photo or frame. " + offNote,
            "required": [String: Any](),
            "optional": [
                "camera": cameraSpec,
                "max_width": ["type": "integer", "description": "Max picture width in pixels. Default 1280."],
                "quality": ["type": "integer", "description": "JPEG quality 10-95. Default 70."],
                "inline": ["type": "boolean", "description": "true: return the picture as data_b64 now. Default false: hold it in memory and return image_id."],
                "image_id": ["type": "string", "description": "Return this held capture as data_b64 (with its size, scale and origin) instead of taking a new one; it is freed afterwards unless keep=true."],
                "keep": ["type": "boolean", "description": "With image_id: keep holding the picture after returning it."],
                "save_path": ["type": "string", "description": "Absolute path to write the JPEG to instead."],
            ] as [String: Any],
            "timeout_ms": 30000,
        ],
        "camera.record": [
            "description": "Record a video with the device's camera, with sound when the microphone is on (MP4). Returns the file (saved, bytes, seconds, width, height, audio), where Muse can open it (uploaded) and a few still frames as image_id (camera.capture image_id=... returns one). " + offNote,
            "required": [String: Any](),
            "optional": [
                "seconds": ["type": "integer", "description": "How long, 1-120. Default 10."],
                "camera": cameraSpec,
                "audio": ["type": "boolean", "description": "Record sound too. Default: true when the microphone is on."],
                "microphone": micSpec,
                "frames": ["type": "integer", "description": "Still frames to return, 0-6, evenly spread. Default 3."],
                "frame_width": ["type": "integer", "description": "Frame width in pixels. Default 640."],
                "save_path": saveSpec,
                "upload": uploadSpec,
            ] as [String: Any],
            "timeout_ms": (120 + 90) * 1000,
        ],
        "audio.record": [
            "description": "Record sound with the device's microphone (M4A/AAC). Returns the file (saved, bytes, seconds) and where Muse can open it (uploaded). " + offNote,
            "required": [String: Any](),
            "optional": [
                "seconds": ["type": "integer", "description": "How long, 1-300. Default 10."],
                "microphone": micSpec,
                "save_path": saveSpec,
                "upload": uploadSpec,
            ] as [String: Any],
            "timeout_ms": (300 + 90) * 1000,
        ],
    ]

    struct Failure: Error { let text: String }

    static func run(_ command: String, _ params: [String: Any], link: MuseLink) async -> [String: Any] {
        do {
            switch command {
            case "camera.list": return Commands.ok(list())
            case "camera.capture": return Commands.ok(try await capture(params))
            case "camera.record": return Commands.ok(try await record(params, link: link))
            case "audio.record": return Commands.ok(try await recordAudio(params, link: link))
            default: return Commands.fail("unknown command \(command)")
            }
        } catch let f as Failure {
            return Commands.fail(f.text)
        } catch {
            return Commands.fail("\(command): \(error.localizedDescription)")
        }
    }

    // MARK: rules

    private static func require(_ video: Bool) throws {
        let s = MediaSettings.shared
        guard video ? s.camera : s.microphone else {
            throw Failure(text: "disabled: the \(video ? "camera" : "microphone") is off on this device; the owner turns it on in the device's settings (\(video ? "摄像头" : "麦克风"))")
        }
        if MediaSettings.status(video) != .authorized {
            throw Failure(text: "the app has no \(video ? "camera" : "microphone") permission: the owner allows it in Muse Gadget › 设置 › 权限 › \(video ? "摄像头" : "麦克风")")
        }
    }

    private static func int(_ p: [String: Any], _ key: String, _ lo: Int, _ hi: Int, _ d: Int) throws -> Int {
        guard let raw = p[key], !(raw is NSNull) else { return d }
        guard let v = Commands.number(raw), v == v.rounded() else { throw Failure(text: "\(key) must be a number") }
        guard v >= Double(lo), v <= Double(hi) else { throw Failure(text: "\(key) must be \(lo)-\(hi)") }
        return Int(v)
    }

    struct Device {
        let index: Int
        let name: String
        let facing: String?
        let camera: AVCaptureDevice?
        let input: AVAudioSessionPortDescription?
    }

    private static func cameras() -> [Device] {
        let types: [AVCaptureDevice.DeviceType] = [.builtInWideAngleCamera, .builtInUltraWideCamera, .builtInTelephotoCamera, .external]
        let found = AVCaptureDevice.DiscoverySession(deviceTypes: types, mediaType: .video, position: .unspecified).devices
        let ordered = found.filter { $0.position == .back } + found.filter { $0.position == .front } + found.filter { $0.position == .unspecified }
        return ordered.enumerated().map { i, d in
            let facing = d.position == .front ? "front" : d.position == .back ? "back" : "external"
            return Device(index: i, name: d.localizedName, facing: facing, camera: d, input: nil)
        }
    }

    private static func microphones() -> [Device] {
        let inputs = AVAudioSession.sharedInstance().availableInputs ?? []
        if inputs.isEmpty { return [Device(index: 0, name: "\(thisDevice) 麦克风", facing: nil, camera: nil, input: nil)] }
        return inputs.enumerated().map { i, p in Device(index: i, name: p.portName, facing: nil, camera: nil, input: p) }
    }

    private static func pick(_ devices: [Device], _ wanted: Any?, _ what: String) throws -> Device {
        guard let first = devices.first else { throw Failure(text: "no \(what) found on this device") }
        guard let wanted, !(wanted is NSNull) else { return first }
        let text = "\(wanted)".trimmingCharacters(in: .whitespaces)
        if text.isEmpty { return first }
        let all = devices.map { "\($0.index) \($0.name)" }.joined(separator: ", ")
        if let n = Int(text) {
            if let d = devices.first(where: { $0.index == n }) { return d }
        } else {
            let found = devices.filter { $0.name.lowercased().contains(text.lowercased()) }
            if found.count == 1 || (found.first.map { $0.name.lowercased() == text.lowercased() } ?? false) { return found[0] }
            if found.count > 1 {
                throw Failure(text: "\(wanted) matches several \(what)s: " + found.map { "\($0.index) \($0.name)" }.joined(separator: ", "))
            }
        }
        throw Failure(text: "no \(what) \(wanted); there are: \(all)")
    }

    private static func claim(_ video: Bool) async throws {
        if busy { throw Failure(text: "busy: the camera or microphone is already recording on this device") }
        if video, !(await Commands.inFront()) {
            throw Failure(text: "iOS gives the camera only to the app in front: open Muse Gadget on the \(thisDevice) (it stays usable while it is in front)")
        }
        busy = true
    }

    // MARK: files

    /// A relative save_path refused in the words every platform uses (musegadget/screen.py
    /// save_path_error), with an example path this app may write to (its Documents folder).
    static var savePathError: String {
        let docs = FileManager.default.urls(for: .documentDirectory, in: .userDomainMask)[0]
        return "save_path must be an absolute path such as \(docs.appendingPathComponent("a.jpg").path): a relative path has no fixed base here (the app's working folder is not defined)"
    }

    static func mediaFolder() -> URL {
        let docs = FileManager.default.urls(for: .documentDirectory, in: .userDomainMask)[0]
        let dir = docs.appendingPathComponent("media", isDirectory: true)
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        return dir
    }

    private static func outputURL(_ p: [String: Any], kind: String, ext: String) throws -> URL {
        if let path = p["save_path"] as? String, !path.isEmpty {
            guard path.hasPrefix("/") else { throw Failure(text: savePathError) }
            let url = URL(fileURLWithPath: path)
            try? FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
            try? FileManager.default.removeItem(at: url)
            return url
        }
        let dir = mediaFolder()
        prune(dir, keepFiles - 1)
        let f = DateFormatter()
        f.dateFormat = "yyyyMMdd-HHmmss"
        f.locale = Locale(identifier: "en_US_POSIX")
        let stamp = f.string(from: Date())
        var url = dir.appendingPathComponent("\(kind)-\(stamp).\(ext)")
        var n = 1
        while FileManager.default.fileExists(atPath: url.path) {
            n += 1
            url = dir.appendingPathComponent("\(kind)-\(stamp)-\(n).\(ext)")
        }
        return url
    }

    private static func prune(_ dir: URL, _ keep: Int) {
        let fm = FileManager.default
        guard let files = try? fm.contentsOfDirectory(at: dir, includingPropertiesForKeys: [.contentModificationDateKey]) else { return }
        let ours = files.filter { ["video", "audio"].contains($0.lastPathComponent.split(separator: "-").first.map(String.init) ?? "") }
        let sorted = ours.sorted {
            let a = (try? $0.resourceValues(forKeys: [.contentModificationDateKey]).contentModificationDate) ?? .distantPast
            let b = (try? $1.resourceValues(forKeys: [.contentModificationDateKey]).contentModificationDate) ?? .distantPast
            return a > b
        }
        for old in sorted.dropFirst(Swift.max(0, keep)) { try? fm.removeItem(at: old) }
    }

    private static func size(_ url: URL) -> Int {
        ((try? FileManager.default.attributesOfItem(atPath: url.path)[.size]) as? NSNumber)?.intValue ?? 0
    }

    private static func upload(_ out: inout [String: Any], _ url: URL, mime: String, _ p: [String: Any], link: MuseLink) async {
        if jsonBool(p["upload"]) == false { return }
        let bytes = size(url)
        if bytes > maxUpload { out["upload_error"] = "not uploaded: \(bytes) bytes is over 50 MB"; return }
        guard let data = try? Data(contentsOf: url) else { out["upload_error"] = "not uploaded: cannot read the file"; return }
        let target = "\(uploadDir)/\(url.lastPathComponent)"
        if await link.uploadFile(path: target, data: data, filename: url.lastPathComponent, mimeType: mime) {
            out["uploaded"] = target
        } else {
            out["upload_error"] = "not uploaded: Muse did not take the file (not connected?)"
        }
    }

    // MARK: pictures

    /// A JPEG no wider than maxWidth and under maxBytes (quality first, then width), as screen.capture.
    nonisolated static func encode(_ image: UIImage, maxWidth: Int, quality: Int, maxBytes: Int = 180_000) -> (Data, [String: Any])? {
        let srcW = image.size.width * image.scale, srcH = image.size.height * image.scale
        guard srcW > 0, srcH > 0 else { return nil }
        var width = Swift.min(srcW, CGFloat(Swift.max(160, maxWidth)))
        var q = quality
        let format = UIGraphicsImageRendererFormat()
        format.scale = 1
        while true {
            let size = CGSize(width: width.rounded(), height: Swift.max(1, (srcH * width / srcW).rounded()))
            let data = UIGraphicsImageRenderer(size: size, format: format).jpegData(withCompressionQuality: CGFloat(q) / 100) { _ in
                image.draw(in: CGRect(origin: .zero, size: size))
            }
            if data.count <= maxBytes || (width <= 320 && q <= 30) {
                return (data, ["format": "jpeg", "bytes": data.count, "width": Int(size.width), "height": Int(size.height),
                               "scale": Double(size.width / srcW), "quality": q,
                               "source_width": Int(srcW), "source_height": Int(srcH)])
            }
            if q > 40 { q -= 15 } else { width = Swift.max(320, width * 0.8) }
        }
    }

    static func list() -> [String: Any] {
        let cams = cameras(), mics = microphones()
        var out: [String: Any] = [
            "camera_enabled": MediaSettings.shared.camera,
            "microphone_enabled": MediaSettings.shared.microphone,
            "cameras": cams.map { ["index": $0.index, "name": $0.name, "facing": $0.facing ?? "unknown"] as [String: Any] },
            "microphones": mics.map { ["index": $0.index, "name": $0.name] as [String: Any] },
            "camera_available": !cams.isEmpty,
            "microphone_available": !mics.isEmpty,
        ]
        // The same words as every platform (musegadget/media.py empty_note).
        let missing = [cams.isEmpty ? "camera" : nil, mics.isEmpty ? "microphone" : nil].compactMap { $0 }
        if !missing.isEmpty {
            out["note"] = "no \(missing.joined(separator: " or ")) found: none attached, or the system has not allowed this program (Settings > Privacy & Security > Camera / Microphone > Muse Gadget); camera_enabled / microphone_enabled are only the owner's switches here, not whether a device exists"
        }
        return out
    }

    static func capture(_ p: [String: Any]) async throws -> [String: Any] {
        if let id = p["image_id"] as? String, !id.isEmpty {
            let keep = jsonBool(p["keep"]) == true
            guard let item = HeldImages.take(id, keep: keep) else {
                let held = HeldImages.ids.joined(separator: ", ")
                throw Failure(text: "no held capture '\(id)' (freed after use, after 10 minutes, beyond the newest 8, or by a restart); held now: \(held.isEmpty ? "none" : held)")
            }
            let (jpeg, meta) = item
            var out = meta
            out["image_id"] = id
            out["bytes"] = jpeg.count
            out["data_b64"] = jpeg.base64EncodedString()
            if keep { out["kept"] = true }
            return out
        }
        try require(true)
        let maxWidth = try int(p, "max_width", 160, 3840, 1280)
        let quality = try int(p, "quality", 10, 95, 70)
        let camera = try pick(cameras(), p["camera"], "camera")
        try await claim(true)
        defer { busy = false }
        guard let device = camera.camera else { throw Failure(text: "the camera is not available") }
        let shot = try await PhotoTaker.take(device)
        guard let image = UIImage(data: shot), let encoded = encode(image, maxWidth: maxWidth, quality: quality) else {
            throw Failure(text: "the camera's picture could not be read")
        }
        let (jpeg, meta) = encoded
        var out = meta
        out["camera"] = camera.name
        if let path = p["save_path"] as? String, !path.isEmpty {
            guard path.hasPrefix("/") else { throw Failure(text: savePathError) }
            let url = URL(fileURLWithPath: path)
            try? FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
            do { try jpeg.write(to: url) } catch { throw Failure(text: "could not write \(path): \(error.localizedDescription)") }
            out["saved"] = url.path
        } else if jsonBool(p["inline"]) == true {
            out["data_b64"] = jpeg.base64EncodedString()
        } else {
            out["image_id"] = HeldImages.put(jpeg, meta)
            out["held_s"] = Int(HeldImages.ttl)
        }
        return out
    }

    // MARK: recording

    static func record(_ p: [String: Any], link: MuseLink) async throws -> [String: Any] {
        try require(true)
        let seconds = try int(p, "seconds", 1, maxVideo, 10)
        let count = try int(p, "frames", 0, 6, 3)
        let frameWidth = try int(p, "frame_width", 160, 1920, 640)
        var audio = MediaSettings.shared.microphone
        if let a = jsonBool(p["audio"]) {
            if a { try require(false) }
            audio = a
        }
        let camera = try pick(cameras(), p["camera"], "camera")
        var mic: Device?
        if audio { mic = try pick(microphones(), p["microphone"], "microphone") }
        let url = try outputURL(p, kind: "video", ext: "mp4")
        try await claim(true)
        defer { busy = false }
        guard let device = camera.camera else { throw Failure(text: "the camera is not available") }
        try await Recorder.video(device, audio: mic, seconds: seconds, to: url)
        let asset = AVURLAsset(url: url)
        let duration = (try? await asset.load(.duration)).map { CMTimeGetSeconds($0) } ?? Double(seconds)
        var out: [String: Any] = ["format": "mp4", "saved": url.path, "bytes": size(url),
                                  "seconds": (duration * 100).rounded() / 100, "camera": camera.name]
        if let track = try? await asset.loadTracks(withMediaType: .video).first,
           let natural = try? await track.load(.naturalSize), let t = try? await track.load(.preferredTransform) {
            let r = CGRect(origin: .zero, size: natural).applying(t)
            out["width"] = Int(abs(r.width).rounded())
            out["height"] = Int(abs(r.height).rounded())
        }
        let hasAudio = ((try? await asset.loadTracks(withMediaType: .audio)) ?? []).isEmpty == false
        out["audio"] = hasAudio
        if let mic { out["microphone"] = mic.name }
        if count > 0 {
            out["frames"] = await frames(asset, seconds: duration, count: count, width: frameWidth)
        }
        await upload(&out, url, mime: "video/mp4", p, link: link)
        return out
    }

    private static func frames(_ asset: AVAsset, seconds: Double, count: Int, width: Int) async -> [[String: Any]] {
        let gen = AVAssetImageGenerator(asset: asset)
        gen.appliesPreferredTrackTransform = true
        gen.maximumSize = CGSize(width: width, height: width * 4)
        var out: [[String: Any]] = []
        for i in 0..<count {
            let t = ((Double(i) + 0.5) * seconds / Double(count) * 100).rounded() / 100
            guard let shot = try? await gen.image(at: CMTime(seconds: t, preferredTimescale: 600)),
                  let encoded = encode(UIImage(cgImage: shot.image), maxWidth: width, quality: 70) else { continue }
            let (jpeg, meta) = encoded
            let w = meta["width"] as? Int ?? 0, h = meta["height"] as? Int ?? 0
            let id = HeldImages.put(jpeg, ["format": "jpeg", "width": w, "height": h])
            out.append(["image_id": id, "t_s": t, "width": w, "height": h])
        }
        return out
    }

    static func recordAudio(_ p: [String: Any], link: MuseLink) async throws -> [String: Any] {
        try require(false)
        let seconds = try int(p, "seconds", 1, maxAudio, 10)
        let mic = try pick(microphones(), p["microphone"], "microphone")
        let url = try outputURL(p, kind: "audio", ext: "m4a")
        try await claim(false)
        defer { busy = false }
        try await Recorder.audio(input: mic.input, seconds: seconds, to: url)
        let duration = (try? await AVURLAsset(url: url).load(.duration)).map { CMTimeGetSeconds($0) } ?? Double(seconds)
        var out: [String: Any] = ["format": "m4a", "saved": url.path, "bytes": size(url),
                                  "seconds": (duration * 100).rounded() / 100, "microphone": mic.name]
        await upload(&out, url, mime: "audio/mp4", p, link: link)
        return out
    }
}

/// One photo: a session on [device], a second for the exposure to settle, then a capture.
final class PhotoTaker: NSObject, AVCapturePhotoCaptureDelegate, @unchecked Sendable {
    private var done: CheckedContinuation<Data, Error>?

    static func take(_ device: AVCaptureDevice) async throws -> Data {
        let session = AVCaptureSession()
        session.sessionPreset = .photo
        let input: AVCaptureDeviceInput
        do { input = try AVCaptureDeviceInput(device: device) } catch {
            throw MediaCommands.Failure(text: "the camera could not open: \(error.localizedDescription)")
        }
        let output = AVCapturePhotoOutput()
        guard session.canAddInput(input), session.canAddOutput(output) else {
            throw MediaCommands.Failure(text: "the camera refused the session")
        }
        session.addInput(input)
        session.addOutput(output)
        if let c = output.connection(with: .video), c.isVideoRotationAngleSupported(90) { c.videoRotationAngle = 90 }
        await Task.detached { session.startRunning() }.value
        defer { Task.detached { session.stopRunning() } }
        guard session.isRunning else { throw MediaCommands.Failure(text: "the camera did not start (another app may be using it)") }
        try? await Task.sleep(nanoseconds: 1_000_000_000)
        let taker = PhotoTaker()
        let data: Data = try await withCheckedThrowingContinuation { c in
            taker.done = c
            output.capturePhoto(with: AVCapturePhotoSettings(), delegate: taker)
        }
        withExtendedLifetime(taker) {}
        return data
    }

    func photoOutput(_ output: AVCapturePhotoOutput, didFinishProcessingPhoto photo: AVCapturePhoto, error: Error?) {
        if let error { done?.resume(throwing: MediaCommands.Failure(text: "the camera gave no picture: \(error.localizedDescription)")) }
        else if let data = photo.fileDataRepresentation() { done?.resume(returning: data) }
        else { done?.resume(throwing: MediaCommands.Failure(text: "the camera gave no picture")) }
        done = nil
    }
}

/// Video (camera + optional microphone, then MP4) and sound (AAC in M4A).
final class Recorder: NSObject, AVCaptureFileOutputRecordingDelegate, @unchecked Sendable {
    private var finished: CheckedContinuation<Void, Error>?

    private static func activate(_ input: AVAudioSessionPortDescription?) throws {
        let s = AVAudioSession.sharedInstance()
        do {
            try s.setCategory(.playAndRecord, mode: .default, options: [.mixWithOthers, .defaultToSpeaker, .allowBluetooth])
            try s.setActive(true)
            if let input { try? s.setPreferredInput(input) }
        } catch {
            throw MediaCommands.Failure(text: "the microphone could not start: \(error.localizedDescription)")
        }
    }

    private static func deactivate() {
        try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
    }

    static func video(_ device: AVCaptureDevice, audio: MediaCommands.Device?, seconds: Int, to url: URL) async throws {
        let session = AVCaptureSession()
        session.sessionPreset = session.canSetSessionPreset(.hd1280x720) ? .hd1280x720 : .high
        session.automaticallyConfiguresApplicationAudioSession = false
        do {
            let input = try AVCaptureDeviceInput(device: device)
            guard session.canAddInput(input) else { throw MediaCommands.Failure(text: "the camera refused the session") }
            session.addInput(input)
            if audio != nil {
                try activate(audio?.input)
                guard let mic = AVCaptureDevice.default(for: .audio) else { throw MediaCommands.Failure(text: "no microphone found on this device") }
                let micInput = try AVCaptureDeviceInput(device: mic)
                if session.canAddInput(micInput) { session.addInput(micInput) }
            }
        } catch let f as MediaCommands.Failure { deactivate(); throw f } catch {
            deactivate()
            throw MediaCommands.Failure(text: "the camera could not open: \(error.localizedDescription)")
        }
        defer { if audio != nil { deactivate() } }
        let output = AVCaptureMovieFileOutput()
        guard session.canAddOutput(output) else { throw MediaCommands.Failure(text: "the camera refused to record") }
        session.addOutput(output)
        if let c = output.connection(with: .video), c.isVideoRotationAngleSupported(90) { c.videoRotationAngle = 90 }
        await Task.detached { session.startRunning() }.value
        defer { Task.detached { session.stopRunning() } }
        guard session.isRunning else { throw MediaCommands.Failure(text: "the camera did not start (another app may be using it)") }
        let mov = url.deletingPathExtension().appendingPathExtension("mov")
        try? FileManager.default.removeItem(at: mov)
        let recorder = Recorder()
        try await withCheckedThrowingContinuation { (c: CheckedContinuation<Void, Error>) in
            recorder.finished = c
            output.startRecording(to: mov, recordingDelegate: recorder)
            DispatchQueue.main.asyncAfter(deadline: .now() + .seconds(seconds)) {
                if output.isRecording { output.stopRecording() }
            }
        }
        withExtendedLifetime(recorder) {}
        defer { try? FileManager.default.removeItem(at: mov) }
        // QuickTime from the camera, then the same streams in MP4 (no re-encoding).
        guard let export = AVAssetExportSession(asset: AVURLAsset(url: mov), presetName: AVAssetExportPresetPassthrough) else {
            throw MediaCommands.Failure(text: "the video could not be converted to MP4")
        }
        try? FileManager.default.removeItem(at: url)
        export.outputURL = url
        export.outputFileType = .mp4
        await export.export()
        if export.status != .completed {
            throw MediaCommands.Failure(text: "the video could not be converted to MP4: \(export.error?.localizedDescription ?? "unknown")")
        }
    }

    func fileOutput(_ output: AVCaptureFileOutput, didFinishRecordingTo outputFileURL: URL, from connections: [AVCaptureConnection], error: Error?) {
        // An "error" that still finished the file (a time limit, an interruption) leaves it usable.
        let ok = error == nil || ((error as NSError?)?.userInfo[AVErrorRecordingSuccessfullyFinishedKey] as? Bool ?? false)
        if ok { finished?.resume() }
        else { finished?.resume(throwing: MediaCommands.Failure(text: "the recording failed: \(error?.localizedDescription ?? "")")) }
        finished = nil
    }

    static func audio(input: AVAudioSessionPortDescription?, seconds: Int, to url: URL) async throws {
        try activate(input)
        defer { deactivate() }
        let settings: [String: Any] = [AVFormatIDKey: kAudioFormatMPEG4AAC, AVSampleRateKey: 44_100,
                                       AVNumberOfChannelsKey: 1, AVEncoderBitRateKey: 128_000]
        let recorder: AVAudioRecorder
        do { recorder = try AVAudioRecorder(url: url, settings: settings) } catch {
            throw MediaCommands.Failure(text: "the recorder could not start: \(error.localizedDescription)")
        }
        guard recorder.record(forDuration: TimeInterval(seconds)) else {
            throw MediaCommands.Failure(text: "the recorder did not start (iOS may not let the app start the microphone in the background: open Muse Gadget)")
        }
        try? await Task.sleep(nanoseconds: UInt64(seconds) * 1_000_000_000 + 300_000_000)
        if recorder.isRecording { recorder.stop() }
        guard FileManager.default.fileExists(atPath: url.path) else {
            throw MediaCommands.Failure(text: "the recording left no file")
        }
    }
}
