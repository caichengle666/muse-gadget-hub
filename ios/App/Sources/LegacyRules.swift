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
}
