import Foundation
import UIKit

// The legacy XCTest path: iOS/iPadOS below 27 (XCTSession.path == .legacy).
//
// testmanagerd on iPadOS 26 answered the in-process runner's reads and refused its
// actions (XCTDaemonErrorDomain 41), so below 27 the app can also be its own UI
// test host (runner_mode test_host: the bridge is the IDE, XCTest's own driver runs
// PlugIns/MuseGadgetRunner.xctest), finish UI-automation init in-process (stage 1)
// and relaunch itself through DVT as a test host (stage 2). None of this is reached
// on 27 and later, which runs XCTPathModern.swift.

/// What only the legacy path keeps (XCTSession.legacy).
struct XCTLegacyState {
    /// The runner mode this process uses once it started (inprocess / test_host).
    var modeInUse: String?
    /// runner_mode test_host: the IDE side is held and XCTest's driver was started.
    var hostStarted = false
    /// How many of the host's events are already in 记录.
    var hostEventsSeen = 0
    /// The session id the bridge authorized under (stage 1 names it to XCTest).
    var sessionId = ""
    /// Stage 1 (finish UI-automation init in-process) ran, and what it answered.
    var stage1: [String: Any] = [:]
    var tunnelLossNoted = false
    var relaunchNote = ""
    /// host_config / host_ctrl_caps this process's test host was started with
    /// (the settings take effect at the next launch or action=relaunch).
    var hostConfigInUse: String?
    var hostCtrlCapsInUse: Bool?
    /// What was in front when UI access was last proven (a cached "ok" holds only
    /// while the same app is in front: testmanagerd answers about our own app
    /// without any authorization).
    var okFront = ""
}

extension XCTSession {
    // MARK: runner mode

    /// How this app's XCTest becomes a UI test runner (UserDefaults xct_runner_mode,
    /// input.xctest runner_mode=): inprocess = XCTest inside the app with the bridge
    /// authorizing its pid (device-proven on iOS 27); test_host = the app as its own
    /// UI test host: XCTest's own driver joins the bridge's test session and runs the
    /// app's PlugIns/MuseGadgetRunner.xctest (for iPadOS 26, where testmanagerd
    /// refused the in-process runner's actions); auto (default) = test_host below 27,
    /// inprocess from 27, and a relaunch as test host when testmanagerd refuses.
    static let runnerModeKey = "xct_runner_mode"
    static var runnerModeSetting: String {
        let v = UserDefaults.standard.string(forKey: runnerModeKey) ?? "auto"
        return ["inprocess", "test_host"].contains(v) ? v : "auto"
    }
    /// This process was launched again by DVT as a test host (stage 2).
    static let relaunched = ProcessInfo.processInfo.environment["MG_TEST_HOST"] != nil
    /// This process was launched again by DVT as a plain app (action=relaunch with
    /// runner_mode inprocess): it reconnects and starts the in-process runner.
    static let relaunchedPlain = ProcessInfo.processInfo.environment["MG_RELAUNCH"] != nil
    /// Stage 2 may relaunch the app by itself (UserDefaults xct_auto_relaunch, default on;
    /// not in runner_mode inprocess, at most once per 10 minutes, never from a relaunched process).
    static let autoRelaunchKey = "xct_auto_relaunch"
    static var autoRelaunch: Bool { UserDefaults.standard.object(forKey: autoRelaunchKey) as? Bool ?? true }
    static let relaunchAtKey = "xct_relaunch_at"
    /// test_host: the configuration from the IDE (default) or built in the app ("local").
    static let hostConfigKey = "xct_host_config"
    /// test_host: send Xcode's IDE capabilities on the control session too.
    static let hostCtrlCapsKey = "xct_host_ctrl_caps"

    /// The mode this process starts in (once, at its first ready). runner_mode
    /// inprocess wins even in a process DVT launched as a test host (the setting
    /// was changed after that launch); otherwise a test-host launch is a test host,
    /// and auto / test_host mean test_host on this path.
    static func pickMode() -> String {
        runnerModeSetting == "inprocess" ? "inprocess" : "test_host"
    }

