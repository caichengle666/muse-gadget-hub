import AVFoundation
import CoreLocation
import Foundation
import UIKit

/// Keeps the app running in the background: a silent, looping sound mixed with
/// other audio (UIBackgroundModes audio). iOS pauses it for a phone call, Siri,
/// an alarm or an app that takes the audio session; we resume it when the
/// interruption ends, when the media services restart, when the app comes back
/// to the front, and on a 20-second check.
///
/// "后台常驻" (resident, on by default) keeps it running even while Muse is
/// offline. With it off, it runs only while pairing or while Muse is online.
/// It cannot survive the user swiping the app away, a reboot, or iOS killing
/// the app under memory pressure.
///
/// The sound never fights another app for the audio session: while location
/// keepalive has "Always" permission the sound is not used at all, and while a
/// call or another app holds the session (WeChat voice/video, a phone call,
/// recording) it stays off and is not re-activated until that app lets go.
@MainActor
final class KeepAlive: ObservableObject {
    static let shared = KeepAlive()
    private var player: AVAudioPlayer?
    private var wanted = false
    private var timer: Timer?
    /// Another app interrupted us (a call, WeChat voice/video, recording); wait for it to let go.
    private var yielded = false
    /// A call or another app's non-mixable audio is on (WeChat voice/video, phone, recording).
    private var otherAppHoldsAudio: Bool { AVAudioSession.sharedInstance().secondaryAudioShouldBeSilencedHint }
    /// Location updates with "Always" keep the app alive on their own, so the sound is not needed.
    var locationCovers: Bool { locationKeep && location.authorizationStatus == .authorizedAlways }
    /// Kept alive by either way.
    var alive: Bool { running || locationCovers }
    @Published private(set) var running = false
    @Published private(set) var note = ""
    /// What happened to the app in the background, newest last, kept across launches
    /// (so a kill shows up as a gap followed by "启动").
    @Published private(set) var events: [String] = UserDefaults.standard.stringArray(forKey: "keep_events") ?? []

    func event(_ text: String) {
        EventLog.add("后台：\(text)")
        let t = DateFormatter.localizedString(from: Date(), dateStyle: .short, timeStyle: .medium)
        events.append("\(t) \(text)")
        if events.count > 40 { events.removeFirst(events.count - 40) }
        UserDefaults.standard.set(events, forKey: "keep_events")
    }

    // Location keepalive: iOS keeps an app that receives background location
    // updates running, also while the phone is locked. Needs "Always" permission.
    static let locationKey = "keep_location"
    private let location = CLLocationManager()
    private var locationDelegate: LocationDelegate?
    var locationKeep: Bool {
        get { UserDefaults.standard.object(forKey: Self.locationKey) as? Bool ?? true }   // on unless turned off
        set {
            UserDefaults.standard.set(newValue, forKey: Self.locationKey)
            objectWillChange.send()
            if newValue { startLocation() } else { location.stopUpdatingLocation(); event("定位保活关闭"); revive() }
        }
    }
    var locationStatus: String {
        switch location.authorizationStatus {
        case .authorizedAlways: return "始终允许"
        case .authorizedWhenInUse: return "仅使用期间（锁屏会失效，请改成「始终」）"
        case .denied, .restricted: return "未允许（去 设置 › Muse Gadget › 位置 改成「始终」）"
        default: return "未询问"
        }
    }

    private func startLocation() {
        if locationDelegate == nil {
            let d = LocationDelegate()
            locationDelegate = d
            location.delegate = d
        }
        location.desiredAccuracy = kCLLocationAccuracyThreeKilometers
        location.distanceFilter = kCLDistanceFilterNone
        location.pausesLocationUpdatesAutomatically = false
        location.allowsBackgroundLocationUpdates = true
        location.showsBackgroundLocationIndicator = false
        if location.authorizationStatus == .notDetermined || location.authorizationStatus == .authorizedWhenInUse {
            location.requestAlwaysAuthorization()
        }
        location.startUpdatingLocation()
        event("定位保活开启（\(locationStatus)）")
        if locationCovers { silence("定位保活中，不占用声音") }
    }

    /// Location permission changed: use the sound only when location can't keep us alive.
    func authorizationChanged() {
        objectWillChange.send()
        if locationCovers { silence("定位保活中，不占用声音") } else { revive() }
    }

    /// Stops the sound and gives the audio session back, without changing what is wanted.
    private func silence(_ why: String) {
        let had = player != nil
        player?.stop()
        player = nil
        if had { try? AVAudioSession.sharedInstance().setActive(false, options: [.notifyOthersOnDeactivation]) }
        running = false
        note = why
    }

    static let residentKey = "keep_resident"
    var resident: Bool {
        get { UserDefaults.standard.object(forKey: Self.residentKey) as? Bool ?? true }
        set {
            UserDefaults.standard.set(newValue, forKey: Self.residentKey)
            objectWillChange.send()
            if newValue { start() } else if !UserDefaults.standard.bool(forKey: "muse_online") { stop() }
        }
    }

