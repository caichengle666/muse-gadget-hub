import Foundation
import UIKit

// This app's own XCTest automation, with no WebDriverAgent: the bridge is the
// IDE side (testmanagerd's control and test sessions for our pid, held on the
// developer tunnel) and the app is the runner (XCTest from the Developer Disk
// Image). Reading the screen's controls needs only the sessions; typing needs
// automation mode on top, which makes iOS show "Automation Running" and may
// ask for the passcode the first time after a restart.

/// Where the automation stands, for the 首页 step and device.health.
@MainActor final class AutomationStatus: ObservableObject {
    static let shared = AutomationStatus()
    enum Phase: String { case off, starting, reading, ready, failed }
    @Published var phase: Phase = .off
    /// What happened, in the person's words.
    @Published var detail = ""
    /// What the person should do about it ("" when nothing).
    @Published var hint = ""
}

/// The Developer Disk Image, mounted on demand so nobody has to remember the button.
enum DDI {
    static let base = "https://raw.githubusercontent.com/doronz88/DeveloperDiskImage/main/PersonalizedImages/Xcode_iOS_DDI_Personalized/"

    /// Download (once, kept in the app's folder) and mount. Blocking.
    static func mount() -> [String: Any] {
        let dir = Bridge.supportDir.appendingPathComponent("DDI", isDirectory: true)
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        for name in ["BuildManifest.plist", "Image.dmg", "Image.dmg.trustcache"] {
            let target = dir.appendingPathComponent(name)
            if FileManager.default.fileExists(atPath: target.path) { continue }
            guard let url = URL(string: base + name), let data = try? Data(contentsOf: url) else {
                return ["ok": false, "error": "下载 \(name) 失败（需要联网）"]
            }
            do { try data.write(to: target, options: .atomic) } catch { return ["ok": false, "error": "保存 \(name) 失败"] }
        }
        return Bridge.mountDDI(image: dir.appendingPathComponent("Image.dmg"),
                               trustCache: dir.appendingPathComponent("Image.dmg.trustcache"),
                               manifest: dir.appendingPathComponent("BuildManifest.plist"))
    }

    /// nil = mounted (now or already), else why not. Blocking.
    static func ensureMounted() -> String? {
        let s = Bridge.status()
        guard (s["ok"] as? Bool) == true else { return "tunnel: \(s["error"] as? String ?? "developer services not connected")" }
        if (s["ddi_mounted"] as? Bool) == true { return nil }
        let r = mount()
        if (r["ok"] as? Bool) != true { return "DDI: \(r["error"] as? String ?? "mount failed")" }
        let again = Bridge.status()
        return (again["ddi_mounted"] as? Bool) == true ? nil : "DDI: mounted, but the services are still missing (restart the iPhone, then try again)"
    }
}