    static var runnerBundle: URL? {
        guard let u = Bundle.main.builtInPlugInsURL?.appendingPathComponent("MuseGadgetRunner.xctest"),
              FileManager.default.fileExists(atPath: u.appendingPathComponent("MuseGadgetRunner").path) else { return nil }
        return u
    }

    /// Whether this process may relaunch itself now (auto or test_host, not itself
    /// relaunched, the runner bundle there, at most once per 10 minutes).
    static func mayAutoRelaunch() -> Bool {
        guard runnerModeSetting != "inprocess", autoRelaunch, !relaunched, !relaunchedPlain, runnerBundle != nil else { return false }
        return Date().timeIntervalSince1970 - UserDefaults.standard.double(forKey: relaunchAtKey) > 600
    }

    /// At launch: say how the last test host ended, and a relaunched process sets
    /// itself up at once (tunnel, then XCTest as test host).
    static func bootIfRelaunched() {
        if let e = MGXCT.takeTestHostExit() {
            let age = (e["age_s"] as? NSNumber)?.intValue ?? 0
            EventLog.add("XCTest：上次的 test host 进程是 XCTest 自己结束的（exit，运行了 \(age) 秒，测试\((e["running"] as? Bool) == true ? "已" : "未")开始）")
        }
        if relaunchedPlain {
            EventLog.add("XCTest：本进程由 action=relaunch 以普通方式启动（runner_mode inprocess），连上开发者服务后自动开启进程内 XCTest")
        } else if relaunched {
            let sid = ProcessInfo.processInfo.environment["XCTestSessionIdentifier"] ?? "?"
            EventLog.add("XCTest：本进程由 DVT 以 test host 方式启动（stage 2，会话 \(sid.prefix(8))），连上开发者服务后自动开启\(runnerModeSetting == "inprocess" ? "（runner_mode 已改成 inprocess：这次按进程内 XCTest 开启）" : "")")
        } else {
            return
        }
        Task.detached {
            for _ in 0..<20 {
                let r = await Bridge.run { Bridge.connect() }
                if (r["ok"] as? Bool) == true { break }
                try? await Task.sleep(nanoseconds: 3_000_000_000)
            }
            _ = await XCTSession.shared.ready(.write, force: true)
        }
    }

    // MARK: getting ready (legacy)

