import CoreGraphics
import Foundation

// MARK: pure decisions for the below-27 (legacy XCTest) paths
//
// No UIKit, no XCTest, no state: compiled with Orient.swift into the CI test binary
// (ios/Tests/main.swift, step "Orientation math tests" in ios.yml), so each rule is
// checked on every build. The callers (Commands.takeShot, AgentOps keep_awake / hit
// check, ScreenGeo) hold the state and do the I/O.
enum LegacyRules {

    // MARK: 1. keep_awake pulses below 27

    /// After how many pulses in a row the bridge refused (an answer with an error) the
    /// pulses stop for the app's lifetime.
    static let pulseRefusalsToStop = 3

    /// Stop pulsing? `consecutiveRefused` refusals in a row, or one pulse with no answer at
    /// all (`noAnswer`): asking again would hold the main thread (XCUIDevice runs there)
    /// for the same wait every pulse, and an unanswered press may still have gone out.
    static func stopPulses(consecutiveRefused: Int, noAnswer: Bool) -> Bool {
        noAnswer || consecutiveRefused >= pulseRefusalsToStop
    }

    // MARK: 2. screen.capture right after a turn

    /// Why a capture should wait and shoot again, and how long to wait first (nil = the
    /// picture stands). `disagreed`: SpringBoard services and the fresh screenshot's shape
    /// disagree (one of them has not caught up with a turn). `sinceTurn`: s since the
    /// orientation last changed between two known answers (nil = never). `gravityDisagrees`:
    /// the accelerometer says the other shape than the answer and that gravity reading was
    /// not already waited out once (the rotation lock or an app that does not turn keeps
    /// gravity and screen apart for good; that costs one wait, not one per capture).
    static func captureSettle(disagreed: Bool, sinceTurn: TimeInterval?, gravityDisagrees: Bool) -> (reason: String, wait: TimeInterval)? {
        let turning = Orient.settleWait(sinceTurn: sinceTurn)
        if turning > 0 { return ("turned", turning) }
        if disagreed { return ("shape_vs_springboard", 0.5) }
        if gravityDisagrees { return ("gravity", Orient.settleAfterTurn) }
        return nil
    }

    /// At most this long in all for a capture's settle (shots and waits), and this many
    /// extra shots.
    static let captureSettleBudget: TimeInterval = 1.6
    static let captureExtraShots = 2

    // MARK: 3. the stored touch_rotation of older builds

    /// Builds before this migration stored "record" as the legacy default's pin; 6a1a55a
    /// made portrait the default (record put landscape taps on the wrong key on iPadOS
    /// 26.7.3). A stored value written before the migration marker is dropped once (auto =
    /// portrait); one written since (the marker is set whenever touch_rotation is set) is
    /// the owner's or the AI's choice and stays. Returns true = remove the stored value.
    static func dropStoredRotation(stored: String?, migrated: Bool) -> Bool {
        !migrated && stored?.lowercased() == "record"
    }

    // MARK: 4. the pre-tap hit note (warning, never a refusal)

    /// Container classes a hit test names when no control is at the point.
    static let containerTypes: Set<String> = ["Other", "Window", "Application", "Group", "ScrollView", "Table", "CollectionView", "Any"]

    /// A warning for a tap whose point the hit test finds empty (a container with no text)
    /// where the last ui.tree had a control or a text (`treeClass` / `treeText`; nil class =
    /// the tree had nothing there). `treeStale` = input reached the screen after that tree
    /// (or it is from another orientation): the screen most likely changed. Only adds a
    /// note; a tap is refused only by hitMismatch (different texts, no overlap, fresh tree).
    static func hitNote(hitClass: String, hitText: String, treeClass: String?, treeText: String,
                        treeStale: Bool, clickable: Set<String>) -> String? {
        guard containerTypes.contains(hitClass), hitText.trimmingCharacters(in: .whitespaces).isEmpty,
              let tc = treeClass, clickable.contains(tc) || !treeText.isEmpty else { return nil }
        let what = treeText.isEmpty ? tc : "\(tc) \"\(treeText.prefix(60))\""
        if treeStale {
            return "screen changed since ui.tree: it showed \(what) here, the hit test now finds only an empty \(hitClass) (input reached the screen after that ui.tree). The tap was sent; take ui.tree or screen.capture before the next one"
        }
        return "the hit test finds only an empty \(hitClass) where the last ui.tree shows \(what): if nothing happened, take ui.tree or screen.capture again"
    }

    // MARK: 5. keep_awake pulses: bounds and when not to send one (2027-01-03)

