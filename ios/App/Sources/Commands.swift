import Foundation
import UIKit

/// The commands Muse sees on this iPhone, named like the hub's Android gadget
/// (screen.capture, input.touch, input.keyboard, clipboard.*), run through the
/// Rust bridge: DVT screenshot and HID touch/keys over the phone's own
/// developer services.
@MainActor
enum Commands {
    static var specs: [String: Any] { baseSpecs.merging(moreSpecs) { a, _ in a }.merging(Messages.specs) { a, _ in a } }

    static let baseSpecs: [String: Any] = [
        "screen.capture": [
            "description": "Screenshot of the whole iPhone screen as a JPEG. Returns width/height in image pixels; input.touch takes the same pixels. Uploaded to gadget-data/iphone-screen.jpg; image_base64 is included when small enough.",
            "required": [String: Any](),
            "optional": [
                "max_width": ["type": "integer", "description": "Max image width in pixels. Default 720."],
                "quality": ["type": "integer", "description": "JPEG quality 10-95. Default 60."],
                "inline": ["type": "boolean", "description": "Include image_base64 in the reply (default true)."],
            ],
            "timeout_ms": 30000,
        ],
        "input.touch": [
            "description": "Touch the screen: tap (default), double, long, swipe, drag. drag presses and holds still at x/y (hold_ms), moves to end_x/end_y, holds there (end_hold_ms) and lifts: use it to move a home screen icon (in edit mode; hold over another icon about 1 s to make a folder), a slider or a list row. swipe moves at once (scrolls). x/y (and end_x/end_y) are pixels of the last screen.capture image, or fractions 0-1 with unit=fraction.",
            "required": [String: Any](),
            "optional": [
                "action": ["type": "string", "description": "tap / double / long / swipe / drag."],
                "hold_ms": ["type": "integer", "description": "drag: hold still before moving. Default 600 (enough to pick up an icon in edit mode); 1200 picks one up from the normal home screen."],
                "end_hold_ms": ["type": "integer", "description": "drag: hold at the end before lifting. Default 1000 (makes a folder over another icon)."],
                "x": ["type": "number", "description": "X."],
                "y": ["type": "number", "description": "Y."],
                "end_x": ["type": "number", "description": "swipe end X."],
                "end_y": ["type": "number", "description": "swipe end Y."],
                "direction": ["type": "string", "description": "swipe without coordinates: up / down / left / right (scrolls the content that way)."],
                "duration_ms": ["type": "integer", "description": "swipe or long length, or the move part of a drag. Defaults: swipe 400, long 800, drag 800."],
                "unit": ["type": "string", "description": "pixels (default) or fraction."],
                "via": ["type": "string", "description": "auto (default: WebDriverAgent when it is running, else the CoreDevice HID path) or hid."],
            ],
            "timeout_ms": 30000,
        ],
        "input.hid_config": [
            "description": "Read or change how the CoreDevice HID path opens its auth gate (for probing a new iOS): settle_ms (wait after starting the screen stream), keep_stream (keep the stream up between gestures), idle_close_ms (close a kept stream this long after the last gesture; 0 = never), max_age_s (start a fresh stream when the kept one is older), device_type / framework_version / os_version (the host the stream claims to be). No params just reads them.",
            "required": [String: Any](),
            "optional": [
                "settle_ms": ["type": "integer", "description": "Default 600."],
                "keep_stream": ["type": "boolean", "description": "Default true."],
                "idle_close_ms": ["type": "integer", "description": "Default 15000. While the stream is up the phone treats it as screen sharing (power, and it can take the microphone and camera from other apps)."],
                "max_age_s": ["type": "integer", "description": "Default 0 (never). A kept stream older than this is replaced; RTCP receiver reports keep it honoured, so this is a backstop."],
                "device_type": ["type": "string", "description": "Default Mac17,7."],
                "framework_version": ["type": "string", "description": "Default 2205.3.1."],
                "os_version": ["type": "string", "description": "Default 25F71."],
            ],
            "timeout_ms": 15000,
        ],
        "input.keyboard": [
            "description": "Type text into the focused field (any language; pasted when this app is in front, otherwise typed through this app's own XCTest automation, so the input method never changes it; the first time takes up to a minute and the phone shows Automation Running) or press keys: home, enter, backspace, delete, tab, space, esc, up, down, left, right, paste, select_all, lock, volume-up, volume-down.",
            "required": [String: Any](),
            "optional": [
                "text": ["type": "string", "description": "Text to type."],
                "method": ["type": "string", "description": "paste (default) or keys (ASCII key by key, for fields that block paste). iOS lets the app use the clipboard only while it is in front, so when another app is in front ASCII text goes key by key on its own and other text is typed by WebDriverAgent, started on demand when installed."],
                "keys": ["type": "string", "description": "Key names in order, separated by commas (\"select_all, backspace\")."],
            ],
        "input.xctest": [
            "description": "This app's own XCTest automation, which types Chinese and emoji while another app is in front (no WebDriverAgent). action: status (default), start (turn automation on now; iOS shows Automation Running and may ask the owner for the passcode once after a restart) or stop (end it and its banner). idle_close_s closes it after that many idle seconds (0 = never, the default). Answers state, detail and hint (what the owner should do).",
            "required": [String: Any](),
            "optional": [
                "action": ["type": "string", "description": "status / start / stop."],
                "idle_close_s": ["type": "integer", "description": "Close after this many idle seconds; 0 = never."],
            ],
            "timeout_ms": 150000,
        ],
            "timeout_ms": 150000,
        ],
        "clipboard.set": [
            "description": "Put text on the iPhone clipboard.",
            "required": ["text": ["type": "string", "description": "Text."]],
            "optional": [String: Any](),
            "timeout_ms": 10000,
        ],
        "clipboard.get": [
            "description": "Read the iPhone clipboard text (iOS may ask the user to allow pasting).",
            "required": [String: Any](),
            "optional": [String: Any](),
            "timeout_ms": 10000,
        ],
        "device.health": [
            "description": "Status: developer services connected, Developer Disk Image, screen size, last error, accounts on this iPhone and who controls touch and keys (with several), recent_messages (sends between accounts: who, when, ok; no text).",
            "required": [String: Any](),
            "optional": [String: Any](),
            "timeout_ms": 15000,
        ],
        "device.guide": [
            "description": "How to operate this iPhone.",
            "required": [String: Any](),
            "optional": [String: Any](),
            "timeout_ms": 5000,
        ],
    ]

