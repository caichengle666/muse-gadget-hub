import CryptoKit
import Foundation

/// file.download / file.download_status / file.download_cancel: a large file from
/// an https link into this app's sandbox, in a background job that outlives the
/// command (and any cancelled caller). Writes `dest.part` with a `dest.part.json`
/// sidecar so a later call with the same urls resumes with Range; `dest` only
/// appears once it is complete (and its sha256 matches when given).
/// Official Muse /files/ links go through the owner's relay when one is set.
enum FileDownloads {
    /// Official hosts of Muse public file links (the relay forwards /files/... to https://muse.ai/files/...).
    static let officialFileHosts: Set<String> = ["muse.ai", "api.muse.ai"]
    static let defaultMaxBytes: Int64 = 50 * 1_000_000_000   // 50 GB, as on the desktop
    static let keepFinished = 20
    /// Longest wait_ms on file.download / file.download_status (download.py MAX_WAIT_MS).
    static let maxWaitMs = 300_000

    struct Params: Sendable {
        var urls: [String]
        var dest: URL
        var sha256: String?
        var size: Int64?
        var overwrite: Bool
        var maxBytes: Int64
        var createParents: Bool = false
    }

    private static let lock = NSLock()
    private static var jobs: [String: DownloadJob] = [:]

    /// A new job, or the running one for the same dest and urls (nil + error when
    /// another download is writing that dest).
    static func start(_ p: Params) -> (job: DownloadJob?, existing: Bool, error: String?) {
        lock.lock()
        if let running = jobs.values.first(where: { $0.p.dest == p.dest && $0.running }) {
            lock.unlock()
            if running.p.urls == p.urls { return (running, true, nil) }
            return (nil, false, "busy: job \(running.id) is already downloading to this dest")
        }
        let job = DownloadJob(p)
        jobs[job.id] = job
        let done = jobs.values.filter { !$0.running }.sorted { $0.started < $1.started }
        for old in done.dropLast(keepFinished) { jobs[old.id] = nil }
        lock.unlock()
        Task.detached(priority: .utility) { await job.run() }
        return (job, false, nil)
    }

    /// Delete a stopped job's .part files, unless a running job (a newer one with
    /// the same dest) now owns them. Checked and deleted under `lock`, so no job for
    /// that dest can start in between.
    static func deletePartsIfFree(_ stopped: DownloadJob) {
        lock.lock(); defer { lock.unlock() }
        if jobs.values.contains(where: { $0 !== stopped && $0.p.dest == stopped.p.dest && $0.running }) { return }
        stopped.deleteParts()
    }

    static func job(_ id: String) -> DownloadJob? {
        lock.lock(); defer { lock.unlock() }
        return jobs[id]
    }

    static func recent() -> [[String: Any]] {
        lock.lock()
        let all = jobs.values.sorted { $0.started > $1.started }
        lock.unlock()
        return all.map { $0.report() }
    }

    // MARK: routes

    /// Where to fetch `link`, in order: the relay for an official /files/ link, then direct.
    static func routes(_ link: URL) -> [(url: URL, via: String)] {
        var out: [(url: URL, via: String)] = []
        let relay = MuseServerHosts.relay
        if !relay.isEmpty, officialFileHosts.contains(link.host?.lowercased() ?? ""), link.port == nil || link.port == 443,
           link.path.hasPrefix("/files/"), var c = URLComponents(url: link, resolvingAgainstBaseURL: false) {
            let parts = relay.split(separator: ":", maxSplits: 1).map(String.init)
            c.host = parts[0]
            c.port = parts.count > 1 ? Int(parts[1]) : nil
            if let u = c.url { out.append((url: u, via: "relay")) }
        }
        out.append((url: link, via: "direct"))
        return out
    }

    // MARK: paths

    static var documents: URL { FileManager.default.urls(for: .documentDirectory, in: .userDomainMask)[0] }

