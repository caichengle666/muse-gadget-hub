import Foundation
import UIKit

/// A real JSON true / false: JSONSerialization gives an NSNumber backed by CFBoolean
/// for those, and a plain NSNumber for 1 / 0, which `as? Bool` would also accept.
/// nil for anything else (1, 0, "true").
func jsonBool(_ v: Any?) -> Bool? {
    guard let v, !(v is NSNull) else { return nil }
    if let n = v as? NSNumber { return CFGetTypeID(n) == CFBooleanGetTypeID() ? n.boolValue : nil }
    return nil
}

func isJSONBool(_ v: Any?) -> Bool { jsonBool(v) != nil }

/// The commands Muse sees on this iPhone, named like the hub's Android gadget
/// (screen.capture, input.touch, input.keyboard, clipboard.*), run through the
/// Rust bridge: DVT screenshot and HID touch/keys over the phone's own
/// developer services.
@MainActor
enum Commands {
    static var specs: [String: Any] {
        let all = baseSpecs.merging(moreSpecs) { a, _ in a }.merging(Messages.specs) { a, _ in a }
            .merging(agentSpecs) { a, _ in a }.merging(MediaCommands.specs) { a, _ in a }
        return withForce(patchSpecs(all))
    }

    static let forceSpec: [String: Any] = [
        "type": "boolean",
        "description": "Run even while someone is using the \(thisDevice) (human_input.active). Only when the user asked for it.",
    ]

    /// Every action command takes force (the human_input check is in ActionOutcome.wrap).
    static func withForce(_ all: [String: Any]) -> [String: Any] {
        var out = all
        for name in Accounts.actions {
            guard var spec = out[name] as? [String: Any] else { continue }
            var optional = spec["optional"] as? [String: Any] ?? [:]
            optional["force"] = forceSpec
            spec["optional"] = optional
            out[name] = spec
        }
        return out
    }