    static let guide = """
    # Muse Gadget iPhone

    This is the user's own iPhone, controlled through its developer services (no board, no computer).

    1. Look: `screen.capture` (JPEG; width/height in image pixels).
    2. Act: `input.touch` with x/y in those pixels (tap, double, long, swipe), or `direction` to scroll.
       Go home with `input.keyboard keys=home`. Open an app: home, swipe down on the Home Screen
       (`input.touch action=swipe direction=down` from the middle) to open search, type its name, then tap it.
    3. Type: `input.keyboard text=...` into the focused field (tap the field first). Chinese and emoji are pasted.
    4. Check: `screen.capture` again after each step; screens change.

    5. Find things: `ui.find text=...` / `ui.tree` (accessibility elements with bounds and center, through
       WebDriverAgent), then `ui.act ref=N` or `ui.act find_text=...`; `ui.wait` waits for one. Text the app
       draws itself: `screen.ocr text=...`. Pictures: `screen.find_image`.
    6. Apps: `app.list`, `app.start package=... | name=...`, `app.stop`, `app.install url=...`.
    7. Several steps in one go: `input.sequence`; react later: `trigger.start`.
    8. Also: `location.set` / `location.clear`, `device.log`, `device.info`.
    9. Several Muse accounts can be paired on this iPhone. Only one controls touch and keys at a time: an
       account that touches or types holds control until 60 s after its last action (the primary account
       takes it at once); the others are refused with the holder and the seconds left (`device.health` shows
       them). `message.send to_account=... text=...` sends a chat message to another account's Muse here
       (marked with who sent it; at most one every 5 s and 60 an hour to one account); `message.inbox` shows
       or sets the chat they land in (only your own may be set).

    Notes: each touch or key takes about a second (the phone opens a short screen session for input).
    The app must stay running in the background and the loopback VPN on. No passcode entry or unlock.
    """

    /// The last screenshot's size in image pixels (what x/y refer to).
    static var imageSize = CGSize(width: 0, height: 0)
    static var lastError = ""

