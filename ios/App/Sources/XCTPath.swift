import Foundation

/// Which XCTest path this process runs, chosen once at launch by the system's
/// major version (XCTSession.path) and never changed while it runs.
///
/// - modern (iOS/iPadOS 27 and later): the in-process runner as last device-tested
///   on an iPhone with iOS 27: 7bf36ac (2026-12-25, taps/trees/typing) and 7d12a01
///   (2026-12-26, typing); 433cf68 and later were not tested on iOS 27
///   (XCTPathModern.swift). runner_mode, test_host, relaunch and the other legacy
///   settings answer not_applicable_ios27.
/// - legacy (below 27): the in-process runner plus the test host, stage 1 and the
///   stage 2 relaunch for systems where testmanagerd refuses the in-process runner
///   (XCTPathLegacy.swift).
enum XCTPath: String {
    case modern
    case legacy

    static func forSystem(major: Int) -> XCTPath { major >= 27 ? .modern : .legacy }

    /// input.xctest parameters that belong to the legacy path only.
    static let legacyParams = ["runner_mode", "auto_relaunch", "host_config", "host_ctrl_caps"]
}