    /// dest inside this app's Documents folder (relative = under Documents), no "..", no symlink on the way.
    static func resolveDest(_ raw: String) -> (url: URL?, error: String?) {
        if raw.isEmpty || raw.contains("\0") || raw.hasSuffix("/") { return (nil, "dest must be a file path") }
        let url = (raw.hasPrefix("/") ? URL(fileURLWithPath: raw) : documents.appendingPathComponent(raw)).standardizedFileURL
        if url.pathComponents.contains("..") { return (nil, "dest must not contain ..") }
        // Documents only: Library/Application Support holds guard.json, pairings and the
        // passcode-free settings; Muse may never write over its own rules.
        let docs = documents.standardizedFileURL.path
        var roots = [docs]
        if let r = realpath(docs, nil) { roots.append(String(cString: r)); free(r) }
        let path = url.path
        guard let root = roots.first(where: { path.hasPrefix($0 + "/") }) else {
            return (nil, "dest must be inside the app's Documents folder (a relative path goes there)")
        }
        var p = root
        for comp in path.dropFirst(root.count + 1).split(separator: "/") {
            p += "/" + String(comp)
            var st = stat()
            guard lstat(p, &st) == 0 else { break }
            if (st.st_mode & S_IFMT) == S_IFLNK { return (nil, "dest path goes through a symlink: \(p)") }
        }
        var st = stat()
        if lstat(path, &st) == 0, (st.st_mode & S_IFMT) == S_IFDIR { return (nil, "dest is a folder") }
        return (url, nil)
    }

    // MARK: stale .part files (registry, never a disk scan)

    private static var registryURL: URL {
        let dir = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        return dir.appendingPathComponent("download-parts.json")
    }
    private static let regLock = NSLock()

    static func register(_ part: String, _ add: Bool) {
        regLock.lock(); defer { regLock.unlock() }
        var reg = ((try? JSONSerialization.jsonObject(with: Data(contentsOf: registryURL))) as? [String: Double]) ?? [:]
        reg[part] = add ? Date().timeIntervalSince1970 : nil
        if let d = try? JSONSerialization.data(withJSONObject: reg) { try? d.write(to: registryURL, options: .atomic) }
    }

    /// At app start: delete .part (+ .json) left by file.download untouched for 24 h.
    static func cleanStale() {
        regLock.lock(); defer { regLock.unlock() }
        guard var reg = (try? JSONSerialization.jsonObject(with: Data(contentsOf: registryURL))) as? [String: Double] else { return }
        let fm = FileManager.default
        for (part, added) in reg {
            let when = ((try? fm.attributesOfItem(atPath: part))?[.modificationDate] as? Date)?.timeIntervalSince1970
            if when == nil && !fm.fileExists(atPath: part + ".json") { reg[part] = nil; continue }
            guard Date().timeIntervalSince1970 - (when ?? added) > 24 * 3600 else { continue }
            try? fm.removeItem(atPath: part)
            try? fm.removeItem(atPath: part + ".json")
            reg[part] = nil
            EventLog.add("删除 24 小时未续传的下载残留 \((part as NSString).lastPathComponent)")
        }
        if let d = try? JSONSerialization.data(withJSONObject: reg) { try? d.write(to: registryURL, options: .atomic) }
    }

    static func freeBytes(_ dir: URL) -> Int64? {
        (try? dir.resourceValues(forKeys: [.volumeAvailableCapacityForImportantUsageKey]))?.volumeAvailableCapacityForImportantUsage
    }

    /// nil when `remaining` more bytes fit with 10% to spare and 1 GB left over.
    static func spaceError(_ remaining: Int64, in dir: URL) -> String? {
        guard remaining > 0, let free = freeBytes(dir) else { return nil }
        let need = max(remaining + remaining / 10, remaining + 1_000_000_000)
        return free >= need ? nil : "not enough space: need \(need) bytes free (download + 10%, keeping 1 GB), have \(free)"
    }

    static func hex(_ d: SHA256.Digest) -> String { d.map { String(format: "%02x", $0) }.joined() }
}

/// The sidecar next to dest.part: what the bytes are, to resume only the same download.
struct DownloadSidecar: Codable {
    struct Volume: Codable { var etag: String?; var lastModified: String?; var bytes: Int64; var done: Bool }
    var urls: [String]
    var size: Int64?
    var sha256: String?
    var volumes: [Volume]
}

final class DownloadJob: @unchecked Sendable {
    enum Stop: Error { case cancelled, fail(String, keep: Bool), restartAll }