    /// ready() below 27. nil = ready for `level`, else why not. A failure is retried
    /// after 15 s, or at once with `force`.
    func readyLegacy(_ level: Level, force: Bool) async -> String? {
        if authorized, (await Commands.off { Bridge.xctState() })["current"] as? Bool != true {
            if legacy.modeInUse == "test_host" {
                // XCTest's driver cannot start again in this process: keep going (the
                // runner's own daemon session is local) and let the answers tell.
                if !legacy.tunnelLossNoted {
                    legacy.tunnelLossNoted = true
                    note("隧道重连过：test host 的 IDE 会话断了（本进程的 XCTest 仍在，操作以实际结果为准；XCTest 若因此结束 App，下次启动会记下）")
                }
            } else {
                // The tunnel was reopened (lock, network change): testmanagerd ended them.
                authorized = false
                automation = false
                typedOnce = false
                note("会话已失效（隧道重连过），重建")
            }
        }
        if authorized, level == .read || automation {
            lastUse = Date()
            return nil
        }
        if !force, let f = failure, f.level.rawValue >= level.rawValue, Date().timeIntervalSince(f.at) < 15 {
            return f.error
        }
        // One start at a time (XCTest opens its daemon session once per process):
        // a second caller waits for the first, then uses what it set up.
        var waited = 0
        while (starting || closing) && waited < 900 && !Task.isCancelled {
            try? await Task.sleep(nanoseconds: 100_000_000)
            waited += 1
        }
        if starting || closing { return "busy: XCTest is still starting or stopping for another request" }
        if authorized, level == .read || automation {
            lastUse = Date()
            return nil
        }
        if waited > 0, !force, let f = failure, f.level.rawValue >= level.rawValue, Date().timeIntervalSince(f.at) < 15 {
            return f.error
        }
        starting = true
        defer { starting = false }
        await show(.starting, level == .write ? "正在开启自动化…（第一次最多 1 分钟）" : "正在连接 XCTest…", "")

        if let e = await Commands.offText({ DDI.ensureMounted() }) { return await fail(level, e) }
        if legacy.modeInUse == nil {
            let m = Self.pickMode()
            legacy.modeInUse = m
            note("runner_mode \(m)（设置 \(Self.runnerModeSetting)，iOS \(Self.iosMajor)，legacy 路径\(Self.relaunched ? "，本进程由 DVT 以 test host 方式启动" : (Self.relaunchedPlain ? "，本进程由 action=relaunch 普通启动" : ""))）")
        }
        if legacy.modeInUse == "test_host", !legacy.hostStarted {
            if let e = await startTestHost() {
                let scheduled = (MGXCT.testHostState()["scheduled"] as? Bool) == true
                if e.hasPrefix("needs_fresh_process"), Self.mayAutoRelaunch() {
                    return await fail(level, await relaunchAsTestHost("进程内 XCTest 已打开，test host 要新进程"))
                }
                if !scheduled, !MGXCT.sessionOpened(), Self.runnerModeSetting == "auto", !Self.relaunched {
                    // Nothing of XCTest started yet: the in-process runner is still possible.
                    note("test host 没起来（\(e)），这次改用进程内 XCTest")
                    if authorized { _ = await Commands.off { Bridge.xctRelease() } }
                    authorized = false
                    legacy.modeInUse = "inprocess"
                } else if scheduled, Self.mayAutoRelaunch() {
                    return await fail(level, await relaunchAsTestHost("进程内启动 test host 没成功：\(e)"))
                } else {
                    return await fail(level, e)
                }
            }
        }
        if legacy.modeInUse == "test_host", legacy.hostStarted {
            // XCTest's driver runs once per process: it is running, or this process is done with it.
            guard MGXCT.testHostRunning() else {
                return await fail(level, "test_host: 测试没有在运行（\(Self.oneLine(MGXCT.testHostState()))）；把 Muse Gadget 划掉重开再试")
            }
            MGXCT.markSessionOpenedByXCTest()
            if !authorized { authorized = true; note("test host：测试后来开始了，本进程现在是 UI 测试 runner") }
        }
        // Closed earlier in this run (or the tunnel was reopened): XCTest opens its
        // shared session only once, so destroy it and build a new one below.
        let rebuild = legacy.modeInUse != "test_host" && !authorized && MGXCT.sessionOpened()
        if legacy.modeInUse != "test_host", !authorized {
            let r = await Commands.off { Bridge.xctAuthorize(UInt64(getpid())) }
            guard (r["ok"] as? Bool) == true, let session = r["session"] as? String else {
                authorizeInfo = r.filter { $0.key == "testmanagerd_services" }
                return await fail(level, "authorize: \(r["error"] as? String ?? "?")")
            }
            // Named before XCTest starts its daemon session, which reads it.
            MGXCT.useSession(session)
            legacy.sessionId = session
            authorized = true
            authorizeInfo = r.filter { ["service", "proxied", "authorize_reply", "testmanagerd_services", "ios", "pid"].contains($0.key) }
            let services = (r["testmanagerd_services"] as? [String] ?? []).joined(separator: ", ")
            note("已授权，会话 \(session.prefix(8))（testmanagerd 服务 \(r["service"] as? String ?? "?")，授权回复 \(r["authorize_reply"] as? String ?? "?")；RSD 里有：\(services.isEmpty ? "无" : services)）")
            note("签名：\(Signing.report["summary"] ?? "?")")
        }
        if !loaded {
            if let e = await Commands.offText({ MGXCT.loadFrameworks() }) { return await fail(level, "load: \(e)") }
            loaded = true
            MainWatch.start()
            note("XCTest 已加载（关掉 \(MGXCT.idleWaitsSkipped()) 处空闲等待）")
        }
        if !configured, legacy.modeInUse != "test_host" {
            // (A test host's configuration is the IDE's, set by XCTest's driver.)
            if let e = await Commands.offText({ MGXCT.prepare() }) { return await fail(level, "prepare: \(e)") }
            configured = true
        }
        if rebuild {
            if let e = await Commands.offText({ MGXCT.rebuildSession(30) }) {
                return await fail(level, "session_dead: 重建 XCTest 会话失败（\(e)），要把 App 划掉重开")
            }
            automation = false
            note("XCTest 会话已重建（第 \(MGXCT.rebuilds()) 次）")
        }
        if !MGXCT.sessionOpened() {
            // Reading needs the daemon session too (XCUIApplication used to open it
            // on its own); automation mode and its banner wait for writing.
            if let e = await Commands.offText({ MGXCT.openSession(30) }) { return await fail(level, "session: \(e)") }
            note("XCTest 会话已打开（只读）")
        }
        if level == .write, !automation {
            if let e = await Commands.offText({ MGXCT.startAutomation(60) }) {
                if e.hasPrefix("needs_user:") {
                    watchPending()
                    return await fail(level, "automation_needs_user: 开启自动化时手机没有回应，可能在等锁屏密码（\(e.dropFirst(11).trimmingCharacters(in: .whitespaces))）；没有打字")
                }
                return await fail(level, "automation: \(e)")
            }
            automation = true
            idleStopped = false
            note("自动化已开启（enableAutomationMode 返回成功）")
            // Stage 1 (legacy path only): finish UI-automation init as a runner does.
            if legacy.modeInUse == "inprocess", legacy.stage1.isEmpty, !legacy.sessionId.isEmpty {
                let sid = legacy.sessionId
                let d = await Commands.off { MGXCT.finishUIAutomationInit(sid) as? [String: Any] ?? [:] }
                legacy.stage1 = d
                note("stage 1（补完 UI 自动化初始化）：配置会话 \(d["config_session"] ?? "?")；finishInitializationForUIAutomation \(d["finish_init"] ?? "?")；requestAutomationSessionForTestTargetWithPID \(d["automation_session"] ?? "?")；IDE 套接字 \(d["ide_socket"] ?? "?")\(d["error"].map { "；\($0)" } ?? "")")
            }
            // Automation "on" proves nothing by itself (iPadOS 26.7.3): ask for an answer
            // only an authorized runner gets, and log what the runner side looks like.
            let d = MGXCT.sessionDiagnostics()
            note("会话自检：\(Self.oneLine(d))")
            if let e = await probeUIAccessLegacy() {
                note("自动化开着，但 testmanagerd 不让操作界面（\(legacy.modeInUse ?? "?")）：\(e)")
                // Stage 2: a fresh process launched by DVT as the app's own test host.
                if UIAccess.current.state == .denied, Self.mayAutoRelaunch() {
                    return await fail(level, await relaunchAsTestHost("\(legacy.modeInUse ?? "?") 被 testmanagerd 拒绝：\(e)"))
                }
            } else {
                note("UI 授权已确认（\(UIAccess.current.via)，\(legacy.modeInUse ?? "?")）")
            }
        }
        failure = nil
        lastUse = Date()
        watchIdle()
        if automation, typedOnce {
            await show(.ready, "已开启并实际打过字：可以在任何 App 里打中文。屏幕上的「自动化正在运行」是系统提示，属正常", "")
        } else if automation {
            let denied = UIAccess.current.state == .denied
            await show(denied ? .failed : .ready,
                       denied ? "自动化开着，但 testmanagerd 不让本 App 操作界面：点按、读界面、打中文都会落空"
                              : "已开启，还没实际打过字（第一次打中文时才能确认）",
                       denied ? UIAccess.hint
                              : (Self.iosMajor >= 18 ? "点按、读界面或打中文报错时，先确认「设置 › 开发者 › 启用 UI 自动化」开着" : ""))
        } else {
            await show(.reading, "能读控件；打中文时会自动开启自动化", "")
        }
        return nil
    }

