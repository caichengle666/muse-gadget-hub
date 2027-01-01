import Foundation
import SwiftUI

// The Developer Disk Image's files: where they download from (the owner's choice,
// kept in UserDefaults), the progress the UI shows while 挂载 runs, the download
// itself, and the owner's own copy imported from Files / AirDrop.

/// What 挂载 is doing right now, for the bar under step 3 and in 开发者镜像.
@MainActor final class DDIProgress: ObservableObject {
    static let shared = DDIProgress()
    @Published var active = false
    /// In the person's words, e.g. "下载 Image.dmg（jsDelivr）12.3 / 19.7 MB · 第 2/5 个文件".
    @Published var phase = ""
    /// 0...1, nil = no known size (a spinner instead of a bar).
    @Published var fraction: Double?
    /// Writes a line to 运行记录 (Lab sets it, so the line shows at once).
    var log: (@MainActor (String) -> Void)?

    /// From any thread; applied on the main thread in the order called.
    nonisolated static func set(_ phase: String, _ fraction: Double? = nil) {
        DispatchQueue.main.async {
            MainActor.assumeIsolated {
                let p = DDIProgress.shared
                p.active = true
                p.phase = phase
                p.fraction = fraction.map { min(max($0, 0), 1) }
            }
        }
    }
    nonisolated static func end() {
        DispatchQueue.main.async {
            MainActor.assumeIsolated {
                let p = DDIProgress.shared
                p.active = false
                p.phase = ""
                p.fraction = nil
            }
        }
    }
    nonisolated static func note(_ line: String) {
        DispatchQueue.main.async {
            MainActor.assumeIsolated {
                if let log = DDIProgress.shared.log { log(line) } else { EventLog.add(line) }
            }
        }
    }
}

/// Where 挂载 downloads the image from (UserDefaults ddi_source / ddi_custom_base).
enum DDISource: String, CaseIterable {
    case auto, github, jsdelivr, fastly, gcore, custom
    static let key = "ddi_source"
    static let customKey = "ddi_custom_base"

    var label: String {
        switch self {
        case .auto: return "自动（先测速，最快的先试）"
        case .github: return "GitHub"
        case .jsdelivr: return "jsDelivr"
        case .fastly: return "jsDelivr fastly"
        case .gcore: return "jsDelivr gcore"
        case .custom: return "自定义"
        }
    }
    /// The host name DDI.bases uses for this source (nil = auto / custom).
    var host: String? {
        switch self {
        case .github: return "GitHub"
        case .jsdelivr: return "jsDelivr"
        case .fastly: return "jsDelivr fastly"
        case .gcore: return "jsDelivr gcore"
        case .auto, .custom: return nil
        }
    }
    static var chosen: DDISource {
        UserDefaults.standard.string(forKey: key).flatMap(DDISource.init(rawValue:)) ?? .auto
    }
    static var customBase: String {
        (UserDefaults.standard.string(forKey: customKey) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
    }
}

extension DDI {
    /// The doronz88 folder this method's files are in.
    static func folderName(_ method: Method) -> String {
        method == .cryptex ? "Xcode_iOS_DDI_Cryptex" : "Xcode_iOS_DDI_Personalized"
    }

    /// The sources 挂载 tries, by the owner's choice: 自动 = every mirror in order,
    /// one named source = only that one, 自定义 = the base URL + the file names.
    static func sources(_ method: Method, _ tag: String) -> [(host: String, url: String)] {
        let choice = DDISource.chosen
        switch choice {
        case .auto:
            return bases(method, tag)
        case .custom:
            var base = DDISource.customBase
            guard !base.isEmpty else { return [] }
            if !base.hasSuffix("/") { base += "/" }
            return [("自定义", base)]
        default:
            return bases(method, tag).filter { $0.host == choice.host }
        }
    }

    /// This device's image folder and which of its files are there (cheap: a few stats).
    static func fileState() -> (method: Method, tag: String, dir: URL, present: [String], missing: [String]) {
        let plan = current
        let dir = Bridge.supportDir.appendingPathComponent(folder(plan.method, plan.tag), isDirectory: true)
        let names = files[plan.method] ?? []
        let present = names.filter { FileManager.default.fileExists(atPath: dir.appendingPathComponent($0).path) }
        return (plan.method, plan.tag, dir, present, names.filter { !present.contains($0) })
    }

