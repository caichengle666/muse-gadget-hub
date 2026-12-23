import Foundation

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
}