    static func fail(_ text: String) -> [String: Any] {
        lastError = text
        return ["ok": false, "error": text]
    }

    static func ok(_ payload: [String: Any] = [:]) -> [String: Any] { ["ok": true, "payload": payload] }

    static func number(_ v: Any?) -> Double? {
        if let d = v as? Double { return d }
        if let i = v as? Int { return Double(i) }
        if let s = v as? String { return Double(s) }
        if let n = v as? NSNumber { return n.doubleValue }
        return nil
    }

    static func run(_ command: String, _ params: [String: Any], link: MuseLink) async -> [String: Any] {
        switch command {
        case "screen.capture": return await capture(params, link: link)
        case "input.touch": return await touch(params)
        case "input.keyboard": return await keyboard(params)
        case "input.xctest":
            if let n = number(params["idle_close_s"]) { UserDefaults.standard.set(max(0, Int(n)), forKey: XCTSession.idleKey) }
            switch params["action"] as? String ?? "status" {
            case "start":
                if let e = await XCTSession.shared.ready(.write, force: true) { var r = fail(e); r["payload"] = await XCTSession.shared.report(); return r }
            case "stop":
                await XCTSession.shared.close("Muse 要求")
            default:
                break
            }
            return ok(await XCTSession.shared.report())
        case "clipboard.set":
            guard let text = params["text"] as? String else { return fail("text is required") }
            if !(await inFront()) { return fail(backgroundPasteboard) }
            guard await writePasteboard(text) else { return fail("the clipboard did not take the text") }
            return ok(["set": true])
        case "clipboard.get":
            if !(await inFront()) { return fail(backgroundPasteboard) }
            return ok(["text": await MainActor.run { UIPasteboard.general.string } ?? ""])
        case "input.hid_config":
            var patch = params; patch.removeValue(forKey: "device")
            let data = (try? JSONSerialization.data(withJSONObject: patch)) ?? Data("{}".utf8)
            let r = await off { Bridge.hidConfig(String(decoding: data, as: UTF8.self)) }
            return bridgeError(r) ?? ok(r.filter { $0.key != "ok" })
        case "device.health":
            let r = await off { Bridge.status() }
            var p: [String: Any] = ["connected": (r["ok"] as? Bool) == true,
                                    "ddi_mounted": (r["ddi_mounted"] as? Bool) == true,
                                    "missing_services": r["missing"] ?? [],
                                    "tunnel_reopened": r["reopened"] ?? false,
                                    "locked": r["locked"] ?? NSNull(),
                                    "hid_stream": r["hid_stream"] ?? false,
                                    // The services answering is proof the loopback route works, whatever the
                                    // interface list says (LocalDevVPN may not show as 10.7.0.2); the raw read
                                    // stays in vpn_interface.
                                    "vpn": (r["ok"] as? Bool) == true ? "on" : LoopbackVPN.describe(LoopbackVPN.state()),
                                    "vpn_interface": LoopbackVPN.describe(LoopbackVPN.state()),
                                    "image_width": Int(imageSize.width), "image_height": Int(imageSize.height),
                                    "app_state": UIApplication.shared.applicationState == .active ? "foreground" : "background"]
            if let e = r["error"] as? String { p["error"] = e }
            if !lastError.isEmpty { p["last_error"] = lastError }
            p["wda"] = await wdaAlive() ? "running" : ((Bridge.wdaState()["state"] as? String) ?? "none")
            p["xctest"] = await XCTSession.shared.report()
            let hs = await off { Bridge.hidSurfaces() }
            p["hid"] = (hs["ok"] as? Bool) == true ? ["touchscreen": hs["touchscreen"] ?? NSNull(), "surfaces": hs["surfaces"] ?? []] as [String: Any] : ["error": hs["error"] ?? "unknown"]
            p["relay"] = MuseServerHosts.relay
            p["keep_alive"] = KeepAlive.shared.alive
            p["keep_alive_sound"] = KeepAlive.shared.running
            p["location_keepalive"] = KeepAlive.shared.locationKeep
            p["background_events"] = Array(KeepAlive.shared.events.suffix(12))
            if let account = AccountContext.current { p["account"] = account }
            if let accounts = Accounts.shared.health() { p["accounts"] = accounts }
            p["recent_messages"] = ChatLog.shared.recent(ChatLog.healthCount, text: false)
            return ok(p)
        case "message.send": return await Messages.send(params)
        case "message.inbox": return Messages.inboxCommand(params)
        default:
            return await runMore(command, params, link: link)
        }
    }