actor XCTSession {
    static let shared = XCTSession()

    enum Level: Int { case read = 0, write = 1 }
    enum Typed { case typed(verified: Bool?), unknown(String), failed(String) }

    private var loaded = false
    private var configured = false
    /// testmanagerd's sessions are held on the tunnel in use.
    private var authorized = false
    private var automation = false
    /// A type went through since automation was turned on: "ready" is proven, not assumed.
    private var typedOnce = false
    private var failure: (level: Level, at: Date, error: String)?
    private var lastUse = Date.distantPast
    private var idleWatch: Task<Void, Never>?

    /// Close automation (and its banner) after this many idle seconds; 0 = never.
    static let idleKey = "xct_idle_close_s"
    static var idleClose: Int { UserDefaults.standard.object(forKey: idleKey) as? Int ?? 0 }

    // MARK: getting ready

    /// nil = ready for `level`, else why not. A failure is retried after 15 s,
    /// or at once with `force` (the 开启 button, a retry after a dead session).
    func ready(_ level: Level, force: Bool = false) async -> String? {
        if authorized, (await Commands.off { Bridge.xctState() })["current"] as? Bool != true {
            // The tunnel was reopened (lock, network change): testmanagerd ended them.
            authorized = false
            automation = false
            typedOnce = false
            if MGXCT.sessionOpened() {
                // XCTest opens its daemon session once per process, so it cannot
                // follow the new tunnel: only a fresh start of the app can.
                return await fail(level, "session_dead: 隧道重连过，XCTest 会话每次启动只能开一次")
            }
            note("会话已失效（隧道重连过），重新打开")
        }
        if authorized, level == .read || automation {
            lastUse = Date()
            return nil
        }
        if !force, let f = failure, f.level.rawValue >= level.rawValue, Date().timeIntervalSince(f.at) < 15 {
            return f.error
        }
        await show(.starting, level == .write ? "正在开启自动化…（第一次最多 1 分钟）" : "正在连接 XCTest…", "")

        if let e = await Commands.offText({ DDI.ensureMounted() }) { return await fail(level, e) }
        if !authorized, MGXCT.sessionOpened() {
            // Closed earlier in this run: XCTest cannot open its session again.
            return await fail(level, "session_dead: 本次启动已关过一次自动化，要重开 App 才能再开")
        }
        if !authorized {
            let r = await Commands.off { Bridge.xctAuthorize(UInt64(getpid())) }
            guard (r["ok"] as? Bool) == true, let session = r["session"] as? String else {
                return await fail(level, "authorize: \(r["error"] as? String ?? "?")")
            }
            // Named before XCTest starts its daemon session, which reads it.
            MGXCT.useSession(session)
            authorized = true
            note("已授权，会话 \(session.prefix(8))")
        }
        if !loaded {
            if let e = MGXCT.loadFrameworks() { return await fail(level, "load: \(e)") }
            loaded = true
            MainWatch.start()
            note("XCTest 已加载（关掉 \(MGXCT.idleWaitsSkipped()) 处空闲等待）")
        }
        if !configured {
            if let e = MGXCT.prepare() { return await fail(level, "prepare: \(e)") }
            configured = true
        }
        if !MGXCT.sessionOpened() {
            // Reading needs the daemon session too (XCUIApplication used to open it
            // on its own); automation mode and its banner wait for writing.
            if let e = await Commands.offText({ MGXCT.openSession(30) }) { return await fail(level, "session: \(e)") }
            note("XCTest 会话已打开（只读）")
        }
        if level == .write, !automation {
            if let e = await Commands.offText({ MGXCT.startAutomation(60) }) { return await fail(level, "automation: \(e)") }
            automation = true
            note("自动化已开启")
        }
        failure = nil
        lastUse = Date()
        watchIdle()
        if automation, typedOnce {
            await show(.ready, "已开启并实际打过字：可以在任何 App 里打中文。屏幕上的「自动化正在运行」是系统提示，属正常", "")
        } else if automation {
            await show(.ready, "已开启，还没实际打过字（第一次打中文时才能确认）",
                       Self.iosMajor >= 18 ? "如果打中文报错，先打开「设置 › 开发者 › 启用 UI 自动化」" : "")
        } else {
            await show(.reading, "能读控件；打中文时会自动开启自动化", "")
        }
        return nil
    }

    /// End the sessions (and with them automation mode and its banner).
    func close(_ why: String) async {
        idleWatch?.cancel(); idleWatch = nil
        guard authorized else { return }
        _ = await Commands.off { Bridge.xctRelease() }
        authorized = false
        automation = false
        typedOnce = false
        note("已关闭自动化：\(why)")
        await show(.off, "已关闭（\(why)）", MGXCT.sessionOpened() ? "要再打中文，把 Muse Gadget 从后台划掉重新打开" : "下次打中文会自动开启")
    }

    private func watchIdle() {
        idleWatch?.cancel(); idleWatch = nil
        let limit = Self.idleClose
        guard limit > 0, automation else { return }
        idleWatch = Task {
            while !Task.isCancelled {
                try? await Task.sleep(nanoseconds: 15_000_000_000)
                if await self.idleFor() >= Double(limit) { await self.close("闲置 \(limit) 秒"); return }
            }
        }
    }

    private func idleFor() -> Double { Date().timeIntervalSince(lastUse) }

    // MARK: typing

    /// Automation is on now (typing through XCTest costs nothing more).
    var writing: Bool { authorized && automation }

    /// What the last type() saw: the field's text before, the keyboard before
    /// and after (an app that ends editing when the keyboard hides drops text).
    private(set) var lastTypeInfo: [String: Any] = [:]
    func typeInfo() -> [String: Any] { lastTypeInfo }

    /// Characters per second after the first one (60 dropped characters in some
    /// apps; about 12 did not). UserDefaults type_cps changes it.
    static var typingSpeed: Int { max(1, min(UserDefaults.standard.object(forKey: "type_cps") as? Int ?? 12, 60)) }

    /// Type into the focused field. A sent event that got no answer is never
    /// sent again (it may have been typed); one that was refused is retried
    /// once on a fresh session. The first character goes alone and slowly, then
    /// a 0.5 s pause (the field and its input method settle), then the rest.
    func type(_ text: String) async -> Typed {
        lastTypeInfo = [:]
        if let e = await ready(.write) { return .failed(e) }
        let before = await fieldState()
        if before == nil {
            // Could not see the screen's controls in time: type anyway, and say so.
            lastTypeInfo["field_check"] = "unread: \(lastFieldError)"
        }
        if let b = before {
            lastTypeInfo["keyboard_before"] = b.keyboard
            if let v = b.value { lastTypeInfo["field_before"] = v }
            lastTypeInfo["editable_fields"] = b.editable
            if !b.keyboard && !b.focused {
                if b.editable == 0 {
                    note("打字前没看到键盘、选中的输入框，也没有任何输入框，没有发送")
                    return .failed("no_focus: 屏幕上没有键盘也没有输入框，先点一下输入框再打字")
                }
                // The tree does not always show the keyboard or the focus (iOS 27
                // read by pid): with a field on screen, type and check afterwards.
                lastTypeInfo["field_check"] = "keyboard not seen in the tree; typed anyway (\(b.editable) field(s) on screen)"
            }
        }
        let speed = Self.typingSpeed
        for attempt in 0..<2 {
            if let e = await ready(.write, force: attempt > 0) { return .failed(e) }
            let started = Date()
            note("开始打字 \(text.count) 字（首字单发，其余 \(speed) 字/秒）")
            MainWatch.begin()
            let r = await Commands.offText {
                let first = String(text.prefix(1))
                let rest = String(text.dropFirst())
                if let e = MGXCT.typeText(first, speed: 6) { return e }
                if rest.isEmpty { return nil }
                Thread.sleep(forTimeInterval: 0.5)
                if let e = MGXCT.typeText(rest, speed: speed) {
                    return e.hasPrefix("unknown:") ? e : "partial: 第一个字已打出，其余失败：\(e)"
                }
                return nil
            }
            MainWatch.end()
            lastUse = Date()
            note("打字返回（\(MGXCT.lastPath())，\(String(format: "%.1f", Date().timeIntervalSince(started))) 秒）：\(r ?? "ok")")
            guard let r else {
                if !typedOnce {
                    typedOnce = true
                    await show(.ready, "已开启并实际打过字：可以在任何 App 里打中文。屏幕上的「自动化正在运行」是系统提示，属正常", "")
                }
                return .typed(verified: await verifyAfter(text, before: before))
            }
            if r.hasPrefix("unknown:") { return .unknown(r) }
            // Part of it is in already: typing it all again would double it.
            if r.hasPrefix("partial:") { return .failed(r) }
            note("打字失败：\(r)")
            // Keep the daemon session (it opens once per process); turn automation
            // mode on again on the retry.
            automation = false
            typedOnce = false
            if attempt == 0 { note("重开会话后再试一次") } else { return .failed(r) }
        }
        return .failed("typing failed")
    }

    struct FieldState { var keyboard = false; var focused = false; var value: String?; var editable = 0 }

    /// Why the last fieldState() could not read the tree.
    private var lastFieldError = ""

    /// The keyboard and the focused field of the app in front, nil when the
    /// tree could not be read in time.
    private func fieldState() async -> FieldState? {
        MainWatch.begin()
        defer { MainWatch.end() }
        let bundle = await Commands.frontmostBundle()
        let frontPid = await Commands.lastFrontPid
        let pid = Int32(frontPid)
        let longest = await Commands.treeWait(bundle)
        let wait = min(longest, 8)
        let read = await Commands.off {
            var err: NSString?
            if let root = MGXCT.tree(ofPid: pid, timeout: wait, error: &err) { return ["root": root] }
            return ["error": (err as String?) ?? "?"]
        }
        guard let root = read["root"] as? [String: Any] else {
            lastFieldError = "\(bundle): \(read["error"] as? String ?? "?")"
            return nil
        }
        var st = FieldState()
        func walk(_ d: [String: Any], _ own: Bool) {
            let t = (d["type"] as? NSNumber)?.intValue ?? 0
            if t == 19 || t == 20 { st.keyboard = true }        // Keyboard, Key
            if own, [45, 49, 50, 52].contains(t) { st.editable += 1 }   // SearchField, TextField, SecureTextField, TextView
            if own, !st.focused, (d["focused"] as? Bool) == true {
                st.focused = true
                st.value = d["value"] as? String
            }
            for c in d["children"] as? [[String: Any]] ?? [] { walk(c, own) }
        }
        walk(root, true)
        if !st.focused, let f = root["keyboard_focus"] as? [String: Any] {
            st.focused = true
            st.value = f["value"] as? String
        }
        if !st.keyboard && !st.focused && pid > 0 {
            // The keyboard may be drawn by SpringBoard's side rather than the app.
            let sys = await Commands.off {
                var err: NSString?
                if let r = MGXCT.tree(ofPid: 0, timeout: 4, error: &err) { return ["root": r] }
                return [:]
            }
            if let r = sys["root"] as? [String: Any] { walk(r, false) }
        }
        return st
    }

    /// Read the field back after typing: true = the text is in it, false = it is
    /// not, nil = cannot tell (no focused field, a secure field, a slow app).
    /// Also notes whether the keyboard went away while typing.
    private func verifyAfter(_ text: String, before: FieldState?) async -> Bool? {
        try? await Task.sleep(nanoseconds: 400_000_000)
        guard let after = await fieldState() else {
            lastTypeInfo["field_check_after"] = "unread: \(lastFieldError)"
            return nil
        }
        lastTypeInfo["keyboard_after"] = after.keyboard
        if before?.keyboard == true && !after.keyboard {
            lastTypeInfo["keyboard_dismissed"] = true
            note("打字后键盘收起了：有的聊天框会当成编辑结束")
        }
        if let v = after.value { lastTypeInfo["field_after"] = String(v.suffix(200)) }
        guard let v = after.value, !v.isEmpty, !v.allSatisfy({ $0 == "•" || $0 == "●" }) else { return nil }
        return v.contains(String(text.suffix(20)))
    }

    // MARK: report

    func report() async -> [String: Any] {
        let s = await MainActor.run { (AutomationStatus.shared.phase.rawValue, AutomationStatus.shared.detail, AutomationStatus.shared.hint) }
        var r: [String: Any] = ["state": s.0, "automation": automation, "typing_confirmed": typedOnce,
                                "session_opened": MGXCT.sessionOpened(), "idle_close_s": Self.idleClose,
                                "event_path": MGXCT.lastPath(), "idle_waits_skipped": Int(MGXCT.idleWaitsSkipped()),
                                "main_thread_failure": MGXCT.lastSwallowedFailure(),
                                "main_thread_stalls": MainWatch.report()]
        if !s.1.isEmpty { r["detail"] = s.1 }
        if !s.2.isEmpty { r["hint"] = s.2 }
        if let f = failure { r["last_error"] = f.error }
        return r
    }

    // MARK: helpers

    private func note(_ line: String) {
        Task { @MainActor in Commands.xctNote(line) }
        _ = EventLog.add("XCTest：\(line)")
    }

    private func fail(_ level: Level, _ error: String) async -> String {
        failure = (level, Date(), error)
        let (detail, hint) = Self.explain(error)
        note("失败：\(error)")
        await show(.failed, detail, hint)
        return "\(error) — \(hint)"
    }

    private func show(_ phase: AutomationStatus.Phase, _ detail: String, _ hint: String) async {
        await MainActor.run {
            let s = AutomationStatus.shared
            s.phase = phase
            s.detail = detail
            s.hint = hint
        }
    }

    static var iosMajor: Int { ProcessInfo.processInfo.operatingSystemVersion.majorVersion }

    /// What went wrong and what to do, for someone who has never heard of XCTest.
    static func explain(_ e: String) -> (String, String) {
        let l = e.lowercased()
        if l.hasPrefix("session_dead") || l.contains("more than once") {
            return ("自动化会话断了", "把 Muse Gadget 从后台划掉重新打开（XCTest 每次启动只能开一次会话）")
        }
        if l.hasPrefix("tunnel") || l.contains("lockdown") || l.contains("authorize timed out") {
            return ("开发者服务没连上", "首页第 2 步点「连接」；先确认回环 VPN 和 Wi-Fi 都开着")
        }
        if l.hasPrefix("ddi") || l.contains("developer disk image") || l.contains("no xctest under") {
            return ("开发者镜像（DDI）没挂上", "首页第 3 步点「挂载」（要联网）；还不行就重启 iPhone 再挂载")
        }
        if l.contains("unknown:") || l.contains("no answer within") {
            return ("手机没回应开启自动化", "解锁手机看一眼：重启后第一次开启时 iOS 会要你输入锁屏密码，输入后再点「开启」")
        }
        if l.contains("automation") || l.contains("not authorized") || l.contains("ui testing") || l.contains("disabled") {
            let setting = "打开「设置 › 开发者 › 启用 UI 自动化」（找不到「开发者」就先在「设置 › 隐私与安全性」里打开开发者模式）"
            return ("iOS 没允许自动化", iosMajor < 27 ? "\(setting)，再回来点「开启」"
                                                    : "\(setting)；没有这个开关就把 Muse Gadget 从后台划掉重新打开，再点「开启」")
        }
        return ("开启失败", "把 Muse Gadget 从后台划掉重新打开，再点「开启」；还不行把「记录」页截图发给开发者")
    }
}


