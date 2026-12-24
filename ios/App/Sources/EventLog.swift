import Foundation
import UIKit
import os

/// A record kept on disk of what happened, in front and in the background
/// (connects, drops, commands from Muse, errors), so it can be read after the
/// fact, even when iOS ended the app meanwhile. Newest last in the file; the
/// app shows it newest first. Kept to the last 3000 lines.
enum EventLog {
    private static let queue = DispatchQueue(label: "MuseGadget.eventlog")
    private static let maxLines = 3000
    private static var url: URL { Bridge.supportDir.appendingPathComponent("eventlog.txt") }
    private static let stamp: DateFormatter = {
        let f = DateFormatter()
        f.dateFormat = "MM-dd HH:mm:ss"
        return f
    }()
    private static var appended = 0

    static func line(_ text: String) -> String { "\(stamp.string(from: Date()))  \(text)" }

    /// Append one stamped line; returns it as written.
    @discardableResult
    static func add(_ text: String) -> String {
        let l = line(text)
        queue.async {
            let data = Data((l + "\n").utf8)
            if let h = try? FileHandle(forWritingTo: url) {
                h.seekToEndOfFile(); h.write(data); try? h.close()
            } else {
                try? data.write(to: url)
            }
            appended += 1
            // Trim on the first write of each launch too: iOS may end the app
            // long before it reaches 200 writes, and the file would keep growing.
            if appended == 1 || appended % 200 == 0 { trim() }
        }
        return l
    }

    private static func trim() {
        guard let s = try? String(contentsOf: url, encoding: .utf8) else { return }
        let lines = s.split(separator: "\n", omittingEmptySubsequences: true)
        if lines.count > maxLines {
            try? (lines.suffix(maxLines).joined(separator: "\n") + "\n").write(to: url, atomically: true, encoding: .utf8)
        }
    }

    /// The last `n` lines, newest first.
    static func recent(_ n: Int) -> [String] {
        queue.sync {
            guard let s = try? String(contentsOf: url, encoding: .utf8) else { return [] }
            return Array(s.split(separator: "\n").suffix(n).reversed().map(String.init))
        }
    }

    /// The whole record as text (for copying).
    static func all() -> String {
        queue.sync { (try? String(contentsOf: url, encoding: .utf8)) ?? "" }
    }

    static func clear() {
        queue.sync { try? FileManager.default.removeItem(at: url) }
    }

    // MARK: was the app ended? (heartbeat)

    /// Memory this app uses now and how much more iOS lets it have, in MB.
    static func memory() -> (used: Int, left: Int) {
        var info = task_vm_info_data_t()
        var count = mach_msg_type_number_t(MemoryLayout<task_vm_info_data_t>.size / MemoryLayout<natural_t>.size)
        let kr = withUnsafeMutablePointer(to: &info) {
            $0.withMemoryRebound(to: integer_t.self, capacity: Int(count)) { task_info(mach_task_self_, task_flavor_t(TASK_VM_INFO), $0, &count) }
        }
        let used = kr == KERN_SUCCESS ? Int(info.phys_footprint / 1_048_576) : -1
        return (used, Int(os_proc_available_memory() / 1_048_576))
    }

    private static let beatKey = "heartbeat"
    private static var beatTimer: DispatchSourceTimer?
    private static var peak = 0

    /// Call once at launch: says how the last run ended (its last heartbeat, in
    /// front or not, its memory), then records a heartbeat every 10 s. A run that
    /// ends without "App 正常退出" was ended by iOS (memory, a crash, a watchdog)
    /// or swiped away.
    static func startHeartbeat() {
        let d = UserDefaults.standard
        if let last = d.dictionary(forKey: beatKey), let t = last["t"] as? Double {
            let when = stamp.string(from: Date(timeIntervalSince1970: t))
            if (last["clean"] as? Bool) == true {
                add("App 启动（上次在 \(when) 正常退出）")
            } else {
                add("App 启动：上次运行没有正常退出，最后心跳 \(when)（\(last["state"] as? String ?? "?")，内存 \(last["mb"] as? Int ?? -1) MB、峰值 \(last["peak"] as? Int ?? -1) MB、剩余 \(last["left"] as? Int ?? -1) MB）。多半是 iOS 收回了内存或 App 崩溃，见 设置 › 隐私与安全性 › 分析与改进 › 分析数据")
            }
        } else {
            add("App 启动")
        }
        let t = DispatchSource.makeTimerSource(queue: queue)
        t.schedule(deadline: .now(), repeating: 10)
        t.setEventHandler { beat(clean: false) }
        t.resume()
        beatTimer = t
        NotificationCenter.default.addObserver(forName: UIApplication.willTerminateNotification, object: nil, queue: nil) { _ in
            beat(clean: true)
            queue.sync {}
        }
        NotificationCenter.default.addObserver(forName: UIApplication.didReceiveMemoryWarningNotification, object: nil, queue: nil) { _ in
            let m = memory()
            add("内存警告：本 App 用 \(m.used) MB，还剩 \(m.left) MB")
        }
    }

    static var appState = "前台"

    private static func beat(clean: Bool) {
        let m = memory()
        peak = max(peak, m.used)
        UserDefaults.standard.set(["t": Date().timeIntervalSince1970, "clean": clean, "state": appState,
                                   "mb": m.used, "peak": peak, "left": m.left], forKey: beatKey)
        if clean { add("App 正常退出") }
    }
}