    /// Copy the owner's files (from Files / AirDrop) into this device's image folder.
    /// Only the doronz88 file names count; a file already there is replaced. Returns
    /// what to tell the person and whether every file is there now.
    static func importFiles(_ urls: [URL]) -> (text: String, complete: Bool) {
        let fm = FileManager.default
        let state = fileState()
        let names = files[state.method] ?? []
        try? fm.createDirectory(at: state.dir, withIntermediateDirectories: true)
        var taken: [String] = [], ignored: [String] = [], errors: [String] = []
        for url in urls {
            let name = url.lastPathComponent
            guard names.contains(name) else { ignored.append(name); continue }
            let scoped = url.startAccessingSecurityScopedResource()
            defer { if scoped { url.stopAccessingSecurityScopedResource() } }
            if name == "BuildManifest.plist" {
                guard let data = try? Data(contentsOf: url),
                      (try? PropertyListSerialization.propertyList(from: data, format: nil)) != nil else {
                    errors.append("BuildManifest.plist 读不出来（不是 plist，可能下载不完整）")
                    continue
                }
            }
            let target = state.dir.appendingPathComponent(name)
            let temp = state.dir.appendingPathComponent(".\(name).importing")
            do {
                try? fm.removeItem(at: temp)
                try fm.copyItem(at: url, to: temp)
                try? fm.removeItem(at: target)
                try fm.moveItem(at: temp, to: target)
                if !taken.contains(name) { taken.append(name) }
            } catch {
                try? fm.removeItem(at: temp)
                errors.append("\(name) 没复制成功：\(error.localizedDescription)")
            }
        }
        let missing = fileState().missing
        var parts: [String] = []
        if !taken.isEmpty { parts.append("已导入 \(taken.joined(separator: "、"))") }
        if !ignored.isEmpty { parts.append("不认识的文件名（没导入）：\(ignored.joined(separator: "、"))") }
        parts.append(contentsOf: errors)
        if missing.isEmpty {
            parts.append("镜像文件齐了，点「挂载」")
        } else {
            parts.append("还缺 \(missing.joined(separator: "、"))（\(folderName(state.method)) 里的，文件名不要改）")
        }
        return ("导入镜像文件：" + parts.joined(separator: "；"), missing.isEmpty)
    }

    /// Delete this device's downloaded / imported image files (both methods), e.g.
    /// after a broken download; 挂载 downloads them again.
    static func removeDownloaded() -> Int {
        let tag = current.tag
        var removed = 0
        for method in [Method.cryptex, .personalized] {
            let dir = Bridge.supportDir.appendingPathComponent(folder(method, tag), isDirectory: true)
            let count = ((try? FileManager.default.contentsOfDirectory(atPath: dir.path)) ?? []).count
            if (try? FileManager.default.removeItem(at: dir)) != nil { removed += count }
        }
        return removed
    }

    /// 自动: one speed test per 挂载 — the first 256 KB of Image.dmg from every mirror
    /// at once (5 s each) — and the mirrors fastest first, the failed ones last in
    /// their usual order. Logs one 运行记录 line. fastest = the host that won (nil
    /// when every probe failed).
    static func rankBySpeed(_ candidates: [(host: String, url: String)]) -> (ordered: [(host: String, url: String)], fastest: String?) {
        guard candidates.count > 1 else { return (candidates, nil) }
        DDIProgress.set("测速中…")
        let probes = candidates.map { Probe(url: URL(string: $0.url + "Image.dmg")) }
        probes.forEach { $0.start() }
        let deadline = DispatchTime.now() + 6
        for probe in probes { _ = probe.done.wait(timeout: deadline) }
        probes.forEach { $0.stop() }
        let results = probes.map { $0.outcome() }
        let order = candidates.indices.sorted { a, b in
            switch (results[a].speed, results[b].speed) {
            case let (x?, y?): return x > y
            case (.some, nil): return true
            case (nil, .some): return false
            default: return a < b
            }
        }
        let line = order.map { i -> String in
            if let v = results[i].speed { return "\(candidates[i].host) \(String(format: "%.1f", v / 1_048_576)) MB/s" }
            return "\(candidates[i].host) \(results[i].error)"
        }.joined(separator: "、")
        note("镜像测速：\(line)")
        let first = order[0]
        return (order.map { candidates[$0] }, results[first].speed != nil ? candidates[first].host : nil)
    }

    private static func note(_ line: String) { DDIProgress.note(line) }

    /// One speed probe: a ranged GET that stops after 256 KB or 5 s.
    final class Probe: NSObject, URLSessionDataDelegate, @unchecked Sendable {
        static let limit = 262_144
        let url: URL?
        let done = DispatchSemaphore(value: 0)
        private let lock = NSLock()
        private var session: URLSession?
        private var began = Date()
        private var bytes = 0
        private var finished: Date?
        private var error = "没有应答"
        private var signalled = false

        init(url: URL?) { self.url = url }