    /// Run a blocking bridge call off the main actor.
    static func off(_ work: @escaping @Sendable () -> [String: Any]) async -> [String: Any] {
        await Task.detached(priority: .userInitiated) { work() }.value
    }

    static func bridgeError(_ r: [String: Any]) -> [String: Any]? {
        (r["ok"] as? Bool) == true ? nil : fail((r["error"] as? String) ?? "failed")
    }

    // MARK: screen

    static func capture(_ params: [String: Any], link: MuseLink) async -> [String: Any] {
        let url = Bridge.supportDir.appendingPathComponent("muse-screen.png")
        let r = await off { Bridge.screenshot(to: url) }
        if let e = bridgeError(r) { return e }
        guard let image = UIImage(contentsOfFile: url.path), let cg = image.cgImage else {
            return fail("screenshot could not be read")
        }
        let maxWidth = max(160, min(Int(number(params["max_width"]) ?? 720), 2000))
        let quality = max(10, min(Int(number(params["quality"]) ?? 60), 95))
        let srcW = CGFloat(cg.width), srcH = CGFloat(cg.height)
        let scale = min(1, CGFloat(maxWidth) / srcW)
        let size = CGSize(width: (srcW * scale).rounded(), height: (srcH * scale).rounded())
        let format = UIGraphicsImageRendererFormat()
        format.scale = 1
        let jpeg = UIGraphicsImageRenderer(size: size, format: format).jpegData(withCompressionQuality: CGFloat(quality) / 100) { _ in
            UIImage(cgImage: cg).draw(in: CGRect(origin: .zero, size: size))
        }
        imageSize = size
        var payload: [String: Any] = ["width": Int(size.width), "height": Int(size.height), "format": "jpeg",
                                      "screen_width": Int(srcW), "screen_height": Int(srcH), "bytes": jpeg.count]
        let path = "gadget-data/iphone-screen.jpg"
        if await link.uploadFile(path: path, data: jpeg, filename: "iphone-screen.jpg", mimeType: "image/jpeg") {
            payload["path"] = path
        }
        if (params["inline"] as? Bool) ?? true, jpeg.count <= 170_000 {
            payload["image_base64"] = jpeg.base64EncodedString()
        }
        return ok(payload)
    }

    // MARK: touch

    /// A point in 0...1 of the screen, from image pixels (or fractions).
    static func unit(_ x: Double, _ y: Double, fraction: Bool) -> (Double, Double)? {
        if fraction { return (x, y) }
        guard imageSize.width > 0, imageSize.height > 0 else { return nil }
        return (x / Double(imageSize.width), y / Double(imageSize.height))
    }

