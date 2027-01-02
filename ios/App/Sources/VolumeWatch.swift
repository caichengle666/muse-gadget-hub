import AVFoundation
import Foundation
import UIKit

/// The system output volume for keep_awake's volume pulse order (half rule), read as
/// honestly as iOS allows.
///
/// Device reports 2027-01-02 (iPhone 13 Pro, iOS 27.2.1, 2accd53):
/// - Muse Gadget in the background (Control Center / Music in front), music at ~70 %, then
///   media at ~30 %: volume 1, volume_source last_known, order down_then_up.
/// - Foreground, nothing playing: volume 1, volume_source audio_session, volume_target media.
///
/// Mechanism:
/// 1. Background reads failed. This app has no audio background mode (UIBackgroundModes
///    bluetooth-peripheral + location; it stays running through location). Apple,
///    AVAudioSession.ErrorCode.cannotStartPlaying: "It can also occur if the app is in the
///    background and using a category that doesn't allow background audio" — ambient does
///    not allow background audio, so setActive(true) threw and the old code fell back to
///    any value read in the last 10 min ("last_known"): the 1 read earlier in the
///    foreground, from before the owner changed the volume in Control Center.
/// 2. Nothing refreshed that value: the KVO observer (Apple, outputVolume: "You can observe
///    changes to the value of this property by using key-value observing") lived only
///    while the loop ran and was dropped with it, and KVO only reports changes.
///    Our own pulses did not write it (they go down then up, back to where they were, and
///    with nothing playing they change the ringer, not outputVolume).
/// 3. volume_target came from isOtherAudioPlaying, which Apple says is true "if any other
///    audio is playing, including audio from an app using the ambient category" and "Most
///    apps should instead use the secondaryAudioShouldBeSilencedHint property" ("whether
///    another app, with a nonmixable audio session, is playing audio" = music, podcasts,
///    video). Now the hint decides.
/// Reading 1 in the foreground with nothing playing may simply be the media volume at its
/// maximum (outputVolume is the media volume; with nothing playing the buttons change the
/// ringer, Apple Support "Adjust the volume on iPhone"), not something we can tell apart.
///
/// Now:
/// - One KVO observer from app launch for the app's lifetime (VolumeWatch.start): every
///   change iOS reports, in the foreground or while the app runs in the background, is
///   kept with its time (source kvo). Whether iOS delivers outputVolume changes to an app
///   without an active audio session is not documented; when it does, the value is fresh.
/// - A read tries the ambient session (foreground works; in the background iOS may refuse,
///   reported as volume_error, e.g. cannot_start_playing).
/// - A value from before the app last went to the background is never used in the
///   background (the owner may have changed it since): then volume is unknown and the
///   default order (down then up) applies, with volume_age_s saying how old the last value was.
@MainActor
final class VolumeWatch {
    static let shared = VolumeWatch()

    /// The last value: what, when, and how (kvo / audio_session / recording_session).
    private(set) var known: (value: Double, at: Date, how: String)?
    private var observation: NSKeyValueObservation?
    /// When the app last went to the background (nil while in the foreground).
    private var backgroundSince: Date?
    private var started = false

    nonisolated static func valid(_ v: Float) -> Double? { v.isFinite && v >= 0 && v <= 1 ? Double(v) : nil }

    /// At app launch: observe outputVolume for the app's lifetime and track foreground/background.
    func start() {
        guard !started else { return }
        started = true
        let s = AVAudioSession.sharedInstance()
        observation = s.observe(\.outputVolume, options: [.new]) { _, change in
            guard let n = change.newValue, let v = VolumeWatch.valid(n) else { return }
            Task { @MainActor in VolumeWatch.shared.note(v, how: "kvo") }
        }
        if UIApplication.shared.applicationState == .background { backgroundSince = Date() }
        let nc = NotificationCenter.default
        nc.addObserver(forName: UIApplication.didEnterBackgroundNotification, object: nil, queue: .main) { _ in
            Task { @MainActor in VolumeWatch.shared.backgroundSince = Date() }
        }
        nc.addObserver(forName: UIApplication.willEnterForegroundNotification, object: nil, queue: .main) { _ in
            Task { @MainActor in VolumeWatch.shared.backgroundSince = nil }
        }
    }

    func note(_ v: Double, how: String) {
        known = (value: v, at: Date(), how: how)
    }

    /// AVAudioSession error codes by name (Apple, AVAudioSession.ErrorCode).
    static func describe(_ error: Error) -> String {
        let code = (error as NSError).code
        let names: [(AVAudioSession.ErrorCode, String)] = [
            (.cannotStartPlaying, "cannot_start_playing"), (.cannotInterruptOthers, "cannot_interrupt_others"),
            (.insufficientPriority, "insufficient_priority"), (.siriIsRecording, "siri_is_recording"),
            (.isBusy, "is_busy"), (.expiredSession, "expired_session"),
        ]
        for (c, n) in names where c.rawValue == code { return "\(n) (\(code))" }
        return "\((error as NSError).domain) \(code)"
    }

    /// Which volume the buttons change now: "media" while this app records or another
    /// app's nonmixable audio plays (secondaryAudioShouldBeSilencedHint), else
    /// "ringer_or_media" (ringer when Change with Buttons is on; no API reads the ringer).
    func target() -> String {
        MediaCommands.recording || AVAudioSession.sharedInstance().secondaryAudioShouldBeSilencedHint ? "media" : "ringer_or_media"
    }

    func read() async -> Commands.VolumeRead {
        start()
        let s = AVAudioSession.sharedInstance()
        let target = self.target()
        func age(_ at: Date) -> Int { Int(Date().timeIntervalSince(at)) }
        // The camera / microphone records: its session is active, read it.
        if MediaCommands.recording, let v = VolumeWatch.valid(s.outputVolume) {
            note(v, how: "recording_session")
            return .init(level: v, source: "recording_session", target: target, ageS: 0)
        }
        var error: String?
        if !MediaCommands.recording {
            do {
                // Apple: ambient sets mixWithOthers by itself (other audio keeps playing).
                try s.setCategory(.ambient, mode: .default, options: [])
                try s.setActive(true)
                let before = known?.at ?? .distantPast
                // A KVO update right after activation (the first read can be the cached
                // value); KVO reports changes only, so an unchanged volume sends none.
                var kvo: Double?
                for _ in 0..<6 {
                    try? await Task.sleep(nanoseconds: 50_000_000)
                    if let k = known, k.at > before, k.how == "kvo" { kvo = k.value; break }
                }
                let v = kvo ?? VolumeWatch.valid(s.outputVolume)
                if !MediaCommands.recording { try? s.setActive(false, options: .notifyOthersOnDeactivation) }
                if let v {
                    note(v, how: "audio_session")
                    return .init(level: v, source: kvo != nil ? "audio_session_kvo" : "audio_session", target: target, ageS: 0)
                }
                error = "no_value"
            } catch let e {
                error = VolumeWatch.describe(e)
                if !MediaCommands.recording { try? s.setActive(false, options: .notifyOthersOnDeactivation) }
            }
        }
        // No read now. A value the observer saw since the app last went to the background
        // (or any value while in the foreground) is the latest change iOS reported.
        if let k = known, age(k.at) < 600, backgroundSince.map({ k.at >= $0 }) ?? true {
            return .init(level: k.value, source: k.how == "kvo" ? "kvo" : "last_known", target: target, ageS: age(k.at), error: error)
        }
        // From before the app went to the background, or none: unknown, not stale.
        return .init(level: nil, source: "unknown", target: target, ageS: known.map { age($0.at) }, error: error)
    }
}