    // MARK: runner_mode test_host

    /// Make this process its own UI test host: the bridge holds the IDE side
    /// (authorized for this pid, answering the runner with a configuration naming
    /// PlugIns/MuseGadgetRunner.xctest), then XCTest's driver starts here and runs
    /// that bundle's one test. Each stage goes to 记录. nil = the test is running.
    func startTestHost() async -> String? {
        if MGXCT.sessionOpened() && !MGXCT.testHostRunning() {
            return "needs_fresh_process: 本进程已用进程内 XCTest 打开过会话，test host 要新进程（把 App 划掉重开，或 input.xctest action=relaunch）"
        }
        guard let plug = Self.runnerBundle else {
            return "runner_bundle_missing: App 里没有 PlugIns/MuseGadgetRunner.xctest（签名工具删了插件？用 Sideloadly / iloader 重新签名时保留插件）"
        }
        let envSession = Self.relaunched ? (ProcessInfo.processInfo.environment["XCTestSessionIdentifier"] ?? "") : ""
        let caps = UserDefaults.standard.bool(forKey: Self.hostCtrlCapsKey)
        let url = plug.absoluteString
        let r = await Commands.off { Bridge.xctHostStart(UInt64(getpid()), bundleURL: url, module: "MuseGadgetRunner", ctrlCaps: caps, session: envSession) }
        guard (r["ok"] as? Bool) == true, let session = r["session"] as? String else {
            authorizeInfo = r.filter { $0.key == "testmanagerd_services" }
            return "test_host: IDE 会话没建成：\(r["error"] as? String ?? "?")"
        }
        legacy.sessionId = session
        authorizeInfo = r.filter { ["service", "proxied", "authorize_reply", "testmanagerd_services", "ios", "pid", "ctrl_caps"].contains($0.key) }
        authorizeInfo["runner_mode"] = "test_host"
        note("test host 第 1 步：IDE 会话已建好并授权本进程（会话 \(session.prefix(8))，授权回复 \(r["authorize_reply"] as? String ?? "?")，control 能力 \(caps ? "Xcode" : "空")，测试包 \(plug.lastPathComponent)）")
        if !loaded {
            // Nothing may touch XCTest's accessibility client before its driver runs.
            MGXCT.deferSessionUse()
            if let e = await Commands.offText({ MGXCT.loadFrameworks() }) {
                _ = await Commands.off { Bridge.xctRelease() }
                return "load: \(e)"
            }
            loaded = true
            MainWatch.start()
            note("XCTest 已加载（关掉 \(MGXCT.idleWaitsSkipped()) 处空闲等待）")
        }
        let local = UserDefaults.standard.string(forKey: Self.hostConfigKey) == "local"
        legacy.hostConfigInUse = local ? "local" : "ide"
        legacy.hostCtrlCapsInUse = caps
        let path = plug.path
        if let e = await Commands.offText({ MGXCT.startTestHost(path, sessionId: session, localConfig: local) }) {
            // XCTest's driver did not start: the IDE side is of no use.
            if (MGXCT.testHostState()["scheduled"] as? Bool) != true { _ = await Commands.off { Bridge.xctRelease() } }
            return "test_host: \(e)"
        }
        legacy.hostStarted = true
        note("test host 第 2 步：本进程已启动 XCTest 驱动（_XCTestMain，配置来自\(local ? "本地" : " IDE")），等测试开始（最多 40 秒）…")
        let deadline = Date().addingTimeInterval(40)
        var stage = ""
        var error = ""
        while Date() < deadline && !Task.isCancelled {
            try? await Task.sleep(nanoseconds: 500_000_000)
            let st = await Commands.off { Bridge.xctHostState() }
            logHostEvents(st)
            stage = st["stage"] as? String ?? ""
            error = st["error"] as? String ?? ""
            if MGXCT.testHostRunning() { break }
            let failure = MGXCT.testHostState()["failure"] as? String ?? ""
            if !failure.isEmpty { error = error.isEmpty ? failure : "\(error); \(failure)"; break }
            if !error.isEmpty || (st["finished"] as? Bool) == true { break }
        }
        logHostEvents(await Commands.off { Bridge.xctHostState() })
        guard MGXCT.testHostRunning() else {
            let st = MGXCT.testHostState()
            return "test_host: 测试没有开始（IDE 侧阶段 \(stage.isEmpty ? "?" : stage)\(error.isEmpty ? "" : "，\(error)")；驱动 \(Self.oneLine(st))）"
        }
        MGXCT.markSessionOpenedByXCTest()
        authorized = true
        note("test host 第 3 步：测试在运行（IDE 侧 \(stage)）：本进程现在是 UI 测试 runner")
        return nil
    }

