import AVFoundation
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
@MainActor
final class KeepAlive: ObservableObject {
    static let shared = KeepAlive()
    private var player: AVAudioPlayer?
    private var wanted = false
    private var timer: Timer?
    @Published private(set) var running = false
    @Published private(set) var note = ""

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
            Task { @MainActor in KeepAlive.shared.interrupted(ended: ended) }
        }
        nc.addObserver(forName: AVAudioSession.mediaServicesWereResetNotification, object: nil, queue: .main) { _ in
            Task { @MainActor in KeepAlive.shared.rebuild("媒体服务重启，已恢复") }
        }
        nc.addObserver(forName: UIApplication.didBecomeActiveNotification, object: nil, queue: .main) { _ in
            Task { @MainActor in KeepAlive.shared.revive() }
        }
    }

    /// Call once at launch: starts it when resident is on.
    func boot() { if resident { start() } }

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
        do {
            try AVAudioSession.sharedInstance().setCategory(.playback, options: [.mixWithOthers])
            try AVAudioSession.sharedInstance().setActive(true)
            if player == nil {
                let p = try AVAudioPlayer(data: Self.silentWav(seconds: 2))
                p.numberOfLoops = -1
                p.volume = 0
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

    private func interrupted(ended: Bool) {
        guard wanted else { return }
        if ended {
            play()
            note = running ? "" : "保活被打断，回到 App 会恢复"
        } else {
            running = false
            note = "保活被打断（来电、Siri 或别的 App 占用声音），结束后自动恢复"
        }
    }

    private func rebuild(_ why: String) {
        guard wanted else { return }
        player = nil
        play()
        if running { note = why }
    }

    private func revive() {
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