    static let baseSpecs: [String: Any] = [
        "screen.capture": [
            "description": "Screenshot of the whole \(thisDevice) screen as a JPEG, upright the way the app in front is turned (landscape comes out wider than tall), with a coordinate grid drawn on it by default (grid=off for a clean picture). Returns width/height in image pixels; input.touch takes the same pixels, and the grid labels are those pixels; ui.* bounds and centers are in them too. Also orientation (portrait / landscape_right / landscape_left / portrait_upside_down), orientation_source, rotated (degrees the raw framebuffer was turned), screen_points (the screen in points that way up) and touch_rotation. Uploaded to gadget-data/iphone-screen.jpg; image_base64 is included when small enough.",
            "required": [String: Any](),
            "optional": ([
                "max_width": ["type": "integer", "description": "Max image width in pixels. Default 720."],
                "quality": ["type": "integer", "description": "JPEG quality 10-95. Default 60."],
                "inline": ["type": "boolean", "description": "Include image_base64 in the reply (default true)."],
                "skip_same": ["type": "boolean", "description": "When the screen is exactly the same as the last capture, reply unchanged=true with no image (for polling or a live preview). Default false."],
            ] as [String: Any]).merging(ShotGrid.specs) { a, _ in a },
            "timeout_ms": 30000,
        ],
        "input.touch": [
            "description": "Touch the screen: tap (default), double, long, swipe, drag, pinch, drag_collect, multi. drag presses and holds still at x/y (hold_ms), moves to end_x/end_y, holds there (end_hold_ms) and lifts: use it to move a home screen icon (in edit mode; hold over another icon about 1 s to make a folder), a slider or a list row. swipe up/down moves and rests 120 ms before lifting, so a list scrolls by the distance moved; a sideways swipe (direction left/right, or mostly horizontal) is a quick 180 ms flick that turns a page. fling=true/false overrides. pinch: two fingers around x/y, scale >1 zooms in, <1 zooms out. drag_collect: hold the icon at x/y, a second finger taps each of taps [[x, y], ...] to stack them, then all go to end_x/end_y (home screen multi-select). multi: fingers = [[{x, y, t_ms}, ...], ...], one list per finger, up to 5 down at once. x/y (and end_x/end_y, taps, fingers) are pixels of the last screen.capture image, or fractions 0-1 with unit=fraction (of the upright screen, in portrait and landscape alike). If the screen turned since that capture, pixel touches are refused with reason orientation_changed: capture again.",
            "required": [String: Any](),
            "optional": [
                "action": ["type": "string", "description": "tap / double / long / swipe / drag / pinch / drag_collect / multi."],
                "scale": ["type": "number", "description": "pinch: end distance / start distance. Default 2 (zoom in); 0.5 zooms out."],
                "scale_factor": ["type": "number", "description": "pinch: same as scale (the name Android uses, where scale is screen.capture's)."],
                "distance": ["type": "number", "description": "pinch: start distance between the fingers in pixels."],
                "taps": ["type": "array", "description": "drag_collect: the other icons to add, [[x, y], ...]."],
                "fingers": ["type": "array", "description": "multi: one list of points {x, y, t_ms} per finger; t_ms counts from the start; a finger touches from its first point to its last."],
                "gap_ms": ["type": "integer", "description": "double: time between the two taps. Default 80."],
                "fling": ["type": "boolean", "description": "swipe: lift while still moving (momentum). Default true for sideways swipes (page turns), false for up/down."],
                "hold_ms": ["type": "integer", "description": "drag: hold still before moving. Default 600 (enough to pick up an icon in edit mode); 1200 picks one up from the normal home screen. A floating button (AssistiveTouch): 0, since a hold is read as its long press."],
                "end_hold_ms": ["type": "integer", "description": "drag: hold at the end before lifting. Default 1000 (makes a folder over another icon)."],
                "x": ["type": "number", "description": "X."],
                "y": ["type": "number", "description": "Y."],
                "end_x": ["type": "number", "description": "swipe end X."],
                "end_y": ["type": "number", "description": "swipe end Y."],
                "direction": ["type": "string", "description": "swipe without coordinates: up / down / left / right (scrolls the content that way)."],
                "duration_ms": ["type": "integer", "description": "swipe or long length, or the move part of a drag. Defaults: swipe 400 (sideways 180), long 800, drag 800."],
                "unit": ["type": "string", "description": "pixels (default) or fraction."],
                "via": ["type": "string", "description": "auto (default: this app's XCTest when automation is on, or always below iOS 27, where it starts by itself; else WebDriverAgent when it is running, else the CoreDevice HID path), xctest, wda or hid."],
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
            "description": "Type text into the focused field (any language) or press keys. Text is pasted when this app is in front; otherwise typed through this app's own XCTest automation, so the input method never changes it (the first time takes up to a minute and the \(thisDevice) shows Automation Running). Typing never waits long: when XCTest does not answer within seconds the call returns an error (reason typing_timeout / busy / partial / field_dropped_focus) instead of hanging, and nothing is typed a second time. Keys: home, enter, backspace, delete, tab, space, esc, up, down, left, right, paste, select_all, lock, volume-up, volume-down.",
            "required": [String: Any](),
            "optional": [
                "text": ["type": "string", "description": "Text to type."],
                "method": ["type": "string", "description": "paste (default) or keys (ASCII key by key over the hardware keyboard, for fields that block paste; a Chinese input method turns letters into pinyin)."],
                "keys": ["type": "string", "description": "Key names in order, separated by commas (\"select_all, backspace\"). Media keys: volume_up, volume_down, mute, play_pause, next_track, prev_track, media_stop. wake: light a dark, locked screen (never unlocks)."],
                "cps": ["type": "integer", "description": "XCTest typing speed in characters per second after the first one (1-60). Default 12; lower it for apps that drop characters."],
                "slow": ["type": "boolean", "description": "Type the first character alone and slowly, pause 0.5 s, then the rest (default true; some fields skip characters right after focusing)."],
                "soft_keys": ["type": "boolean", "description": "When the field loses focus while typing ASCII (the keyboard went away), tap the on-screen keyboard's keys instead (default true). Never presses Return/Send."],
                "via": ["type": "string", "description": "auto (default) or hid (hardware keys only, ASCII)."],
            ],
            "timeout_ms": 90000,
        ],
        "input.xctest": [
            "description": "This app's own XCTest automation, which types Chinese and emoji while another app is in front (no WebDriverAgent). action: status (default), start (turn automation on now; iOS shows Automation Running and may ask the owner for the passcode once after a restart) or stop (end it and its banner). It stops by itself after idle_close_s idle seconds (default 90; 0 = never; the banner goes away); on 27+ touches and ASCII typing then go HID, and the next command that needs XCTest (Chinese typing, ui.tree / ui.find / ui.act / ui.windows) reopens it first and answers automation_reopened=true with reopen_ms. If the reopen fails that command answers ok=false, nothing sent, reason xctest_unavailable (or automation_needs_user when iOS waits for the owner's passcode) with hint. Answers automation_state (on / off / idle_stopped), idle_s, and after an idle stop idle_stopped_s_ago and note. Answers state, detail and hint (what the owner should do), ui_access / xctest_authorized (whether testmanagerd answers this app's UI requests), authorize (testmanagerd service, its authorize reply, the RSD testmanagerd names), runner (the XCTest daemon session as the app sees it), event_path, and geometry (orientation, orientation_source, orientation_via, raw_shot, shot_delivered, screen_points, portrait_points, screen_scale, touch_rotation). xct_path: modern (iOS/iPadOS 27+, the in-process runner as device-tested on iOS 27) or legacy (below 27). signing (get_task_allow, profile_type, team_name) and build (commit) on every system. Legacy only: runner_mode / runner_mode_in_use (inprocess or test_host), relaunched, test_host (the app as its own UI test host: scheduled, running, IDE-side stage and error), stage1, and settings (runner_mode / host_config / host_ctrl_caps: pending = saved, in_use = this process; relaunch_needed). On 27+ runner_mode, auto_relaunch, host_config, host_ctrl_caps and action=relaunch answer ok=false reason not_applicable_ios27 and change nothing. diagnostics=true also reads the runner session object (runner; 27+ does not read it otherwise).",
            "required": [String: Any](),
            "optional": [
                "action": ["type": "string", "description": "status / start / stop / check (ask testmanagerd now whether it lets this app drive the screen: ui_access ok / denied / silent) / relaunch (below 27 only: launch this app again through the developer services, as its own UI test host, or as a plain app when runner_mode is inprocess; it is closed and comes back by itself in about 30 s)."],
                "runner_mode": ["type": "string", "description": "Below iOS 27 only: how the app becomes a UI test runner: auto (default: test_host, relaunch as test host when testmanagerd refuses), inprocess (XCTest inside the app) or test_host (XCTest's own driver runs the app's MuseGadgetRunner test bundle). Saved; takes effect after action=relaunch (or reopening the app), also for inprocess. Kept."],
                "auto_relaunch": ["type": "boolean", "description": "Below iOS 27 only: in auto mode, let the app relaunch itself as a test host when testmanagerd refuses (default true; at most once per 10 minutes). Kept."],
                "host_config": ["type": "string", "description": "Below iOS 27, test_host only: ide (default: the test configuration comes from the developer-services side) or local (built in the app). Saved; takes effect after action=relaunch."],
                "host_ctrl_caps": ["type": "boolean", "description": "Below iOS 27, test_host only: send Xcode's IDE capabilities on testmanagerd's control session too (default false). Saved; takes effect after action=relaunch."],
                "event_path": ["type": "string", "description": "How XCTest events go out: auto (default: in-process synthesizeWithError:, the daemon when that refuses), direct or daemon. Kept. Below iOS 27 only: 27+ always uses auto (as device-tested)."],
                "idle_close_s": ["type": "integer", "description": "Stop after this many idle seconds (default 90); 0 = never."],
                "orientation": ["type": "string", "description": "Which way up the screen is: auto (default: testmanagerd, SpringBoard services, the screenshot's shape, gravity, in that order) or pin portrait / landscape_right (home button or bottom edge on the right) / landscape_left / portrait_upside_down, only when auto reads it wrong. Kept until set back to auto."],
                "touch_rotation": ["type": "string", "description": "How a landscape / upside-down touch reaches XCTest: portrait (turned into portrait points here, record orientation 1; the default on every system: device-proven on iOS 27, and on iPadOS 26.7.3 record put landscape taps where the same numbers lie as portrait points) or record (UI points plus the orientation in the record). auto = back to the default. Kept."],
            ],
            "timeout_ms": 150000,
        ],
        "clipboard.set": [
            "description": "Put text on the \(thisDevice) clipboard.",
            "required": ["text": ["type": "string", "description": "Text."]],
            "optional": [String: Any](),
            "timeout_ms": 10000,
        ],
        "clipboard.get": [
            "description": "Read the \(thisDevice) clipboard text (iOS may ask the user to allow pasting).",
            "required": [String: Any](),
            "optional": [String: Any](),
            "timeout_ms": 10000,
        ],
        "device.health": [
            "description": "Status: developer services connected, Developer Disk Image, screen size, last error, accounts on this \(thisDevice) and who controls touch and keys (with several), human_input {active, last_input_age_ms, source: the signals this \(thisDevice) can see (no global touch on iOS)}, recent_messages (sends between accounts: who, when, ok; no text), control_ready (touch and ui.* usable now: developer services connected and DDI mounted) with control_reason when false, ddi_source (where 挂载 downloads the image: auto/github/jsdelivr/fastly/gcore/custom), ddi_method (the planned method: personalized on 27+ and below 26.4, cryptex on 26.4–26.x), ddi_mounted_method (what is really mounted now: personalized / cryptex / none / unknown), ddi_files_missing, build {commit, date, run_id, variant (standard / ios27), plugin_present}, signing {summary, get_task_allow, profile_type (development / ad-hoc / enterprise / app-store / none), team_name, certificate, certificate_kind (development / distribution), profile_name, free_apple_id_profile, bundle_id; without get-task-allow testmanagerd refuses UI testing: XCTDaemonErrorDomain 41}, service_names + service_count (the developer services offered, only when some are missing), version_info {current, prerelease, latest_release, channel, auto_update_enabled, auto_update_off_by}.",
            "required": [String: Any](),
            "optional": [String: Any](),
            "timeout_ms": 15000,
        ],
        "device.guide": [
            "description": "How to operate this iPhone/iPad.",
            "required": [String: Any](),
            "optional": [String: Any](),
            "timeout_ms": 5000,
        ],
    ]

    static let guide = """
    # Muse Gadget iPhone/iPad

    The user's own iPhone/iPad via its developer services (no computer).

    1. Look: `screen.capture` (JPEG; width/height in image pixels).
    2. Act: `input.touch` x/y in those pixels: tap, double, long, swipe, drag, pinch, drag_collect
       (multi-select), multi (5 fingers); `direction` scrolls.
       Home: `input.keyboard keys=home`. Taps return `hit` (`empty` = nothing);
       direction swipes `moved`.
    3. Type: `input.keyboard text=...` into the focused field (tap it first). Chinese and emoji use
       XCTest automation (self-starting; automation_needs_user: owner unlocks).
    4. Check: `screen.capture` after each step. Any orientation: touch the upright picture's
       pixels; recapture after a turn.
    5. Find: `ui.find text=...` / `ui.tree`, then `ui.act ref=N` or `ui.act find_text=...`; `ui.wait`; `ui.scroll_to`.
       Drawn text: `screen.ocr text=...`. Pictures: `screen.find_image`.
    6. Apps: `app.list`, `app.start package=... | name=...`, `app.stop`, `app.install url=...`.
       App Switcher: `ui.app_switcher` (`open=<bundle>` taps a card). Control Center: slow swipe down
       from the top-right corner, wait 1 s, then read.
    7. Steps in one go: `input.sequence` (incl. launch, act); react later: `trigger.start`.
    8. Also: `location.*`, `device.*` (log, info, keep_awake, selftest, wait_auth).
    9. Several Muse accounts may pair. One controls touch/keys at a time, until 60 s after its last
       action (primary takes it now); others are refused with the holder (`device.health`).
       `message.send to_account=... text=...` chats to another account's Muse; `message.inbox`.
    10. Actions answer `outcome`: done (confirmed/sent), not_sent (nothing happened: guard, busy,
       ref_stale, human_interference), unknown (may have happened: capture before retrying; never
       repeated by itself). input.sequence stops at the first step not done.
    11. Someone using the device (touch, unlock) refuses actions for 3 s with human_interference
       (`notices`). Wait; `force=true` only if the user asks.

    Keep the app running, loopback VPN on. No unlock.
    """

    /// The last screenshot's size in image pixels (what x/y refer to).
    static var imageSize = CGSize(width: 0, height: 0)
    /// The interface orientation that picture was taken in (0 = not from a capture).
    static var imageOrientation = 0
    static var lastError = ""

    static func fail(_ text: String) -> [String: Any] {
        lastError = text
        return ["ok": false, "error": text]
    }

    static func ok(_ payload: [String: Any] = [:]) -> [String: Any] { ["ok": true, "payload": payload] }

    /// device.health version_info, the keys every platform has (musegadget/autoupdate.py
    /// version_info). The app has no auto-updater, so no latest release is known here.
    static func versionInfo() -> [String: Any] {
        let v = (Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String) ?? ""
        let pre = v.range(of: "[A-Za-z]", options: .regularExpression) != nil
        return ["current": v, "prerelease": pre, "latest_release": NSNull(), "channel": pre ? "prerelease" : "release",
                "auto_update_enabled": false, "auto_update_off_by": "the app updates itself (no daemon auto-update here)"]
    }

    /// A refusal by the owner's rules (拦截规则).
    static func guardFail(_ why: String) -> [String: Any] {
        var r = fail(why)
        r["reason"] = "guard"
        return r
    }

    /// Keys that only leave or switch off the app in front: allowed into a blocked app.
    static let escapeKeys: Set<String> = ["home", "lock", "wake", "power", "volume-up", "volume-down", "mute",
                                          "play-pause", "next-track", "prev-track", "media-stop"]

    /// A finite number from a JSON value (or a numeric string); nil otherwise, so
    /// "inf" / "nan" fall back to the default instead of reaching a conversion.
    static func number(_ v: Any?) -> Double? {
        var d: Double?
        // JSON true/false is an NSNumber too: not a number here (Python refuses bools).
        if isJSONBool(v) { return nil }
        if let x = v as? Double { d = x }
        else if let i = v as? Int { d = Double(i) }
        else if let s = v as? String { d = Double(s) }
        else if let n = v as? NSNumber { d = n.doubleValue }
        guard let d, d.isFinite else { return nil }
        return d
    }

    /// A parameter as an Int in lo...hi, clamped while still a Double (Int(1e20),
    /// Int(.infinity) or Int(.nan) would trap). nil / not finite = the default.
    nonisolated static func clampInt(_ v: Double?, min lo: Int, max hi: Int, default d: Int) -> Int {
        let x: Double
        if let v, v.isFinite { x = v } else { x = Double(d) }
        return Int(Swift.max(Double(lo), Swift.min(x, Double(hi))))
    }

    /// The same for UInt32 (a negative or huge Double would trap in UInt32()).
    nonisolated static func clampU32(_ v: Double?, min lo: UInt32 = 0, max hi: UInt32, default d: UInt32) -> UInt32 {
        let x: Double
        if let v, v.isFinite { x = v } else { x = Double(d) }
        return UInt32(Swift.max(Double(lo), Swift.min(x, Double(hi))))
    }

    /// A call stopped part way (its time ran out, or trigger.stop): nothing more was done.
    static func cancelledFail() -> [String: Any] {
        var r = fail("cancelled: the call ran past its time limit or was stopped; nothing more was done after that point")
        r["reason"] = "cancelled"
        return r
    }

    /// Run a command, answering before Muse's own timeout for it (timeout_ms in
    /// its spec, less a few seconds) even when the work inside is stuck: a late
    /// answer counts as a dead node and the link drops.
    /// 27+: when the command reopened automation the idle stop had ended, its answer
    /// says so (automation_reopened, reopen_ms), or why the reopen failed.
    static func runBounded(_ command: String, _ params: [String: Any], link: MuseLink) async -> [String: Any] {
        let reopen = XCTReopen()
        let r = await XCTReopen.$current.withValue(reopen) { await runBoundedInner(command, params, link: link) }
        return reopen.annotate(r)
    }

    private static func runBoundedInner(_ command: String, _ params: [String: Any], link: MuseLink) async -> [String: Any] {
        if let why = MuseGuard.refuseCommand(command) {
            var r = fail(why)
            r["reason"] = "guard"
            return r
        }
        // Circuit breaker: never queue a UI call behind an XCTest call that is stuck.
        if let busy = stuckRefusal(command) { return busy }
        let spec = specs[command] as? [String: Any]
        guard let ms = number(spec?["timeout_ms"]), ms >= 8000 else {
            let r = await run(command, params, link: link)
            if retryOnce.contains(command), transient(r) {
                EventLog.add("\(command) 连接断了，重连后重试一次")
                var again = await run(command, params, link: link)
                if (again["ok"] as? Bool) == true, var p = again["payload"] as? [String: Any] { p["retried"] = true; again["payload"] = p }
                return again
            }
            return r
        }
        let limit = ms / 1000 - 4
        let box = ParamBox(params)
        let started = Date()
        let first = Task { @MainActor in await Commands.run(command, box.params, link: link) }
        var inner = first
        var r = await withDeadline(limit) { await first.value }
        // Read-only commands get one more try after a dropped connection (never actions:
        // one that failed half way may have acted).
        if let got = r, retryOnce.contains(command), transient(got), Date().timeIntervalSince(started) < limit / 2 {
            EventLog.add("\(command) 连接断了，重连后重试一次")
            let second = Task { @MainActor in await Commands.run(command, box.params, link: link) }
            inner = second
            r = await withDeadline(limit - Date().timeIntervalSince(started)) { await second.value }
            if var again = r, (again["ok"] as? Bool) == true, var p = again["payload"] as? [String: Any] {
                p["retried"] = true
                again["payload"] = p
                r = again
            }
        }
        if let r { return r }
        stuckSeq += 1
        let stuckId = stuckSeq
        stuckCalls[stuckId] = StuckCall(command: command, started: started)
        // Stop the work that is still running: loops check Task.isCancelled and stop
        // between steps, so a late input.sequence / trigger step does not go on acting.
        inner.cancel()
        let late = inner
        Task { @MainActor in
            _ = await late.value
            stuckCalls[stuckId] = nil
            EventLog.add("\(command) 迟了 \(Int(Date().timeIntervalSince(started))) 秒才做完")
        }
        EventLog.add("\(command) \(Int(limit)) 秒没做完，先回复 Muse（连接保持，命令可能仍在手机上完成）")
        var f = fail("\(command) did not finish within \(Int(Date().timeIntervalSince(started))) s on the \(thisDevice); answered early so the connection stays up (it may still complete: check with screen.capture)")
        f["reason"] = "phone_timeout"
        return f
    }

    static func run(_ command: String, _ params: [String: Any], link: MuseLink) async -> [String: Any] {
        if let r = await runAgent(command, params, link: link) { return r }
        switch command {
        case "screen.capture": return await capture(params, link: link)
        case "input.touch": return await agentTouch(params)
        case "input.keyboard": return await keyboard(params)
        case "input.xctest":
            // iOS/iPadOS 27+: the modern path has no runner modes, test host or relaunch:
            // refuse those before acting on anything else in the call.
            if XCTSession.path == .modern {
                let legacyOnly = XCTPath.legacyParams.filter { params[$0] != nil }
                    + ((params["action"] as? String) == "relaunch" ? ["action=relaunch"] : [])
                if !legacyOnly.isEmpty {
                    var r = fail("not_applicable_ios27: \(legacyOnly.joined(separator: ", ")) only apply below iOS 27; on \(Lab.systemVersion) this app always uses the in-process XCTest runner (xct_path modern). Nothing was changed.")
                    r["reason"] = "not_applicable_ios27"
                    r["xct_path"] = XCTPath.modern.rawValue
                    r["ignored"] = legacyOnly
                    return r
                }
            }
            if let v = params["orientation"] {
                guard let o = ScreenGeo.parse(v) else { return fail("orientation: auto, portrait, portrait_upside_down, landscape_right, landscape_left (or 0-4)") }
                if let o { UserDefaults.standard.set(String(o), forKey: ScreenGeo.orientationKey) }
                else { UserDefaults.standard.removeObject(forKey: ScreenGeo.orientationKey) }
            }
            if let v = params["touch_rotation"] as? String {
                guard ["record", "portrait", "auto"].contains(v.lowercased()) else { return fail("touch_rotation: auto, portrait or record") }
                if v.lowercased() == "auto" { UserDefaults.standard.removeObject(forKey: ScreenGeo.rotationKey) }
                else { UserDefaults.standard.set(v.lowercased(), forKey: ScreenGeo.rotationKey) }
                UserDefaults.standard.set(true, forKey: ScreenGeo.rotationMigratedKey)   // a choice made on this build stays
            }
            if let v = params["event_path"] as? String {
                guard ["auto", "direct", "daemon"].contains(v.lowercased()) else { return fail("event_path: auto, direct or daemon") }
                UserDefaults.standard.set(v.lowercased(), forKey: "xct_event_path")
            }
            if params["orientation"] != nil || params["touch_rotation"] != nil {
                await ScreenGeo.refresh(maxAge: 0, open: false)
            }
            // Below 27 only (legacy path): kept, and used by the next launch or action=relaunch.
            var pendingNote: String?
            if let v = params["runner_mode"] as? String {
                guard ["auto", "inprocess", "test_host"].contains(v.lowercased()) else { return fail("runner_mode: auto, inprocess or test_host") }
                UserDefaults.standard.set(v.lowercased(), forKey: XCTSession.runnerModeKey)
                pendingNote = "runner_mode"
            }
            if let v = jsonBool(params["auto_relaunch"]) { UserDefaults.standard.set(v, forKey: XCTSession.autoRelaunchKey) }
            if let v = params["host_config"] as? String {
                guard ["ide", "local"].contains(v.lowercased()) else { return fail("host_config: ide or local") }
                UserDefaults.standard.set(v.lowercased(), forKey: XCTSession.hostConfigKey)
                pendingNote = [pendingNote, "host_config"].compactMap { $0 }.joined(separator: ", ")
            }
            if let v = jsonBool(params["host_ctrl_caps"]) {
                UserDefaults.standard.set(v, forKey: XCTSession.hostCtrlCapsKey)
                pendingNote = [pendingNote, "host_ctrl_caps"].compactMap { $0 }.joined(separator: ", ")
            }
            if let n = number(params["idle_close_s"]) {
                UserDefaults.standard.set(clampInt(n, min: 0, max: 31_536_000, default: 0), forKey: XCTSession.idleKey)
                await XCTSession.shared.rewatch()
            }
            switch params["action"] as? String ?? "status" {
            case "check":
                // Ask testmanagerd now whether it lets this app drive the screen.
                _ = await XCTSession.shared.checkUIAccess(force: true)
            case "start":
                if let e = await XCTSession.shared.ready(.write, force: true) {
                    var r = fail(e)
                    if e.hasPrefix("automation_needs_user") { r["reason"] = "automation_needs_user" }
                    r["payload"] = await XCTSession.shared.report()
                    return r
                }
            case "relaunch":
                let e = await XCTSession.shared.relaunchAsTestHost("Muse 要求（input.xctest action=relaunch）")
                let next = XCTSession.runnerModeSetting == "inprocess" ? "inprocess" : "test_host"
                var r = e.hasPrefix("relaunching") ? ok(["relaunching": true, "note": e, "next_runner_mode": next]) : fail(e)
                if !e.hasPrefix("relaunching") { r["payload"] = await XCTSession.shared.report() }
                return r
            case "stop":
                let stopped = await XCTSession.shared.close("Muse 要求")
                if !stopped {
                    var r = fail("busy: XCTest 正在打字或开启，没有停止；稍后再试")
                    r["reason"] = "busy"
                    r["payload"] = await XCTSession.shared.report()
                    return r
                }
            default:
                break
            }
            var rep = await UIAccess.$wantDiagnostics.withValue(jsonBool(params["diagnostics"]) == true) { await XCTSession.shared.report() }
            rep["geometry"] = ScreenGeo.report
            if let pendingNote {
                rep["note"] = "\(pendingNote) saved; takes effect after action=relaunch (or reopening the app). This process still runs runner_mode \(rep["runner_mode_in_use"] ?? "?") (see settings.*.pending / in_use)."
            }
            return ok(rep)
        case "clipboard.set":
            guard let text = params["text"] as? String else { return fail("text is required") }
            if !(await inFront()) { return fail(backgroundPasteboard) }
            guard await writePasteboard(text) else { return fail("the clipboard did not take the text") }
            // writePasteboard already checked the change count and the text read back.
            return ok(["set": true, "outcome": ActionOutcome.done, "outcome_reason": "confirmed"])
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
                                    "route": r["route"] ?? NSNull(),
                                    "locked": lockedNow(passcodeLocked: r["locked"]),
                                    "hid_stream": r["hid_stream"] ?? false,
                                    // The services answering is proof the loopback route works, whatever the
                                    // interface list says (LocalDevVPN may not show as 10.7.0.2); the raw read
                                    // stays in vpn_interface.
                                    "vpn": (r["ok"] as? Bool) == true ? "on" : LoopbackVPN.describe(LoopbackVPN.state()),
                                    "vpn_interface": LoopbackVPN.describe(LoopbackVPN.state()),
                                    "image_width": Int(imageSize.width), "image_height": Int(imageSize.height),
                                    "app_state": UIApplication.shared.applicationState == .active ? "foreground" : "background",
                                    "memory_mb": EventLog.memory().used, "memory_left_mb": EventLog.memory().left]
            if let e = r["error"] as? String { p["error"] = e }
            // Where 挂载 downloads the image from and which of its files are already here.
            let ddiFiles = DDI.fileState()
            p["ddi_source"] = DDISource.chosen.rawValue
            p["ddi_method"] = ddiFiles.method.rawValue
            p["ddi_files_missing"] = ddiFiles.missing
            // What is really mounted now (the phone's answer), not the plan above.
            if (r["ok"] as? Bool) == true {
                let m = await off { DDI.mountedNow() }
                p["ddi_mounted_method"] = (m["ok"] as? Bool) == true ? (m["method"] as? String ?? "unknown") : "unknown"
                if let v = m["cryptex_version"] { p["ddi_cryptex_version"] = v }
                if (m["ok"] as? Bool) != true, let e = m["error"] { p["ddi_mounted_error"] = e }
            } else {
                p["ddi_mounted_method"] = "unknown"
            }
            p["build"] = Build.info
            p["signing"] = Signing.report
            // 27+: testmanagerd's refusals (41) this run, the same object input.xctest has.
            p["testmanagerd_refusal"] = XCTRefusal.report
            p["xctest_authorized"] = UIAccess.authorized
            // Services missing: the full RSD list (names only) tells why (late, or never offered).
            if let m = r["missing"] as? [String], !m.isEmpty, let names = r["names"] as? [String] {
                p["service_names"] = names
                p["service_count"] = names.count
            }
            if !lastError.isEmpty { p["last_error"] = lastError }
            // Same keys as every platform (musegadget/controlready.py): can touch and ui.* work now?
            let servicesUp = (r["ok"] as? Bool) == true, ddiUp = (r["ddi_mounted"] as? Bool) == true
            let refused = UIAccess.current.state == .denied
            // 27+: a refusal seen by the probe is a diagnostic (touches still go HID).
            p["control_ready"] = servicesUp && ddiUp && !(refused && XCTSession.path == .legacy)
            if refused && servicesUp && ddiUp && XCTSession.path == .legacy {
                p["control_reason"] = "XCTest is refused by testmanagerd (\(UIAccess.current.why)): \(UIAccess.hint)"
            } else if !servicesUp {
                p["control_reason"] = "developer services not connected: " + ((r["error"] as? String) ?? "step 2 「连接」 in the app")
            } else if !ddiUp {
                let m = (r["missing"] as? [String]) ?? []
                p["control_reason"] = m.isEmpty ? "the Developer Disk Image is not mounted: step 3 「挂载」 in the app"
                    : "developer services missing (\(m.joined(separator: ", "))): step 3 「挂载」 in the app; still missing: restart this \(thisDevice) and mount again (service_names lists what it offers)"
            }
            p["version_info"] = versionInfo()
            p["wda"] = await wdaAlive() ? "running" : ((Bridge.wdaState()["state"] as? String) ?? "none")
            p["xctest"] = await XCTSession.shared.report()
            p["guard"] = MuseGuard.shared.report()
            p["proxy"] = MuseProxy.shown
            let hs = await off { Bridge.hidSurfaces() }
            p["hid"] = (hs["ok"] as? Bool) == true ? ["touchscreen": hs["touchscreen"] ?? NSNull(), "surfaces": hs["surfaces"] ?? []] as [String: Any] : ["error": hs["error"] ?? "unknown"]
            p["relay"] = MuseServerHosts.relay
            p["keep_alive"] = KeepAlive.shared.alive
            p["location_keepalive"] = KeepAlive.shared.running
            p["location_permission"] = KeepAlive.shared.locationStatus
            p["background_events"] = Array(KeepAlive.shared.events.suffix(12))
            // Same key on every platform (Android: PowerManager.isPowerSaveMode; Windows:
            // battery saver; Linux/macOS desktop: null).
            p["low_power_mode"] = KeepAlive.lowPowerMode
            if KeepAlive.lowPowerMode { p["low_power_note"] = KeepAlive.lowPowerNote }
            if let account = AccountContext.current { p["account"] = account }
            if let accounts = Accounts.shared.health() { p["accounts"] = accounts }
            p["recent_messages"] = ChatLog.shared.recent(ChatLog.healthCount, text: false)
            p["human_input"] = HumanInput.shared.health()
            p["stuck_calls"] = stuckReport()
            p["feedback"] = Notices.shared.health()
            p["action_budget"] = budgetReport()
            p["keep_awake"] = awakeReport()
            p["auto_unlock"] = AutoUnlock.shared.health()
            p["ui_access"] = UIAccess.report
            p["touch_route"] = await XCTSession.shared.writing ? (UIAccess.current.state == .denied && XCTSession.path == .legacy ? "none (xctest refused by testmanagerd: \(UIAccess.hint))" : (XCTSession.path == .modern ? "xctest (hid when xctest refuses)" : "xctest"))
                : (await wdaAlive() ? "wda" : (XCTSession.iosMajor < 27 ? "xctest (starts on the first touch; no HID touch below 27)" : "hid"))
            await ScreenGeo.refresh(open: false)
            p["geometry"] = ScreenGeo.report
            return ok(p)
        case "message.send": return await Messages.send(params)
        case "message.inbox": return Messages.inboxCommand(params)
        case "camera.list", "camera.capture", "camera.record", "audio.record":
            return await MediaCommands.run(command, params, link: link)
        default:
            return await runMore(command, params, link: link)
        }
    }