    /// The IDE side's new events, into 记录.
    func logHostEvents(_ st: [String: Any]) {
        let events = st["events"] as? [String] ?? []
        if events.count < legacy.hostEventsSeen { legacy.hostEventsSeen = 0 }
        for e in events.dropFirst(legacy.hostEventsSeen) { note("test host（IDE 侧）：\(e)") }
        legacy.hostEventsSeen = events.count
    }

    /// Stage 2: launch this app again through DVT process control the way Xcode
    /// launches a test host (KillExisting: this process ends; ActivateSuspended; the
    /// XCTest environment). The new process (MG_TEST_HOST) reconnects and becomes
    /// its own test host at once (bootIfRelaunched), with the session named here.
    /// Returns the text for the command that triggered it.
    func relaunchAsTestHost(_ why: String) async -> String {
        guard let bundle = Bundle.main.bundleIdentifier else { return "relaunch: this app has no bundle id" }
        if Self.runnerModeSetting == "inprocess" { return relaunchPlain(bundle, why) }
        guard let plug = Self.runnerBundle else { return "runner_bundle_missing: App 里没有 PlugIns/MuseGadgetRunner.xctest，不能以 test host 方式重启" }
        UserDefaults.standard.set(Date().timeIntervalSince1970, forKey: Self.relaunchAtKey)
        UserDefaults.standard.set(String(why.prefix(300)), forKey: "xct_relaunch_reason")
        let session = UUID().uuidString.uppercased()
        let env: [String: String] = [
            "MG_TEST_HOST": "1",
            "XCTestSessionIdentifier": session,
            "XCTestManagerVariant": "DDI",
            "XCTestBundlePath": plug.path,
            "XCTestConfigurationFilePath": "",
            "DYLD_FRAMEWORK_PATH": "/System/Developer/Library/Frameworks",
            "DYLD_LIBRARY_PATH": "/System/Developer/usr/lib",
            "NSUnbufferedIO": "YES",
            "OS_ACTIVITY_DT_MODE": "YES",
        ]
        note("stage 2：以 test host 方式重启 App（\(why)）：DVT 启动 \(bundle)（KillExisting，本进程会被结束，会话 \(session.prefix(8))），新进程约 20–40 秒后自动连上并开启")
        legacy.relaunchNote = "requested: \(why)"
        Task.detached {
            // Let the reply to the command that triggered it go out first.
            try? await Task.sleep(nanoseconds: 1_500_000_000)
            let r = Bridge.xctRelaunch(bundle, env: env)
            EventLog.add("XCTest：stage 2 重启调用返回了，本进程没有被结束：\(r)")
            await XCTSession.shared.noteRelaunch(r)
        }
        return "relaunching: App 正在以 test host 方式重启（\(why)）；约 30 秒后重试，记录页会写每一步"
    }

