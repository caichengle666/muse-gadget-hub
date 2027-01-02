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
/// 4. Reads after a re-activation are stale on iOS 18+: Apple Developer Forums 799104
///    (setActive(false), change the volume, setActive(true): outputVolume returns the OLD
///    value until the user changes the volume again; correct on iOS 16/17.6.1, wrong on
///    18.x) and 813242 (outputVolume does not reflect changes made while the app was in
///    the background, even after it returns to the foreground). The old code activated,
///    read and deactivated on every pulse: exactly the stale pattern.
///
/// Now:
/// - One KVO observer from app launch for the app's lifetime (VolumeWatch.start). A KVO
///   change is a real, current value and clears "stale".
/// - The ambient session is activated once (first volume read in the foreground) and kept
///   active: no activate/deactivate per read, so no stale re-activation. It stays active
///   after keep_awake stops (ambient mixes, plays nothing, the silent switch silences it);
///   a camera/microphone recording ends with its own deactivation, then it is activated again.
/// - "stale" from: going to the background, an audio interruption, a media-services reset,
///   the session being deactivated under us (recording ended). Until KVO reports a change,
///   the volume is unknown: volume null, volume_source stale (unknown when never read),
///   volume_age_s = age of the last trusted value; keep_awake then pulses brightness
///   instead (volume_order brightness_instead), since no volume order is net-zero at both
///   ends (down then up at 0 leaves +1 step, up then down at the top -1 step).
/// - In the background the activation is still tried (volume_error names iOS's refusal,
///   e.g. cannot_start_playing) but only a KVO change seen since then counts.
@MainActor
final class VolumeWatch {
    static let shared = VolumeWatch()

    /// The last trusted value: what, when, and how (kvo / audio_session / recording_session).
    private(set) var known: (value: Double, at: Date, how: String)?
    private var observation: NSKeyValueObservation?
    /// When reads stopped being trustworthy (background, interruption, re-activation);
    /// nil = outputVolume is current. Cleared by a KVO change.
    private(set) var staleSince: Date?
    /// Our ambient session is active (activated once, kept).
    private var held = false
    /// A camera/microphone recording was seen (its end deactivates the session).
    private var sawRecording = false
    private var started = false

    nonisolated static func valid(_ v: Float) -> Double? { v.isFinite && v >= 0 && v <= 1 ? Double(v) : nil }

    /// At app launch: observe outputVolume for the app's lifetime and track what makes reads stale.
    func start() {
        guard !started else { return }
        started = true
        let s = AVAudioSession.sharedInstance()
        observation = s.observe(\.outputVolume, options: [.new]) { _, change in
            guard let n = change.newValue, let v = VolumeWatch.valid(n) else { return }
            Task { @MainActor in VolumeWatch.shared.note(v, how: "kvo") }
        }
        if UIApplication.shared.applicationState == .background { staleSince = Date() }
        let nc = NotificationCenter.default
        nc.addObserver(forName: UIApplication.didEnterBackgroundNotification, object: nil, queue: .main) { _ in
            Task { @MainActor in VolumeWatch.shared.markStale() }
        }
        nc.addObserver(forName: AVAudioSession.interruptionNotification, object: nil, queue: .main) { _ in
            Task { @MainActor in
                VolumeWatch.shared.held = false
                VolumeWatch.shared.markStale()
            }
        }
        nc.addObserver(forName: AVAudioSession.mediaServicesWereResetNotification, object: nil, queue: .main) { _ in
            Task { @MainActor in
                VolumeWatch.shared.held = false
                VolumeWatch.shared.markStale()
            }
        }
    }

    func markStale() {
        if staleSince == nil { staleSince = Date() }
    }

    func note(_ v: Double, how: String) {
        known = (value: v, at: Date(), how: how)
        if how == "kvo" { staleSince = nil }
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

    /// Activate the ambient session once and keep it. nil = active, else iOS's error.
    private func hold() -> String? {
        if held { return nil }
        do {
            // Apple: ambient sets mixWithOthers by itself (other audio keeps playing).
            try AVAudioSession.sharedInstance().setCategory(.ambient, mode: .default, options: [])
            try AVAudioSession.sharedInstance().setActive(true)
            held = true
            return nil
        } catch {
            return VolumeWatch.describe(error)
        }
    }

    func read() async -> Commands.VolumeRead {
        start()
        let s = AVAudioSession.sharedInstance()
        let target = self.target()
        func age(_ at: Date) -> Int { Int(Date().timeIntervalSince(at)) }
        let background = UIApplication.shared.applicationState == .background
        var error: String?
        if MediaCommands.recording {
            sawRecording = true
        } else {
            if sawRecording {
                // The recording's end deactivated the shared session: ours is gone, and a
                // re-activation reads stale until a change (forums 799104).
                sawRecording = false
                held = false
                markStale()
            }
            error = hold()
        }
        // Current: the session is active (ours or the recording's), in the foreground, and
        // nothing made it stale since the last KVO change.
        if staleSince == nil, !background, held || MediaCommands.recording, let v = VolumeWatch.valid(s.outputVolume) {
            let how = MediaCommands.recording ? "recording_session" : "audio_session"
            if known?.value != v || known?.how != "kvo" { note(v, how: how) }
            return .init(level: v, source: how, target: target, ageS: 0, error: error)
        }
        // No live read: the latest KVO change, if nothing made it stale since.
        if staleSince == nil, let k = known {
            return .init(level: k.value, source: k.how == "kvo" ? "kvo" : "last_known", target: target, ageS: age(k.at), error: error)
        }
        // Stale (or never read): unknown, not a confident old value.
        return .init(level: nil, source: known == nil ? "unknown" : "stale", target: target,
                     ageS: known.map { age($0.at) }, error: error ?? (background ? "background" : nil))
    }
}