/// Notices when the main thread stops answering (it runs the Muse link and the
/// screen) while an XCTest call is under way, and writes it to 记录 with how
/// long, so a stall can be traced to the step that caused it. Idle otherwise:
/// the watching thread sleeps until a call begins (no wake-ups, no battery).
final class MainWatch: @unchecked Sendable {
    private static let lock = NSLock()
    private static var started = false
    private static var active = 0
    private static let wake = DispatchSemaphore(value: 0)
    private static var stalls: [String] = []

    static func start() {
        lock.lock(); defer { lock.unlock() }
        guard !started else { return }
        started = true
        let t = Thread {
            while true {
                lock.lock(); let on = active > 0; lock.unlock()
                if !on { wake.wait(); continue }
                let answered = DispatchSemaphore(value: 0)
                let sent = Date()
                DispatchQueue.main.async { answered.signal() }
                if answered.wait(timeout: .now() + 3) == .timedOut {
                    _ = EventLog.add("主线程卡住了（3 秒没响应），在等它…")
                    answered.wait()
                    let line = "主线程卡了 \(String(format: "%.0f", Date().timeIntervalSince(sent))) 秒"
                    _ = EventLog.add(line)
                    lock.lock(); stalls.append(EventLog.line(line)); if stalls.count > 10 { stalls.removeFirst() }; lock.unlock()
                }
                Thread.sleep(forTimeInterval: 1)
            }
        }
        t.name = "MuseGadget.mainwatch"
        t.start()
    }

    /// Watch from now until the matching end().
    static func begin() {
        lock.lock(); active += 1; let first = active == 1; lock.unlock()
        if first { wake.signal() }
    }

    static func end() {
        lock.lock(); active = max(0, active - 1); lock.unlock()
    }

    static func report() -> [String] {
        lock.lock(); defer { lock.unlock() }
        return stalls
    }
}