    let id = String(UUID().uuidString.prefix(12)).lowercased()
    let p: FileDownloads.Params
    let started = Date()
    var part: URL { URL(fileURLWithPath: p.dest.path + ".part") }
    var sidecarURL: URL { URL(fileURLWithPath: p.dest.path + ".part.json") }

    // Shown by status (under lock).
    private let lock = NSLock()
    private var state = "running", bytes: Int64 = 0, sessionBytes: Int64 = 0, total: Int64?, via = "", volume = 0
    private var error: String?, already = false, finished: Date?, sha: String?, resumedFrom: Int64 = 0
    private var cancelFlag = false
    private var current: URLSessionTask?

    // The job's own (only the job and its URLSession delegate, one at a time).
    var fh: FileHandle?
    var side = DownloadSidecar(urls: [], size: nil, sha256: nil, volumes: [])
    var hasher = SHA256(), volHasher = SHA256()
    var base: Int64 = 0, cur: Int64 = 0

    init(_ p: FileDownloads.Params) { self.p = p }

    private func locked<T>(_ f: () -> T) -> T { lock.lock(); defer { lock.unlock() }; return f() }
    var running: Bool { locked { state == "running" } }
    var isCancelled: Bool { locked { cancelFlag } }
    func setTask(_ t: URLSessionTask?) { locked { current = t } }
    func setVia(_ v: String) { locked { via = v } }
    func setTotal(_ t: Int64?) { locked { total = t } }
    func progress(_ n: Int64) { locked { bytes = base + cur; sessionBytes += n } }

    func cancel() {
        let t: URLSessionTask? = locked { cancelFlag = true; return current }
        t?.cancel()
        if !running {
            FileDownloads.deletePartsIfFree(self)
            locked { if state == "failed" { state = "cancelled" } }
        }
    }

    func report() -> [String: Any] {
        locked {
            let secs = (finished ?? Date()).timeIntervalSince(started)
            var r: [String: Any] = ["job_id": id, "state": state, "bytes": bytes, "seconds": (secs * 10).rounded() / 10,
                                    "speed_bps": secs > 0 ? Int(Double(sessionBytes) / secs) : 0,
                                    "volume": volume, "volumes": p.urls.count,
                                    "dest": p.dest.path]
            if let total { r["total"] = total }
            if !via.isEmpty { r["via"] = via }      // omitted until a route is chosen, as on the desktop
            if resumedFrom > 0 { r["resumed_from"] = resumedFrom }
            if let error { r["error"] = error }
            if already { r["already"] = true }
            if let sha { r["sha256"] = sha }
            return r
        }
    }

    private func finish(_ s: String, _ e: String? = nil) {
        locked { state = s; error = e; finished = Date(); current = nil }
        EventLog.add("下载 \(p.dest.lastPathComponent) \(s)\(e.map { "：\($0)" } ?? "")")
    }

    func deleteParts() {
        try? fh?.close()
        fh = nil
        try? FileManager.default.removeItem(at: part)
        try? FileManager.default.removeItem(at: sidecarURL)
        FileDownloads.register(part.path, false)
    }

    // MARK: the job

    func run() async {
        do {
            try await body()
        } catch Stop.cancelled {
            deleteParts()
            finish("cancelled")
        } catch Stop.fail(let why, keep: let keep) {
            if keep { try? fh?.synchronize(); try? fh?.close(); fh = nil } else { deleteParts() }
            finish("failed", why + (keep ? " (the .part is kept: the same call resumes it)" : ""))
        } catch {
            try? fh?.close(); fh = nil
            finish("failed", error.localizedDescription)
        }
    }

