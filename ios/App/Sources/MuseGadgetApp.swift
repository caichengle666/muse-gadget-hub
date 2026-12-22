import SwiftUI
import UIKit

@main
struct MuseGadgetApp: App {
    var body: some Scene {
        WindowGroup { ContentView() }
    }
}

/// Step 1 of the iOS gadget: prove that this iPhone can see and touch itself
/// through its own developer services (pair, tunnel, Developer Disk Image,
/// screenshot, tap, keys). The Muse link comes next, on top of these calls.
@MainActor
final class Lab: ObservableObject {
    @Published var log: [String] = []
    @Published var busy = false
    @Published var needPin = false
    @Published var pin = ""
    @Published var shot: UIImage?
    @Published var paired = false

    private static let ddiBase = "https://raw.githubusercontent.com/doronz88/DeveloperDiskImage/main/PersonalizedImages/Xcode_iOS_DDI_Personalized/"

    init() {
        let r = Bridge.initialize()
        paired = (r["paired"] as? Bool) ?? false
        say(paired ? "已配对过，可以直接点「连接」" : "还没配对：先开好回环 VPN 和 Wi-Fi，再点「配对」")
    }

    func say(_ line: String) {
        let t = DateFormatter.localizedString(from: Date(), dateStyle: .none, timeStyle: .medium)
        log.insert("\(t)  \(line)", at: 0)
        if log.count > 200 { log.removeLast() }
    }

    private func describe(_ r: [String: Any]) -> String {
        if (r["ok"] as? Bool) == true {
            var copy = r
            copy.removeValue(forKey: "ok")
            copy.removeValue(forKey: "names")
            if copy.isEmpty { return "成功" }
            return "成功 " + copy.map { "\($0.key)=\($0.value)" }.sorted().joined(separator: " ")
        }
        return "失败：\(r["error"] ?? "未知错误")"
    }

    /// Run a blocking bridge call off the main thread and log what it said.
    func run(_ title: String, _ work: @escaping () -> [String: Any], then: (([String: Any]) -> Void)? = nil) {
        guard !busy else { return }
        busy = true
        say("\(title)…")
        // Keep running for a while after the user switches to another app.
        var bg = UIBackgroundTaskIdentifier.invalid
        bg = UIApplication.shared.beginBackgroundTask(withName: title) {
            UIApplication.shared.endBackgroundTask(bg)
        }
        Task.detached {
            let r = work()
            await MainActor.run {
                UIApplication.shared.endBackgroundTask(bg)
                self.busy = false
                self.say("\(title)：\(self.describe(r))")
                then?(r)
            }
        }
    }

    // MARK: pairing

    func pair() {
        guard !busy else { return }
        _ = Bridge.pairBegin()
        say("配对：连接 10.7.0.1…")
        busy = true
        Task {
            var last = ""
            while true {
                try? await Task.sleep(nanoseconds: 500_000_000)
                let s = await Task.detached { Bridge.pairState() }.value
                let state = s["state"] as? String ?? ""
                if state != last {
                    last = state
                    switch state {
                    case "need_pin":
                        needPin = true
                        say("去「设置 › 隐私与安全性 › 开发者模式」点「与 Muse Gadget 配对」（或看弹出的配对码），把码填到下面")
                    case "verifying": say("配对：校验中…")
                    case "paired":
                        needPin = false; busy = false; paired = true
                        say("配对成功，已保存。点「连接」")
                        return
                    case "failed":
                        needPin = false; busy = false
                        say("配对失败：\(s["error"] ?? "")")
                        return
                    default: break
                    }
                }
            }
        }
    }

    func submitPin() {
        let code = pin.trimmingCharacters(in: .whitespaces)
        guard !code.isEmpty else { return }
        say(describe(Bridge.pairPin(code)) == "成功" ? "已提交配对码" : "提交配对码失败")
        needPin = false
        pin = ""
    }

    // MARK: developer services

    func connect() {
        run("连接", { Bridge.connect() }) { r in
            if (r["ok"] as? Bool) == true, (r["ddi_mounted"] as? Bool) != true {
                self.say("开发者磁盘镜像还没挂载：点「挂载 DDI」（需要联网，约 20 MB）")
            }
        }
    }

    func mount() {
        run("挂载 DDI", {
            let dir = Bridge.supportDir.appendingPathComponent("DDI", isDirectory: true)
            try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
            for name in ["BuildManifest.plist", "Image.dmg", "Image.dmg.trustcache"] {
                let target = dir.appendingPathComponent(name)
                if FileManager.default.fileExists(atPath: target.path) { continue }
                guard let url = URL(string: Lab.ddiBase + name),
                      let data = try? Data(contentsOf: url) else {
                    return ["ok": false, "error": "下载 \(name) 失败"]
                }
                do { try data.write(to: target) } catch { return ["ok": false, "error": "保存 \(name) 失败"] }
            }
            return Bridge.mountDDI(image: dir.appendingPathComponent("Image.dmg"),
                                   trustCache: dir.appendingPathComponent("Image.dmg.trustcache"),
                                   manifest: dir.appendingPathComponent("BuildManifest.plist"))
        })
    }

    func screenshot() {
        let url = Bridge.supportDir.appendingPathComponent("screen.png")
        run("截图", { Bridge.screenshot(to: url) }) { r in
            if (r["ok"] as? Bool) == true { self.shot = UIImage(contentsOfFile: url.path) }
        }
    }

    /// Wait a few seconds so the user can switch to the Home Screen first.
    func delayed(_ title: String, _ work: @escaping () -> [String: Any]) {
        run(title + "（3 秒后，先切到桌面）", {
            Thread.sleep(forTimeInterval: 3)
            return work()
        })
    }
}

struct ContentView: View {
    @StateObject private var lab = Lab()

    var body: some View {
        NavigationStack {
            List {
                Section("1 配对（只需一次）") {
                    Button("配对") { lab.pair() }.disabled(lab.busy)
                    if lab.needPin {
                        HStack {
                            TextField("配对码", text: $lab.pin).keyboardType(.numberPad)
                            Button("提交") { lab.submitPin() }
                        }
                    }
                }
                Section("2 连接与镜像") {
                    Button("连接") { lab.connect() }.disabled(lab.busy)
                    Button("挂载 DDI") { lab.mount() }.disabled(lab.busy)
                }
                Section("3 试一下") {
                    Button("截图") { lab.screenshot() }.disabled(lab.busy)
                    Button("点屏幕正中") { lab.delayed("点屏幕正中") { Bridge.tap(0.5, 0.5) } }.disabled(lab.busy)
                    Button("向上滑") { lab.delayed("向上滑") { Bridge.drag(0.5, 0.75, 0.5, 0.3) } }.disabled(lab.busy)
                    Button("按 Home") { lab.delayed("按 Home") { Bridge.button("home") } }.disabled(lab.busy)
                    Button("输入 hello") { lab.delayed("输入 hello") { Bridge.type("hello") } }.disabled(lab.busy)
                }
                if let shot = lab.shot {
                    Section("截图") {
                        Image(uiImage: shot).resizable().scaledToFit().frame(maxHeight: 360)
                    }
                }
                Section("记录") {
                    ForEach(Array(lab.log.enumerated()), id: \.offset) { _, line in
                        Text(line).font(.footnote.monospaced()).textSelection(.enabled)
                    }
                }
            }
            .navigationTitle("Muse Gadget")
        }
    }
}
