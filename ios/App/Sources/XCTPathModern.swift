import Foundation
import UIKit

// The modern XCTest path: iOS/iPadOS 27 and later (XCTSession.path == .modern).
//
// This is the in-process runner exactly as device-tested on an iPhone with iOS 27
// (433cf68): the bridge authorizes this pid with testmanagerd, XCTest loads inside
// the app, opens its daemon session, automation mode on for writing, and the UI
// access probe is a SpringBoard read then testmanagerd's orientation. Nothing of
// the legacy path runs here: no runner_mode, no test host, no _XCTestMain, no
// runner bundle loading, no stage 1, no stage 2 relaunch.
// Keep this file as it is unless a change was device-tested on iOS 27.

extension XCTSession {
    /// 433cf68's ready(), unchanged.
    func readyModern(_ level: Level, force: Bool) async -> String? {
        if authorized, (await Commands.off { Bridge.xctState() })["current"] as? Bool != true {
            // The tunnel was reopened (lock, network change): testmanagerd ended them.
            authorized = false
            automation = false
            typedOnce = false
            note("会话已失效（隧道重连过），重建")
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
        // Closed earlier in this run (or the tunnel was reopened): XCTest opens its
        // shared session only once, so destroy it and build a new one below.
        let rebuild = !authorized && MGXCT.sessionOpened()
        if !authorized {
            let r = await Commands.off { Bridge.xctAuthorize(UInt64(getpid())) }
            guard (r["ok"] as? Bool) == true, let session = r["session"] as? String else {
                authorizeInfo = r.filter { $0.key == "testmanagerd_services" }
                return await fail(level, "authorize: \(r["error"] as? String ?? "?")")
            }
            // Named before XCTest starts its daemon session, which reads it.
            MGXCT.useSession(session)
            authorized = true
            authorizeInfo = r.filter { ["service", "proxied", "authorize_reply", "testmanagerd_services", "ios", "pid"].contains($0.key) }
            let services = (r["testmanagerd_services"] as? [String] ?? []).joined(separator: ", ")
            note("已授权，会话 \(session.prefix(8))（testmanagerd 服务 \(r["service"] as? String ?? "?")，授权回复 \(r["authorize_reply"] as? String ?? "?")；RSD 里有：\(services.isEmpty ? "无" : services)）")
        }
        if !loaded {
            if let e = await Commands.offText({ MGXCT.loadFrameworks() }) { return await fail(level, "load: \(e)") }
            loaded = true
            MainWatch.start()
            note("XCTest 已加载（关掉 \(MGXCT.idleWaitsSkipped()) 处空闲等待）")
        }
        if !configured {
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
            // Automation "on" proves nothing by itself (iPadOS 26.7.3): ask for an answer
            // only an authorized runner gets, and log what the runner side looks like.
            let d = MGXCT.sessionDiagnostics()
            note("会话自检：\(Self.oneLine(d))")
            if let e = await probeUIAccessModern() {
                note("自动化开着，但 testmanagerd 不让操作界面：\(e)")
            } else {
                note("UI 授权已确认（\(UIAccess.current.via)）")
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

    // MARK: UI testing authorization (433cf68, unchanged)

    /// nil = testmanagerd answers this app's UI requests (checked within 2 minutes),
    /// else why not. A refusal is asked again after 5 s at most.
    func checkUIAccessModern(force: Bool) async -> String? {
        let c = UIAccess.current
        if !force, c.state == .ok, c.age < 120 { return nil }
        if !force, c.state == .denied || c.state == .silent, c.age < 5 { return c.why }
        return await probeUIAccessModern()
    }

    /// One read only an authorized runner gets: SpringBoard's top element (depth 1),
    /// then the interface orientation from testmanagerd.
    func probeUIAccessModern() async -> String? {
        let r = await Commands.off {
            var err: NSString?
            if MGXCT.tree(ofPid: 0, timeout: 4, depth: 1, maxChildren: 2, error: &err) != nil { return ["ok": true] }
            return ["error": (err as String?) ?? "no snapshot"]
        }
        if (r["ok"] as? Bool) == true { UIAccess.ok("springboard_read"); return nil }
        let e = r["error"] as? String ?? "?"
        if UIAccess.isDenial(e) { UIAccess.denied(e); return e }
        let o = await Commands.off { (MGXCT.interfaceOrientation(1.0) as? [String: Any]) ?? [:] }
        if o["orientation"] != nil { UIAccess.ok("testmanagerd_orientation"); return nil }
        let why = "testmanagerd answered neither a SpringBoard read (\(e)) nor the orientation"
        UIAccess.silent(why)
        return why
    }
}