    /// action=relaunch with runner_mode inprocess: launch the app again through DVT
    /// as an ordinary app (KillExisting, no XCTest environment, MG_RELAUNCH only),
    /// so the new process starts the in-process runner (bootIfRelaunched).
    func relaunchPlain(_ bundle: String, _ why: String) -> String {
        UserDefaults.standard.set(Date().timeIntervalSince1970, forKey: Self.relaunchAtKey)
        UserDefaults.standard.set(String(why.prefix(300)), forKey: "xct_relaunch_reason")
        let env: [String: String] = ["MG_RELAUNCH": "inprocess"]
        note("重启 App（普通方式，runner_mode inprocess：\(why)）：DVT 启动 \(bundle)（KillExisting，本进程会被结束），新进程约 20–40 秒后自动连上并开启进程内 XCTest")
        legacy.relaunchNote = "requested (plain, inprocess): \(why)"
        Task.detached {
            try? await Task.sleep(nanoseconds: 1_500_000_000)
            let r = Bridge.xctRelaunch(bundle, env: env)
            EventLog.add("XCTest：普通重启调用返回了，本进程没有被结束：\(r)")
            await XCTSession.shared.noteRelaunch(r)
        }
        return "relaunching: App 正在以普通方式重启（runner_mode inprocess，\(why)）；约 30 秒后重试，记录页会写每一步"
    }