    /// Run a blocking bridge call off the main actor.
    static func off(_ work: @escaping @Sendable () -> [String: Any]) async -> [String: Any] {
        await Bridge.run(work)
    }

    static func bridgeError(_ r: [String: Any]) -> [String: Any]? {
        (r["ok"] as? Bool) == true ? nil : fail((r["error"] as? String) ?? "failed")
    }

    // MARK: screen

    /// Locked or not: SpringBoard's lock state (right with or without a passcode,
    /// as WebDriverAgent reads it), else what lockdown says about the passcode.
    static func lockedNow(passcodeLocked: Any?) -> Any {
        switch MGXCT.lockState() {
        case 1: return true
        case 0: return false
        default: return passcodeLocked ?? NSNull()
        }
    }

    /// A screenshot in its own temporary file, read into memory and the file removed,
    /// so calls at the same time (screen.capture, a trigger's or wait_auth's OCR) never
    /// read another's frame or a half-written file. The bridge's reply and the image.
    /// How the last takeShot spent its time (selftest's OCR step reports it).
    static var lastShotTiming: [String: Any] = [:]

    static func takeShot() async -> (r: [String: Any], image: CGImage?) {
        func shoot() async -> (r: [String: Any], image: CGImage?) {
            let url = FileManager.default.temporaryDirectory.appendingPathComponent("muse-shot-\(UUID().uuidString).png")
            defer { try? FileManager.default.removeItem(at: url) }
            let r = await off { Bridge.screenshot(to: url) }
            guard (r["ok"] as? Bool) == true, let data = try? Data(contentsOf: url),
                  let image = UIImage(data: data), let cg = image.cgImage else { return (r, nil) }
            // The developer services' screenshot is the panel's portrait framebuffer or,
            // on some systems, already upright (ScreenGeo.shotsComeUpright). Its raw shape
            // also tells the orientation when nothing else does.
            ScreenGeo.noteShot(width: cg.width, height: cg.height)
            return (r, cg)
        }
        // Below 27 the gravity reading (~0.1 s, the accelerometer) is taken while the shot
        // is on its way, so it adds nothing in steady state. 27+: no reading at all.
        let legacy = XCTSession.path == .legacy
        let t0 = Date()
        async let gravityRead: Int? = ScreenGeo.gravityIf(legacy)
        let firstShot = await shoot()
        let gravityNow = await gravityRead
        let shotMs = Int(Date().timeIntervalSince(t0) * 1000)
        var r = firstShot.r
        guard var cg = firstShot.image else { return (r, nil) }
        // 27+: exactly v0.2.21rc2's capture: the DVT screenshot and nothing else (no
        // orientation lookup at all; the picture is turned by the orientation the touch
        // and ui.* paths last read from SpringBoard services, portrait by default).
        // Below 27: SpringBoard services and the picture's shape (no testmanagerd, no XCTest).
        // Steady state (2027-01-03, rc3 selftest 9/11 with OCR over its 6 s): the last full
        // read is reused when nothing changed (same raw shape, same gravity reading, no input
        // since, under 5 s old, no open disagreement; LegacyRules.captureReuse) - no
        // SpringBoard read, no wait. Otherwise read fresh and settle as input does: a turn
        // under 0.6 s ago, SpringBoard services vs this shot's shape disagreeing for the
        // first time, or gravity newly pointing the other shape (LegacyRules.gravityWait:
        // only on a change of reading) -> wait, shoot again, read again (at most 2 more
        // shots / 1.6 s). iPadOS 26.7.3 (6a1a55a): the first capture after a turn to
        // landscape_right said portrait, the next one 3 s later landscape_right.
        var settleMs = 0
        var settleReason: String?
        var unsettled = false
        var shots = 1
        var readHow = "fresh"
        var readMs = 0
        if legacy {
            let since = ScreenGeo.changedAt == .distantPast ? nil : Date().timeIntervalSince(ScreenGeo.changedAt)
            let reuse = LegacyRules.captureReuse(
                readAge: ScreenGeo.captureReadAt == .distantPast ? nil : Date().timeIntervalSince(ScreenGeo.captureReadAt),
                sameShape: ScreenGeo.lastRawShot == ScreenGeo.captureReadShape,
                gravityNow: gravityNow, gravityAtRead: ScreenGeo.captureReadGravity,
                inputSinceRead: AwakeGate.shared.lastRealInput >= ScreenGeo.captureReadAt,
                sinceTurn: since, openDisagreement: ScreenGeo.openDisagreement)
            let gravityChanged = LegacyRules.gravityWait(previous: ScreenGeo.lastCaptureGravity, now: gravityNow,
                                                         interfaceLandscape: ScreenGeo.landscape)
            ScreenGeo.lastCaptureGravity = gravityNow
            if reuse && !gravityChanged {
                readHow = "cached"
            } else {
                let tr = Date()
                await ScreenGeo.refresh(maxAge: 0, open: false)
                readMs = Int(Date().timeIntervalSince(tr) * 1000)
                var previous = ScreenGeo.orientation
                // Gravity changed since the last capture: does it still point the other shape
                // than the orientation read just now?
                var gravityPending = gravityChanged && gravityNow.map { ScreenGeo.isLandscape($0) != ScreenGeo.landscape } == true
                while true {
                    let sinceTurn = ScreenGeo.changedAt == .distantPast ? nil : Date().timeIntervalSince(ScreenGeo.changedAt)
                    let why = LegacyRules.captureSettle(disagreed: ScreenGeo.openDisagreement, sinceTurn: sinceTurn,
                                                        gravityDisagrees: gravityPending)
                    gravityPending = false        // gravity costs at most one wait per change
                    guard let w = why else { break }
                    // A disagreement that outlives a second shot with the orientation unchanged is
                    // not a turn: the shot's answer stands, and it is not waited for again.
                    if w.reason == "shape_vs_springboard", shots > 1, ScreenGeo.orientation == previous {
                        ScreenGeo.markDisagreementStanding()
                        break
                    }
                    settleReason = w.reason
                    if shots > LegacyRules.captureExtraShots || Date().timeIntervalSince(t0) + w.wait > LegacyRules.captureSettleBudget + Double(shotMs) / 1000 {
                        unsettled = true
                        break
                    }
                    previous = ScreenGeo.orientation
                    try? await Task.sleep(nanoseconds: UInt64(w.wait * 1_000_000_000))
                    settleMs += Int(w.wait * 1000)
                    let again = await shoot()
                    shots += 1
                    guard let img = again.image else { break }     // keep the first picture
                    (r, cg) = (again.r, img)
                    await ScreenGeo.refresh(maxAge: 0, open: false)
                }
                ScreenGeo.captureReadAt = Date()
                ScreenGeo.captureReadShape = ScreenGeo.lastRawShot
                ScreenGeo.captureReadGravity = gravityNow
            }
            if settleMs > 0 || unsettled {
                EventLog.add("截图：屏幕方向在变（\(settleReason ?? "?")），等了 \(settleMs) ms，拍了 \(shots) 张，现在 \(ScreenGeo.name(ScreenGeo.orientation))\(unsettled ? "，仍未稳定" : "")")
            }
        }
        lastShotTiming = ["shot_ms": shotMs, "orientation_read": legacy ? readHow : "none", "orientation_read_ms": readMs,
                          "orientation_settle_ms": settleMs, "total_ms": Int(Date().timeIntervalSince(t0) * 1000)]
        let o = ScreenGeo.orientation
        let upright = ScreenGeo.shotsComeUpright
        let picture = cg
        let (up, degrees) = await Task.detached(priority: .userInitiated) { ScreenGeo.upright(picture, o, comesUpright: upright) }.value
        var out = r
        out["rotated"] = degrees
        out["raw_width"] = cg.width
        out["raw_height"] = cg.height
        if legacy {
            out["orientation_settle_ms"] = settleMs
            out["orientation_unsettled"] = unsettled
            out["orientation_read"] = readHow
            out["orientation_read_ms"] = readMs
            out["shot_ms"] = shotMs
            if let settleReason { out["orientation_settle_reason"] = settleReason }
            if shots > 1 { out["orientation_shots"] = shots }
        }
        return (out, up)
    }