    static func touch(_ params: [String: Any]) async -> [String: Any] {
        let action = (params["action"] as? String ?? "tap").lowercased()
        let fraction = (params["unit"] as? String)?.lowercased() == "fraction"
        if action == "swipe", params["x"] == nil, let dir = (params["direction"] as? String)?.lowercased() {
            // Content moves the way it says: "up" drags the finger up (shows what is below).
            let (x1, y1, x2, y2): (Double, Double, Double, Double)
            switch dir {
            case "up": (x1, y1, x2, y2) = (0.5, 0.75, 0.5, 0.3)
            case "down": (x1, y1, x2, y2) = (0.5, 0.3, 0.5, 0.75)
            case "left": (x1, y1, x2, y2) = (0.85, 0.5, 0.15, 0.5)
            case "right": (x1, y1, x2, y2) = (0.15, 0.5, 0.85, 0.5)
            default: return fail("direction must be up, down, left or right")
            }
            let ms = UInt32(number(params["duration_ms"]) ?? 400)
            if params["via"] as? String != "hid", let w = await wdaTouch("swipe", x1, y1, x2, y2, ms: Int(ms)) {
                return (w["ok"] as? Bool) == true ? ok(["swiped": dir, "via": "wda"]) : w
            }
            let r = await off { Bridge.drag(x1, y1, x2, y2, ms: ms) }
            return bridgeError(r) ?? ok(["swiped": dir])
        }
        guard let x = number(params["x"]), let y = number(params["y"]) else { return fail("x and y are required") }
        guard let (ux, uy) = unit(x, y, fraction: fraction) else {
            return fail("call screen.capture first (x/y are its image pixels), or pass unit=fraction")
        }
        // WebDriverAgent, when it is running, synthesizes touches through XCTest
        // (works where the CoreDevice HID path is gated, e.g. iOS 27.2).
        if params["via"] as? String != "hid" {
            var ex: Double? = nil, ey: Double? = nil
            if let a = number(params["end_x"]), let b = number(params["end_y"]), let (c, d) = unit(a, b, fraction: fraction) { ex = c; ey = d }
            let defMs = action == "long" ? 800 : (action == "drag" ? 800 : 400)
            if let r = await wdaTouch(action, ux, uy, ex, ey, ms: Int(number(params["duration_ms"]) ?? Double(defMs))) {
                if (r["ok"] as? Bool) != true { return r }
                return ok(["tapped": [x, y], "action": action, "via": "wda"])
            }
        }
        switch action {
        case "tap":
            let r = await off { Bridge.tap(ux, uy) }
            return bridgeError(r) ?? ok(["tapped": [x, y], "surface": r["surface"] ?? NSNull()])
        case "double":
            let r1 = await off { Bridge.tap(ux, uy) }
            if let e = bridgeError(r1) { return e }
            let r2 = await off { Bridge.tap(ux, uy) }
            return bridgeError(r2) ?? ok(["double_tapped": [x, y]])
        case "long":
            let ms = UInt32(number(params["duration_ms"]) ?? 800)
            let r = await off { Bridge.drag(ux, uy, ux, uy, ms: ms) }
            return bridgeError(r) ?? ok(["long_pressed": [x, y]])
        case "drag":
            guard let ex = number(params["end_x"]), let ey = number(params["end_y"]),
                  let (uex, uey) = unit(ex, ey, fraction: fraction) else { return fail("end_x and end_y are required") }
            let moveMs = UInt32(number(params["duration_ms"]) ?? 800)
            let holdMs = UInt32(number(params["hold_ms"]) ?? 600)
            let endMs = UInt32(number(params["end_hold_ms"]) ?? 1000)
            let r = await off { Bridge.holdDrag(ux, uy, uex, uey, moveMs: moveMs, holdMs: holdMs, endMs: endMs) }
            return bridgeError(r) ?? ok(["dragged": [x, y, ex, ey], "hold_ms": Int(holdMs), "end_hold_ms": Int(endMs)])
        case "swipe":
            guard let ex = number(params["end_x"]), let ey = number(params["end_y"]),
                  let (uex, uey) = unit(ex, ey, fraction: fraction) else { return fail("end_x and end_y are required") }
            let ms = UInt32(number(params["duration_ms"]) ?? (action == "drag" ? 1200 : 400))
            let r = await off { Bridge.drag(ux, uy, uex, uey, ms: ms) }
            return bridgeError(r) ?? ok(["swiped": [x, y, ex, ey], "surface": r["surface"] ?? NSNull()])
        default:
            return fail("action must be tap, double, long, swipe or drag")
        }
    }

    // MARK: keyboard

    static let buttons: Set<String> = ["home", "lock", "power", "volume-up", "volume-down", "mute", "siri"]

    static let backgroundPasteboard = "Muse Gadget 在后台时 iOS 不让它读写剪贴板（系统限制）"

    /// Whether this app is the one in front (only then may it use the clipboard).
    static func inFront() async -> Bool {
        await MainActor.run { UIApplication.shared.applicationState == .active }
    }

    private static var savedPasteboard: String?

    /// Write the clipboard and check it took (its change count moves); keepOld
    /// remembers what it held for restorePasteboard.
    static func writePasteboard(_ text: String, keepOld: Bool = false) async -> Bool {
        await MainActor.run {
            let pb = UIPasteboard.general
            if keepOld { savedPasteboard = pb.string }
            let before = pb.changeCount
            pb.string = text
            return pb.changeCount != before && pb.string == text
        }
    }