    private func body() async throws {
        let fm = FileManager.default
        let dest = p.dest
        var st = stat()
        if lstat(dest.path, &st) == 0 {
            if (st.st_mode & S_IFMT) == S_IFLNK { throw Stop.fail("dest is a symlink", keep: true) }
            if let want = p.sha256, try hashFile(dest) == want {
                locked { already = true; sha = want; bytes = Int64(st.st_size) }
                finish("done")
                return
            }
            if !p.overwrite { throw Stop.fail("dest already exists (overwrite=true replaces it)", keep: true) }
        }
        // dest was checked to be inside Documents (resolveDest), so its folders are too.
        let parent = dest.deletingLastPathComponent()
        var isDir: ObjCBool = false
        if !fm.fileExists(atPath: parent.path, isDirectory: &isDir) || !isDir.boolValue {
            guard p.createParents else {
                throw Stop.fail("the folder \(parent.path) does not exist (create_parents=true makes it)", keep: true)
            }
            try fm.createDirectory(at: parent, withIntermediateDirectories: true)
        }
        try openPart()
        var restarts = 0
        while true {
            do {
                try await download()
                break
            } catch Stop.restartAll {
                restarts += 1
                if restarts > 1 { throw Stop.fail("the file changed on the server twice while downloading", keep: false) }
                EventLog.add("下载 \(dest.lastPathComponent)：服务器上的文件变了，从头下载")
                try reset()
            }
        }
        if let size = p.size, base != size { throw Stop.fail("size mismatch: got \(base) bytes, expected \(size)", keep: false) }
        let got = FileDownloads.hex(hasher.finalize())
        if let want = p.sha256, got != want { throw Stop.fail("sha256 mismatch: got \(got), expected \(want)", keep: false) }
        try fh?.synchronize()
        try fh?.close()
        fh = nil
        if isCancelled { throw Stop.cancelled }
        if !p.overwrite, lstat(dest.path, &st) == 0 { throw Stop.fail("dest appeared while downloading (overwrite=true replaces it)", keep: true) }
        guard rename(part.path, dest.path) == 0 else { throw Stop.fail("rename to dest failed: \(String(cString: strerror(errno)))", keep: true) }
        try? fm.removeItem(at: sidecarURL)
        FileDownloads.register(part.path, false)
        locked { sha = got; bytes = base }
        finish("done")
    }

    /// Open dest.part (no symlinks), keep it only when the sidecar names the same download.
    private func openPart() throws {
        let fresh = DownloadSidecar(urls: p.urls, size: p.size, sha256: p.sha256,
                                    volumes: p.urls.map { _ in DownloadSidecar.Volume(etag: nil, lastModified: nil, bytes: 0, done: false) })
        let old = (try? Data(contentsOf: sidecarURL)).flatMap { try? JSONDecoder().decode(DownloadSidecar.self, from: $0) }
        if let old, old.urls == p.urls, old.size == p.size, old.sha256 == p.sha256, old.volumes.count == p.urls.count {
            side = old
        } else {
            side = fresh
            try? FileManager.default.removeItem(at: part)
        }
        let fd = open(part.path, O_RDWR | O_CREAT | O_NOFOLLOW | O_CLOEXEC, 0o644)
        guard fd >= 0 else { throw Stop.fail("cannot open \(part.lastPathComponent): \(String(cString: strerror(errno)))", keep: true) }
        let h = FileHandle(fileDescriptor: fd, closeOnDealloc: true)
        fh = h
        FileDownloads.register(part.path, true)
        var len = Int64(try h.seekToEnd())
        // Done volumes come first; what follows them belongs to the current one.
        var i = side.volumes.firstIndex { !$0.done } ?? side.volumes.count
        base = side.volumes.prefix(i).reduce(0) { $0 + $1.bytes }
        if len < base { try reset(); len = 0; i = 0 }
        cur = len - base
        hasher = SHA256()
        try hashPart(upTo: base)
        volHasher = hasher
        try hashPart(from: base, upTo: len)
        try h.seek(toOffset: UInt64(len))
        locked { bytes = len; resumedFrom = len; volume = i }
        if let size = p.size, let e = FileDownloads.spaceError(size - len, in: p.dest.deletingLastPathComponent()) {
            throw Stop.fail(e, keep: true)
        }
        if let size = p.size, size > p.maxBytes { throw Stop.fail("size \(size) is over max_bytes \(p.maxBytes)", keep: false) }
        try saveSide()
    }