    func noteRelaunch(_ r: [String: Any]) {
        legacy.relaunchNote = (r["ok"] as? Bool) == true ? "launched pid \(r["pid"] ?? "?") but this process was not ended" : "failed: \(r["error"] as? String ?? "?")"
    }

    // MARK: UI testing authorization (legacy)

    /// What is in front now, as far as it is known without asking XCTest: this
    /// app (active) or another one, and the last front pid seen (0 = SpringBoard).
    static func frontKey() async -> String {
        let mine = await MainActor.run { UIApplication.shared.applicationState == .active }
        let pid = await Commands.lastFrontPid
        return mine ? "self" : "other:\(pid)"
    }

    /// nil = testmanagerd answers this app's UI requests, else why not. A proven
    /// "ok" is reused for 2 minutes only while the same app is in front (testmanagerd
    /// answers about our own app without authorization, so an "ok" seen while Muse
    /// Gadget was in front says nothing about the next app). A refusal is asked again
    /// after 5 s at most.
    func checkUIAccessLegacy(force: Bool) async -> String? {
        let c = UIAccess.current
        let front = await Self.frontKey()
        if !force, c.state == .ok, c.age < 120, front == legacy.okFront { return nil }
        if !force, c.state == .denied || c.state == .silent, c.age < 5 { return c.why }
        if !force, c.state == .ok, front != legacy.okFront, !legacy.okFront.isEmpty {
            note("前台 App 变了（\(legacy.okFront) → \(front)）：重新确认 UI 授权")
        }
        let r = await probeUIAccessLegacy()
        legacy.okFront = r == nil ? front : ""
        return r
    }

    /// Answers only an authorized runner gets, never an answer about this app itself
    /// (testmanagerd's self-exemption: on iPadOS 26.7.3 a hit on Muse Gadget's own
    /// window answered while every other app got XCTDaemonErrorDomain 41): a hit test
    /// at the screen's centre counts only when the element belongs to another pid;
    /// else SpringBoard's top element (the system application, depth 1). The
    /// orientation is not proof on this path (it may be answered without authorization).
    func probeUIAccessLegacy() async -> String? {
        let me = Int(getpid())
        let center = await MainActor.run { ScreenGeo.point(0.5, 0.5) }
        let hit = await Commands.off { () -> [String: Any] in
            let d = MGXCT.element(at: center, timeout: 2.0)
            return ["answered": d != nil, "pid": (d?["pid"] as? NSNumber)?.intValue ?? 0, "error": MGXCT.lastHitError()]
        }
        let hitPid = hit["pid"] as? Int ?? 0
        var he = hit["error"] as? String ?? ""
        if (hit["answered"] as? Bool) == true {
            if hitPid > 0, hitPid != me { UIAccess.ok("hit_test (pid \(hitPid))"); return nil }
            he = hitPid == me ? "answered about this app itself (pid \(me), not proof)" : "answered without a pid"
        }
        if UIAccess.isDenial(he) { UIAccess.denied(he); return he }
        let r = await Commands.off {
            var err: NSString?
            if MGXCT.tree(ofPid: 0, timeout: 4, depth: 1, maxChildren: 2, error: &err) != nil { return ["ok": true] }
            return ["error": (err as String?) ?? "no snapshot"]
        }
        if (r["ok"] as? Bool) == true { UIAccess.ok("springboard_read (hit test: \(he.isEmpty ? "?" : he))"); return nil }
        let e = r["error"] as? String ?? "?"
        if UIAccess.isDenial(e) { UIAccess.denied(e); return e }
        let why = "testmanagerd answered nothing about another app: hit test \(he.isEmpty ? "?" : he); SpringBoard (system application) read \(e)"
            + (e.contains("no system application") ? "（系统应用元素拿不到，多半是 XCTDaemonErrorDomain 41：没有 UI 测试授权）" : "")
        UIAccess.silent(why)
        return why
    }