    static func restorePasteboard() async {
        await MainActor.run {
            if let s = savedPasteboard { UIPasteboard.general.string = s }
            savedPasteboard = nil
        }
    }

    static func keyboard(_ params: [String: Any]) async -> [String: Any] {
        var done: [String] = []
        var note = ""
        var extra: [String: Any] = [:]
        if let text = params["text"] as? String, !text.isEmpty {
            if params["via"] as? String != "hid", let r = await wdaType(text) {
                if (r["ok"] as? Bool) != true { return r }
                done.append("typed_wda")
            } else if params["method"] as? String == "keys" {
                // Key by key (ASCII only). Letters go through the active input
                // method, so a Chinese keyboard turns them into pinyin candidates.
                let r = await off { Bridge.type(text) }
                if let e = bridgeError(r) { return e }
                done.append("typed")
            } else if await inFront(), await writePasteboard(text, keepOld: true) {
                // Paste (any language, not touched by the input method), then put
                // back what the pasteboard held, as Pinky does.
                let r = await off { Bridge.key("paste") }
                try? await Task.sleep(nanoseconds: 500_000_000)
                await restorePasteboard()
                if let e = bridgeError(r) { return e }
                done.append("pasted")
            } else {
                // Another app is in front, so the clipboard is closed to us.
                var why = ""
                var handled = false
                let ascii = text.unicodeScalars.allSatisfy({ $0.isASCII })
                // This app's own XCTest: any language, the input method bypassed. Plain
                // ASCII uses it only when automation is already on; otherwise HID keys
                // type it without turning automation (and its banner) on.
                var useXCT = false
                if params["via"] as? String != "hid" {
                    useXCT = ascii ? await XCTSession.shared.writing : true
                }
                if useXCT {
                    switch await XCTSession.shared.type(text) {
                    case .typed(let verified):
                        done.append("typed_xctest")
                        handled = true
                        if verified == false { note = "已发送，但读回输入框没看到这段文字：请截图确认输入框是否选中" }
                        if let verified { extra["verified"] = verified }
                    case .unknown(let e):
                        // Sent and unanswered: it may be in already, so nothing else types it again.
                        return ok(["done": done + ["typed_xctest_unconfirmed"], "verified": NSNull(),
                                   "note": "已发出但手机没及时回应，可能已经打进去了；为免重复没有再发，请截图确认（\(e)）"])
                    case .failed(let e):
                        why = e
                    }
                }
                if !handled {
                    if ascii {
                        // ASCII goes key by key over HID.
                        let r = await off { Bridge.type(text) }
                        if let e = bridgeError(r) { return e }
                        done.append("typed_keys")
                        do {
                            note = "按键逐个输入\(why.isEmpty ? "" : "（XCTest 不可用：\(why)）")；中文输入法下字母会变成拼音候选，要先切到英文键盘"
                        }
                    } else if params["via"] as? String != "hid", await wdaRunner() != nil {
                        // Last resort for Chinese / emoji: an installed WebDriverAgent.
                        if let e = await ensureWDA() { return fail("中文打字失败。XCTest：\(why)；WebDriverAgent：\(e)") }
                        guard let r = await wdaType(text) else { return fail("WebDriverAgent started but did not answer; try again") }
                        if (r["ok"] as? Bool) != true { return r }
                        done.append("typed_wda")
                    } else {
                        return fail(why.isEmpty ? "via=hid 只能逐键打 ASCII，中文和 emoji 要用 XCTest" : "中文打字没开成：\(why)")
                    }
                }
            }
        }
        var keys: [String] = []
        if let k = params["keys"] as? String {
            keys = k.split(separator: ",").map { $0.trimmingCharacters(in: .whitespaces).lowercased() }.filter { !$0.isEmpty }
        } else if let list = params["keys"] as? [String] {
            keys = list.map { $0.lowercased() }
        }
        for key in keys {
            let name = key == "back" ? "esc" : key
            let isButton = buttons.contains(name)
            let r = await off { isButton ? Bridge.button(name) : Bridge.key(name) }
            if let e = bridgeError(r) { return e }
            done.append(name)
        }
        if done.isEmpty { return fail("give text or keys") }
        extra["done"] = done
        if !note.isEmpty { extra["note"] = note }
        return ok(extra)
    }
}