    private func reset() throws {
        side.volumes = p.urls.map { _ in DownloadSidecar.Volume(etag: nil, lastModified: nil, bytes: 0, done: false) }
        try fh?.truncate(atOffset: 0)
        try fh?.seek(toOffset: 0)
        base = 0; cur = 0; hasher = SHA256(); volHasher = hasher
        locked { bytes = 0; resumedFrom = 0; volume = 0 }
        try saveSide()
    }

    private func saveSide() throws {
        try JSONEncoder().encode(side).write(to: sidecarURL, options: .atomic)
    }

    private func hashPart(from start: Int64 = 0, upTo end: Int64) throws {
        guard end > start, let h = fh else { return }
        try h.seek(toOffset: UInt64(start))
        var left = end - start
        while left > 0 {
            if isCancelled { throw Stop.cancelled }
            guard let d = try h.read(upToCount: Int(min(left, 4 << 20))), !d.isEmpty else { break }
            hasher.update(data: d)
            left -= Int64(d.count)
        }
    }

    private func hashFile(_ url: URL) throws -> String {
        let h = try FileHandle(forReadingFrom: url)
        defer { try? h.close() }
        var s = SHA256()
        while let d = try h.read(upToCount: 4 << 20), !d.isEmpty {
            if isCancelled { throw Stop.cancelled }
            s.update(data: d)
        }
        return FileDownloads.hex(s.finalize())
    }

    /// Every volume from the first not done, each appended to the .part.
    private func download() async throws {
        let first = side.volumes.firstIndex { !$0.done } ?? side.volumes.count
        for i in first..<p.urls.count {
            locked { volume = i }
            try await fetchVolume(i)
            side.volumes[i].bytes = cur
            side.volumes[i].done = true
            base += cur
            cur = 0
            volHasher = hasher
            try saveSide()
        }
        locked { volume = max(0, p.urls.count - 1); bytes = base }
    }

    /// One volume: routes in order on connect failure, a few retries with backoff
    /// after a dropped connection; then fail keeping the .part.
    private func fetchVolume(_ i: Int) async throws {
        guard let link = URL(string: p.urls[i]) else { throw Stop.fail("bad url", keep: false) }
        let delays: [Double] = [2, 5, 15, 30]
        var lastError = "no answer"
        for attempt in 0...delays.count {
            for route in FileDownloads.routes(link) {
                if isCancelled { throw Stop.cancelled }
                var req = URLRequest(url: route.url)
                req.setValue("identity", forHTTPHeaderField: "Accept-Encoding")
                if cur > 0 { req.setValue("bytes=\(cur)-", forHTTPHeaderField: "Range") }
                let pipe = DownloadPipe(job: self, volume: i)
                await pipe.run(req)
                if let stop = pipe.stop {
                    switch stop {
                    case .restartVolume:
                        try restartVolume()
                        lastError = "the server did not resume where asked"
                        continue
                    case .retry(let why):
                        lastError = why
                    case .thrown(let e):
                        throw e
                    }
                } else if let e = pipe.netError {
                    lastError = "\(route.via): \(e)"
                    if !pipe.responded { continue }   // never connected: next route
                } else {
                    setVia(route.via)
                    return
                }
                setVia(route.via)
                break
            }
            if attempt < delays.count {
                EventLog.add("下载 \(p.dest.lastPathComponent) 中断（\(lastError)），\(Int(delays[attempt])) 秒后续传")
                let until = Date().addingTimeInterval(delays[attempt])
                while Date() < until {
                    if isCancelled { throw Stop.cancelled }
                    try? await Task.sleep(nanoseconds: 500_000_000)
                }
            }
        }
        throw Stop.fail("network: \(lastError)", keep: true)
    }

    func restartVolume() throws {
        try fh?.truncate(atOffset: UInt64(base))
        try fh?.seek(toOffset: UInt64(base))
        cur = 0
        hasher = volHasher
        locked { bytes = base }
    }