    // MARK: report (legacy keys)

    func legacyReport(into r: inout [String: Any]) async {
        r["runner_mode"] = Self.runnerModeSetting
        r["runner_mode_in_use"] = legacy.modeInUse ?? "not_started"
        r["relaunched"] = Self.relaunched
        r["auto_relaunch"] = Self.autoRelaunch
        r["runner_bundle"] = Self.runnerBundle != nil
        if legacy.modeInUse == "test_host" || legacy.hostStarted {
            var host = MGXCT.testHostState() as? [String: Any] ?? [:]
            let b = await Commands.off { Bridge.xctHostState() }
            for k in ["stage", "error", "runner_ready_replies", "held", "age_s"] { if let v = b[k], !(v is NSNull) { host["ide_\(k)"] = v } }
            host["config_setting"] = UserDefaults.standard.string(forKey: Self.hostConfigKey) ?? "ide"
            host["ctrl_caps"] = UserDefaults.standard.bool(forKey: Self.hostCtrlCapsKey)
            r["test_host"] = host
        }
        r["settings"] = pendingSettings()
        if !legacy.stage1.isEmpty { r["stage1"] = legacy.stage1 }
        let last = UserDefaults.standard.double(forKey: Self.relaunchAtKey)
        if last > 0 { r["last_relaunch_s_ago"] = Int(Date().timeIntervalSince1970 - last); r["last_relaunch_reason"] = UserDefaults.standard.string(forKey: "xct_relaunch_reason") ?? "" }
        if !legacy.relaunchNote.isEmpty { r["relaunch"] = legacy.relaunchNote }
    }

    /// runner_mode / host_config / host_ctrl_caps: what is set (pending, used by
    /// the next launch or action=relaunch) against what this process runs with.
    func pendingSettings() -> [String: Any] {
        let cfg = UserDefaults.standard.string(forKey: Self.hostConfigKey) ?? "ide"
        let caps = UserDefaults.standard.bool(forKey: Self.hostCtrlCapsKey)
        let modeNext = Self.runnerModeSetting == "inprocess" ? "inprocess" : "test_host"
        var out: [String: Any] = [
            "runner_mode": ["pending": Self.runnerModeSetting, "next_launch": modeNext, "in_use": legacy.modeInUse ?? "not_started"],
            "host_config": ["pending": cfg, "in_use": legacy.hostConfigInUse ?? "not_started"],
            "host_ctrl_caps": ["pending": caps, "in_use": legacy.hostCtrlCapsInUse.map { $0 as Any } ?? "not_started"] as [String: Any],
        ]
        let changed = (legacy.modeInUse != nil && legacy.modeInUse != modeNext)
            || (legacy.hostConfigInUse != nil && legacy.hostConfigInUse != cfg)
            || (legacy.hostCtrlCapsInUse != nil && legacy.hostCtrlCapsInUse != caps)
        out["takes_effect"] = "after action=relaunch (or reopening the app)"
        out["relaunch_needed"] = changed
        return out
    }
}