    /// The digest of the last screenshot screen.capture gave Muse: skip_same compares
    /// with that, not with the bridge's last shot (OCR, wait_auth, triggers and the
    /// scroll check take screenshots Muse never saw).
    static var lastCaptureDigest: String?

    static func capture(_ params: [String: Any], link: MuseLink) async -> [String: Any] {
        // 2027-01-02 (蔡总, iPhone 27): the "自动化正在运行" banner went right after a
        // capture. A capture now touches only the DVT screenshot and SpringBoard services
        // (no testmanagerd, no XCTest), and says whether automation or testmanagerd's
        // sessions were lost while it ran (automation_lost, 运行记录), so a repeat names itself.
        await XCTSession.shared.noteUse()
        let was = await XCTSession.shared.automationSnapshot()
        let heldBefore = await Bridge.run { Bridge.xctHeld() }
        let (r, shot) = await takeShot()
        let heldAfter = await Bridge.run { Bridge.xctHeld() }
        let now = await XCTSession.shared.automationSnapshot()
        let lost = (was.automation && !now.automation) || (heldBefore && !heldAfter)
        if lost {
            EventLog.add("截图时自动化 / testmanagerd 会话丢了：automation \(was.automation)→\(now.automation)，会话 \(heldBefore)→\(heldAfter)，截图 reconnected=\(r["reconnected"] ?? false) tries=\(r["tries"] ?? "?") reused=\(r["reused_connection"] ?? "?")")
        }
        if let e = bridgeError(r) {
            var f = e
            if lost { f["automation_lost"] = true }
            return f
        }
        let digest = r["digest"] as? String
        if jsonBool(params["skip_same"]) == true, let digest, digest == lastCaptureDigest, imageSize.width > 0 {
            return ok(["unchanged": true, "width": Int(imageSize.width), "height": Int(imageSize.height),
                       "orientation": ScreenGeo.name(ScreenGeo.orientation)])
        }
        guard let cg = shot else {
            return fail("screenshot could not be read")
        }
        let maxWidth = clampInt(number(params["max_width"]), min: 160, max: 2000, default: 720)
        let quality = clampInt(number(params["quality"]), min: 10, max: 95, default: 60)
        let srcW = CGFloat(cg.width), srcH = CGFloat(cg.height)
        let scale = min(1, CGFloat(maxWidth) / srcW)
        let size = CGSize(width: (srcW * scale).rounded(), height: (srcH * scale).rounded())
        // The overlay (grid, as on the other hubs): labels in this picture's pixels.
        let gridOpts: ShotGrid.Options
        do { gridOpts = try ShotGrid.options(params) } catch let e as ShotGrid.GridError { return fail(e.message) } catch { return fail("grid: \(error)") }
        var plan: ShotGrid.Plan?
        if gridOpts.mode == .points {
            do { plan = try ShotGrid.planPoints(Double(size.width), Double(size.height), gridOpts) }
            catch let e as ShotGrid.GridError { return fail(e.message) } catch { return fail("grid: \(error)") }
        } else if gridOpts.mode == .lines {
            plan = ShotGrid.planLines(Double(size.width), Double(size.height), screenScale: Double(scale * UIScreen.main.scale))
        }
        let format = UIGraphicsImageRendererFormat()
        format.scale = 1
        let jpeg = UIGraphicsImageRenderer(size: size, format: format).jpegData(withCompressionQuality: CGFloat(quality) / 100) { rc in
            UIImage(cgImage: cg).draw(in: CGRect(origin: .zero, size: size))
            if let plan { ShotGrid.draw(plan, gridOpts, in: rc.cgContext) }
        }
        imageSize = size
        imageOrientation = ScreenGeo.orientation
        var payload: [String: Any] = ["width": Int(size.width), "height": Int(size.height), "format": "jpeg",
                                      "screen_width": Int(srcW), "screen_height": Int(srcH), "bytes": jpeg.count,
                                      "rotated": r["rotated"] ?? 0]
        payload.merge(ScreenGeo.report) { a, _ in a }
        // Below 27: how long this capture waited for a turn to settle (0 = none), and
        // whether it still had not (the picture may be mid-turn: capture again).
        for k in ["orientation_settle_ms", "orientation_unsettled", "orientation_settle_reason", "orientation_shots",
                  "orientation_read", "orientation_read_ms", "shot_ms"] {
            if let v = r[k] { payload[k] = v }
        }
        if (r["orientation_unsettled"] as? Bool) == true {
            payload["hint"] = "the screen was still turning when this was taken (\(r["orientation_settle_reason"] ?? "?")): take screen.capture again before tapping"
        }
        if let plan { payload["grid"] = ShotGrid.describe(plan) }
        let path = "gadget-data/iphone-screen.jpg"
        if await link.uploadFile(path: path, data: jpeg, filename: "iphone-screen.jpg", mimeType: "image/jpeg") {
            payload["path"] = path
        }
        if jsonBool(params["inline"]) ?? true, jpeg.count <= 170_000 {
            payload["image_base64"] = jpeg.base64EncodedString()
        }
        payload["screenshot_connection"] = ["reused": r["reused_connection"] ?? NSNull(), "tries": r["tries"] ?? NSNull(),
                                            "tunnel_reconnected": r["reconnected"] ?? false] as [String: Any]
        if lost {
            payload["automation_lost"] = true
            payload["automation_note"] = "automation or testmanagerd's sessions ended while this capture ran (see 运行记录); the next Chinese typing or ui.tree turns it on again"
        }
        lastCaptureDigest = digest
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
        if let why = await MuseGuard.refuseFront("touch") { return guardFail(why) }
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
            // Left/right turns pages (home screen, photos, tabs): a quick flick that
            // lifts while moving, as a finger does. Up/down scrolls and stops.
            let sideways = dir == "left" || dir == "right"
            let ms = clampU32(number(params["duration_ms"]), max: 30_000, default: sideways ? 180 : 400)
            let flingX = jsonBool(params["fling"]) ?? sideways
            var finger: Finger = [(x1, y1, 0), (x2, y2, Double(ms) / 1000)]
            if !flingX { finger.append((x2, y2, Double(ms) / 1000 + 0.12)) }
            if let r = await xctGesture([finger], name: "swipe", via: params["via"] as? String) {
                guard (r["ok"] as? Bool) == true else { return r }
                var out = xctKeys(r)
                out["swiped"] = dir
                return ok(out)
            }
            if params["via"] as? String != "hid", params["via"] as? String != "xctest", let w = await wdaTouch("swipe", x1, y1, x2, y2, ms: Int(ms)) {
                return (w["ok"] as? Bool) == true ? ok(["swiped": dir, "via": "wda"]) : w
            }
            let fling = jsonBool(params["fling"]) ?? sideways
            let r = await off { swipeHID(x1, y1, x2, y2, ms: ms, fling: fling) }
            return (r["ok"] as? Bool) == true ? ok(hidKeys(r, ["swiped": dir, "via": "hid"], x1, y1)) : hidFail(r)
        }
        if action == "multi" { return await multiTouch(params, fraction: fraction) }
        guard let x = number(params["x"]), let y = number(params["y"]) else { return fail("x and y are required") }
        guard let (ux, uy) = unit(x, y, fraction: fraction) else {
            return fail("call screen.capture first (x/y are its image pixels), or pass unit=fraction")
        }
        if action == "pinch" { return await pinch(params, ux, uy) }
        if action == "drag_collect" { return await dragCollect(params, ux, uy, fraction: fraction) }
        // This app's own XCTest first (when automation is on, or via=xctest; a path in
        // points needs it), then WebDriverAgent, then the CoreDevice HID path.
        if let f = fingers(action, params, ux, uy, fraction: fraction) {
            let via: String? = params["points"] != nil && params["via"] == nil ? "xctest" : params["via"] as? String
            if let r = await xctGesture(f, name: action, via: via) {
                guard (r["ok"] as? Bool) == true else { return r }
                var out = xctKeys(r)
                out["action"] = action
                out["at"] = [x, y]
                if let ex = number(params["end_x"]), let ey = number(params["end_y"]) { out["end"] = [ex, ey] }
                if let pts = params["points"] as? [Any] { out["points"] = pts.count }
                return ok(out)
            }
        }
        // WebDriverAgent, when it is running, synthesizes touches through XCTest
        // (works where the CoreDevice HID path is gated, e.g. iOS 27.2).
        if params["via"] as? String != "hid" {
            var ex: Double? = nil, ey: Double? = nil
            if let a = number(params["end_x"]), let b = number(params["end_y"]), let (c, d) = unit(a, b, fraction: fraction) { ex = c; ey = d }
            let defMs = action == "long" ? 800 : (action == "drag" ? 800 : 400)
            if let r = await wdaTouch(action, ux, uy, ex, ey, ms: clampInt(number(params["duration_ms"]), min: 0, max: 30_000, default: defMs)) {
                if (r["ok"] as? Bool) != true { return r }
                return ok(["tapped": [x, y], "action": action, "via": "wda"])
            }
        }
        switch action {
        case "tap":
            let r = await off { Bridge.tap(ux, uy) }
            return (r["ok"] as? Bool) == true ? ok(hidKeys(r, ["tapped": [x, y], "surface": r["surface"] ?? NSNull(), "via": "hid"], ux, uy)) : hidFail(r)
        case "double":
            // Both taps in one screen session, 80 ms apart: two separate taps were
            // about a second apart and read as two single taps.
            let gap = clampU32(number(params["gap_ms"]), min: 30, max: 400, default: 80)
            let r = await off { Bridge.doubleTap(ux, uy, gapMs: gap) }
            return (r["ok"] as? Bool) == true ? ok(hidKeys(r, ["double_tapped": [x, y], "via": "hid"], ux, uy)) : hidFail(r)
        case "long":
            let ms = clampU32(number(params["duration_ms"]), max: 30_000, default: 800)
            let r = await off { Bridge.drag(ux, uy, ux, uy, ms: ms) }
            return (r["ok"] as? Bool) == true ? ok(hidKeys(r, ["long_pressed": [x, y], "via": "hid"], ux, uy)) : hidFail(r)
        case "drag":
            guard let ex = number(params["end_x"]), let ey = number(params["end_y"]),
                  let (uex, uey) = unit(ex, ey, fraction: fraction) else { return fail("end_x and end_y are required") }
            let moveMs = clampU32(number(params["duration_ms"]), max: 30_000, default: 800)
            let holdMs = clampU32(number(params["hold_ms"]), max: 30_000, default: 600)
            let endMs = clampU32(number(params["end_hold_ms"]), max: 30_000, default: 1000)
            let r = await off { Bridge.holdDrag(ux, uy, uex, uey, moveMs: moveMs, holdMs: holdMs, endMs: endMs) }
            return (r["ok"] as? Bool) == true ? ok(["dragged": [x, y, ex, ey], "hold_ms": Int(holdMs), "end_hold_ms": Int(endMs), "via": "hid"]) : hidFail(r)
        case "swipe":
            guard let ex = number(params["end_x"]), let ey = number(params["end_y"]),
                  let (uex, uey) = unit(ex, ey, fraction: fraction) else { return fail("end_x and end_y are required") }
            // Mostly sideways = a page turn: quick and flung, unless told otherwise.
            let sideways = abs(uex - ux) > 2 * abs(uey - uy)
            let ms = clampU32(number(params["duration_ms"]), max: 30_000, default: sideways ? 180 : 400)
            let fling = jsonBool(params["fling"]) ?? sideways
            let r = await off { swipeHID(ux, uy, uex, uey, ms: ms, fling: fling) }
            return (r["ok"] as? Bool) == true ? ok(["swiped": [x, y, ex, ey], "surface": r["surface"] ?? NSNull(), "via": "hid"]) : hidFail(r)
        default:
            return fail("action must be tap, double, long, swipe, drag, pinch, drag_collect or multi")
        }
    }

    /// A HID touch's result with what it went out on: the screen stream (new or kept,
    /// its age, what the phone sent on it), the orientation the panel point was turned
    /// by and the panel fraction (diagnostics for taps that were sent but did not land).
    static func hidKeys(_ r: [String: Any], _ base: [String: Any], _ ux: Double, _ uy: Double) -> [String: Any] {
        var out = base
        out["route"] = "hid"
        if let st = r["stream"] { out["hid_stream"] = st }
        if let w = r["gap_wait_ms"] as? NSNumber, w.intValue > 0 { out["hid_gap_wait_ms"] = w }
        let o = Bridge.hidOrientation
        let pnl = Bridge.panel(ux, uy)
        out["hid_orientation"] = o
        out["hid_panel"] = [(Double(pnl.0) / 65535 * 1000).rounded() / 1000, (Double(pnl.1) / 65535 * 1000).rounded() / 1000]
        return out
    }

    /// A swipe that stops where it ends: the finger rests 120 ms before lifting,
    /// so a list scrolls by the distance moved instead of flinging on. fling=true
    /// lifts while still moving (the old swipe: momentum scrolling).
    nonisolated static func swipeHID(_ x1: Double, _ y1: Double, _ x2: Double, _ y2: Double, ms: UInt32, fling: Bool) -> [String: Any] {
        if fling { return Bridge.drag(x1, y1, x2, y2, ms: ms) }
        return Bridge.holdDrag(x1, y1, x2, y2, moveMs: max(ms, 100), holdMs: 0, endMs: 120)
    }

    /// Two fingers around (cx, cy) moving apart (scale > 1, zoom in) or together
    /// (scale < 1, zoom out).
    static func pinch(_ params: [String: Any], _ cx: Double, _ cy: Double) async -> [String: Any] {
        let scale = max(0.2, min(number(params["scale_factor"] ?? params["scale"]) ?? 2, 5))
        let ms = max(150, min(number(params["duration_ms"]) ?? 500, 5000))
        // Half the finger distance as a fraction of the screen width; the y offset
        // is scaled so the fingers sit on a 45° line in real pixels.
        let size = ScreenGeo.ui
        let aspect = size.height > 0 ? Double(size.width / size.height) : 0.5
        var start = scale >= 1 ? 0.08 : 0.25
        if let d = number(params["distance"]), imageSize.width > 0 { start = d / Double(imageSize.width) / 2 }
        start = max(0.03, min(start, 0.45))
        let end = max(0.03, min(start * scale, 0.45))
        func finger(_ sign: Double) -> [(Double, Double, Double)] {
            let a = (cx + sign * start, cy + sign * start * aspect)
            let b = (cx + sign * end, cy + sign * end * aspect)
            return [(0, a.0, a.1), (60, a.0, a.1), (60 + ms, b.0, b.1), (60 + ms + 120, b.0, b.1)]
        }
        let strokes = [finger(-1), finger(1)]
        let r = await sendStrokes(strokes, name: "pinch", via: params["via"] as? String)
        guard (r["ok"] as? Bool) == true else { return r }
        var out = xctKeys(r)
        out["pinched"] = scale
        out["duration_ms"] = Int(ms)
        if out["via"] == nil { out["via"] = "hid" }
        return ok(out)
    }

    /// Several icons at once (iOS home screen): one finger picks up the icon at
    /// x/y and keeps holding, a second finger taps each of taps [[x, y], ...] to
    /// add it to the stack, then the first carries them all to end_x/end_y and
    /// lets go there.
    static func dragCollect(_ params: [String: Any], _ ux: Double, _ uy: Double, fraction: Bool) async -> [String: Any] {
        guard let ex = number(params["end_x"]), let ey = number(params["end_y"]),
              let (uex, uey) = unit(ex, ey, fraction: fraction) else { return fail("end_x and end_y are required") }
        var taps: [(Double, Double)] = []
        for t in params["taps"] as? [Any] ?? [] {
            let pair = t as? [Any] ?? []
            guard pair.count == 2, let a = number(pair[0]), let b = number(pair[1]), let p = unit(a, b, fraction: fraction) else {
                return fail("taps is a list of [x, y]")
            }
            taps.append(p)
        }
        if taps.isEmpty { return fail("taps: give the icons to add, as [[x, y], ...]") }
        if taps.count > 20 { return fail("taps: at most 20") }
        let hold = max(300, min(number(params["hold_ms"]) ?? 800, 3000))
        let move = max(200, min(number(params["duration_ms"]) ?? 900, 5000))
        let endHold = max(100, min(number(params["end_hold_ms"]) ?? 600, 3000))
        // Finger 1: press, hold, lift the icon a little (so iOS starts the drag), wait
        // while finger 2 taps, carry it to the end, rest, lift.
        let nudge = 0.03
        let t1 = hold + 300
        var tapStrokes: [[(Double, Double, Double)]] = []
        var t = t1 + 250
        for p in taps {
            tapStrokes.append([(t, p.0, p.1), (t + 90, p.0, p.1)])
            t += 700
        }
        let t2 = t + 100
        let holder: [(Double, Double, Double)] = [
            (0, ux, uy), (hold, ux, uy), (t1, ux + nudge, uy + nudge), (t2, ux + nudge, uy + nudge),
            (t2 + move, uex, uey), (t2 + move + endHold, uex, uey),
        ]
        let all = [holder] + tapStrokes
        let r = await sendStrokes(all, name: "drag_collect", via: params["via"] as? String)
        guard (r["ok"] as? Bool) == true else { return r }
        var out = xctKeys(r)
        out["collected"] = taps.count + 1
        out["dropped_at"] = [ex, ey]
        if out["via"] == nil { out["via"] = "hid" }
        return ok(out)
    }

    /// Fingers as the caller draws them: fingers = [[{x, y, t_ms}, ...], ...]
    /// (or [x, y, t_ms] triples); each inner list is one finger, down from its
    /// first point to its last. At most 5 down at once.
    static func multiTouch(_ params: [String: Any], fraction: Bool) async -> [String: Any] {
        guard let fingers = params["fingers"] as? [Any], !fingers.isEmpty else {
            return fail("fingers is required: [[{x, y, t_ms}, ...], ...], one list per finger")
        }
        var strokes: [[(Double, Double, Double)]] = []
        for f in fingers {
            var pts: [(Double, Double, Double)] = []
            for p in f as? [Any] ?? [] {
                var x: Double?, y: Double?, t: Double?
                if let d = p as? [String: Any] { x = number(d["x"]); y = number(d["y"]); t = number(d["t_ms"] ?? d["t"]) }
                else if let a = p as? [Any], a.count == 3 { x = number(a[0]); y = number(a[1]); t = number(a[2]) }
                guard let x, let y, let t, let (ux, uy) = unit(x, y, fraction: fraction) else {
                    return fail("each point is {x, y, t_ms} (or [x, y, t_ms]); call screen.capture first or pass unit=fraction")
                }
                if let last = pts.last, t < last.0 { return fail("t_ms must not go back within a finger") }
                pts.append((max(0, min(t, 30_000)), ux, uy))      // the bridge plays at most 30 s
            }
            if pts.isEmpty { return fail("a finger has no points") }
            strokes.append(pts)
        }
        if strokes.count > 20 { return fail("at most 20 fingers in one call") }
        let r = await sendStrokes(strokes, name: "multi", via: params["via"] as? String)
        guard (r["ok"] as? Bool) == true else { return r }
        var out = xctKeys(r)
        out["fingers"] = strokes.count
        if out["via"] == nil { out["via"] = "hid" }
        return ok(out)
    }

    // MARK: keyboard

    /// Lock the screen. On iOS 27 a short power press over HID no longer locks
    /// (WebDriverAgent found the same): press it through XCTest for 0.5 s; when
    /// that is refused or the phone stays unlocked 1.5 s later, over HID for
    /// 0.5 s; each time wait for SpringBoard to say locked.
    /// A sleep that a cancelled caller (runBounded after its timeout) does not cut
    /// short: lock checks, paste-then-restore and WDA start must keep their timing.
    static func steadySleep(_ ns: UInt64) async {
        await Task.detached { try? await Task.sleep(nanoseconds: ns) }.value
    }

    static func pressLock() async -> [String: Any] {
        if MGXCT.lockState() == 1 {
            return ok(["locked": true, "already_locked": true, "lock_via": "already",
                       "outcome": ActionOutcome.done, "outcome_reason": "already_locked"])
        }
        func waitLocked(_ seconds: Double) async -> Int32 {
            var st = MGXCT.lockState()
            for _ in 0..<Int(seconds * 5) where st != 1 {
                await Commands.steadySleep(200_000_000)
                st = MGXCT.lockState()
            }
            return st
        }
        var tried: [String] = []
        var xct = ""
        // 1. XCTest: XCUIDevice.pressLockButton (WebDriverAgent), then a 0.5 s
        //    power-button device event.
        _ = await XCTSession.shared.reopenAfterIdle()   // 27+: after the idle stop (automation_reopened)
        if let e = await XCTSession.shared.ready(.write) {
            xct = "not ready: \(e)"
        } else {
            var notes: [String] = []
            let ways: [(String, @Sendable () -> String?)] = [
                ("xctest_lock", { MGXCT.pressLockButton() }),
                ("xctest_event", { MGXCT.deviceEventPage(0x0C, usage: 0x30, duration: 0.5) }),
            ]
            for (name, way) in ways {
                // An earlier way with no answer in time may still have locked it.
                if !tried.isEmpty || !notes.isEmpty, await waitLocked(0.6) == 1 {
                    return ok(["locked": true, "lock_via": tried.last ?? name, "xctest": notes.joined(separator: "; "),
                               "outcome": ActionOutcome.done, "outcome_reason": "confirmed"])
                }
                if let e = await offText(way) {
                    if e.hasPrefix("unknown:") {
                        // No answer in time: the press may have gone out. Never press
                        // again; wait for the lock state instead.
                        tried.append(name)
                        let st = await waitLocked(3)
                        if st == 1 {
                            return ok(["locked": true, "lock_via": name, "outcome": ActionOutcome.done, "outcome_reason": "confirmed"])
                        }
                        notes.append("\(name): \(e)")
                        return ok(["locked": st == 0 ? false : NSNull(), "lock_via": name, "xctest": notes.joined(separator: "; "),
                                   "note": "锁屏键可能已按下但没有回应，未再按一次：请截图确认",
                                   "outcome": ActionOutcome.unknown, "outcome_reason": "no_answer"])
                    }
                    notes.append("\(name) refused: \(e)")
                    continue
                }
                tried.append(name)
                ActionTrace.mark()
                let st = await waitLocked(1.5)
                if st == 1 { return ok(["locked": true, "lock_via": name, "outcome": ActionOutcome.done, "outcome_reason": "confirmed"]) }
                if st < 0 { return ok(["locked": NSNull(), "lock_via": name, "note": "按了锁屏键，但读不到锁屏状态：请截图确认",
                                     "outcome": ActionOutcome.unknown, "outcome_reason": "lock_state_unreadable"]) }
                notes.append("\(name) sent, the \(thisDevice) did not lock")
            }
            xct = notes.joined(separator: "; ")
        }
        // 2. The same button over HID, 0.5 s (unless an XCTest press with no answer
        //    in time locked it after all).
        if await waitLocked(0.6) == 1 {
            return ok(["locked": true, "lock_via": tried.last ?? "xctest", "xctest": xct,
                       "outcome": ActionOutcome.done, "outcome_reason": "confirmed"])
        }
        let r = await off { Bridge.button("lock") }
        if let e = bridgeError(r) {
            var f = e
            f["xctest"] = xct
            return f
        }
        tried.append("hid")
        let st = await waitLocked(2)
        if st == 1 { return ok(["locked": true, "lock_via": "hid", "xctest": xct, "outcome": ActionOutcome.done, "outcome_reason": "confirmed"]) }
        if st < 0 { return ok(["locked": NSNull(), "lock_via": "hid", "xctest": xct, "note": "按了锁屏键，但读不到锁屏状态：请截图确认",
                                     "outcome": ActionOutcome.unknown, "outcome_reason": "lock_state_unreadable"]) }
        var f = fail("pressed the lock button (\(tried.joined(separator: " then "))) but the \(thisDevice) did not lock; XCTest: \(xct)")
        f["reason"] = "not_locked"
        f["locked"] = st == 0 ? false : NSNull()
        f["lock_via"] = tried
        f["xctest"] = xct
        return f
    }

    static let buttons: Set<String> = ["home", "lock", "power", "volume-up", "volume-down", "mute", "siri",
                                       "play-pause", "next-track", "prev-track", "media-stop"]

    /// The media key names every platform takes (focusguard.MEDIA_ALIASES) as
    /// this bridge's button names.
    static let mediaAliases: [String: String] = [
        "volume_up": "volume-up", "volumeup": "volume-up", "vol_up": "volume-up", "volup": "volume-up",
        "volume_down": "volume-down", "volumedown": "volume-down", "vol_down": "volume-down", "voldown": "volume-down",
        "volume_mute": "mute", "volumemute": "mute",
        "play_pause": "play-pause", "playpause": "play-pause", "play": "play-pause", "media_play_pause": "play-pause",
        "next_track": "next-track", "nexttrack": "next-track", "media_next": "next-track",
        "prev_track": "prev-track", "prevtrack": "prev-track", "previous_track": "prev-track", "media_prev": "prev-track",
        "media_stop": "media-stop", "stop_media": "media-stop",
    ]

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

    /// The key names of a keyboard call, as this bridge names them.
    static func keyNames(_ params: [String: Any]) -> [String] {
        var keys: [String] = []
        if let k = params["keys"] as? String {
            keys = k.split(separator: ",").map { $0.trimmingCharacters(in: .whitespaces).lowercased() }.filter { !$0.isEmpty }
        } else if let list = params["keys"] as? [String] {
            keys = list.map { $0.lowercased() }
        }
        return keys.map { key in key == "back" ? "esc" : (mediaAliases[key] ?? key) }
    }

    static func keyboard(_ params: [String: Any]) async -> [String: Any] {
        await XCTSession.shared.noteUse()
        var done: [String] = []
        var note = ""
        var extra: [String: Any] = [:]
        let hasText = !((params["text"] as? String) ?? "").isEmpty
        let names = keyNames(params)
        if hasText || names.contains(where: { !escapeKeys.contains($0) }) {
            if let why = await MuseGuard.refuseFront("type") { return guardFail(why) }
        }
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
                await Commands.steadySleep(500_000_000)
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
                // 27+: testmanagerd refused UI actions in this automation session (41):
                // XCTest typing would answer "typed" with nothing typed (iPhone 27.2.1,
                // 2027-01-02). ASCII goes HID keys (checked by OCR), Chinese fails honestly.
                let refused41 = XCTSession.path == .modern && XCTRefusal.actionsRefused && jsonBool(params["allow_unauthorized"]) != true
                if params["via"] as? String != "hid" {
                    if refused41 {
                        useXCT = false
                        why = "xctest_unavailable: testmanagerd 在本次自动化会话里拒绝了 UI 操作（XCTDaemonErrorDomain 41），XCTest 打字不会落地"
                        extra["xctest_fallback"] = "refused_41"
                    } else if ascii {
                        // Only while automation is on (as 7d12a01); after the idle stop
                        // ASCII goes out as HID keys (no reopen just for it).
                        useXCT = await XCTSession.shared.writing
                    } else {
                        useXCT = true
                    }
                }
                if useXCT {
                    var opts = XCTSession.TypeOptions()
                    if let c = number(params["cps"]) { opts.cps = clampInt(c, min: 1, max: 60, default: 60) }
                    if let b = jsonBool(params["slow"]) { opts.slow = b }
                    if let b = jsonBool(params["soft_keys"]) { opts.softKeys = b }
                    // Bounded: getting automation ready has its own limits; the typing
                    // itself gets a budget for its length. Past it the call answers
                    // (typing_timeout) and the link stays up; the XCTest call is left
                    // to finish on its own and the next type is refused until it has.
                    let writingNow = await XCTSession.shared.writing
                    let limit = min(80, (writingNow ? 0 : 60) + XCTSession.typingBudget(text, opts))
                    let started = Date()
                    let allow = jsonBool(params["allow_unauthorized"]) == true
                    let outcome = await withDeadline(limit) { await UIAccess.$sendAnyway.withValue(allow) { await XCTSession.shared.type(text, opts) } }
                    guard let outcome else {
                        EventLog.add("XCTest：打字 \(Int(limit)) 秒内没有返回，已放弃等待（连接保持）")
                        var r = fail("typing_timeout: XCTest 在 \(Int(Date().timeIntervalSince(started))) 秒内没有返回，已停止等待；文字可能已部分打进去，为免重复没有重发。请截图确认；若一直这样，用 input.xctest action=stop 再 start，或把 Muse Gadget 划掉重开")
                        r["reason"] = "typing_timeout"
                        return r
                    }
                    switch outcome {
                    case .typed(let verified):
                        let info0 = await XCTSession.shared.typeInfo()
                        // 27+: "typed" is not proof. The field could not be read back because
                        // testmanagerd refused (41), or the read-back did not show the text:
                        // answered ok:false typing_not_verified (it may be in: not retyped).
                        if XCTSession.path == .modern, verified != true {
                            let unread = [info0["field_check"], info0["field_check_after"]].compactMap { $0 as? String }
                                .first { $0.hasPrefix("unread") && (UIAccess.isDenial($0) || XCTRefusal.is41($0)) }
                            if verified == false || unread != nil || XCTRefusal.actionsRefused {
                                var r = fail("typing_not_verified: XCTest 说已发送，但\(unread != nil || XCTRefusal.actionsRefused ? "testmanagerd 拒绝读回输入框（XCTDaemonErrorDomain 41），无法确认文字进去了" : "读回输入框没看到这段文字")。没有重打：先截图确认，再决定要不要重打。\(unread != nil || XCTRefusal.actionsRefused ? XCTRefusal.hint : "")")
                                r["reason"] = "typing_not_verified"
                                r["route"] = "xctest_" + MGXCT.lastPath()
                                r["verified"] = verified.map { $0 as Any } ?? NSNull()
                                for (k, v) in info0 where r[k] == nil { r[k] = v }
                                r.merge(UIAccess.report) { a, _ in a }
                                if XCTRefusal.everRefused { r["testmanagerd_refusal"] = XCTRefusal.report; r["hint"] = XCTRefusal.hint }
                                return r
                            }
                        }
                        done.append("typed_xctest")
                        handled = true
                        extra["route"] = "xctest_" + MGXCT.lastPath()
                        if verified == false { note = "已发送，但读回输入框没看到这段文字：请截图确认输入框是否选中" }
                        if let verified { extra["verified"] = verified }
                        let info = await XCTSession.shared.typeInfo()
                        for (k, v) in info { extra[k] = v }
                        if (info["keyboard_dismissed"] as? Bool) == true {
                            note = (note.isEmpty ? "" : note + "；") + "打字后键盘收起了，有的聊天框（如闲鱼）会当成编辑结束：截图确认文字还在"
                        }
                    case .unknown(let e):
                        // Sent and unanswered: it may be in already, so nothing else types it again.
                        return ok(["done": done + ["typed_xctest_unconfirmed"], "verified": NSNull(),
                                   "note": "已发出但手机没及时回应，可能已经打进去了；为免重复没有再发，请截图确认（\(e)）",
                                   "outcome": ActionOutcome.unknown, "outcome_reason": "confirm_timeout",
                                   "outcome_detail": "typed through XCTest but the \(thisDevice) did not answer in time; not typed again"])
                    case .failed(let e):
                        // Nothing to type into, part typed already, the field dropped its
                        // focus mid-way, or an earlier type still busy: no other path
                        // should type it (HID keys would double or misplace it).
                        var stops = ["no_focus", "partial:", "field_dropped_focus:", "busy:", "automation_needs_user:"]
                        // Below 27 nothing else can type: say it plainly (27+ ASCII goes on to HID keys).
                        if XCTSession.iosMajor < 27 || XCTReopen.current?.state.error != nil { stops.append("xctest_unavailable:") }
                        // 27+ refused in this session (41), found by type() itself: note it
                        // like the up-front refusal (ASCII goes on to HID keys below).
                        if e.hasPrefix("xctest_unavailable:"), XCTRefusal.actionsRefused { extra["xctest_fallback"] = "refused_41" }
                        if let hit = stops.first(where: { e.hasPrefix($0) }) {
                            var r = fail(e)
                            r["reason"] = hit.trimmingCharacters(in: CharacterSet(charactersIn: ":"))
                            let info = await XCTSession.shared.typeInfo()
                            for (k, v) in info { r[k] = v }
                            if hit == "xctest_unavailable:" { r["hint"] = UIAccess.hint; r["setting"] = UIAccess.settingPath; r["route"] = "none" }
                            return r
                        }
                        why = e
                    }
                }
                if !handled {
                    if ascii {
                        // ASCII goes key by key over HID.
                        let r = await off { Bridge.type(text) }
                        if let e = bridgeError(r) { return e }
                        done.append("typed_keys")
                        extra["route"] = "hid"
                        do {
                            note = "按键逐个输入\(why.isEmpty ? "" : "（XCTest 不可用：\(why)）")；中文输入法下字母会变成拼音候选，要先切到英文键盘"
                        }
                        if extra["xctest_fallback"] as? String == "refused_41" {
                            // No tree read here (refused): check the text on screen by OCR.
                            await Commands.steadySleep(500_000_000)
                            let (lines, oe) = await ocr(area: nil, fast: false)
                            if oe == nil {
                                let seen = squash(lines.map { $0.text }.joined())
                                let found = seen.contains(squash(text))
                                extra["verified"] = found
                                extra["verified_by"] = "ocr"
                                if !found {
                                    var f = fail("typing_not_verified: 英文按键已用 HID 逐个发出（testmanagerd 拒绝 XCTest，41），但截图文字识别没看到「\(text)」。没有重打：先截图确认（中文输入法下字母会变成拼音候选）。\(XCTRefusal.hint)")
                                    f["reason"] = "typing_not_verified"
                                    f["route"] = "hid"
                                    f["xctest_fallback"] = "refused_41"
                                    f["verified"] = false
                                    f["verified_by"] = "ocr"
                                    f["testmanagerd_refusal"] = XCTRefusal.report
                                    f.merge(UIAccess.report) { a, _ in a }
                                    return f
                                }
                            } else {
                                extra["verified"] = NSNull()
                                extra["verify_error"] = oe ?? "?"
                            }
                            extra["testmanagerd_refusal"] = XCTRefusal.report
                        }
                    } else if params["via"] as? String != "hid", await wdaRunner() != nil {
                        // Last resort for Chinese / emoji: an installed WebDriverAgent.
                        if let e = await ensureWDA() { return fail("中文打字失败。XCTest：\(why)；WebDriverAgent：\(e)") }
                        guard let r = await wdaType(text) else { return fail("WebDriverAgent started but did not answer; try again") }
                        if (r["ok"] as? Bool) != true { return r }
                        done.append("typed_wda")
                    } else {
                        var f = fail(why.isEmpty ? "via=hid 只能逐键打 ASCII，中文和 emoji 要用 XCTest" : "中文打字没开成：\(why)")
                        if why.hasPrefix("xctest_unavailable:") || XCTRefusal.actionsRefused {
                            // 27+ refused (41): nothing typed; say so with what to do.
                            f = fail("xctest_unavailable: 中文/emoji 没有打：testmanagerd 在本次自动化会话里拒绝了 UI 操作（XCTDaemonErrorDomain 41），XCTest 打字不会落地，HID 按键只能打英文。\(XCTRefusal.hint)")
                            f["reason"] = "xctest_unavailable"
                            f["hint"] = XCTRefusal.hint
                            f["setting"] = UIAccess.settingPath
                            f["route"] = "none"
                            f["testmanagerd_refusal"] = XCTRefusal.report
                            f.merge(UIAccess.report) { a, _ in a }
                        }
                        return f
                    }
                }
            }
        }
        for name in names {
            if name == "wake" {
                // Wakes a locked (dark) phone to its lock screen; an unlocked one is left alone.
                if MGXCT.lockState() == 1 {
                    let r = await off { Bridge.button("home") }
                    if let e = bridgeError(r) { return e }
                    done.append("wake")
                } else {
                    done.append("wake (already awake)")
                }
                continue
            }
            if name == "lock" {
                let r = await pressLock()
                if (r["ok"] as? Bool) != true { return r }
                for (k, v) in r["payload"] as? [String: Any] ?? [:] { extra[k] = v }
                done.append(name)
                continue
            }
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