    /// What to do with the answer to a request for volume `i` (from `cur`).
    func decide(_ h: HTTPURLResponse, volume i: Int) -> DownloadPipe.Stop? {
        let code = h.statusCode
        if code == 429 || code >= 500 { return .retry("HTTP \(code)") }
        guard code == 200 || code == 206 else { return .thrown(Stop.fail("HTTP \(code)", keep: true)) }
        let etag = h.value(forHTTPHeaderField: "ETag"), lm = h.value(forHTTPHeaderField: "Last-Modified")
        var vol = side.volumes[i]
        var length: Int64? = h.expectedContentLength >= 0 ? h.expectedContentLength : nil
        var total: Int64?
        if code == 206 {
            // bytes <start>-<end>/<total>
            let cr = h.value(forHTTPHeaderField: "Content-Range") ?? ""
            let nums = cr.split(whereSeparator: { !$0.isNumber }).compactMap { Int64($0) }
            guard cr.lowercased().hasPrefix("bytes "), nums.count >= 2, nums[0] == cur else { return .restartVolume }
            if nums.count >= 3 { total = nums[2] }
            if cur > 0 {
                if let old = vol.etag, let etag, old != etag { return .thrown(Stop.restartAll) }
                if vol.etag == nil, let old = vol.lastModified, let lm, old != lm { return .thrown(Stop.restartAll) }
            }
        } else {
            if cur > 0 { do { try restartVolume() } catch { return .thrown(Stop.fail("\(error.localizedDescription)", keep: true)) } }
            total = length
        }
        if length == nil, let total { length = total - cur }
        vol.etag = etag
        vol.lastModified = lm
        side.volumes[i] = vol
        try? saveSide()
        if p.urls.count == 1 { setTotal(p.size ?? total) } else if let size = p.size { setTotal(size) }
        if let length {
            if base + cur + length > p.maxBytes { return .thrown(Stop.fail("over max_bytes \(p.maxBytes)", keep: false)) }
            if let size = p.size, base + cur + length > size { return .thrown(Stop.fail("larger than size \(size)", keep: false)) }
            if p.size == nil, let e = FileDownloads.spaceError(length, in: p.dest.deletingLastPathComponent()) {
                return .thrown(Stop.fail(e, keep: true))
            }
        }
        return nil
    }

    /// Append a chunk (URLSession delegate queue).
    func append(_ d: Data) -> DownloadPipe.Stop? {
        if isCancelled { return .thrown(Stop.cancelled) }
        let n = Int64(d.count)
        if base + cur + n > p.maxBytes { return .thrown(Stop.fail("over max_bytes \(p.maxBytes)", keep: false)) }
        if let size = p.size, base + cur + n > size { return .thrown(Stop.fail("larger than size \(size)", keep: false)) }
        do { try fh?.write(contentsOf: d) } catch { return .thrown(Stop.fail("write failed: \(error.localizedDescription)", keep: true)) }
        hasher.update(data: d)
        cur += n
        progress(n)
        return nil
    }
}

/// One request through a URLSession whose delegate writes into the job as data arrives.
final class DownloadPipe: NSObject, URLSessionDataDelegate, @unchecked Sendable {
    enum Stop { case restartVolume, retry(String), thrown(Error) }

    let job: DownloadJob
    let volume: Int
    private let lock = NSLock()
    private var cont: CheckedContinuation<Void, Never>?
    private var _responded = false
    private(set) var stop: Stop?
    private(set) var netError: String?

    init(job: DownloadJob, volume: Int) { self.job = job; self.volume = volume }

    var responded: Bool { lock.lock(); defer { lock.unlock() }; return _responded }

    func run(_ req: URLRequest) async {
        let cfg = URLSessionConfiguration.ephemeral
        cfg.timeoutIntervalForRequest = 60          // idle read
        cfg.timeoutIntervalForResource = 7 * 24 * 3600
        cfg.urlCache = nil
        cfg.requestCachePolicy = .reloadIgnoringLocalCacheData
        cfg.httpShouldSetCookies = false
        cfg.httpCookieAcceptPolicy = .never
        let queue = OperationQueue()
        queue.maxConcurrentOperationCount = 1
        let session = URLSession(configuration: cfg, delegate: self, delegateQueue: queue)
        let task = session.dataTask(with: req)
        await withCheckedContinuation { (c: CheckedContinuation<Void, Never>) in
            lock.lock(); cont = c; lock.unlock()
            job.setTask(task)
            task.resume()
            // Connect timeout 15 s: no answer by then = try the next route.
            DispatchQueue.global().asyncAfter(deadline: .now() + 15) { [weak task] in
                if !self.responded { task?.cancel() }
            }
        }
        job.setTask(nil)
        session.finishTasksAndInvalidate()
    }