        func start() {
            guard let url = url else { error = "网址不对"; finish(); return }
            var request = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 5)
            request.setValue("bytes=0-\(Self.limit - 1)", forHTTPHeaderField: "Range")
            let config = URLSessionConfiguration.ephemeral
            config.timeoutIntervalForRequest = 5
            config.timeoutIntervalForResource = 5
            let s = URLSession(configuration: config, delegate: self, delegateQueue: nil)
            session = s
            began = Date()
            s.dataTask(with: request).resume()
        }
        func stop() { session?.invalidateAndCancel() }

        private func finish() {
            lock.lock(); defer { lock.unlock() }
            guard !signalled else { return }
            signalled = true
            done.signal()
        }

        /// Bytes per second, or nil and why not.
        func outcome() -> (speed: Double?, error: String) {
            lock.lock(); defer { lock.unlock() }
            guard let end = finished, bytes > 0 else { return (nil, signalled ? error : "超时") }
            return (Double(bytes) / max(end.timeIntervalSince(began), 0.001), "")
        }

        func urlSession(_ session: URLSession, dataTask: URLSessionDataTask, didReceive response: URLResponse,
                        completionHandler: @escaping (URLSession.ResponseDisposition) -> Void) {
            let code = (response as? HTTPURLResponse)?.statusCode ?? 0
            if code == 200 || code == 206 { completionHandler(.allow); return }
            lock.lock(); error = "HTTP \(code)"; lock.unlock()
            completionHandler(.cancel)
        }

        func urlSession(_ session: URLSession, dataTask: URLSessionDataTask, didReceive data: Data) {
            lock.lock()
            bytes += data.count
            let enough = bytes >= Self.limit
            if enough && finished == nil { finished = Date() }
            lock.unlock()
            // A server that ignores Range sends the whole file: 256 KB is enough to judge.
            if enough { dataTask.cancel(); finish() }
        }

        func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
            lock.lock()
            if finished == nil {
                if let error = error {
                    if self.error == "没有应答" {
                        self.error = (error as? URLError)?.code == .timedOut ? "超时" : error.localizedDescription
                    }
                    bytes = 0
                } else {
                    finished = Date()
                }
            }
            lock.unlock()
            finish()
        }
    }

    static func megabytes(_ bytes: Int64) -> String { String(format: "%.1f", Double(bytes) / 1_048_576) }

    /// One download, reported as it goes; the file lands in a temp file (HTTP 200 only).
    final class Downloader: NSObject, URLSessionDownloadDelegate, @unchecked Sendable {
        let report: (Int64, Int64) -> Void
        var result: Result<URL, FetchError> = .failure(FetchError(text: "没有应答"))
        let done = DispatchSemaphore(value: 0)
        private var last = Date.distantPast

        init(report: @escaping (Int64, Int64) -> Void) { self.report = report }

        func urlSession(_ session: URLSession, downloadTask: URLSessionDownloadTask, didWriteData bytesWritten: Int64,
                        totalBytesWritten: Int64, totalBytesExpectedToWrite: Int64) {
            let now = Date()
            // ~10 updates a second is plenty for a bar.
            guard now.timeIntervalSince(last) >= 0.1 else { return }
            last = now
            report(totalBytesWritten, totalBytesExpectedToWrite)
        }

        func urlSession(_ session: URLSession, downloadTask: URLSessionDownloadTask, didFinishDownloadingTo location: URL) {
            if let code = (downloadTask.response as? HTTPURLResponse)?.statusCode, code != 200 {
                result = .failure(FetchError(text: "HTTP \(code)"))
                return
            }
            // The system deletes `location` when this returns: move it now.
            let temp = FileManager.default.temporaryDirectory.appendingPathComponent("ddi-\(UUID().uuidString)")
            do {
                try FileManager.default.moveItem(at: location, to: temp)
                let size = ((try? FileManager.default.attributesOfItem(atPath: temp.path))?[.size] as? NSNumber)?.int64Value ?? 0
                if size > 0 {
                    result = .success(temp)
                } else {
                    try? FileManager.default.removeItem(at: temp)
                    result = .failure(FetchError(text: "内容为空"))
                }
            } catch {
                result = .failure(FetchError(text: "保存临时文件失败：\(error.localizedDescription)"))
            }
        }

        func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
            if let error = error {
                if case .success(let temp) = result { try? FileManager.default.removeItem(at: temp) }
                result = .failure(FetchError(text: error.localizedDescription))
            }
            done.signal()
        }
    }
}

/// The bar under step 3 and in 开发者镜像 while 挂载 runs.
struct DDIProgressRow: View {
    @ObservedObject var progress: DDIProgress
    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            if let f = progress.fraction {
                ProgressView(value: f)
                Text(progress.phase).font(.caption).foregroundStyle(.secondary)
            } else {
                HStack(spacing: 8) {
                    ProgressView()
                    Text(progress.phase).font(.caption).foregroundStyle(.secondary)
                }
            }
        }
        .padding(.vertical, 2)
    }
}