    /// The whole legacy pulse (both keys) gets this long; the AwakeGate is released then.
    static let pulseDeadline: TimeInterval = 3
    /// One key's wait: its hold plus 1.5 s, cut to what is left of the pulse's deadline
    /// (nil = nothing left: do not send it).
    static func pulseKeyTimeout(hold: Double, elapsed: TimeInterval) -> Double? {
        let left = pulseDeadline - elapsed
        guard left >= 0.5 else { return nil }
        return min(hold + 1.5, left)
    }

    /// Why a legacy pulse is not sent now (nil = send it). XCUIDevice runs on the main
    /// thread, and on iPadOS 26.7.3 one press can hold it for seconds: (1) with Muse
    /// Gadget itself in front no pulse is needed (isIdleTimerDisabled keeps the screen on;
    /// Apple: only while the app is in front); (2) a Muse command that started under
    /// commandHold s ago is not run into (its OCR / hit test / capture need the main
    /// thread: rc3 selftest 9/11, OCR over 6 s and an empty hit test).
    static let commandHold: TimeInterval = 15
    static func pulseSkip(selfActive: Bool, commandRunningFor: TimeInterval?) -> String? {
        if selfActive { return "self_in_front" }
        if let t = commandRunningFor, t < commandHold { return "command_running" }
        return nil
    }

    // MARK: 6. screen.capture in steady state (no added latency when nothing changed)

    /// The last full orientation read (SpringBoard services + shot shape) is reused for
    /// this capture when it is under captureReuseMaxAge s old, this shot has the same raw
    /// shape as the shot of that read, gravity gives the same reading as then (a turn
    /// between the same shapes, left <-> right, moves gravity), no input reached the
    /// screen since (an app change can turn the interface without moving the device), no
    /// turn is still settling, and that read left no disagreement to wait out.
    static let captureReuseMaxAge: TimeInterval = 5
    static func captureReuse(readAge: TimeInterval?, sameShape: Bool, gravityNow: Int?, gravityAtRead: Int?,
                             inputSinceRead: Bool, sinceTurn: TimeInterval?, openDisagreement: Bool) -> Bool {
        guard let age = readAge, age >= 0, age < captureReuseMaxAge else { return false }
        guard sameShape, gravityNow == gravityAtRead, !inputSinceRead, !openDisagreement else { return false }
        return Orient.settleWait(sinceTurn: sinceTurn) <= 0
    }

    /// Wait for gravity only on an actual change: this capture's reading differs from the
    /// previous capture's and points the other shape than the orientation just read. A
    /// lasting difference (the rotation lock, an app that does not turn, a first reading)
    /// never costs a wait.
    static func gravityWait(previous: Int?, now: Int?, interfaceLandscape: Bool) -> Bool {
        guard let g = now, let p = previous, g != p else { return false }
        return (g == 3 || g == 4) != interfaceLandscape
    }

    /// A disagreement between SpringBoard services (`springboard`) and the shot's shape
    /// (`shotLandscape`) already waited out once with nothing moving is standing: the same
    /// pair again costs no wait (capture and input), until either side changes.
    static func disagreementOpen(springboard: Int, shotLandscape: Bool, standing: (Int, Bool)?) -> Bool {
        guard let s = standing else { return true }
        return !(s.0 == springboard && s.1 == shotLandscape)
    }

    // MARK: 7. the self-test's hit test

    /// testmanagerd answered the hit test, only with no element at the point ("No
    /// AXElement found at {x y}"): the round trip works, the point is empty (or the app in
    /// front did not answer its accessibility in time). Not a refusal (41 / not authorized).
    static func hitAnsweredEmpty(_ error: String) -> Bool {
        let e = error.lowercased()
        return e.contains("no axelement found") || e == "empty"
    }

    // MARK: 8. device.unlock below 27: the passcode pad's keys

    /// The label of a passcode-pad key for digit `d` ("1", "2 ABC", "2\nABC", "0 +"...).
    static func isPadKey(_ label: String, digit: Character) -> Bool {
        let t = label.trimmingCharacters(in: .whitespacesAndNewlines)
        guard t.first == digit else { return false }
        let rest = t.dropFirst().trimmingCharacters(in: .whitespacesAndNewlines)
        return rest.isEmpty || rest.allSatisfy { $0.isLetter || $0 == "+" || $0 == " " || $0 == "\n" }
    }

    /// The pad's delete key.
    static func isPadDelete(_ label: String) -> Bool {
        ["删除", "刪除", "delete", "退格", "backspace"].contains(label.trimmingCharacters(in: .whitespaces).lowercased())
    }
}