    func urlSession(_ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse,
                    newRequest request: URLRequest, completionHandler: @escaping (URLRequest?) -> Void) {
        guard request.url?.scheme?.lowercased() == "https" else {
            stop = .thrown(DownloadJob.Stop.fail("redirected to a non-https url", keep: true))
            completionHandler(nil)
            return
        }
        completionHandler(request)
    }

    func urlSession(_ session: URLSession, dataTask: URLSessionDataTask, didReceive response: URLResponse,
                    completionHandler: @escaping (URLSession.ResponseDisposition) -> Void) {
        lock.lock(); _responded = true; lock.unlock()
        if stop == nil {
            if let h = response as? HTTPURLResponse { stop = job.decide(h, volume: volume) }
            else { stop = .thrown(DownloadJob.Stop.fail("not an http answer", keep: true)) }
        }
        completionHandler(stop == nil ? .allow : .cancel)
    }

    func urlSession(_ session: URLSession, dataTask: URLSessionDataTask, didReceive data: Data) {
        guard stop == nil else { return }
        if let s = job.append(data) {
            stop = s
            dataTask.cancel()
        }
    }

    func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
        if stop == nil, let error {
            netError = job.isCancelled ? nil : error.localizedDescription
            if job.isCancelled { stop = .thrown(DownloadJob.Stop.cancelled) }
        }
        lock.lock(); let c = cont; cont = nil; lock.unlock()
        c?.resume()
    }
}

// MARK: - the commands

extension Commands {
    static var fileSpecs: [String: Any] {
        var d: [String: Any] = [:]
        d["file.download"] = [
            "description": "Download a large file from an https link into this app's Documents folder, as a background job: answers job_id and state running at once (or the final result when it finishes within wait_ms). Official Muse /files/ links go through the owner's relay when one is set, else direct. Writes dest.part and resumes it with Range when called again with the same urls; dest only appears when complete (and its sha256 matches). Several urls are volumes joined into one file.",
            "required": ["dest": ["type": "string", "description": "Target path: relative = under this app's Documents folder (Files app › On My \(thisDevice) › Muse Gadget); absolute must be inside Documents."]],
            "optional": [
                "url": ["type": "string", "description": "https link (url or urls is required)."],
                "urls": ["type": "array", "description": "https links of the volumes, downloaded in order and joined into one file."],
                "sha256": ["type": "string", "description": "Hex sha256 of the whole file: checked before dest appears; a mismatch deletes the download."],
                "size": ["type": "integer", "description": "Total bytes, when known (checks free space before starting)."],
                "overwrite": ["type": "boolean", "description": "Replace an existing dest. Default false. A dest with the same sha256 answers already=true without downloading."],
                "max_bytes": ["type": "integer", "description": "Refuse more than this many bytes in total. Default 50 GB."],
                "create_parents": ["type": "boolean", "description": "Create missing folders (inside Documents). Default false."],
                "wait_ms": ["type": "integer", "description": "Wait up to this long (max 300000) and answer the final result when done in time. Default 0."],
            ] as [String: Any],
            "timeout_ms": FileDownloads.maxWaitMs + 15000,
        ] as [String: Any]
        d["file.download_status"] = [
            "description": "A download job: state running / done / failed / cancelled, bytes, total (when known), seconds, speed_bps (average), via (relay / direct), volume, error. No job_id: the recent jobs.",
            "required": [String: Any](),
            "optional": [
                "job_id": ["type": "string", "description": "From file.download."],
                "wait_ms": ["type": "integer", "description": "Wait up to this long (max 300000) for it to end."],
            ] as [String: Any],
            "timeout_ms": FileDownloads.maxWaitMs + 15000,
        ] as [String: Any]
        d["file.download_cancel"] = [
            "description": "Stop a download job and delete its .part and .part.json.",
            "required": ["job_id": ["type": "string", "description": "From file.download."]],
            "optional": [String: Any](),
            "timeout_ms": 15000,
        ] as [String: Any]
        return d
    }