    private init() {
        let nc = NotificationCenter.default
        nc.addObserver(forName: AVAudioSession.interruptionNotification, object: nil, queue: .main) { n in
            let raw = n.userInfo?[AVAudioSessionInterruptionTypeKey] as? UInt
            let ended = raw == AVAudioSession.InterruptionType.ended.rawValue
            let opts = n.userInfo?[AVAudioSessionInterruptionOptionKey] as? UInt ?? 0
            let resume = AVAudioSession.InterruptionOptions(rawValue: opts).contains(.shouldResume)
            Task { @MainActor in KeepAlive.shared.interrupted(ended: ended, shouldResume: resume) }
        }
        nc.addObserver(forName: AVAudioSession.silenceSecondaryAudioHintNotification, object: nil, queue: .main) { n in
            let raw = n.userInfo?[AVAudioSessionSilenceSecondaryAudioHintTypeKey] as? UInt
            let begin = raw == AVAudioSession.SilenceSecondaryAudioHintType.begin.rawValue
            Task { @MainActor in KeepAlive.shared.otherAudio(begin: begin) }
        }
        nc.addObserver(forName: AVAudioSession.mediaServicesWereResetNotification, object: nil, queue: .main) { _ in
            Task { @MainActor in KeepAlive.shared.rebuild("媒体服务重启，已恢复") }
        }
        nc.addObserver(forName: UIApplication.didBecomeActiveNotification, object: nil, queue: .main) { _ in
            Task { @MainActor in KeepAlive.shared.revive() }
        }
        let watched: [(Notification.Name, String)] = [
            (UIApplication.didEnterBackgroundNotification, "进入后台"),
            (UIApplication.willEnterForegroundNotification, "回到前台"),
            (UIApplication.protectedDataWillBecomeUnavailableNotification, "锁屏"),
            (UIApplication.protectedDataDidBecomeAvailableNotification, "解锁"),
            (UIApplication.didReceiveMemoryWarningNotification, "内存警告"),
            (UIApplication.willTerminateNotification, "即将被结束"),
        ]
        for (name, text) in watched {
            nc.addObserver(forName: name, object: nil, queue: .main) { _ in
                Task { @MainActor in KeepAlive.shared.event(text) }
            }
        }
    }

    /// Call once at launch: starts it when resident is on.
    func boot() {
        event("启动")
        if resident { start() }
        if locationKeep { startLocation() }
    }

    func start() {
        wanted = true
        play()
        if timer == nil {
            timer = Timer.scheduledTimer(withTimeInterval: 20, repeats: true) { _ in
                Task { @MainActor in KeepAlive.shared.revive() }
            }
        }
    }

    /// Stops unless resident is on.
    func stop() {
        if resident { return }
        wanted = false
        timer?.invalidate(); timer = nil
        player?.stop()
        player = nil
        running = false
        note = ""
        try? AVAudioSession.sharedInstance().setActive(false, options: [.notifyOthersOnDeactivation])
    }

    private func play() {
        if locationCovers { silence("定位保活中，不占用声音"); return }
        // Never take the session back while a call or another app's audio holds it.
        if otherAppHoldsAudio {
            if !yielded { event("别的 App 在用声音/麦克风，保活让开") }
            yielded = true
            silence("别的 App 在通话或录音，保活暂停，结束后恢复")
            return
        }
        yielded = false
        do {
            try AVAudioSession.sharedInstance().setCategory(.playback, options: [.mixWithOthers])
            try AVAudioSession.sharedInstance().setActive(true)
            if player == nil {
                let p = try AVAudioPlayer(data: Self.silentWav(seconds: 2))
                p.numberOfLoops = -1
                // The samples are silent; a non-zero volume keeps iOS counting it as playing.
                p.volume = 0.01
                player = p
            }
            if player?.isPlaying != true { player?.play() }
            running = player?.isPlaying == true
            if running { note = "" }
        } catch {
            running = false
            note = "保活启动失败：\(error.localizedDescription)"
        }
    }

    private func interrupted(ended: Bool, shouldResume: Bool) {
        guard wanted else { return }
        if ended {
            yielded = false
            // Resume only when iOS says the other app is done; else the 20-second check retries.
            if shouldResume || !otherAppHoldsAudio { play() }
            if !running && note.isEmpty { note = "保活被打断，回到 App 会恢复" }
        } else {
            yielded = true
            player?.pause()
            running = false
            // Give the session back right away so the call or recording gets the microphone cleanly.
            try? AVAudioSession.sharedInstance().setActive(false, options: [.notifyOthersOnDeactivation])
            note = "保活被打断（来电、微信语音/视频、Siri 或别的 App 占用声音），结束后自动恢复"
            event("声音保活被打断")
        }
    }

    private func otherAudio(begin: Bool) {
        guard wanted else { return }
        if begin { silence("别的 App 在通话或录音，保活暂停，结束后恢复"); yielded = true }
        else { yielded = false; play() }
    }

    private func rebuild(_ why: String) {
        guard wanted else { return }
        player = nil
        play()
        if running { note = why }
    }

    func revive() {
        guard wanted, player?.isPlaying != true else { return }
        play()
    }

    /// A mono 8 kHz 16-bit PCM WAV of silence.
    private static func silentWav(seconds: Int) -> Data {
        let rate: UInt32 = 8000
        let samples = rate * UInt32(seconds)
        let dataBytes = samples * 2
        var d = Data()
        func u32(_ v: UInt32) { var x = v.littleEndian; d.append(Data(bytes: &x, count: 4)) }
        func u16(_ v: UInt16) { var x = v.littleEndian; d.append(Data(bytes: &x, count: 2)) }
        d.append(Data("RIFF".utf8)); u32(36 + dataBytes); d.append(Data("WAVE".utf8))
        d.append(Data("fmt ".utf8)); u32(16); u16(1); u16(1); u32(rate); u32(rate * 2); u16(2); u16(16)
        d.append(Data("data".utf8)); u32(dataBytes)
        d.append(Data(count: Int(dataBytes)))
        return d
    }
}

/// Location updates only keep the app alive; nothing is stored or sent.
final class LocationDelegate: NSObject, CLLocationManagerDelegate {
    func locationManagerDidChangeAuthorization(_ manager: CLLocationManager) {
        Task { @MainActor in KeepAlive.shared.authorizationChanged() }
    }
}
