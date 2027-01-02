import CoreLocation
import Foundation
import UIKit

/// Keeps the app running in the background with location updates (UIBackgroundModes
/// location): iOS keeps an app that receives background location updates
/// running, also while the phone is locked. Needs "Always" permission. Coarse
/// (3 km, cell/Wi-Fi, no GPS) to save power; nothing is stored or sent.
///
/// Runs only while needed: while pairing or while Muse is online (the agent may
/// send commands). "后台常驻" (off by default) also keeps it running while offline.
/// No silent sound any more (2026-12-25: it cost too much battery), so the audio
/// session, calls and the microphone are never touched.
/// It cannot survive the user swiping the app away, a reboot, or iOS killing
/// the app under memory pressure.
@MainActor
final class KeepAlive: ObservableObject {
    static let shared = KeepAlive()
    private let location = CLLocationManager()
    private var locationDelegate: LocationDelegate?
    /// Location updates are on and iOS lets them run in the background.
    var alive: Bool { running && location.authorizationStatus == .authorizedAlways }
    @Published private(set) var running = false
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

    var locationStatus: String {
        switch location.authorizationStatus {
        case .authorizedAlways: return "始终允许"
        case .authorizedWhenInUse: return "仅使用期间（锁屏会失效，请改成「始终」）"
        case .denied, .restricted: return "未允许（去 设置 › Muse Gadget › 位置 改成「始终」）"
        default: return "未询问"
        }
    }

    static let residentKey = "keep_resident_v2"
    /// Also keep running while Muse is offline. Off unless turned on.
    var resident: Bool {
        get { UserDefaults.standard.bool(forKey: Self.residentKey) }
        set {
            UserDefaults.standard.set(newValue, forKey: Self.residentKey)
            objectWillChange.send()
            if newValue { start() } else if !UserDefaults.standard.bool(forKey: "muse_online") { stop() }
        }
    }

    private init() {
        let nc = NotificationCenter.default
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
        // Low Power Mode (Apple: NSProcessInfoPowerStateDidChange, isLowPowerModeEnabled):
        // iOS throttles background work, background location included, so this app can be
        // suspended in the background while it is on (iPad 26.7.3, 2027-01-02 21:54-22:30:
        // no JetsamEvent, location keep-alive suspended). Logged here so a gap shows why.
        nc.addObserver(forName: Notification.Name.NSProcessInfoPowerStateDidChange, object: nil, queue: .main) { _ in
            let on = ProcessInfo.processInfo.isLowPowerModeEnabled
            Task { @MainActor in KeepAlive.shared.event(on ? "低电量模式开启（iOS 会限制后台定位，Gadget 在后台可能被挂起）" : "低电量模式关闭") }
        }
    }

    /// Low Power Mode now (health, keep_awake).
    static var lowPowerMode: Bool { ProcessInfo.processInfo.isLowPowerModeEnabled }
    static let lowPowerNote = "Low Power Mode is on: iOS throttles background location, so Muse Gadget may be suspended while in the background (commands then wait until it runs again). Turn Low Power Mode off in Settings › Battery, or keep Muse Gadget in front."

    /// Call once at launch: starts it when resident is on.
    func boot() {
        event(Self.lowPowerMode ? "启动（低电量模式开着）" : "启动")
        if resident { start() }
    }

    func start() {
        if running { return }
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
        running = true
        event("定位保活开启（\(locationStatus)）")
    }

    /// Stops unless resident is on.
    func stop() {
        if resident { return }
        // Always stop, whatever `running` says, and drop the background flag too,
        // so the status-bar location arrow goes away (device test 2026-12-25).
        location.stopUpdatingLocation()
        location.allowsBackgroundLocationUpdates = false
        let was = running
        running = false
        if was { event("定位保活关闭") }
    }

    func authorizationChanged() {
        objectWillChange.send()
    }
}

/// Location updates only keep the app alive; nothing is stored or sent.
final class LocationDelegate: NSObject, CLLocationManagerDelegate {
    func locationManagerDidChangeAuthorization(_ manager: CLLocationManager) {
        Task { @MainActor in KeepAlive.shared.authorizationChanged() }
    }
}