    static func fileDownload(_ params: [String: Any]) async -> [String: Any] {
        var urls: [String] = []
        if params["url"] != nil && params["urls"] != nil { return fail("give url or urls, not both") }
        if let u = params["url"] as? String { urls = [u] }
        else if let list = params["urls"] as? [Any] {
            for v in list { guard let s = v as? String else { return fail("urls must be a list of strings") }; urls.append(s) }
        }
        guard !urls.isEmpty, urls.count <= 1000 else { return fail("url (or urls) is required") }
        for s in urls {
            guard let u = URL(string: s), u.scheme?.lowercased() == "https", !(u.host ?? "").isEmpty, u.user == nil, u.password == nil else {
                return fail("only https links can be downloaded: \(String(s.prefix(200)))")
            }
        }
        guard let raw = params["dest"] as? String else { return fail("dest is required") }
        let (dest, why) = FileDownloads.resolveDest(raw)
        guard let dest else { return fail(why ?? "bad dest") }
        var sha: String?
        if let s = params["sha256"], !(s is NSNull) {
            guard let h = (s as? String)?.lowercased(), h.count == 64, h.allSatisfy({ $0.isHexDigit }) else { return fail("sha256 must be 64 hex characters") }
            sha = h
        }
        var overwrite = false
        if let o = params["overwrite"], !(o is NSNull) {
            guard let b = jsonBool(o) else { return fail("overwrite must be true or false") }
            overwrite = b
        }
        var createParents = false
        if let o = params["create_parents"], !(o is NSNull) {
            guard let b = jsonBool(o) else { return fail("create_parents must be true or false") }
            createParents = b
        }
        let maxBytes = Int64(clampInt(number(params["max_bytes"]), min: 1, max: 1 << 52, default: Int(FileDownloads.defaultMaxBytes)))
        var size: Int64?
        if let s = params["size"], !(s is NSNull) {
            guard let n = number(s), n >= 0, n == n.rounded(), n <= Double(1 << 52) else { return fail("size must be a whole number of bytes") }
            size = Int64(n)
            if size! > maxBytes { return fail("size \(size!) is over max_bytes \(maxBytes)") }
        }
        // Capped below this command's own timeout (maxWaitMs + 15 s).
        let waitMs = clampInt(number(params["wait_ms"]), min: 0, max: FileDownloads.maxWaitMs, default: 0)
        let started = FileDownloads.start(.init(urls: urls, dest: dest, sha256: sha, size: size, overwrite: overwrite,
                                                maxBytes: maxBytes, createParents: createParents))
        guard let job = started.job else { return fail(started.error ?? "could not start") }
        let until = Date().addingTimeInterval(Double(waitMs) / 1000)
        // Only the wait stops when this call is cancelled; the job runs on.
        while job.running, Date() < until, !Task.isCancelled {
            try? await Task.sleep(nanoseconds: 200_000_000)
        }
        var r = job.report()
        if started.existing { r["existing"] = true }
        return ok(r)
    }

    static func fileDownloadStatus(_ params: [String: Any]) async -> [String: Any] {
        guard let id = params["job_id"] as? String, !id.isEmpty else { return ok(["jobs": FileDownloads.recent()]) }
        guard let job = FileDownloads.job(id) else { return fail("no download job \(id) (jobs are forgotten when the app restarts)") }
        let waitMs = clampInt(number(params["wait_ms"]), min: 0, max: FileDownloads.maxWaitMs, default: 0)
        let until = Date().addingTimeInterval(Double(waitMs) / 1000)
        while job.running, Date() < until, !Task.isCancelled {
            try? await Task.sleep(nanoseconds: 200_000_000)
        }
        return ok(job.report())
    }

    static func fileDownloadCancel(_ params: [String: Any]) async -> [String: Any] {
        guard let id = params["job_id"] as? String, !id.isEmpty else { return fail("job_id is required") }
        guard let job = FileDownloads.job(id) else { return fail("no download job \(id) (jobs are forgotten when the app restarts)") }
        job.cancel()
        let until = Date().addingTimeInterval(5)
        while job.running, Date() < until, !Task.isCancelled { try? await Task.sleep(nanoseconds: 100_000_000) }
        return ok(job.report())
    }
}
