import Foundation
import UIKit
import Vision

/// The rest of the iPhone commands, named and shaped like the hub's Android
/// gadget: ui.* (accessibility tree read in-app through XCTest, WebDriverAgent as fallback), screen.ocr and
/// screen.find_image (on the phone), input.sequence, trigger.*, app.*,
/// location.*, device.log and device.info.
extension Commands {
    static let matchSpec: [String: Any] = [
        "text": ["type": "string", "description": "Text substring (label or value, case-insensitive)."],
        "desc": ["type": "string", "description": "Accessibility label substring."],
        "id": ["type": "string", "description": "Accessibility identifier (exact or substring)."],
        "class_name": ["type": "string", "description": "Element type substring, e.g. Button, TextField, Cell."],
        "clickable": ["type": "boolean", "description": "Only elements that can be tapped."],
    ]
    static let staleSpec: [String: Any] = ["type": "boolean", "description": "Act even if the element changed or moved more than 8 px since ui.tree/ui.find. Default false: refused as stale."]

    static var moreSpecs: [String: Any] {
        var d: [String: Any] = [:]
        d["ui.windows"] = [
            "description": "The app in front (iOS shows one app at a time): bundle id, name, pid. front_state: app, home_screen, lock_screen, app_switcher (多任务界面 on screen, not an app: switcher_cards lists the card bundle ids; tap a card or swipe up to get back to an app) or springboard (Control Center etc. over an active app); front_state_by says from what (tree, recent_tree, active_apps, lock_state, self = Muse Gadget itself in front).",
            "required": [String: Any](), "optional": [String: Any](), "timeout_ms": 30000,
        ] as [String: Any]
        d["ui.tree"] = [
            "description": "Accessibility elements of the app in front: ref, class, text, desc, id, value, bounds [left, top, right, bottom] and center in the pixels input.touch uses, enabled, offscreen, and what each can do (click, edit, scroll, check); orientation and frame_space (ui, or portrait when XCTest gave landscape frames in portrait points and they were turned). front_state as in ui.windows (app_switcher + switcher_cards when the App Switcher is on screen). Refs last until the next ui.tree or ui.find. Read inside this app through XCTest; an installed WebDriverAgent runner is only a fallback. measure: bytes (result size), elapsed_ms, nodes (same keys on every platform). \(TreeLines.treeDoc)",
            "required": [String: Any](),
            "optional": [
                "max_nodes": ["type": "integer", "description": "Default 300, max 2000."],
                "all": ["type": "boolean", "description": "Also invisible and empty layout elements. Default false."],
                "depth": ["type": "integer", "description": "How many levels the \(thisDevice) walks (built-in reader). Default 30; raise it when a deep element is missing, lower it for speed. The result gives depth and read_ms."],
                "timeout_ms": ["type": "integer", "description": "How long the read may take (default 10000, SpringBoard/home screen 15000)."],
                "format": ["type": "string", "description": TreeLines.specFormat],
                "interactive": ["type": "boolean", "description": TreeLines.specInteractive],
            ],
            "timeout_ms": 60000,
        ] as [String: Any]
        d["ui.alert"] = [
            "description": "A system or app alert on screen (permission prompts, 'Allow notifications', in-app alerts): title, message and buttons with their centers. action=accept taps the last button (Allow/OK), dismiss the first (Don't Allow/Cancel), or button=<text> taps the one with that text. No alert: alert null.",
            "required": [String: Any](),
            "optional": [
                "action": ["type": "string", "description": "get (default), accept or dismiss."],
                "button": ["type": "string", "description": "Tap the button with this text (contains, case-insensitive)."],
            ],
            "timeout_ms": 30000,
        ] as [String: Any]
        d["ui.find"] = [
            "description": "Elements matching text/desc/id/class_name, with refs; scanned = elements read. Alerts, menus and pop-ups are in the app's tree. No match: reason not_found (with a hint) or no_tree; a tree the app does not hand over within its read time (10-15 s, below the shared 20 s search budget): count 0, reason time_budget.",
            "required": [String: Any](),
            "optional": matchSpec.merging([
                "max": ["type": "integer", "description": "Default 20."],
                "include_offscreen": ["type": "boolean", "description": "Also elements not visible now. Default false."],
            ]) { a, _ in a },
            "timeout_ms": 60000,
        ] as [String: Any]
        d["ui.act"] = [
            "description": "Act on an element: click, long_click, set_text (replace its text with text), clear, focus, scroll_forward, scroll_backward, check, select, show_on_screen. Give ref, or find_text for the one visible element with that text. A ref whose element changed is refused as stale.\(TreeLines.actDoc)",
            "required": [String: Any](),
            "optional": [
                "ref": ["type": "integer", "description": "Element ref from ui.tree or ui.find."],
                "find_text": ["type": "string", "description": "Instead of ref: text/desc substring (an exact match wins); must match one visible element, else the candidates are listed."],
                "role": ["type": "string", "description": "find_text: only this class, e.g. Button."],
                "action": ["type": "string", "description": "Default click."],
                "text": ["type": "string", "description": "set_text: the new text."],
                "stale_ok": staleSpec,
                "diff": ["type": "boolean", "description": TreeLines.specDiff],
                "settle": ["type": "boolean", "description": TreeLines.specSettle],
                "settle_ms": ["type": "integer", "description": TreeLines.specSettleMs],
            ],
            "timeout_ms": 60000,
        ] as [String: Any]
        d["ui.wait"] = [
            "description": "Wait until an element matching text/desc/id/class_name appears (or is gone), or with package alone until that app is in front (or not), or with ocr_text until that text shows on screen (OCR, no WebDriverAgent needed). Times out with an error.",
            "required": [String: Any](),
            "optional": matchSpec.merging([
                "package": ["type": "string", "description": "Bundle id. Alone: wait for this app in front."],
                "ocr_text": ["type": "string", "description": "Wait for this text on screen by OCR."],
                "gone": ["type": "boolean", "description": "Wait for it to disappear."],
                "timeout_ms": ["type": "integer", "description": "Default 10000, max 120000."],
            ]) { a, _ in a },
            "timeout_ms": 130000,
        ] as [String: Any]
        d["screen.ocr"] = [
            "description": "Read the text on screen (Apple Vision on the \(thisDevice), Chinese and English): lines with text, rect {x, y, width, height}, center in the pixels input.touch uses, and confidence; score_source vision: Apple Vision's own confidence passed through (accurate mode gives coarse steps such as 0.3/0.5/1.0), a rough signal only. With text: only the lines containing it (found true/false).",
            "required": [String: Any](),
            "optional": [
                "text": ["type": "string", "description": "Find this text (space- and case-insensitive)."],
                "x": ["type": "integer", "description": "Area left (with y, width, height)."],
                "y": ["type": "integer", "description": "Area top."],
                "width": ["type": "integer", "description": "Area width."],
                "height": ["type": "integer", "description": "Area height."],
                "fast": ["type": "boolean", "description": "Quicker, less accurate recognition. Default false."],
            ],
            "timeout_ms": 45000,
        ] as [String: Any]
        d["screen.find_image"] = [
            "description": "Find a picture on screen. The template is cut from the screen now (template_rect, optionally kept with save_as) or a saved one (template = its name). Returns matches with ref, rect, center and score (0-1), best first.",
            "required": [String: Any](),
            "optional": [
                "template": ["type": "string", "description": "A saved template's name."],
                "template_rect": ["type": "object", "description": "Cut the template from the screen now: {x, y, width, height} in input.touch pixels."],
                "save_as": ["type": "string", "description": "Keep the template_rect picture under this name."],
                "threshold": ["type": "number", "description": "Least score to count, 0-1. Default 0.8."],
                "max_matches": ["type": "integer", "description": "Default 5, max 20."],
                "list": ["type": "boolean", "description": "Only list the saved templates."],
                "delete": ["type": "string", "description": "Delete this saved template."],
            ],
            "timeout_ms": 45000,
        ] as [String: Any]
        d["input.sequence"] = [
            "description": "Run many steps back to back in one call. steps is an array of objects with do = tap/double/long/swipe/drag (x, y, end_x, end_y, duration_ms, unit), key (keys as for input.keyboard), type (text), wait (ms), launch (package/name/uri as app.start), act (find_text or ref, action, text, role as ui.act); any step may add repeat, gap_ms and expect ({text} by OCR, {element: {text/desc/id/class_name}}, {image: template name}, {package}, or as on Android {when: text/element/image/window, ...}; gone, timeout_ms; checked before the step; a pointer step without x/y acts where it matched, e.g. tap the text OCR found). The whole list is checked before anything runs. A run that stops returns completed=false, stopped_at and error. steps lists each step's outcome; the whole outcome is unknown when a step is unknown, not_sent when one stopped it (later steps not run), else done.",
            "required": ["steps": ["type": "array", "description": "Step objects, run in order."]],
            "optional": [String: Any](),
            "timeout_ms": 300000,
        ] as [String: Any]
        d["trigger.start"] = [
            "description": "Watch the \(thisDevice) in the background and react when a condition holds: when = text (OCR finds text), element (an element by text/desc/id/class_name appears), image (a saved template shows), foreground (app package comes to front); gone=true reacts when it disappears. steps run as for input.sequence (pointer steps without x/y act on the matched point); no steps = just record. Checks every interval_ms until max_fires, duration_ms or trigger.stop; wait=true returns when done.",
            "required": ["when": ["type": "string", "description": "text / element / image / foreground."]],
            "optional": [
                "text": ["type": "string", "description": "text: what to find; element: text substring."],
                "desc": ["type": "string", "description": "element: label substring."],
                "id": ["type": "string", "description": "element: identifier."],
                "class_name": ["type": "string", "description": "element: type substring."],
                "template": ["type": "string", "description": "image: saved template name."],
                "package": ["type": "string", "description": "foreground: bundle id."],
                "gone": ["type": "boolean", "description": "Fire when it disappears instead."],
                "steps": ["type": "array", "description": "Steps as for input.sequence."],
                "trigger_id": ["type": "string", "description": "Name it (default t1, t2...)."],
                "interval_ms": ["type": "integer", "description": "Default 1500, min 500."],
                "max_fires": ["type": "integer", "description": "Default 1."],
                "duration_ms": ["type": "integer", "description": "Default 600000 (10 min), max 86400000."],
                "wait": ["type": "boolean", "description": "Return when it is done. Default false."],
            ],
            "timeout_ms": 900000,
        ] as [String: Any]
        d["trigger.stop"] = [
            "description": "Stop a trigger (trigger_id) or all of them.",
            "required": [String: Any](),
            "optional": ["trigger_id": ["type": "string", "description": "Which one. Default all."]],
            "timeout_ms": 10000,
        ] as [String: Any]
        d["trigger.list"] = [
            "description": "Triggers with their state, fires and last error.",
            "required": [String: Any](), "optional": [String: Any](), "timeout_ms": 10000,
        ] as [String: Any]
        d["app.list"] = [
            "description": "Installed apps: package (bundle id), label (the name the Home Screen shows, e.g. 设置), name (the bundle's own, often English), version. query matches any of them.",
            "required": [String: Any](),
            "optional": [
                "query": ["type": "string", "description": "Name or bundle id substring."],
                "system": ["type": "boolean", "description": "Include Apple's built-in apps. Default true."],
                "running": ["type": "boolean", "description": "Also say which are running."],
            ],
            "timeout_ms": 30000,
        ] as [String: Any]
        d["app.start"] = [
            "description": "Open an app by bundle id (package) or name, or open a link (https:, tel:, an app's own scheme).",
            "required": [String: Any](),
            "optional": [
                "package": ["type": "string", "description": "Bundle id, e.g. com.apple.mobilesafari."],
                "name": ["type": "string", "description": "App name substring."],
                "uri": ["type": "string", "description": "Link to open."],
                "restart": ["type": "boolean", "description": "Close a running copy first."],
            ],
            "timeout_ms": 30000,
        ] as [String: Any]
        d["app.stop"] = [
            "description": "Close (kill) an app by bundle id or name.",
            "required": [String: Any](),
            "optional": [
                "package": ["type": "string", "description": "Bundle id."],
                "name": ["type": "string", "description": "App name substring."],
            ],
            "timeout_ms": 30000,
        ] as [String: Any]
        d["app.install"] = [
            "description": "Install a signed .ipa from an https url, or from a file in this app's Documents folder (path). The ipa must be signed for this \(thisDevice).",
            "required": [String: Any](),
            "optional": [
                "url": ["type": "string", "description": "https link to the .ipa."],
                "path": ["type": "string", "description": "File name in this app's Documents folder."],
            ],
            "timeout_ms": 600000,
        ] as [String: Any]
        d["app.uninstall"] = [
            "description": "Delete an app by bundle id.",
            "required": ["package": ["type": "string", "description": "Bundle id."]],
            "optional": [String: Any](),
            "timeout_ms": 60000,
        ] as [String: Any]
        d["location.set"] = [
            "description": "Simulate the GPS position (every app sees it) until location.clear.",
            "required": [
                "latitude": ["type": "number", "description": "Latitude, -90..90."],
                "longitude": ["type": "number", "description": "Longitude, -180..180."],
            ],
            "optional": [String: Any](),
            "timeout_ms": 30000,
        ] as [String: Any]
        d["location.clear"] = [
            "description": "Back to the real GPS position.",
            "required": [String: Any](), "optional": [String: Any](), "timeout_ms": 15000,
        ] as [String: Any]
        d["device.log"] = [
            "description": "System log lines for a few seconds: time, process, level, subsystem, message.",
            "required": [String: Any](),
            "optional": [
                "seconds": ["type": "integer", "description": "How long to collect, 1-30. Default 5."],
                "filter": ["type": "string", "description": "Only lines whose process, subsystem or text contain this."],
                "max_lines": ["type": "integer", "description": "Default 200, max 2000."],
            ],
            "timeout_ms": 45000,
        ] as [String: Any]
        d["device.info"] = [
            "description": "Model, iOS version, name, battery, storage, screen size, low power mode, locked. screen_points is the screen in points the way up it is now (orientation, orientation_source; portrait_points, screen_scale), the space ui.* frames and touches use.",
            "required": [String: Any](), "optional": [String: Any](), "timeout_ms": 15000,
        ] as [String: Any]
        d["device.lock"] = [
            "description": "Lock the \(thisDevice) (the side button: XCTest, then HID) and check SpringBoard's lock state; success only when it reads locked. Already locked: already_locked.",
            "required": [String: Any](), "optional": [String: Any](), "timeout_ms": 30000,
        ] as [String: Any]
        d["device.unlock"] = AutoUnlock.unlockSpec
        d["device.unlock_enable"] = AutoUnlock.enableSpec
        return d.merging(fileSpecs) { a, _ in a }
    }

    static func runMore(_ command: String, _ params: [String: Any], link: MuseLink) async -> [String: Any] {
        switch command {
        case "ui.windows": return await uiWindows()
        case "ui.tree": return await uiTree(params)
        case "ui.find": return await uiFind(params)
        case "ui.act": return await uiActSettled(params)
        case "ui.wait": return await uiWait(params)
        case "ui.alert": return await uiAlert(params)
        case "screen.ocr": return await screenOCR(params)
        case "screen.find_image": return await findImage(params)
        case "input.sequence": return await sequence(params)
        case "trigger.start": return await Triggers.start(params)
        case "trigger.stop": return Triggers.stop(params)
        case "trigger.list": return Triggers.list()
        case "app.list": return await appList(params)
        case "app.start": return await appStart(params)
        case "app.stop": return await appStop(params)
        case "app.install": return await appInstall(params)
        case "app.uninstall": return await appUninstall(params)
        case "location.set":
            guard let lat = number(params["latitude"] ?? params["lat"]), let lon = number(params["longitude"] ?? params["lon"]) else {
                return fail("latitude and longitude are required")
            }
            let r = await off { Bridge.locationSet(lat, lon) }
            return bridgeError(r) ?? ok(["latitude": lat, "longitude": lon])
        case "location.clear":
            let r = await off { Bridge.locationClear() }
            return bridgeError(r) ?? ok(["cleared": true, "was_simulating": r["was_simulating"] ?? false])
        case "device.log":
            let seconds = clampInt(number(params["seconds"]), min: 1, max: 30, default: 5)
            let maxLines = clampInt(number(params["max_lines"]), min: 1, max: 2000, default: 200)
            let filter = params["filter"] as? String ?? ""
            let r = await off { Bridge.syslog(seconds: seconds, filter: filter, max: maxLines) }
            if let e = bridgeError(r) { return e }
            return ok(["lines": r["lines"] ?? [], "scanned": r["scanned"] ?? 0, "truncated": r["truncated"] ?? false])
        case "device.info": return await deviceInfo()
        case "device.lock": return await pressLock()
        case "device.unlock": return await AutoUnlock.shared.unlockCommand(params)
        case "device.unlock_enable": return AutoUnlock.shared.enableCommand(params)
        case "file.download": return await fileDownload(params)
        case "file.download_status": return await fileDownloadStatus(params)
        case "file.download_cancel": return await fileDownloadCancel(params)
        default:
            return fail("unknown command \(command)")
        }
    }

    // MARK: - WebDriverAgent (accessibility tree)

    static let wdaPort = 8100
    static let wdaBundleKey = "wda_bundle"
    static var wdaBase: String { "http://127.0.0.1:\(wdaPort)" }

    static func http(_ method: String, _ path: String, body: [String: Any]? = nil, timeout: TimeInterval = 30) async -> [String: Any]? {
        guard let url = URL(string: wdaBase + path) else { return nil }
        var req = URLRequest(url: url, timeoutInterval: timeout)
        req.httpMethod = method
        if let body {
            req.httpBody = try? JSONSerialization.data(withJSONObject: body)
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        }
        guard let (data, _) = try? await URLSession.shared.data(for: req) else { return nil }
        return (try? JSONSerialization.jsonObject(with: data)) as? [String: Any]
    }

    // MARK: - Input through WebDriverAgent (XCTest event synthesis)

    static var wdaSession: String?

    /// A WDA session for W3C actions and typing (made once, remade when WDA restarts).
    static func wdaSessionId() async -> String? {
        if let s = wdaSession, let r = await http("GET", "/session/\(s)", timeout: 3),
           (r["value"] as? [String: Any])?["error"] == nil { return s }
        wdaSession = nil
        guard let r = await http("POST", "/session", body: ["capabilities": ["alwaysMatch": [String: Any](), "firstMatch": [[String: Any]()]] as [String: Any]], timeout: 20) else { return nil }
        let sid = (r["sessionId"] as? String) ?? ((r["value"] as? [String: Any])?["sessionId"] as? String)
        wdaSession = sid
        return sid
    }

    static func wdaOK(_ r: [String: Any]?) -> String? {
        guard let r else { return "WebDriverAgent did not answer" }
        if let v = r["value"] as? [String: Any], let e = v["error"] as? String { return "\(e): \(v["message"] as? String ?? "")" }
        return nil
    }

    /// Touch through WDA: (fx, fy) fractions of the screen. nil when WDA is not running.
    static func wdaTouch(_ action: String, _ fx: Double, _ fy: Double, _ ex: Double?, _ ey: Double?, ms: Int) async -> [String: Any]? {
        guard await wdaAlive(), let sid = await wdaSessionId() else { return nil }
        // WebDriverAgent's viewport coordinates are UI points (it builds the record
        // with the app's orientation itself).
        await ScreenGeo.refresh(open: false)
        let size = ScreenGeo.ui
        func pt(_ a: Double, _ b: Double) -> [String: Any] { ["x": Int(a * Double(size.width)), "y": Int(b * Double(size.height))] }
        var steps: [[String: Any]] = []
        func move(_ p: [String: Any], _ d: Int) { var m = p; m["type"] = "pointerMove"; m["duration"] = d; m["origin"] = "viewport"; steps.append(m) }
        let down: [String: Any] = ["type": "pointerDown", "button": 0], up: [String: Any] = ["type": "pointerUp", "button": 0]
        func pause(_ d: Int) { steps.append(["type": "pause", "duration": d]) }
        switch action {
        case "tap": move(pt(fx, fy), 0); steps.append(down); pause(60); steps.append(up)
        case "double": for _ in 0..<2 { move(pt(fx, fy), 0); steps.append(down); pause(50); steps.append(up); pause(80) }
        case "long": move(pt(fx, fy), 0); steps.append(down); pause(ms); steps.append(up)
        default:
            guard let ex, let ey else { return nil }
            let isDrag = action == "drag"
            move(pt(fx, fy), 0); steps.append(down); pause(isDrag ? 600 : 50); move(pt(ex, ey), ms)
            if isDrag { pause(1000) }
            steps.append(up)
        }
        let finger: [String: Any] = ["type": "pointer", "id": "finger1", "parameters": ["pointerType": "touch"], "actions": steps]
        let body: [String: Any] = ["actions": [finger]]
        ActionTrace.mark()
        if let e = wdaOK(await http("POST", "/session/\(sid)/actions", body: body)) { wdaSession = nil; return fail("WebDriverAgent touch: \(e)") }
        return ok(["via": "wda"])
    }

    /// Type through WDA (any script, no pasteboard). nil when WDA is not running.
    static func wdaType(_ text: String) async -> [String: Any]? {
        guard await wdaAlive(), let sid = await wdaSessionId() else { return nil }
        ActionTrace.mark()
        if let e = wdaOK(await http("POST", "/session/\(sid)/wda/keys", body: ["value": text.map { String($0) }])) { wdaSession = nil; return fail("WebDriverAgent typing: \(e)") }
        return ok(["via": "wda"])
    }

    static func wdaAlive() async -> Bool {
        await http("GET", "/status", timeout: 1.5) != nil
    }

    /// The installed WebDriverAgent runner: the saved choice, else any *.xctrunner app.
    static func wdaRunner() async -> String? {
        if let saved = UserDefaults.standard.string(forKey: wdaBundleKey), !saved.isEmpty { return saved }
        let r = await off { Bridge.apps(all: false) }
        let apps = r["apps"] as? [[String: Any]] ?? []
        let found = apps.compactMap { $0["bundle_id"] as? String }.first { $0.lowercased().hasSuffix(".xctrunner") }
        if let found { UserDefaults.standard.set(found, forKey: wdaBundleKey) }
        return found
    }

    /// WDA answering on 127.0.0.1:8100, starting its runner when needed. nil = ready, else the error.
    static func ensureWDA() async -> String? {
        if await wdaAlive() { return nil }
        guard let bundle = await wdaRunner() else {
            return "WebDriverAgent is not installed: sign and install WebDriverAgentRunner (its bundle id ends in .xctrunner) with the same Apple ID as this app, then try again"
        }
        // It said running but does not answer (tunnel dropped under it): stop the
        // stale runner first, or wdaStart would only report "already".
        if (await off { Bridge.wdaState() }["state"] as? String) == "running" {
            _ = await off { Bridge.wdaStop() }
            try? await Task.sleep(nanoseconds: 500_000_000)
        }
        let r = await off { Bridge.wdaStart(bundle, port: UInt16(wdaPort)) }
        if (r["ok"] as? Bool) != true { return "WebDriverAgent did not start: \(r["error"] ?? "unknown")" }
        let deadline = Date().addingTimeInterval(45)
        while Date() < deadline {
            if Task.isCancelled { return "cancelled" }
            await Commands.steadySleep(500_000_000)
            if await wdaAlive() { return nil }
            let s = await off { Bridge.wdaState() }
            if (s["state"] as? String) == "stopped" {
                return "WebDriverAgent stopped: \(s["error"] as? String ?? "no reason given"). Is it signed with this Apple ID and trusted (Settings › General › VPN & Device Management)?"
            }
        }
        return "WebDriverAgent did not answer within 45 s"
    }

    struct Node {
        var ref: Int
        var cls: String
        var label: String
        var name: String
        var value: String
        var rect: CGRect      // points
        var enabled: Bool
        var visible: Bool
        var actions: [String]
        /// XCTest's selected / keyboard focus (built-in reader): only ui.tree format=lines and
        /// interactive use them; the JSON nodes are unchanged.
        var selected = false
        var focused = false
        var text: String { !label.isEmpty ? label : value }
    }

    static var lastNodes: [Int: Node] = [:] {
        didSet { lastNodesAt = Date(); lastNodesOrientation = ScreenGeo.orientation }
    }
    /// When lastNodes was last written, and the orientation then (AgentOps.aimedNode).
    static var lastNodesAt = Date.distantPast
    static var lastNodesOrientation = 0
    static var rootSize = CGSize(width: 0, height: 0)
    static var activeApp: [String: Any] = [:]

    static let clickTypes: Set<String> = ["Button", "Cell", "Link", "Icon", "Image", "StaticText", "Tab", "MenuItem", "Key", "SegmentedControl", "Switch", "Toggle", "Stepper", "PickerWheel", "SearchField", "TextField", "SecureTextField", "TextView", "CheckBox", "RadioButton", "PageIndicator", "Slider"]
    static let editTypes: Set<String> = ["TextField", "SecureTextField", "SearchField", "TextView"]
    static let scrollTypes: Set<String> = ["ScrollView", "Table", "CollectionView", "WebView", "Picker"]

    static func rect(_ d: Any?) -> CGRect {
        guard let d = d as? [String: Any] else { return .zero }
        return CGRect(x: number(d["x"]) ?? 0, y: number(d["y"]) ?? 0, width: number(d["width"]) ?? 0, height: number(d["height"]) ?? 0)
    }

    // MARK: experiment: the tree read inside this app (XCTest from the DDI, no WDA)

    static var xctLog: [String] = []

    static let xcTypes: [String] = ["Any", "Other", "Application", "Group", "Window", "Sheet", "Drawer", "Alert", "Dialog", "Button",
        "RadioButton", "RadioGroup", "CheckBox", "DisclosureTriangle", "PopUpButton", "ComboBox", "MenuButton", "ToolbarButton", "Popover", "Keyboard",
        "Key", "NavigationBar", "TabBar", "TabGroup", "Toolbar", "StatusBar", "Table", "TableRow", "TableColumn", "Outline",
        "OutlineRow", "Browser", "CollectionView", "Slider", "PageIndicator", "ProgressIndicator", "ActivityIndicator", "SegmentedControl", "Picker", "PickerWheel",
        "Switch", "Toggle", "Link", "Image", "Icon", "SearchField", "ScrollView", "ScrollBar", "StaticText", "TextField",
        "SecureTextField", "DatePicker", "TextView", "Menu", "MenuItem", "MenuBar", "MenuBarItem", "Map", "WebView", "IncrementArrow",
        "DecrementArrow", "Timeline", "RatingIndicator", "ValueIndicator", "SplitGroup", "Splitter", "RelevanceIndicator", "ColorWell", "HelpTag", "Matte",
        "DockItem", "Ruler", "RulerMarker", "Grid", "LevelIndicator", "Cell", "LayoutArea", "LayoutItem", "Handle", "Stepper",
        "Tab", "TouchBar", "StatusItem"]

    static func xctNote(_ line: String) {
        xctLog.append(line)
        if xctLog.count > 30 { xctLog.removeFirst() }
    }

    /// This app's own XCTest, ready to read the screen's controls (no automation
    /// mode, no banner). nil = ready, else why not and what to do.
    static func ensureInProcess(force: Bool = false) async -> String? {
        // 27+: automation the idle stop ended comes back first, as 开启 turns it on.
        if let e = await XCTSession.shared.reopenAfterIdle() { return e }
        return await XCTSession.shared.ready(.read, force: force)
    }

    /// Run blocking XCTest work off the caller; its error string or nil.
    static func offText(_ work: @escaping @Sendable () -> String?) async -> String? {
        let r = await off { ["error": work() ?? NSNull()] }
        return r["error"] as? String
    }

    /// The app in front (its pid in lastFrontPid, 0 = SpringBoard).
    static func frontmostBundle() async -> String {
        // One ask (as WebDriverAgent): XCTest's accessibility client names the
        // active apps' pids; testmanagerd, or the process list, their bundle ids.
        var r = await off { MGXCT.frontApp(4) as? [String: Any] ?? [:] }
        // Muse Gadget itself in front: frontApp leaves our own pid out of its list, so
        // XCTest "names no active app" although nothing is wrong (device report
        // 2027-01-02, iPhone 27.2.1, 2accd53: selftest "app in front" failed with this app
        // in front; with Notes in front it passed). UIApplication.applicationState is
        // .active only while this app is "running in the foreground and currently
        // receiving events" (developer.apple.com/documentation/uikit/uiapplication/state/active),
        // so that answers it without another XCTest or testmanagerd call, and without
        // assuming SpringBoard. Control Center, the App Switcher or another app over us
        // make it .inactive/.background, and then the list decides as before.
        if (r["pids"] as? [NSNumber] ?? []).isEmpty, let mine = selfInFront(listed: (r["self_active"] as? Bool) == true) {
            return mine
        }
        if (r["pids"] as? [NSNumber] ?? []).isEmpty, await escalate("no active apps") {
            r = await off { MGXCT.frontApp(4) as? [String: Any] ?? [:] }
            if (r["pids"] as? [NSNumber] ?? []).isEmpty, let mine = selfInFront(listed: (r["self_active"] as? Bool) == true) {
                return mine
            }
        }
        // SpringBoard is always active: only SpringBoard besides us while we are .active
        // is us in front too (never "SpringBoard in front").
        let listedSelf = (r["self_active"] as? Bool) == true
        if (r["bundle_id"] as? String) == "com.apple.springboard", let mine = selfInFront(listed: listedSelf) { return mine }
        // A view service (DockFolderViewService, a share sheet) is never the app in front:
        // the next listed app that is neither SpringBoard nor a view service, else SpringBoard.
        if let b = r["bundle_id"] as? String, isViewService(b) {
            let names = r["active"] as? [String] ?? []
            let pids = (r["pids"] as? [NSNumber] ?? []).map { $0.intValue }
            let pairs = Array(zip(pids, names))
            if let app = pairs.first(where: { $0.1 != "com.apple.springboard" && !isViewService($0.1) && !$0.1.hasPrefix("pid ") }) {
                r["bundle_id"] = app.1; r["pid"] = NSNumber(value: app.0); r["how"] = "not_view_service"
            } else {
                if let mine = selfInFront(listed: listedSelf) { return mine }
                let sb = pairs.first { $0.1 == "com.apple.springboard" }
                r["bundle_id"] = "com.apple.springboard"; r["pid"] = NSNumber(value: sb?.0 ?? 0); r["how"] = "view_service_only"
            }
        }
        if let b = r["bundle_id"] as? String, !b.isEmpty {
            lastFrontPid = (r["pid"] as? NSNumber)?.intValue ?? 0
            let how = r["how"] as? String ?? ""
            lastFrontHow = ["how": how, "active": r["active"] ?? [], "source": "xctest",
                            "confidence": how == "on_screen" || how == "only" ? "high" : "medium"]
            return b
        }
        let pids = (r["pids"] as? [NSNumber] ?? []).map { $0.intValue }
        let byPid = await runningApps()
        if !pids.isEmpty {
            // SpringBoard is always active: the first other app is in front.
            let named = pids.map { ($0, byPid[$0] ?? "pid \($0)") }
            if let hit = named.first(where: { byPid[$0.0] != nil && $0.1 != "com.apple.springboard" && !isViewService($0.1) }) {
                lastFrontPid = hit.0
                lastFrontHow = ["how": "not_springboard", "active": named.map { $0.1 }, "source": "xctest_pids+process_list", "confidence": "medium"]
                return hit.1
            }
            if named.contains(where: { $0.1 == "com.apple.springboard" }) {
                if let mine = selfInFront(listed: listedSelf) { return mine }
                lastFrontPid = 0
                lastFrontHow = ["how": "only", "active": named.map { $0.1 }, "source": "xctest_pids+process_list", "confidence": "medium"]
                return "com.apple.springboard"
            }
            xctNote("front app: active pids \(pids) not in the process list")
        } else {
            xctNote("front app: XCTest named no active app")
        }
        // No answer: read SpringBoard's tree (pid 0) for lack of anything better, but
        // never report it as known: ui.windows and the selftest say "unknown" and why.
        // (Asking each running app's XCUIApplication its state made XCTest wait per
        // app and, on a timeout, end this app. The process list names running apps,
        // not the one in front.)
        let access = UIAccess.current
        let why = access.state == .denied
            ? "testmanagerd refuses this app's UI requests (\(access.why)), so XCTest names no active app"
            : "XCTest named no active app (ui_access \(access.state.rawValue))"
        lastFrontPid = 0
        lastFrontHow = ["how": "no_active_app", "source": "none", "confidence": "none", "why": why]
        return "com.apple.springboard"
    }

    /// This app's bundle id when it is the app in front (applicationState .active, read
    /// on the main actor), setting lastFrontPid / lastFrontHow (how "self"); else nil.
    /// lastFrontPid is our own pid only when XCTest listed it among the active apps (tree
    /// reads find the element there), else 0 as before (SpringBoard's element).
    static func selfInFront(listed: Bool) -> String? {
        guard UIApplication.shared.applicationState == .active,
              let mine = Bundle.main.bundleIdentifier, !mine.isEmpty else { return nil }
        lastFrontPid = listed ? Int(getpid()) : 0
        lastFrontHow = ["how": "self", "active": [mine], "source": listed ? "xctest_self+application_state" : "application_state",
                        "confidence": "high"]
        return mine
    }

    /// pid -> bundle id of the running apps (this one left out), from the process
    /// list matched against the installed apps' paths.
    static func runningApps() async -> [Int: String] {
        // Process paths and app paths come in different forms ("file://",
        // "/private/var/..." vs "/var/...", a trailing "/"): compare them normalized,
        // and fall back to the .app folder name when the full path still differs.
        func norm(_ p: String) -> String {
            var s = p.replacingOccurrences(of: "file://", with: "")
            s = s.removingPercentEncoding ?? s
            if s.hasPrefix("/private/") { s.removeFirst("/private".count) }
            while s.hasSuffix("/") { s.removeLast() }
            return s
        }
        func appDir(_ p: String) -> String? {
            guard let r = p.range(of: ".app", options: .backwards) else { return nil }
            return (String(p[..<r.upperBound]) as NSString).lastPathComponent
        }
        let pr = await off { Bridge.processes() }
        let procs: [(Int, String)] = (pr["processes"] as? [[String: Any]] ?? []).compactMap { p in
            guard let path = p["path"] as? String else { return nil }
            return ((p["pid"] as? NSNumber)?.intValue ?? 0, norm(path))
        }
        let ar = await off { Bridge.apps(all: true) }
        let apps = ar["apps"] as? [[String: Any]] ?? []
        let mine = Bundle.main.bundleIdentifier ?? ""
        var byPid: [Int: String] = [:]
        for a in apps {
            guard let b = a["bundle_id"] as? String, b != mine else { continue }
            let base = norm(a["path"] as? String ?? "")
            guard !base.isEmpty else { continue }
            let dir = appDir(base)
            let hits = procs.filter { $0.1.hasPrefix(base + "/") || $0.1 == base || (dir != nil && appDir($0.1) == dir) }
            for h in hits where h.0 > 0 { byPid[h.0] = b }
        }
        // SpringBoard is not an installed app: name it by its executable.
        for (pid, path) in procs where path.hasSuffix("/SpringBoard") || path.hasSuffix("/SpringBoard.app") {
            byPid[pid] = "com.apple.springboard"
        }
        return byPid
    }

    /// The pid frontmostBundle found the app in front by (0 = by the old way).
    static var lastFrontPid = 0
    /// How frontmostBundle picked it, for ui.windows: how (on_screen, not_springboard,
    /// only, state, none_in_front) and the active apps it chose from.
    static var lastFrontHow: [String: Any] = [:]

    /// Seconds a tree read may take: SpringBoard (the home screen, with every
    /// page and widget) answers slower than an app. ui.tree timeout_ms sets one read's.
    static func treeWait(_ bundle: String, _ override: Double? = nil) -> Double {
        if let override, override > 0 { return override }
        return bundle == "com.apple.springboard" ? 15 : 10
    }

    /// One tree read's own limits (ui.tree depth / max_children / timeout_ms), handed
    /// down instead of set globally, so reads at the same time do not change each other's.
    struct TreeLimits {
        var depth: Int32 = -1          // -1 = the global setting
        var maxChildren: Int32 = -1    // -1 = the global setting, 0 = no limit
        var timeout: Double? = nil
    }

    /// testmanagerd refuses accessibility requests ("Not authorized for
    /// performing UI testing actions", no active apps) until automation mode is
    /// on: turn it on once and say whether to ask again.
    static func escalate(_ why: String) async -> Bool {
        if await XCTSession.shared.writing { return false }
        xctNote("读控件被拒（\(why)），开启自动化后重试")
        return await XCTSession.shared.ready(.write) == nil
    }

    static func notAuthorized(_ e: String) -> Bool {
        e.localizedCaseInsensitiveContains("not authorized") || e.localizedCaseInsensitiveContains("authoriz")
    }

    static func readTreeInProcess(_ limits: TreeLimits = TreeLimits()) async -> (nodes: [Node], error: String?) {
        if let e = await ensureInProcess() { return ([], e) }
        var bundle = await frontmostBundle()
        func readOnce(_ bundle: String) async -> [String: Any] {
            let pid = Int32(lastFrontPid)
            let wait = treeWait(bundle, limits.timeout)
            let (depth, children) = (limits.depth, limits.maxChildren)
            // Off the main thread: the read waits up to `wait` s.
            return await off {
                var err: NSString?
                if let root = MGXCT.tree(ofPid: pid, timeout: wait, depth: depth, maxChildren: children, error: &err) { return ["root": root] }
                return ["error": (err as String?) ?? "?"]
            }
        }
        var read = await readOnce(bundle)
        if read["root"] == nil, notAuthorized(read["error"] as? String ?? ""), await escalate("tree") {
            bundle = await frontmostBundle()
            read = await readOnce(bundle)
        }
        guard let root = read["root"] as? [String: Any] else {
            let e = read["error"] as? String ?? "?"
            UIAccess.note(e)
            let front = (lastFrontHow["confidence"] as? String) == "none" ? "the app in front (unknown; read SpringBoard)" : bundle
            return ([], "tree of \(front): \(e)")
        }
        UIAccess.okAbout(pid: lastFrontPid, "tree_read")
        lastTreeBundle = bundle
        var nodes: [Node] = []
        func walk(_ d: [String: Any]) {
            let t = Int(number(d["type"]) ?? 0)
            let cls = t >= 0 && t < xcTypes.count ? xcTypes[t] : "Other"
            let label = d["label"] as? String ?? ""
            let title = d["title"] as? String ?? ""
            let value = d["value"] as? String ?? ""
            var actions: [String] = []
            if clickTypes.contains(cls) { actions.append("click") }
            if editTypes.contains(cls) { actions.append("edit") }
            if scrollTypes.contains(cls) { actions.append("scroll") }
            if cls == "Switch" || cls == "Toggle" || cls == "CheckBox" { actions.append("check") }
            let r = rect(d["frame"])
            nodes.append(Node(ref: nodes.count + 1, cls: cls, label: label.isEmpty ? title : label, name: d["identifier"] as? String ?? "",
                              value: value, rect: r, enabled: (d["enabled"] as? Bool) ?? true,
                              visible: r.width > 0 && r.height > 0, actions: actions,
                              selected: (d["selected"] as? Bool) ?? false, focused: (d["focused"] as? Bool) ?? false))
            for c in d["children"] as? [[String: Any]] ?? [] { walk(c) }
        }
        walk(root)
        if bundle == "com.apple.springboard" {
            let m = switcherMarkers(nodes)
            lastSpringboardTree = (at: Date(), switcher: m.switcher, cards: m.cards, overlay: systemOverlay(nodes))
        }
        if let first = nodes.first, first.rect.width > 0 {
            activeApp = ["name": first.label, "bundle_id": bundle]
        }
        nodes = await toUI(nodes)
        return (nodes, nil)
    }

    /// Read the tree of the app in front. nil + error when WDA is not there.
    static func readTree(_ limits: TreeLimits = TreeLimits()) async -> (nodes: [Node], error: String?) {
        lastTreeBundle = nil
        // Experiment first: inside this app, no WebDriverAgent needed.
        if UserDefaults.standard.object(forKey: "xct_inprocess") as? Bool ?? true {
            let r = await readTreeInProcess(limits)
            if r.error == nil { return r }
            if await wdaRunner() == nil { return ([], "built-in tree (experiment) failed: \(r.error ?? "") ; and no WebDriverAgent installed") }
        }
        if let e = await ensureWDA() { return ([], e) }
        guard let r = await http("GET", "/source?format=json", timeout: 45), let root = r["value"] as? [String: Any] else {
            return ([], "WebDriverAgent gave no tree")
        }
        var nodes: [Node] = []
        func walk(_ d: [String: Any]) {
            let type = (d["type"] as? String ?? "").replacingOccurrences(of: "XCUIElementType", with: "")
            let cls = type.isEmpty ? "Other" : type
            let label = d["label"] as? String ?? ""
            let name = (d["name"] as? String) ?? (d["rawIdentifier"] as? String) ?? ""
            let value: String
            if let v = d["value"] as? String { value = v } else if let v = d["value"] as? NSNumber { value = v.stringValue } else { value = "" }
            let enabled = (d["isEnabled"] as? Bool) ?? ((d["isEnabled"] as? String) != "0")
            let visible = (d["isVisible"] as? Bool) ?? ((d["isVisible"] as? String) != "0")
            var actions: [String] = []
            if clickTypes.contains(cls) { actions.append("click") }
            if editTypes.contains(cls) { actions.append("edit") }
            if scrollTypes.contains(cls) { actions.append("scroll") }
            if cls == "Switch" || cls == "Toggle" || cls == "CheckBox" { actions.append("check") }
            nodes.append(Node(ref: nodes.count + 1, cls: cls, label: label, name: name, value: value,
                              rect: rect(d["rect"] ?? d["frame"]), enabled: enabled, visible: visible, actions: actions))
            for c in d["children"] as? [[String: Any]] ?? [] { walk(c) }
        }
        walk(root)
        if let first = nodes.first, first.rect.width > 0 {
            activeApp = ["name": first.label, "class": first.cls]
        }
        nodes = await toUI(nodes)
        return (nodes, nil)
    }

    /// A tree's frames in UI points (ScreenGeo): the screen's size in the orientation now
    /// is what frames are measured against (rootSize), not the app's own frame, which
    /// XCTest can give with portrait sizes in landscape, and which is smaller than the
    /// screen for an iPad app in a window (Stage Manager, Split View, Slide Over).
    static func toUI(_ nodes: [Node]) async -> [Node] {
        await ScreenGeo.refresh(open: false)
        ScreenGeo.frameSpace = ScreenGeo.space(of: nodes.dropFirst().map(\.rect),
                                               windows: nodes.filter { $0.cls == "Window" }.map(\.rect))
        rootSize = ScreenGeo.ui
        if imageSize.width <= 0 { imageSize = rootSize }
        guard ScreenGeo.frameSpace == "portrait" else { return nodes }
        return nodes.map { n in
            var m = n
            m.rect = ScreenGeo.fromPortrait(n.rect)
            return m
        }
    }

    /// Points -> the pixels input.touch uses (the last screen.capture image).
    static func px(_ p: CGFloat, _ axis: CGFloat, _ img: CGFloat) -> Int {
        guard axis > 0 else { return Int(p) }
        return Int((p / axis * img).rounded())
    }

    static func bounds(_ r: CGRect) -> [Int] {
        [px(r.minX, rootSize.width, imageSize.width), px(r.minY, rootSize.height, imageSize.height),
         px(r.maxX, rootSize.width, imageSize.width), px(r.maxY, rootSize.height, imageSize.height)]
    }

    static func describe(_ n: Node) -> [String: Any] {
        let b = bounds(n.rect)
        var d: [String: Any] = ["ref": n.ref, "class": n.cls, "bounds": b, "center": [(b[0] + b[2]) / 2, (b[1] + b[3]) / 2]]
        if !n.label.isEmpty { d["text"] = n.label }
        if !n.value.isEmpty && n.value != n.label { d["value"] = n.value }
        if !n.name.isEmpty && n.name != n.label { d["id"] = n.name }
        if !n.label.isEmpty { d["desc"] = n.label }
        if !n.enabled { d["enabled"] = false }
        if !n.visible || !onScreen(n.rect) { d["offscreen"] = true }
        if !n.actions.isEmpty { d["actions"] = n.actions }
        return d
    }

    static func onScreen(_ r: CGRect) -> Bool {
        guard rootSize.width > 0 else { return true }
        return r.width > 0 && r.height > 0 && r.intersects(CGRect(origin: .zero, size: rootSize))
    }

    static func treeError(_ e: String, source: String = "tree") -> [String: Any] {
        // A refusal (41) marks the automation session actions_refused on 27+ (XCTRefusal).
        UIAccess.note(e, source: source)
        let refused = UIAccess.isDenial(e) || UIAccess.current.state == .denied
        // Below 27: no system application element / no accessibility client is how
        // XCTDaemonErrorDomain 41 (no UI-testing authorization) shows in a tree read.
        let explicit41 = e.contains("Code=41") || e.contains("XCTDaemonErrorDomain 41")
        let legacy41 = explicit41 || (XCTSession.path == .legacy
            && (refused || e.contains("no system application element") || e.contains("accessibility client not loaded") || e.contains("XCTDaemonErrorDomain")))
        var r: [String: Any]
        if legacy41 {
            r = fail("\(e) — 多半是 XCTDaemonErrorDomain 41：testmanagerd 没把本 App 当成已授权的 UI 测试进程，读界面、点按、打字都会被拒。\(UIAccess.hint)")
            r["xctest_error"] = "XCTDaemonErrorDomain 41"
            r["signing"] = Signing.report
        } else {
            r = fail(refused ? "\(e) — testmanagerd 不让本 App 读界面。\(UIAccess.hint)" : e)
        }
        r["reason"] = "no_tree"
        if refused || legacy41 { r["hint"] = UIAccess.hint; r["setting"] = UIAccess.settingPath }
        r.merge(UIAccess.report) { a, _ in a }
        return r
    }

    /// The bundle id of the app in front: built-in (experiment) first, else WebDriverAgent.
    static func activeBundle() async -> (String?, String?) {
        if UserDefaults.standard.object(forKey: "xct_inprocess") as? Bool ?? true, await ensureInProcess() == nil {
            return (await frontmostBundle(), nil)
        }
        if let e = await ensureWDA() { return (nil, e) }
        let info = (await http("GET", "/wda/activeAppInfo"))?["value"] as? [String: Any] ?? [:]
        return (info["bundleId"] as? String ?? "", nil)
    }

    static func uiWindows() async -> [String: Any] {
        if XCTSession.path == .modern { return await uiWindowsModern() }
        let (found, e) = await activeBundle()
        // Not known: say so (and why) instead of naming SpringBoard as if sure, always
        // as ok=false with reason front_unknown (also when XCTest could not even start).
        let unknownWhy: String? = found == nil || found?.isEmpty == true
            ? (e ?? "no app named as in front")
            : ((lastFrontHow["confidence"] as? String) == "none" ? "\(lastFrontHow["why"] ?? "XCTest named no active app")" : nil)
        if let unknownWhy {
            var r = fail("front_unknown: the app in front is unknown: \(unknownWhy)"
                         + (UIAccess.current.state == .denied ? "。\(UIAccess.hint)" : ""))
            r["reason"] = "front_unknown"
            r["source"] = "none"
            r["confidence"] = "none"
            if UIAccess.current.state == .denied { r["hint"] = UIAccess.hint; r["setting"] = UIAccess.settingPath }
            r.merge(UIAccess.report) { a, _ in a }
            return r
        }
        // SpringBoard read now and settled while a switch is under way (FrontCheck.swift).
        let (bundle, front) = await settledFront(found ?? "")
        let names = await localizedNames()
        var p: [String: Any] = ["windows": [["id": 0, "package": bundle, "title": names[bundle] ?? bundle, "active": true]]]
        for (k, v) in lastFrontHow {
            switch k {
            case "how": p["front_by"] = v
            case "active": p["active_apps"] = v
            default: p[k] = v
            }
        }
        p.merge(front) { _, b in b }
        return ok(p)
    }

    /// ui.windows on iOS 27+: 433cf68's (an XCTest that could not start gives the tree
    /// error; front_unknown only when XCTest named no app), plus front_state from a fresh
    /// SpringBoard read (settledFront).
    static func uiWindowsModern() async -> [String: Any] {
        let (named, e) = await activeBundle()
        guard let named else { return treeError(e ?? "no tree", source: "ui.windows") }
        // Not known: say so (and why) instead of naming SpringBoard as if sure.
        if (lastFrontHow["confidence"] as? String) == "none" {
            var r = fail("the app in front is unknown: \(lastFrontHow["why"] ?? "XCTest named no active app")"
                         + (UIAccess.current.state == .denied ? "。\(UIAccess.hint)" : ""))
            r["reason"] = "front_unknown"
            r["source"] = "none"
            r["confidence"] = "none"
            if UIAccess.current.state == .denied { r["hint"] = UIAccess.hint; r["setting"] = UIAccess.settingPath }
            r.merge(UIAccess.report) { a, _ in a }
            return r
        }
        // SpringBoard read now and settled while a switch is under way (FrontCheck.swift).
        let (bundle, front) = await settledFront(named)
        let names = await localizedNames()
        var p: [String: Any] = ["windows": [["id": 0, "package": bundle, "title": names[bundle] ?? bundle, "active": true]]]
        for (k, v) in lastFrontHow {
            switch k {
            case "how": p["front_by"] = v
            case "active": p["active_apps"] = v
            default: p[k] = v
            }
        }
        p.merge(front) { _, b in b }
        return ok(p)
    }

    /// The first Alert (or Sheet with buttons) in an app's tree, as {title, message, buttons}.
    static func findAlert(_ root: [String: Any]) -> [String: Any]? {
        func type(_ d: [String: Any]) -> Int { (d["type"] as? NSNumber)?.intValue ?? 0 }
        func texts(_ d: [String: Any], _ out: inout [String], _ buttons: inout [[String: Any]]) {
            let t = type(d)
            let label = (d["label"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            if t == 9 {         // Button
                if !label.isEmpty {
                    let r = rect(d["frame"])
                    buttons.append(["text": label, "frame": r])
                }
                return
            }
            if t == 48, !label.isEmpty { out.append(label) }     // StaticText
            for c in d["children"] as? [[String: Any]] ?? [] { texts(c, &out, &buttons) }
        }
        var found: [String: Any]?
        func walk(_ d: [String: Any]) {
            if found != nil { return }
            if type(d) == 7 {   // Alert
                var lines: [String] = []
                var buttons: [[String: Any]] = []
                texts(d, &lines, &buttons)
                let title = (d["label"] as? String).flatMap { $0.isEmpty ? nil : $0 } ?? lines.first ?? ""
                let message = lines.filter { $0 != title }.joined(separator: "\n")
                found = ["title": title, "message": message, "buttons": buttons]
                return
            }
            for c in d["children"] as? [[String: Any]] ?? [] { walk(c) }
        }
        walk(root)
        return found
    }

    static func uiAlert(_ params: [String: Any]) async -> [String: Any] {
        if let e = await ensureInProcess() { return treeError(e) }
        let front = await frontmostBundle()
        var alert: [String: Any]?
        var owner = ""
        let frontPid = Int32(lastFrontPid)
        for (bundle, pid) in [(front, frontPid), ("com.apple.springboard", Int32(0))] where alert == nil {
            let wait = min(treeWait(bundle), 8)
            let read = await off {
                var err: NSString?
                if let root = MGXCT.tree(ofPid: pid, timeout: wait, error: &err) { return ["root": root] }
                return [:]
            }
            if let root = read["root"] as? [String: Any], var a = findAlert(root) {
                // Button frames in UI points, measured against the screen now.
                await ScreenGeo.refresh(open: false)
                var all: [CGRect] = []
                var windows: [CGRect] = []
                func collect(_ d: [String: Any]) {
                    let r = rect(d["frame"])
                    all.append(r)
                    if (d["type"] as? NSNumber)?.intValue == 4 { windows.append(r) }
                    for c in d["children"] as? [[String: Any]] ?? [] { collect(c) }
                }
                collect(root)
                let space = ScreenGeo.space(of: Array(all.dropFirst()), windows: windows)
                a["buttons"] = (a["buttons"] as? [[String: Any]] ?? []).map { b -> [String: Any] in
                    var m = b
                    if space == "portrait", let r = b["frame"] as? CGRect { m["frame"] = ScreenGeo.fromPortrait(r) }
                    return m
                }
                rootSize = ScreenGeo.ui
                if imageSize.width <= 0 { imageSize = rootSize }
                alert = a
                owner = bundle
            }
            if bundle == "com.apple.springboard" { break }
        }
        guard var a = alert else { return ok(["alert": NSNull()]) }
        let frames = (a["buttons"] as? [[String: Any]] ?? [])
        a["buttons"] = frames.map { b -> [String: Any] in
            let r = b["frame"] as? CGRect ?? .zero
            let bb = bounds(r)
            return ["text": b["text"] ?? "", "center": [(bb[0] + bb[2]) / 2, (bb[1] + bb[3]) / 2]]
        }
        a["app"] = owner
        let action = (params["action"] as? String ?? "get").lowercased()
        var pick: [String: Any]?
        if let want = params["button"] as? String, !want.isEmpty {
            pick = frames.first { ($0["text"] as? String ?? "").range(of: want, options: [.caseInsensitive]) != nil }
            if pick == nil { var r = fail("no button '\(want)' on the alert"); r["alert"] = a; return r }
        } else if action == "accept" {
            pick = frames.last
        } else if action == "dismiss" {
            pick = frames.first
        } else if action != "get" {
            return fail("action must be get, accept or dismiss")
        }
        guard let p = pick, let r = p["frame"] as? CGRect, r.width > 0 else {
            if pick != nil { return fail("the alert's button has no position") }
            return ok(["alert": a])
        }
        let size = ScreenGeo.ui
        let (fx, fy) = (Double(r.midX / size.width), Double(r.midY / size.height))
        if let e = await tapFraction(fx, fy, via: params["via"] as? String) { return e }
        return ok(["alert": a, "tapped": p["text"] ?? ""])
    }

    static func uiTree(_ params: [String: Any]) async -> [String: Any] {
        // depth: how many levels the phone walks (default 30; deeper is slower).
        // This read's own limits (never the globals: another read may be running).
        var limits = TreeLimits()
        if let d = number(params["depth"]) { limits.depth = Int32(clampInt(d, min: 3, max: 200, default: 30)) }
        limits.maxChildren = Int32(clampInt(number(params["max_children"]), min: 0, max: 5000, default: 60))
        if let t = number(params["timeout_ms"]) { limits.timeout = max(2, min(t / 1000, 60)) }
        let started = Date()
        let (nodes, error) = await readTree(limits)
        let readMs = Int(Date().timeIntervalSince(started) * 1000)
        let usedDepth = limits.depth >= 0 ? Int(limits.depth) : Int(MGXCT.snapshotDepth())
        if let error {
            var r = treeError(error)
            r["read_ms"] = readMs
            r["depth"] = usedDepth
            for (k, v) in lastFrontHow { r[k == "how" ? "front_by" : "active_apps"] = v }
            return r
        }
        let all = jsonBool(params["all"]) ?? false
        let maxNodes = clampInt(number(params["max_nodes"]), min: 1, max: 2000, default: 300)
        lastNodes = Dictionary(uniqueKeysWithValues: nodes.map { ($0.ref, $0) })
        var out: [[String: Any]] = []
        var lineSource: [[String: Any]] = []
        var skipped = 0
        for n in nodes {
            if !all {
                if !n.visible || !onScreen(n.rect) { skipped += 1; continue }
                if n.cls == "Other" && n.label.isEmpty && n.value.isEmpty && n.name.isEmpty { skipped += 1; continue }
            }
            if out.count >= maxNodes { skipped += 1; continue }
            out.append(describe(n))
            lineSource.append(describeForLines(n))
        }
        var payload: [String: Any] = ["nodes": out, "count": out.count, "skipped": skipped,
                   "image_width": Int(imageSize.width), "image_height": Int(imageSize.height),
                   "orientation": ScreenGeo.name(ScreenGeo.orientation), "frame_space": ScreenGeo.frameSpace,
                   "app": activeApp["name"] ?? "", "depth": usedDepth, "read_ms": readMs, "scanned": nodes.count,
                   "max_children": Int(limits.maxChildren)]
        // What is in front (app / home_screen / lock_screen / app_switcher) from this read.
        if let b = lastTreeBundle { payload.merge(frontState(bundle: b, nodes: nodes)) { _, n in n } }
        // A web view or a canvas: the tree has almost no text. Add what OCR reads, with
        // centers input.touch takes, so one call is enough.
        let forceOcr = jsonBool(params["ocr"]) == true
        if forceOcr || (!all && (jsonBool(params["ocr_fallback"]) ?? true) && thin(out)), let items = await ocrItems() {
            payload["ocr_items"] = items
            if !forceOcr { payload["hint"] = "the accessibility tree has almost no text here (web view or drawn UI): ocr_items are read from the screen; tap their center with input.touch" }
        }
        // format=lines / interactive (TreeLines.swift, the same lines as every platform), and
        // this reading as the baseline ui.act diff=true compares with.
        var source = payload
        source["nodes"] = lineSource
        let (header, elems) = TreeLines.normalize(source)
        let interactive = jsonBool(params["interactive"]) ?? false
        actBaseline = (shown: TreeLines.select(elems, interactive: false), scope: header.scope, interactive: interactive)
        var shownCount = out.count
        if (params["format"] as? String) == "lines" {
            let (text, shown) = TreeLines.render(header, elems, interactive: interactive, payload: source)
            var lp: [String: Any] = ["format": "lines", "lines": text, "count": shown.count, "interactive": interactive]
            for k in ["truncated", "note", "hint", "reason"] where payload[k] != nil { lp[k] = payload[k] }
            payload = lp
            shownCount = shown.count
        } else if interactive {
            let kept = Set(TreeLines.select(elems, interactive: true).map { $0.src })
            let nodesKept = out.enumerated().filter { kept.contains($0.offset) }.map { $0.element }
            payload["nodes"] = nodesKept
            payload["count"] = nodesKept.count
            payload["interactive"] = true
            shownCount = nodesKept.count
        }
        // Same keys as every platform (musegadget/treemeasure.py): result size as compact
        // JSON, time the command took here, elements returned.
        payload["measure"] = treeMeasure(payload, elapsedMs: Int(Date().timeIntervalSince(started) * 1000), nodes: shownCount)
        return ok(payload)
    }

    /// describe(n) plus XCTest's selected / focused, what TreeLines reads (JSON nodes unchanged).
    static func describeForLines(_ n: Node) -> [String: Any] {
        var d = describe(n)
        if n.selected { d["selected"] = true }
        if n.focused { d["focused"] = true }
        return d
    }

    /// The last ui.tree (or ui.act diff) reading: what ui.act diff=true compares with.
    static var actBaseline: (shown: [TreeLines.Elem], scope: String, interactive: Bool)? = nil

    /// One reading for ui.act settle / diff through the same accessibility path ui.tree
    /// uses (readTree: the in-process snapshot, nothing else sent to testmanagerd), kept
    /// to ui.tree's default filter. Refs are not handed out here (lastNodes untouched).
    static func settleRead(timeout: Double) async -> (nodes: [Node], header: TreeLines.Header, elems: [TreeLines.Elem], source: [String: Any])? {
        var limits = TreeLimits()
        limits.timeout = max(2, min(timeout, 10))
        let (nodes, error) = await readTree(limits)
        if error != nil { return nil }
        var list: [[String: Any]] = []
        for n in nodes {
            if !n.visible || !onScreen(n.rect) { continue }
            if n.cls == "Other" && n.label.isEmpty && n.value.isEmpty && n.name.isEmpty { continue }
            if list.count >= 300 { break }
            list.append(describeForLines(n))
        }
        let source: [String: Any] = ["nodes": list, "image_width": Int(imageSize.width), "image_height": Int(imageSize.height),
                                     "orientation": ScreenGeo.name(ScreenGeo.orientation), "app": activeApp["name"] ?? ""]
        let (h, e) = TreeLines.normalize(source)
        return (nodes, h, e, source)
    }

    /// ui.act, then (diff / settle) wait until two readings in a row are the same or
    /// settle_ms (default 1500, max 5000) passes, as musegadget/actsettle.py does on the
    /// other platforms. diff: changes (+ - ~ lines) and new_refs against the last ui.tree,
    /// or tree_lines with diff_fallback; the last reading's refs become the ones to use
    /// (lastNodes, as a ui.tree would). settle alone hands out no refs. The action itself,
    /// its stale-ref refusal and the <27 hit_mismatch / hit_note rules are uiAct's, unchanged.
    static func uiActSettled(_ params: [String: Any]) async -> [String: Any] {
        var r = await uiAct(params)
        let (diff, settle) = TreeLines.wants(params)
        guard diff || settle, (r["ok"] as? Bool) == true, var payload = r["payload"] as? [String: Any] else { return r }
        let limit = Double(TreeLines.settleMs(params["settle_ms"])) / 1000
        let started = Date()
        let deadline = started.addingTimeInterval(limit)
        let hardStop = started.addingTimeInterval(searchBudgetS)
        var last: (nodes: [Node], header: TreeLines.Header, elems: [TreeLines.Elem], source: [String: Any])? = nil
        var prev: [String]? = nil
        var settled = false
        var reads = 0
        if limit > 0 { try? await Task.sleep(nanoseconds: UInt64(min(0.1, limit) * 1e9)) }
        while true {
            let remaining = max(0, deadline.timeIntervalSinceNow)
            let got = await settleRead(timeout: remaining + 1)
            reads += 1
            if let got {
                let sig = TreeLines.signature(TreeLines.select(got.elems, interactive: false))
                last = got
                if let prev, prev == sig { settled = true; break }
                prev = sig
            }
            if limit <= 0 || Date() >= deadline || Date() >= hardStop { break }
            let wait = min(0.2, max(0, deadline.timeIntervalSinceNow))
            if wait > 0 { try? await Task.sleep(nanoseconds: UInt64(wait * 1e9)) }
        }
        payload["settle_ms_used"] = Int(Date().timeIntervalSince(started) * 1000)
        payload["settled"] = settled
        payload["settle_reads"] = reads
        if diff {
            let base = actBaseline
            let interactive = base?.interactive ?? false
            if let last {
                // This reading's refs are the ones Muse holds now (as after a ui.tree).
                lastNodes = Dictionary(uniqueKeysWithValues: last.nodes.map { ($0.ref, $0) })
                let shownAll = TreeLines.select(last.elems, interactive: false)
                let text = TreeLines.render(last.header, last.elems, interactive: interactive, payload: last.source).0
                payload["header"] = String(text.split(separator: "\n", maxSplits: 1, omittingEmptySubsequences: false).first ?? "")
                var reason: String? = nil
                var d: TreeLines.Diff? = nil
                if base == nil { reason = "no_baseline" }
                else if !settled && limit > 0 { reason = "settle_timeout" }
                else {
                    d = TreeLines.diff(base!.shown, shownAll, oldScope: base!.scope, newScope: last.header.scope)
                    reason = d?.fallback
                }
                actBaseline = (shown: shownAll, scope: last.header.scope, interactive: interactive)
                if let reason {
                    payload["diff_fallback"] = reason
                    payload["tree_lines"] = text
                } else if let d {
                    payload["changes"] = d.changes.joined(separator: "\n")
                    payload["new_refs"] = d.newRefs
                }
            } else {
                payload["diff_fallback"] = "read_failed"
                payload["tree_error"] = "no reading"
            }
        }
        r["payload"] = payload
        return r
    }

    static func treeMeasure(_ payload: [String: Any], elapsedMs: Int, nodes: Int) -> [String: Any] {
        var body = payload
        body.removeValue(forKey: "measure")
        let bytes = JSONSerialization.isValidJSONObject(body) ? ((try? JSONSerialization.data(withJSONObject: body))?.count ?? -1) : -1
        return ["bytes": bytes, "elapsed_ms": elapsedMs, "nodes": nodes]
    }

    static func contains(_ hay: String, _ needle: String) -> Bool {
        hay.range(of: needle, options: [.caseInsensitive, .diacriticInsensitive]) != nil
    }

    static func matches(_ n: Node, _ p: [String: Any]) -> Bool {
        if let t = p["text"] as? String, !t.isEmpty, !(contains(n.label, t) || contains(n.value, t)) { return false }
        if let t = p["desc"] as? String, !t.isEmpty, !contains(n.label, t) { return false }
        if let t = p["id"] as? String, !t.isEmpty, !contains(n.name, t) { return false }
        if let t = p["class_name"] as? String, !t.isEmpty, !contains(n.cls, t) { return false }
        if jsonBool(p["clickable"]) == true, !n.actions.contains("click") { return false }
        return true
    }

    static func hasCriteria(_ p: [String: Any]) -> Bool {
        ["text", "desc", "id", "class_name"].contains { !((p[$0] as? String) ?? "").isEmpty } || jsonBool(p["clickable"]) == true
    }

    /// The search time budget every platform shares (musegadget/uibudget.py BUDGET_S).
    /// Here one tree read is a single snapshot bounded by treeWait (10-15 s), below it:
    /// a read that gets no answer in time has nothing partial to hand back.
    static let searchBudgetS = 20.0

    static func timeBudget(_ error: String) -> [String: Any]? {
        guard error.contains("no answer within") else { return nil }
        return ok(["nodes": [], "count": 0, "element_count": 0, "scanned": 0, "truncated": true, "reason": "time_budget",
                   "note": "the search stopped at its time budget: the app did not hand over its tree in time (\(error))",
                   "hint": "nothing matched before the time budget ran out: try again, or use screen.ocr for the text"])
    }

    static func uiFind(_ params: [String: Any]) async -> [String: Any] {
        guard hasCriteria(params) else { return fail("give text, desc, id or class_name") }
        let (nodes, error) = await readTree()
        if let error { return timeBudget(error) ?? treeError(error) }
        lastNodes = Dictionary(uniqueKeysWithValues: nodes.map { ($0.ref, $0) })
        let offscreen = jsonBool(params["include_offscreen"]) ?? false
        let maxN = clampInt(number(params["max"]), min: 1, max: 200, default: 20)
        let hits = nodes.filter { matches($0, params) && (offscreen || ($0.visible && onScreen($0.rect))) }
        if hits.isEmpty, let t = params["text"] as? String, !t.isEmpty, jsonBool(params["ocr_fallback"]) ?? true,
           let seen = await ocrItems(matching: t), !seen.isEmpty {
            return ok(["nodes": [], "element_count": 0, "scanned": nodes.count, "ocr_matches": seen,
                       "hint": "no element has this text, but it is on screen (drawn by the app): tap an ocr_matches center with input.touch"])
        }
        if hits.isEmpty {
            var r = fail("not_found")
            r["reason"] = "not_found"
            r["scanned"] = nodes.count
            r["hint"] = "No element matched in \(activeApp["name"] ?? "the app in front"). Try a shorter text, ui.tree, or screen.ocr for text the app draws itself."
            return r
        }
        return ok(["nodes": hits.prefix(maxN).map(describe), "element_count": hits.count, "scanned": nodes.count])
    }

    /// The element for ui.act now, checked against its snapshot. (node, error)
    static func target(_ params: [String: Any]) async -> (Node?, [String: Any]?) {
        let (nodes, error) = await readTree()
        if let error { return (nil, treeError(error)) }
        if let findText = params["find_text"] as? String, !findText.isEmpty {
            let role = params["role"] as? String ?? ""
            var hits = nodes.filter { $0.visible && onScreen($0.rect) && (contains($0.label, findText) || contains($0.value, findText)) && (role.isEmpty || contains($0.cls, role)) }
            let exact = hits.filter { $0.label.caseInsensitiveCompare(findText) == .orderedSame || $0.value.caseInsensitiveCompare(findText) == .orderedSame }
            if exact.count == 1 { hits = exact }
            // Prefer the tappable one when a label sits inside its button.
            if hits.count > 1 {
                let tappable = hits.filter { $0.cls != "StaticText" && $0.cls != "Other" }
                if tappable.count == 1 { hits = tappable }
            }
            if hits.count == 1 { return (hits[0], nil) }
            lastNodes = Dictionary(uniqueKeysWithValues: nodes.map { ($0.ref, $0) })
            if hits.isEmpty {
                var r = fail("no visible element with text \(findText)")
                r["reason"] = "not_found"
                return (nil, r)
            }
            var r = fail("\(hits.count) elements match \(findText); give ref")
            r["candidates"] = hits.prefix(5).map(describe)
            return (nil, r)
        }
        guard let ref = number(params["ref"]).map({ clampInt($0, min: Int(Int32.min), max: Int(Int32.max), default: 0) }) else { return (nil, fail("give ref or find_text")) }
        guard let old = lastNodes[ref] else {
            var r = fail("unknown ref \(ref): call ui.tree or ui.find first")
            r["reason"] = "stale"
            return (nil, r)
        }
        let staleOK = jsonBool(params["stale_ok"]) ?? false
        let same = nodes.filter { $0.cls == old.cls && $0.label == old.label && $0.name == old.name }
        let best = same.min { a, b in dist(a.rect, old.rect) < dist(b.rect, old.rect) }
        guard let now = best else {
            if staleOK, let n = nodes.first(where: { $0.ref == ref }) { return (n, nil) }
            var r = fail("stale: element ref \(ref) (\(old.cls) \(old.label)) is gone; call ui.find again")
            r["reason"] = "stale"
            return (nil, r)
        }
        let moved = dist(now.rect, old.rect) * (rootSize.width > 0 ? imageSize.width / rootSize.width : 1)
        if moved > 8 && !staleOK {
            var r = fail("stale: element ref \(ref) moved \(Int(moved)) px since ui.find; call ui.find again or pass stale_ok")
            r["reason"] = "stale"
            return (nil, r)
        }
        return (now, nil)
    }

    static func dist(_ a: CGRect, _ b: CGRect) -> CGFloat {
        hypot(a.midX - b.midX, a.midY - b.midY)
    }

    static func frac(_ p: CGPoint) -> (Double, Double) {
        guard rootSize.width > 0, rootSize.height > 0 else { return (0.5, 0.5) }
        return (Double(p.x / rootSize.width), Double(p.y / rootSize.height))
    }

    /// One tap at a fraction of the upright screen: XCTest when it is the route, else
    /// HID. nil = sent.
    static func tapFraction(_ fx: Double, _ fy: Double, via: String?) async -> [String: Any]? {
        if let r = await xctGesture([[(fx, fy, 0)]], name: "tap", via: via) {
            return (r["ok"] as? Bool) == true ? nil : r
        }
        return hidError(await off { Bridge.tap(fx, fy) })
    }

    /// A drag from a to b (fractions of the upright screen) over `ms`, as a scroll.
    static func dragFraction(_ a: (Double, Double), _ b: (Double, Double), ms: Double, via: String?) async -> [String: Any]? {
        if let r = await xctGesture([[(a.0, a.1, 0), (b.0, b.1, ms / 1000), (b.0, b.1, ms / 1000 + 0.12)]], name: "scroll", via: via) {
            return (r["ok"] as? Bool) == true ? nil : r
        }
        return hidError(await off { Bridge.drag(a.0, a.1, b.0, b.1, ms: UInt32(ms)) })
    }

    static func hidError(_ r: [String: Any]) -> [String: Any]? {
        (r["ok"] as? Bool) == true ? nil : hidFail(r)
    }

    static func uiAct(_ params: [String: Any]) async -> [String: Any] {
        if let why = await MuseGuard.refuseFront("act") { return guardFail(why) }
        let action = (params["action"] as? String ?? "click").lowercased()
        let (found, err) = await target(params)
        guard let n = found else { return err ?? fail("no element") }
        if !onScreen(n.rect) && action != "show_on_screen" {
            return fail("element ref \(n.ref) is off screen; scroll first (ui.act scroll_forward on its list, or show_on_screen)")
        }
        let center = CGPoint(x: n.rect.midX, y: n.rect.midY)
        let (cx, cy) = frac(center)
        // Below 27: before touching ref n, the hit test at its center (in the tap's own
        // space) must not name a different element (AgentOps.hitMismatch).
        if XCTSession.path == .legacy, ["click", "check", "select", "focus", "long_click", "set_text", "clear"].contains(action),
           await XCTSession.shared.writing,
           let refusal = hitMismatch(await hitInfo(cx, cy), target: n, at: ScreenGeo.point(cx, cy)) {
            return refusal
        }
        func tap() async -> [String: Any]? { await tapFraction(cx, cy, via: params["via"] as? String) }
        var clearedVia: String? = nil
        switch action {
        case "click", "check", "select", "focus":
            if let e = await tap() { return e }
        case "long_click":
            if let r = await xctGesture([[(cx, cy, 0), (cx, cy, 0.9)]], name: "long", via: params["via"] as? String) {
                if (r["ok"] as? Bool) != true { return r }
            } else if let e = hidError(await off { Bridge.drag(cx, cy, cx, cy, ms: 900) }) { return e }
        case "set_text", "clear":
            if let e = await tap() { return e }
            try? await Task.sleep(nanoseconds: 300_000_000)
            if XCTSession.path == .legacy {
                // Below 27 CoreDevice HID keys are refused (9021 "Remote control requires
                // iOS 27.0 or later"): empty the field with XCTest delete keys (\u{8}, as
                // WebDriverAgent clears a field), one per character of its value.
                let deletes = SeqSteps.legacyDeletes(n.value)
                if deletes > 0 {
                    if let e = await XCTSession.shared.ready(.write) { return fail("\(action): XCTest not ready to clear the field: \(e)") }
                    let text = String(repeating: "\u{8}", count: deletes)
                    if let e = await offText({ MGXCT.typeText(text, speed: 30, timeout: 4 + Double(deletes) / 10) }) {
                        var r = fail("\(action): clearing the field through XCTest failed: \(e)")
                        r["reason"] = e.hasPrefix("unknown") ? "confirm_timeout" : "send_error"
                        return r
                    }
                }
                clearedVia = deletes > 0 ? "xctest_delete" : "empty"
            } else {
                for k in ["select_all", "backspace"] {
                    if let e = bridgeError(await off { Bridge.key(k) }) { return e }
                }
                clearedVia = "hid_select_all"
            }
            if action == "set_text", let text = params["text"] as? String, !text.isEmpty {
                let r = await keyboard(["text": text])
                if (r["ok"] as? Bool) != true { return r }
            }
        case "scroll_forward", "scroll_backward":
            let r = n.rect.insetBy(dx: n.rect.width * 0.1, dy: n.rect.height * 0.2)
            let top = frac(CGPoint(x: r.midX, y: r.minY)), bottom = frac(CGPoint(x: r.midX, y: r.maxY))
            let (a, b) = action == "scroll_forward" ? (bottom, top) : (top, bottom)
            if let e = await dragFraction(a, b, ms: 400, via: params["via"] as? String) { return e }
        case "show_on_screen":
            if onScreen(n.rect) { return ok(["ref": n.ref, "already": true]) }
            let down = n.rect.midY > rootSize.height
            for _ in 0..<8 {
                let (a, b) = down ? ((0.5, 0.75), (0.5, 0.3)) : ((0.5, 0.3), (0.5, 0.75))
                if let e = await dragFraction(a, b, ms: 400, via: params["via"] as? String) { return e }
                let (nodes, _) = await readTree()
                if let m = nodes.first(where: { $0.cls == n.cls && $0.label == n.label && $0.name == n.name }), onScreen(m.rect) {
                    lastNodes[n.ref] = Node(ref: n.ref, cls: m.cls, label: m.label, name: m.name, value: m.value, rect: m.rect, enabled: m.enabled, visible: m.visible, actions: m.actions)
                    return ok(["ref": n.ref, "shown": true, "bounds": bounds(m.rect)])
                }
            }
            return fail("could not scroll ref \(n.ref) into view")
        default:
            return fail("action must be click, long_click, set_text, clear, focus, scroll_forward, scroll_backward, check, select or show_on_screen")
        }
        var done: [String: Any] = ["ref": n.ref, "action": action, "class": n.cls, "text": n.text, "center": [(bounds(n.rect)[0] + bounds(n.rect)[2]) / 2, (bounds(n.rect)[1] + bounds(n.rect)[3]) / 2]]
        if let clearedVia { done["cleared_via"] = clearedVia }
        return ok(done)
    }

    static func uiWait(_ params: [String: Any]) async -> [String: Any] {
        let timeout = Double(clampInt(number(params["timeout_ms"]), min: 100, max: 120000, default: 10000)) / 1000
        let gone = jsonBool(params["gone"]) ?? false
        let deadline = Date().addingTimeInterval(timeout)
        let started = Date()
        let ocrText = params["ocr_text"] as? String ?? ""
        let package = params["package"] as? String ?? ""
        if ocrText.isEmpty && package.isEmpty && !hasCriteria(params) { return fail("give text/desc/id/class_name, package or ocr_text") }
        while true {
            var present = false
            var hit: [String: Any]? = nil
            if !ocrText.isEmpty {
                let r = await ocr(area: nil, fast: ocrText.allSatisfy { $0.isASCII })
                if let e = r.error { return fail(e) }
                if let line = r.lines.first(where: { squash($0.text).contains(squash(ocrText)) }) {
                    present = true
                    hit = lineDict(line)
                }
            } else if !hasCriteria(params) {
                let (bundle, e) = await activeBundle()
                guard let bundle else { return treeError(e ?? "no tree") }
                present = bundle == package
            } else {
                let (nodes, error) = await readTree()
                if let error { return treeError(error) }
                if let n = nodes.first(where: { matches($0, params) && $0.visible && onScreen($0.rect) }) {
                    present = true
                    lastNodes[n.ref] = n
                    hit = describe(n)
                }
            }
            if present != gone {
                var p: [String: Any] = ["waited_ms": Int(Date().timeIntervalSince(started) * 1000)]
                p[gone ? "gone" : "found"] = true
                if let hit { p["node"] = hit }
                return ok(p)
            }
            if Date() >= deadline {
                var r = fail("timeout after \(Int(timeout * 1000)) ms: \(gone ? "still there" : "not found")")
                r["reason"] = "timeout"
                return r
            }
            if Task.isCancelled { return cancelledFail() }
            do { try await Task.sleep(nanoseconds: 400_000_000) } catch { return cancelledFail() }
        }
    }

    // MARK: - Screen: fresh full-size screenshot, OCR, find image

    /// The screen now at full resolution, upright; sets imageSize like screen.capture when
    /// unset or when the screen turned since.
    static func freshScreen() async -> (CGImage?, String?) {
        let (r, shot) = await takeShot()
        if let e = r["error"] as? String, (r["ok"] as? Bool) != true { return (nil, e) }
        guard let cg = shot else { return (nil, "screenshot could not be read") }
        // Unset, or the screen turned since the capture: this picture's shape is the one now.
        if imageSize.width <= 0 || (imageOrientation != 0 && imageOrientation != ScreenGeo.orientation) {
            let scale = min(1, 720 / CGFloat(cg.width))
            imageSize = CGSize(width: (CGFloat(cg.width) * scale).rounded(), height: (CGFloat(cg.height) * scale).rounded())
            imageOrientation = ScreenGeo.orientation
        }
        return (cg, nil)
    }

    struct Line { var text: String; var rect: CGRect; var confidence: Float }   // rect in image px

    static func squash(_ s: String) -> String {
        s.lowercased().filter { !$0.isWhitespace }
    }

    static func lineDict(_ l: Line) -> [String: Any] {
        ["text": l.text,
         "rect": ["x": Int(l.rect.minX), "y": Int(l.rect.minY), "width": Int(l.rect.width), "height": Int(l.rect.height)],
         "center": [Int(l.rect.midX), Int(l.rect.midY)],
         "confidence": (Double(l.confidence) * 100).rounded() / 100]
    }

    /// OCR the screen (area in image px). Lines in image px.
    static func ocr(area: CGRect?, fast: Bool) async -> (lines: [Line], error: String?) {
        let (shot, e) = await freshScreen()
        guard let cg = shot else { return ([], e) }
        let img = imageSize
        let sx = CGFloat(cg.width) / img.width, sy = CGFloat(cg.height) / img.height
        var source = cg
        var offset = CGPoint.zero
        if let area {
            let crop = CGRect(x: area.minX * sx, y: area.minY * sy, width: area.width * sx, height: area.height * sy).integral
                .intersection(CGRect(x: 0, y: 0, width: cg.width, height: cg.height))
            guard !crop.isEmpty, let c = cg.cropping(to: crop) else { return ([], "the area is off screen") }
            source = c
            offset = crop.origin
        }
        let w = CGFloat(source.width), h = CGFloat(source.height)
        let result: Result<[VNRecognizedTextObservation], Error> = await Task.detached(priority: .userInitiated) {
            let req = VNRecognizeTextRequest()
            req.recognitionLevel = fast ? .fast : .accurate
            req.recognitionLanguages = fast ? ["en-US"] : ["zh-Hans", "en-US"]
            req.usesLanguageCorrection = !fast
            do {
                try VNImageRequestHandler(cgImage: source, options: [:]).perform([req])
                return .success(req.results ?? [])
            } catch {
                return .failure(error)
            }
        }.value
        switch result {
        case .failure(let err): return ([], "OCR failed: \(err.localizedDescription)")
        case .success(let obs):
            let lines: [Line] = obs.compactMap { o in
                guard let top = o.topCandidates(1).first else { return nil }
                let b = o.boundingBox   // normalized, origin bottom-left
                let r = CGRect(x: (offset.x + b.minX * w) / sx, y: (offset.y + (1 - b.maxY) * h) / sy,
                               width: b.width * w / sx, height: b.height * h / sy)
                return Line(text: top.string, rect: r, confidence: top.confidence)
            }
            return (lines.sorted { abs($0.rect.minY - $1.rect.minY) > 6 ? $0.rect.minY < $1.rect.minY : $0.rect.minX < $1.rect.minX }, nil)
        }
    }

    static func area(_ p: [String: Any]) -> CGRect? {
        guard let x = number(p["x"]), let y = number(p["y"]), let w = number(p["width"]), let h = number(p["height"]), w > 0, h > 0 else { return nil }
        return CGRect(x: x, y: y, width: w, height: h)
    }

    static func screenOCR(_ params: [String: Any]) async -> [String: Any] {
        let wantFast = jsonBool(params["fast"]) ?? false
        let needle = params["text"] as? String ?? ""
        // Vision's fast level reads Latin script only: Chinese always uses accurate.
        let r = await ocr(area: area(params), fast: wantFast && !needle.isEmpty && needle.allSatisfy { $0.isASCII })
        if let e = r.error { return fail(e) }
        var payload: [String: Any] = ["image_width": Int(imageSize.width), "image_height": Int(imageSize.height),
                                      "score_source": "vision"]
        if let t = params["text"] as? String, !t.isEmpty {
            let hits = r.lines.filter { squash($0.text).contains(squash(t)) }
            payload["found"] = !hits.isEmpty
            payload["lines"] = hits.map(lineDict)
            if hits.isEmpty { payload["all_text"] = String(r.lines.map(\.text).joined(separator: "\n").prefix(2000)) }
        } else {
            payload["lines"] = r.lines.map(lineDict)
            payload["text"] = r.lines.map(\.text).joined(separator: "\n")
        }
        return ok(payload)
    }

    static var templateDir: URL {
        let d = Bridge.supportDir.appendingPathComponent("templates", isDirectory: true)
        try? FileManager.default.createDirectory(at: d, withIntermediateDirectories: true)
        return d
    }

    static func safeName(_ s: String) -> String? {
        let n = s.trimmingCharacters(in: .whitespaces)
        guard !n.isEmpty, n.count <= 64, !n.contains("/"), !n.contains(".."), !n.hasPrefix(".") else { return nil }
        return n
    }

    /// Gray pixels of a CGImage scaled to w x h.
    nonisolated static func gray(_ cg: CGImage, _ w: Int, _ h: Int) -> [Float] {
        var bytes = [UInt8](repeating: 0, count: w * h)
        let ctx = CGContext(data: &bytes, width: w, height: h, bitsPerComponent: 8, bytesPerRow: w,
                            space: CGColorSpaceCreateDeviceGray(), bitmapInfo: CGImageAlphaInfo.none.rawValue)
        ctx?.interpolationQuality = .medium
        ctx?.draw(cg, in: CGRect(x: 0, y: 0, width: w, height: h))
        return bytes.map { Float($0) }
    }

    /// Normalized cross-correlation of template t (tw x th) at (x, y) in s (sw wide).
    nonisolated static func ncc(_ s: [Float], _ sw: Int, _ t: [Float], _ tw: Int, _ th: Int, _ tMean: Float, _ tNorm: Float, _ x: Int, _ y: Int, step: Int = 1) -> Float {
        var sum: Float = 0, sum2: Float = 0, cross: Float = 0, n: Float = 0
        var j = 0
        while j < th {
            let row = (y + j) * sw + x, trow = j * tw
            var i = 0
            while i < tw {
                let v = s[row + i], tv = t[trow + i] - tMean
                sum += v; sum2 += v * v; cross += v * tv; n += 1
                i += step
            }
            j += step
        }
        let varS = sum2 - sum * sum / n
        guard varS > 1, tNorm > 1 else { return tNorm <= 1 && varS <= 1 ? 1 : 0 }
        return cross / (sqrt(varS) * tNorm)
    }

    nonisolated static func match(screen: CGImage, template: CGImage, threshold: Float, maxMatches: Int) -> [(CGRect, Float)] {
        // screen is already in image px (the input.touch space); coarse at 1/3 then refine.
        let sw = screen.width, sh = screen.height
        let tw = template.width, th = template.height
        guard tw >= 4, th >= 4, tw < sw, th < sh else { return [] }
        let s = gray(screen, sw, sh), t = gray(template, tw, th)
        let tMean = t.reduce(0, +) / Float(t.count)
        let tNorm = sqrt(t.reduce(0) { $0 + ($1 - tMean) * ($1 - tMean) })
        // coarse: every 3rd position, every 2nd template pixel
        let step = 3
        var tSub: [Float] = [], tsw = 0, tsh = 0
        var y = 0
        while y < th { var x = 0; tsw = 0; while x < tw { tSub.append(t[y * tw + x]); x += 2; tsw += 1 }; y += 2; tsh += 1 }
        let subMean = tSub.reduce(0, +) / Float(tSub.count)
        let subNorm = sqrt(tSub.reduce(0) { $0 + ($1 - subMean) * ($1 - subMean) })
        var coarse: [(Int, Int, Float)] = []
        var cy = 0
        while cy <= sh - th {
            var cx = 0
            while cx <= sw - tw {
                // sample the screen at stride 2 to line up with tSub
                var sum: Float = 0, sum2: Float = 0, cross: Float = 0, n: Float = 0
                var jj = 0, j = 0
                while jj < tsh {
                    let row = (cy + j) * sw + cx
                    var ii = 0, i = 0
                    while ii < tsw {
                        let v = s[row + i], tv = tSub[jj * tsw + ii] - subMean
                        sum += v; sum2 += v * v; cross += v * tv; n += 1
                        ii += 1; i += 2
                    }
                    jj += 1; j += 2
                }
                let varS = sum2 - sum * sum / n
                let score: Float = (varS > 1 && subNorm > 1) ? cross / (sqrt(varS) * subNorm) : 0
                if score > threshold - 0.2 { coarse.append((cx, cy, score)) }
                cx += step
            }
            cy += step
        }
        coarse.sort { $0.2 > $1.2 }
        var found: [(CGRect, Float)] = []
        for (x0, y0, _) in coarse.prefix(200) {
            if found.count >= maxMatches { break }
            if found.contains(where: { abs($0.0.minX - CGFloat(x0)) < CGFloat(tw) / 2 && abs($0.0.minY - CGFloat(y0)) < CGFloat(th) / 2 }) { continue }
            var best = (x0, y0, Float(-1))
            for dy in -step...step {
                for dx in -step...step {
                    let x = x0 + dx, y = y0 + dy
                    guard x >= 0, y >= 0, x <= sw - tw, y <= sh - th else { continue }
                    let sc = ncc(s, sw, t, tw, th, tMean, tNorm, x, y)
                    if sc > best.2 { best = (x, y, sc) }
                }
            }
            if best.2 >= threshold {
                found.append((CGRect(x: best.0, y: best.1, width: tw, height: th), best.2))
            }
        }
        return found.sorted { $0.1 > $1.1 }
    }

    /// The screen scaled to image px.
    static func scaled(_ cg: CGImage) -> CGImage? {
        let w = Int(imageSize.width), h = Int(imageSize.height)
        guard w > 0, h > 0, let ctx = CGContext(data: nil, width: w, height: h, bitsPerComponent: 8, bytesPerRow: 0,
                                                space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue) else { return nil }
        ctx.interpolationQuality = .medium
        ctx.draw(cg, in: CGRect(x: 0, y: 0, width: w, height: h))
        return ctx.makeImage()
    }

    static func findImage(_ params: [String: Any]) async -> [String: Any] {
        let dir = templateDir
        let saved = ((try? FileManager.default.contentsOfDirectory(atPath: dir.path)) ?? []).filter { $0.hasSuffix(".png") }.map { String($0.dropLast(4)) }.sorted()
        if jsonBool(params["list"]) == true { return ok(["templates": saved]) }
        if let del = params["delete"] as? String {
            guard let name = safeName(del), saved.contains(name) else { return fail("no saved template \(del)") }
            try? FileManager.default.removeItem(at: dir.appendingPathComponent(name + ".png"))
            return ok(["deleted": name])
        }
        let (shot, e) = await freshScreen()
        guard let full = shot, let screen = scaled(full) else { return fail(e ?? "screenshot failed") }
        var template: CGImage?
        var name = ""
        if let r = params["template_rect"] as? [String: Any], let a = area(r) {
            guard let cut = screen.cropping(to: a.integral) else { return fail("template_rect is off screen") }
            template = cut
            if let s = params["save_as"] as? String {
                guard let n = safeName(s) else { return fail("save_as: a short name without / or ..") }
                if let png = UIImage(cgImage: cut).pngData() { try? png.write(to: dir.appendingPathComponent(n + ".png")) }
                name = n
            }
        } else if let t = params["template"] as? String {
            guard let n = safeName(t), let img = UIImage(contentsOfFile: dir.appendingPathComponent(n + ".png").path)?.cgImage else {
                return fail("no saved template \(t); saved: \(saved.joined(separator: ", "))")
            }
            template = img
            name = n
        }
        guard let tmpl = template else { return fail("give template_rect {x, y, width, height} or template (a saved name)") }
        let threshold = Float(max(0.3, min(number(params["threshold"]) ?? 0.8, 1)))
        let maxM = clampInt(number(params["max_matches"]), min: 1, max: 20, default: 5)
        let found = await Task.detached(priority: .userInitiated) { match(screen: screen, template: tmpl, threshold: threshold, maxMatches: maxM) }.value
        let list: [[String: Any]] = found.enumerated().map { i, m in
            ["ref": i + 1, "rect": ["x": Int(m.0.minX), "y": Int(m.0.minY), "width": Int(m.0.width), "height": Int(m.0.height)],
             "center": [Int(m.0.midX), Int(m.0.midY)], "score": (Double(m.1) * 1000).rounded() / 1000]
        }
        var p: [String: Any] = ["matches": list, "found": !list.isEmpty, "template_size": [tmpl.width, tmpl.height]]
        if !name.isEmpty { p["template"] = name }
        return ok(p)
    }

    // MARK: - input.sequence

    /// Check an expect condition once: (holds, point in image px where it matched).
    static func check(_ cond: [String: Any]) async -> (Bool, CGPoint?, String?) {
        if let t = cond["text"] as? String, !t.isEmpty, cond["element"] == nil {
            let r = await ocr(area: area(cond), fast: t.allSatisfy { $0.isASCII })   // .fast reads Latin only
            if let e = r.error { return (false, nil, e) }
            if let l = r.lines.first(where: { squash($0.text).contains(squash(t)) }) { return (true, CGPoint(x: l.rect.midX, y: l.rect.midY), nil) }
            return (false, nil, nil)
        }
        if let el = cond["element"] as? [String: Any] {
            let (nodes, error) = await readTree()
            if let error { return (false, nil, error) }
            if let n = nodes.first(where: { matches($0, el) && $0.visible && onScreen($0.rect) }) {
                treeImageSize()
                let b = bounds(n.rect)
                return (true, CGPoint(x: (b[0] + b[2]) / 2, y: (b[1] + b[3]) / 2), nil)
            }
            return (false, nil, nil)
        }
        if let img = cond["image"] as? String {
            let r = await findImage(["template": img, "threshold": cond["threshold"] ?? 0.8, "max_matches": 1])
            if (r["ok"] as? Bool) != true { return (false, nil, r["error"] as? String) }
            if let m = ((r["payload"] as? [String: Any])?["matches"] as? [[String: Any]])?.first, let c = m["center"] as? [Int] {
                return (true, CGPoint(x: c[0], y: c[1]), nil)
            }
            return (false, nil, nil)
        }
        if let pkg = cond["package"] as? String {
            let (bundle, e) = await activeBundle()
            guard let bundle else { return (false, nil, e) }
            return (bundle == pkg, nil, nil)
        }
        return (false, nil, "expect needs text, element, image or package")
    }

    /// An expect in Android's shape ({"when": "text"|"element"|"image"|"window", ...}, the
    /// trigger.start fields) as the iPhone's own condition; the iPhone's shape passes as is.
    /// nil = a `when` it cannot use (the reason is in SeqSteps.expectProblem).
    static func expectCondition(_ raw: [String: Any]) -> [String: Any]? {
        guard let when = (raw["when"] as? String)?.lowercased(), !when.isEmpty else { return raw }
        var p = raw
        if when == "window" {
            guard let w = (raw["window"] ?? raw["package"]) as? String, !w.isEmpty else { return nil }
            p["when"] = "foreground"; p["package"] = w
        }
        if when == "image", p["template"] == nil, let t = raw["image"] as? String { p["template"] = t }
        guard var c = Triggers.condition(p) else { return nil }
        for k in ["gone", "timeout_ms"] { if let v = raw[k] { c[k] = v } }
        return c
    }

    /// An element's point is in image pixels like the OCR's: when no capture set the
    /// picture's size yet (or the screen turned since), it is the size screen.capture
    /// would give now (freshScreen's rule: 720 px wide at most), so a step without x/y
    /// taps where the element is instead of failing for want of a capture.
    static func treeImageSize() {
        guard imageSize.width <= 0 || (imageOrientation != 0 && imageOrientation != ScreenGeo.orientation) else { return }
        guard rootSize.width > 0, rootSize.height > 0 else { return }
        let s = UIScreen.main.scale
        let pw = rootSize.width * s, ph = rootSize.height * s
        let k = min(1, 720 / pw)
        imageSize = CGSize(width: (pw * k).rounded(), height: (ph * k).rounded())
        imageOrientation = ScreenGeo.orientation
    }

    /// Wait for an expect condition. (point, error)
    static func expect(_ rawCond: [String: Any]) async -> (CGPoint?, String?) {
        guard let cond = expectCondition(rawCond) else { return (nil, "expect: when must be text (text), element (text/desc/id/class_name), image (template) or window (package)") }
        let gone = jsonBool(cond["gone"]) ?? false
        let timeout = Double(clampInt(number(cond["timeout_ms"]), min: 0, max: 120000, default: 5000)) / 1000
        let deadline = Date().addingTimeInterval(timeout)
        while true {
            let (holds, at, err) = await check(cond)
            if let err { return (nil, err) }
            if holds != gone { return (at, nil) }
            if Date() >= deadline { return (nil, "expect not met within \(Int(timeout * 1000)) ms") }
            if Task.isCancelled { return (nil, "cancelled") }
            do { try await Task.sleep(nanoseconds: 300_000_000) } catch { return (nil, "cancelled") }
        }
    }

    static func runStep(_ step: [String: Any], at: CGPoint?) async -> [String: Any] {
        let what = (step["do"] as? String ?? "").lowercased()
        switch what {
        case "tap", "click", "double", "long", "swipe", "drag":
            var p = step
            p["action"] = ["click": "tap"][what] ?? what
            if p["x"] == nil, p["direction"] == nil {
                // No x/y: where the step's expect (or the trigger) matched, as on Android.
                guard let at else { return fail("no x/y and nothing matched to act on") }
                p["x"] = Double(at.x); p["y"] = Double(at.y); p["unit"] = "pixels"
                p.removeValue(forKey: "expect")
            }
            return await touch(p)
        case "launch":
            return await launchStep(step)
        case "act":
            var p: [String: Any] = ["action": step["action"] ?? "click"]
            for k in ["ref", "find_text", "role", "text"] { if let v = step[k] { p[k] = v } }
            return await uiAct(p)
        case "key":
            return await keyboard(["keys": step["keys"] ?? step["key"] ?? ""])
        case "type":
            return await keyboard(["text": step["text"] ?? ""])
        case "wait":
            let ms = clampInt(number(step["ms"]), min: 0, max: 60000, default: 500)
            do { try await Task.sleep(nanoseconds: UInt64(ms) * 1_000_000) } catch { return cancelledFail() }
            return ok()
        default:
            return fail("do must be one of \(SeqSteps.kinds.joined(separator: ", "))")
        }
    }

    /// A launch step: app.start with package, name or uri, then (an app by package or
    /// name) up to 2 s for it to come to the front, as Android's app.start waits; the
    /// next step's tree or OCR then sees the app, not the screen it left.
    static func launchStep(_ step: [String: Any]) async -> [String: Any] {
        var p: [String: Any] = [:]
        for k in ["package", "name", "uri"] { if let v = step[k] as? String, !v.isEmpty { p[k] = v } }
        var r = await appStart(p)
        guard (r["ok"] as? Bool) == true else { return r }
        var payload = r["payload"] as? [String: Any] ?? [:]
        if let bundle = payload["package"] as? String, !bundle.isEmpty {
            for _ in 0..<SeqSteps.startChecks {
                try? await Task.sleep(nanoseconds: SeqSteps.startPollNs)
                if Task.isCancelled { break }
                let (front, _) = await activeBundle()
                if front == bundle { payload["target"] = ["package": bundle]; break }
            }
            if payload["target"] == nil { payload["note"] = "started; not seen in front within 2 s" }
        }
        r["payload"] = payload
        return r
    }

    /// Run the steps in order, each with its own outcome (one trace per run of a step);
    /// stop at the first that is not done. The whole: unknown when any step is unknown,
    /// else not_sent when one stopped it (steps after it did not run), else done.
    /// Each step sent (each repeat) counts against the owner's action budget, so a
    /// sequence or a trigger cannot do more than max_actions; `counted` sends were
    /// already counted by the caller (input.sequence itself is one action in Accounts.run).
    static func runSteps(_ steps: [[String: Any]], matched: CGPoint? = nil, force: Bool = false,
                         counted: Int = 0, budgetName: String = "input.sequence") async -> [String: Any] {
        var done = 0
        var sends = 0
        var results: [[String: Any]] = []

        func stopped(_ i: Int, _ outcome: String, _ reason: String, _ error: Any) -> [String: Any] {
            let restReason = reason == "human_interference" ? reason : "not_run"
            if i + 1 < steps.count {
                for j in (i + 1)..<steps.count {
                    let what = (steps[j]["do"] as? String) ?? ""
                    results.append(["index": j, "do": what, "outcome": ActionOutcome.notSent, "outcome_reason": restReason])
                }
            }
            let whole = outcome == ActionOutcome.unknown ? ActionOutcome.unknown : ActionOutcome.notSent
            let detail = "stopped at step \(i) (\(reason)); \(steps.count - i - 1) later step(s) not run"
            // As on the other platforms: the error names the step that stopped the run.
            let stepKind = ((steps[i]["do"] as? String) ?? "").lowercased()
            let named: Any
            if let text = error as? String { named = "step \(i) (\(stepKind)): \(text)" } else { named = error }
            var payload: [String: Any] = ["completed": false, "stopped_at": i, "steps_done": done, "error": named]
            payload["steps"] = results
            payload["outcome"] = whole
            payload["outcome_reason"] = reason
            payload["outcome_detail"] = detail
            return ["ok": true, "payload": payload, "outcome": whole, "outcome_reason": reason, "outcome_detail": detail]
        }

        for (i, step) in steps.enumerated() {
            let what = (step["do"] as? String ?? "").lowercased()
            let repeats = clampInt(number(step["repeat"]), min: 1, max: 100, default: 1)
            let gap = clampInt(number(step["gap_ms"]), min: 0, max: 60000, default: 0)
            var at = matched
            if Task.isCancelled {
                results.append(["index": i, "do": what, "outcome": ActionOutcome.notSent, "outcome_reason": "cancelled"])
                return stopped(i, ActionOutcome.notSent, "cancelled", "cancelled: the call ran past its time limit or the trigger was stopped")
            }
            if let cond = step["expect"] as? [String: Any] {
                let (p, err) = await expect(cond)
                if Task.isCancelled {
                    results.append(["index": i, "do": what, "outcome": ActionOutcome.notSent, "outcome_reason": "cancelled"])
                    return stopped(i, ActionOutcome.notSent, "cancelled", "cancelled: the call ran past its time limit or the trigger was stopped")
                }
                if let err {
                    results.append(["index": i, "do": what, "outcome": ActionOutcome.notSent, "outcome_reason": "expect_not_met"])
                    return stopped(i, ActionOutcome.notSent, "expect_not_met", err)
                }
                if let p { at = p }
            }
            let here = at
            var stepReason = "sent"
            for k in 0..<repeats {
                if Task.isCancelled {
                    // Repeats already done went out: the step as a whole is unknown then.
                    let o = k > 0 ? ActionOutcome.unknown : ActionOutcome.notSent
                    results.append(["index": i, "do": what, "outcome": o, "outcome_reason": "cancelled", "repeats_done": k])
                    return stopped(i, o, "cancelled", "cancelled: the call ran past its time limit or the trigger was stopped")
                }
                if what != "wait", let age = HumanInput.shared.blockingAge(force: force) {
                    results.append(["index": i, "do": what, "outcome": ActionOutcome.notSent, "outcome_reason": "human_interference",
                                    "last_input_age_ms": age, "repeats_done": k])
                    return stopped(i, ActionOutcome.notSent, "human_interference", "someone is using this \(thisDevice) (\(age) ms ago)")
                }
                if what != "wait" {
                    sends += 1
                    if sends > counted, let over = budgetRefusal(budgetName) {
                        let o = k > 0 ? ActionOutcome.unknown : ActionOutcome.notSent
                        results.append(["index": i, "do": what, "outcome": o, "outcome_reason": "budget", "repeats_done": k])
                        return stopped(i, o, "budget", over["error"] ?? "action budget used up")
                    }
                }
                let trace = ActionTrace()
                if what != "wait" { HumanInput.shared.actionBegan(account: AccountContext.current) }
                let raw = await ActionTrace.$current.withValue(trace) {
                    await runStep(step, at: here)
                }
                if what != "wait" { HumanInput.shared.actionEnded() }
                let r = ActionOutcome.stamp(raw, sent: trace.sent)
                let o = (r["outcome"] as? String) ?? ActionOutcome.unknown
                let reason = (r["outcome_reason"] as? String) ?? ""
                if o != ActionOutcome.done {
                    var entry: [String: Any] = ["index": i, "do": what, "outcome": o, "outcome_reason": reason, "repeats_done": k]
                    if let d = r["outcome_detail"] { entry["outcome_detail"] = d }
                    results.append(entry)
                    return stopped(i, o, reason, r["error"] ?? "failed")
                }
                if reason == "confirmed" { stepReason = reason }
                if gap > 0 && (k < repeats - 1 || i < steps.count - 1) {
                    // Cancelled while waiting: the checks at the next repeat / step stop it.
                    do { try await Task.sleep(nanoseconds: UInt64(gap) * 1_000_000) } catch {}
                }
            }
            results.append(["index": i, "do": what, "outcome": ActionOutcome.done, "outcome_reason": what == "wait" ? "ok" : stepReason])
            done += 1
        }
        var payload: [String: Any] = ["completed": true, "steps_done": done]
        payload["steps"] = results
        payload["outcome"] = ActionOutcome.done
        payload["outcome_reason"] = "sent"
        return ["ok": true, "payload": payload, "outcome": ActionOutcome.done, "outcome_reason": "sent"]
    }

    static func sequence(_ params: [String: Any]) async -> [String: Any] {
        guard let steps = params["steps"] as? [[String: Any]], !steps.isEmpty else { return fail("steps (an array of step objects) is required") }
        guard steps.count <= 200 else { return fail("at most 200 steps") }
        // The whole list is checked before anything is sent (Android's wording).
        if let why = SeqSteps.problem(steps, allowMatch: false) { return fail(why) }
        return await runSteps(steps, force: HumanInput.forced(params), counted: 1)
    }

    // MARK: - apps

    /// Chinese names of Apple's own apps, for apps the Home Screen layout does not list.
    static let appleZh: [String: String] = [
        "com.apple.Preferences": "设置", "com.apple.mobilenotes": "备忘录", "com.apple.mobilesafari": "Safari 浏览器",
        "com.apple.mobileslideshow": "照片", "com.apple.camera": "相机", "com.apple.mobilecal": "日历",
        "com.apple.mobiletimer": "时钟", "com.apple.MobileSMS": "信息", "com.apple.mobilephone": "电话",
        "com.apple.mobilemail": "邮件", "com.apple.Maps": "地图", "com.apple.weather": "天气",
        "com.apple.reminders": "提醒事项", "com.apple.AppStore": "App Store", "com.apple.Music": "音乐",
        "com.apple.calculator": "计算器", "com.apple.DocumentsApp": "文件", "com.apple.Health": "健康",
        "com.apple.Passbook": "钱包", "com.apple.facetime": "FaceTime 通话", "com.apple.MobileAddressBook": "通讯录",
        "com.apple.VoiceMemos": "语音备忘录", "com.apple.findmy": "查找", "com.apple.shortcuts": "快捷指令",
        "com.apple.tv": "TV", "com.apple.podcasts": "播客", "com.apple.iBooks": "图书", "com.apple.stocks": "股市",
        "com.apple.Home": "家庭", "com.apple.measure": "测距仪", "com.apple.Translate": "翻译",
        "com.apple.compass": "指南针", "com.apple.Magnifier": "放大器", "com.apple.freeform": "无边记",
        "com.apple.journal": "手记", "com.apple.Bridge": "Watch", "com.apple.Fitness": "健身",
        "com.apple.tips": "提示", "com.apple.news": "News", "com.apple.mobileme.fmip1": "查找",
        "com.apple.Passwords": "密码", "com.apple.gamecenter": "Game Center", "com.apple.store.Jolly": "Apple Store",
    ]

    static var localNames: [String: String] = [:]
    static var localNamesAt = Date.distantPast

    /// Localized names by bundle id: the Home Screen's, then Apple's own apps in Chinese.
    static func localizedNames() async -> [String: String] {
        if Date().timeIntervalSince(localNamesAt) < 300, !localNames.isEmpty { return localNames }
        var names = appleZh
        let r = await off { Bridge.appNames() }
        for (k, v) in r["names"] as? [String: Any] ?? [:] { if let v = v as? String, !v.isEmpty { names[k] = v } }
        localNames = names
        localNamesAt = Date()
        return names
    }

    /// Apps with "label" (the localized name when known) and "name" (the bundle's own).
    static func appsWithLabels(all: Bool) async -> ([[String: Any]], [String: Any]?) {
        let r = await off { Bridge.apps(all: all) }
        if let e = bridgeError(r) { return ([], e) }
        let names = await localizedNames()
        let apps: [[String: Any]] = (r["apps"] as? [[String: Any]] ?? []).map { a in
            var a = a
            let b = a["bundle_id"] as? String ?? ""
            a["label"] = names[b] ?? (a["name"] as? String) ?? b
            return a
        }
        return (apps, nil)
    }

    static func nameMatches(_ a: [String: Any], _ q: String) -> Bool {
        contains(a["label"] as? String ?? "", q) || contains(a["name"] as? String ?? "", q) || contains(a["bundle_id"] as? String ?? "", q)
    }

    static func findApp(_ params: [String: Any]) async -> (String?, [String: Any]?) {
        if let p = (params["package"] ?? params["bundle_id"]) as? String, !p.isEmpty { return (p, nil) }
        guard let name = params["name"] as? String, !name.isEmpty else { return (nil, fail("give package (bundle id) or name")) }
        let (apps, err) = await appsWithLabels(all: true)
        if let err { return (nil, err) }
        let (found, _, pick) = resolveApp(name, apps)
        if let found { return (found, nil) }
        if pick.isEmpty { return (nil, fail("no app named \(name); see app.list")) }
        var e = fail("\(pick.count) apps match \(name); give package")
        e["candidates"] = pick.prefix(8).map { ["package": $0["bundle_id"] ?? "", "label": $0["label"] ?? "", "name": $0["name"] ?? ""] }
        return (nil, e)
    }

    static func appList(_ params: [String: Any]) async -> [String: Any] {
        let system = jsonBool(params["system"]) ?? true
        let (all, err) = await appsWithLabels(all: system)
        var apps = all
        if let err { return err }
        if let q = params["query"] as? String, !q.isEmpty {
            apps = apps.filter { nameMatches($0, q) }
        }
        var running: Set<String> = []
        if jsonBool(params["running"]) == true {
            let pr = await off { Bridge.processes() }
            let paths = (pr["processes"] as? [[String: Any]] ?? []).compactMap { $0["path"] as? String }
            for a in apps {
                let base = (a["path"] as? String ?? "").replacingOccurrences(of: "file://", with: "")
                if !base.isEmpty, paths.contains(where: { $0.replacingOccurrences(of: "file://", with: "").hasPrefix(base) }) {
                    running.insert(a["bundle_id"] as? String ?? "")
                }
            }
        }
        let list: [[String: Any]] = apps.map { a in
            var d: [String: Any] = ["package": a["bundle_id"] ?? "", "label": a["label"] ?? "", "version": a["version"] ?? ""]
            if let n = a["name"] as? String, n != (a["label"] as? String) { d["name"] = n }
            if (a["system"] as? Bool) == true { d["system"] = true }
            if jsonBool(params["running"]) == true { d["running"] = running.contains(a["bundle_id"] as? String ?? "") }
            return d
        }.sorted { ($0["label"] as? String ?? "") < ($1["label"] as? String ?? "") }
        return ok(["apps": list, "count": list.count])
    }

    static func appStart(_ params: [String: Any]) async -> [String: Any] {
        if let uri = params["uri"] as? String, !uri.isEmpty {
            if let why = MuseGuard.refuseURL(uri) { return guardFail(why) }
            guard let url = URL(string: uri) else { return fail("not a link: \(uri)") }
            if UIApplication.shared.applicationState == .active {
                let opened = await UIApplication.shared.open(url)
                return opened ? ok(["opened": uri]) : fail("no app opens \(uri)")
            }
            // In the background iOS won't open links for us; XCTest can (as
            // WebDriverAgent does), with automation mode on.
            _ = await XCTSession.shared.reopenAfterIdle()   // 27+: after the idle stop (automation_reopened)
            var xctWhy = ""
            if let e = await XCTSession.shared.ready(.write) {
                xctWhy = "XCTest not ready: \(e)"
            } else {
                // iOS 27 refuses "prefs:" through LaunchServices (error 115) but
                // knows Settings' own "App-prefs:" spelling: try both.
                var tries = [uri]
                let low = uri.lowercased()
                if low.hasPrefix("prefs:") { tries.append("App-prefs:" + uri.dropFirst(6)) }
                if low.hasPrefix("app-prefs:") { tries.append("prefs:" + uri.dropFirst(10)) }
                var why: [String] = []
                // XCTest may open it even when it answers with an error.
                ActionTrace.mark()
                for u in tries {
                    let e = await offText { MGXCT.openURL(u, timeout: 10) }
                    if e == nil { return ok(["opened": u, "via": "xctest"]) }
                    why.append("\(u): \(e ?? "")")
                }
                xctWhy = "XCTest refused: " + why.joined(separator: " | ")
            }
            xctNote("open \(uri): \(xctWhy)")
            // Else Safari for web links.
            if url.scheme == "http" || url.scheme == "https" {
                let r = await off { Bridge.appLaunch("com.apple.mobilesafari", restart: false) }
                if let e = bridgeError(r) { return e }
                var f = fail("this app is in the background, so iOS will not open links for it (\(xctWhy)); Safari is open now: type the address there (input.keyboard)")
                f["xctest"] = xctWhy
                return f
            }
            var r = fail("this app is in the background, so iOS will not open \(url.scheme ?? "") links for it; \(xctWhy)")
            r["xctest"] = xctWhy
            return r
        }
        let (bundle, err) = await findApp(params)
        guard let bundle else { return err ?? fail("no app") }
        if let why = MuseGuard.refuseApp(bundle, "opening") { return guardFail(why) }
        let restart = jsonBool(params["restart"]) ?? false
        let r = await off { Bridge.appLaunch(bundle, restart: restart) }
        if let e = bridgeError(r) { return e }
        // What the user called it opened it: next time that name goes straight here.
        if let name = params["name"] as? String, !name.isEmpty, params["package"] == nil, params["bundle_id"] == nil {
            rememberName(name, bundle)
        }
        return ok(["package": bundle, "pid": r["pid"] ?? 0])
    }

    static func appStop(_ params: [String: Any]) async -> [String: Any] {
        let (bundle, err) = await findApp(params)
        guard let bundle else { return err ?? fail("no app") }
        if bundle == Bundle.main.bundleIdentifier { return fail("refusing to close Muse Gadget itself") }
        let r = await off { Bridge.appKill(bundle) }
        return bridgeError(r) ?? ok(["package": bundle, "was_running": r["was_running"] ?? false])
    }

    static func appInstall(_ params: [String: Any]) async -> [String: Any] {
        var file: URL
        if let u = params["url"] as? String, !u.isEmpty {
            guard let url = URL(string: u), url.scheme == "https" else { return fail("url must be an https link") }
            do {
                let (tmp, resp) = try await URLSession.shared.download(from: url)
                if let h = resp as? HTTPURLResponse, !(200..<300).contains(h.statusCode) { return fail("download: HTTP \(h.statusCode)") }
                file = FileManager.default.temporaryDirectory.appendingPathComponent("install-\(UUID().uuidString).ipa")
                try FileManager.default.moveItem(at: tmp, to: file)
            } catch {
                return fail("download failed: \(error.localizedDescription)")
            }
        } else if let p = params["path"] as? String, let name = safeName((p as NSString).lastPathComponent) {
            file = FileManager.default.urls(for: .documentDirectory, in: .userDomainMask)[0].appendingPathComponent(name)
            guard FileManager.default.fileExists(atPath: file.path) else { return fail("no file \(name) in this app's Documents folder (Files app › On My \(thisDevice) › Muse Gadget)") }
        } else {
            return fail("give url (https .ipa) or path (a file in this app's Documents folder)")
        }
        let path = file.path
        if !MuseGuard.shared.rules.blockApps.isEmpty {
            // Check the app inside against the rules before it goes on the phone.
            let fileURL = file
            let bundle = await Bridge.run { IPAInfo.bundleId(fileURL) }
            var why: String?
            if let bundle {
                why = MuseGuard.refuseApp(bundle, "installing")
            } else {
                why = "blocked by the owner's rules (拦截规则): could not read the app's bundle id from the .ipa, and blocked apps are set"
            }
            if let why {
                if params["url"] != nil { try? FileManager.default.removeItem(at: file) }
                return guardFail(why)
            }
        }
        let r = await off { Bridge.install(path) }
        if params["url"] != nil { try? FileManager.default.removeItem(at: file) }
        return bridgeError(r) ?? ok(["installed": true])
    }

    static func appUninstall(_ params: [String: Any]) async -> [String: Any] {
        guard let bundle = params["package"] as? String, !bundle.isEmpty else { return fail("package (bundle id) is required") }
        if bundle == Bundle.main.bundleIdentifier { return fail("refusing to delete Muse Gadget itself") }
        if let why = MuseGuard.refuseApp(bundle, "uninstalling") { return guardFail(why) }
        let r = await off { Bridge.appUninstall(bundle) }
        return bridgeError(r) ?? ok(["uninstalled": bundle])
    }

    // MARK: - device.info

    static func deviceInfo() async -> [String: Any] {
        let dev = UIDevice.current
        dev.isBatteryMonitoringEnabled = true
        var sys = utsname()
        uname(&sys)
        let model = withUnsafeBytes(of: &sys.machine) { raw in
            String(decoding: raw.prefix { $0 != 0 }, as: UTF8.self)
        }
        let states: [UIDevice.BatteryState: String] = [.charging: "charging", .full: "full", .unplugged: "unplugged", .unknown: "unknown"]
        var p: [String: Any] = [
            "model": model, "kind": dev.model, "system": "\(dev.systemName) \(dev.systemVersion)", "name": dev.name,
            "battery": dev.batteryLevel < 0 ? -1 : Int((dev.batteryLevel * 100).rounded()),
            "battery_state": states[dev.batteryState] ?? "unknown",
            "low_power": ProcessInfo.processInfo.isLowPowerModeEnabled,
            "protected_data": UIApplication.shared.isProtectedDataAvailable,
        ]
        // screen_points in the orientation now (the space taps and frames use), with it.
        await ScreenGeo.refresh(open: false)
        p.merge(ScreenGeo.report) { _, b in b }
        if let attrs = try? FileManager.default.attributesOfFileSystem(forPath: NSHomeDirectory()) {
            if let free = (attrs[.systemFreeSize] as? NSNumber)?.int64Value { p["storage_free_gb"] = Double(free / 10_000_000) / 100 }
            if let total = (attrs[.systemSize] as? NSNumber)?.int64Value { p["storage_total_gb"] = Double(total / 10_000_000) / 100 }
        }
        let state = MGXCT.lockState()
        if state >= 0 {
            p["locked"] = state == 1
        } else if await wdaAlive(), let r = await http("GET", "/wda/locked"), let locked = r["value"] as? Bool {
            p["locked"] = locked
        } else {
            p["locked"] = !UIApplication.shared.isProtectedDataAvailable
        }
        return ok(p)
    }
}

// MARK: - triggers

@MainActor
enum Triggers {
    final class Item {
        let id: String
        let params: [String: Any]
        /// The account that started it: its steps act as that account (control lock).
        let account: String?
        var state = "running"
        var fires = 0
        var lastError = ""
        var lastFire: Date?
        var checks = 0
        var lastCheck: Date?
        var task: Task<Void, Never>?
        init(id: String, params: [String: Any], account: String?) { self.id = id; self.params = params; self.account = account }
    }

    static var items: [String: Item] = [:]
    static var counter = 0

    static func condition(_ p: [String: Any]) -> [String: Any]? {
        let when = (p["when"] as? String ?? "").lowercased()
        var c: [String: Any] = [:]
        switch when {
        case "text":
            guard let t = p["text"] as? String, !t.isEmpty else { return nil }
            c["text"] = t
            for k in ["x", "y", "width", "height"] { if let v = p[k] { c[k] = v } }
        case "element":
            var el: [String: Any] = [:]
            for k in ["text", "desc", "id", "class_name"] { if let v = p[k] as? String, !v.isEmpty { el[k] = v } }
            guard !el.isEmpty else { return nil }
            c["element"] = el
        case "image":
            guard let t = p["template"] as? String, !t.isEmpty else { return nil }
            c["image"] = t
            if let th = p["threshold"] { c["threshold"] = th }
        case "foreground":
            guard let pkg = p["package"] as? String, !pkg.isEmpty else { return nil }
            c["package"] = pkg
        default:
            return nil
        }
        return c
    }

    static func start(_ p: [String: Any]) async -> [String: Any] {
        guard let cond = condition(p) else {
            return Commands.fail("when must be text (with text), element (text/desc/id/class_name), image (template) or foreground (package)")
        }
        if let steps = p["steps"] as? [[String: Any]], !steps.isEmpty, let why = SeqSteps.problem(steps, allowMatch: true) { return Commands.fail(why) }
        if items.values.filter({ $0.state == "running" }).count >= 10 { return Commands.fail("at most 10 triggers run at once; trigger.stop one") }
        counter += 1
        let id = (p["trigger_id"] as? String).flatMap { $0.isEmpty ? nil : $0 } ?? "t\(counter)"
        items[id]?.task?.cancel()
        let item = Item(id: id, params: p, account: AccountContext.current)
        items[id] = item
        let interval = Commands.clampInt(Commands.number(p["interval_ms"]), min: 500, max: 600000, default: 1500)
        let maxFires = Commands.clampInt(Commands.number(p["max_fires"]), min: 1, max: 10000, default: 1)
        let duration = Commands.clampInt(Commands.number(p["duration_ms"]), min: 1000, max: 86_400_000, default: 600000)
        let gone = jsonBool(p["gone"]) ?? false
        let steps = p["steps"] as? [[String: Any]] ?? []
        item.task = Task { @MainActor in
            let end = Date().addingTimeInterval(Double(duration) / 1000)
            var wasHolding = false
            while !Task.isCancelled, Date() < end, item.fires < maxFires {
                let (holds, at, err) = await Commands.check(cond)
                item.checks += 1
                item.lastCheck = Date()
                if let err { item.lastError = err } else { item.lastError = "" }
                let now = holds != gone
                // Fire on the change into the condition, not on every check while it holds.
                if now && !wasHolding && err == nil {
                    item.fires += 1
                    item.lastFire = Date()
                    if !steps.isEmpty, let why = Accounts.shared.claim(item.account) {
                        item.lastError = why
                    } else if !steps.isEmpty {
                        let r = await Commands.runSteps(steps, matched: at, budgetName: "trigger step")
                        if let pl = r["payload"] as? [String: Any], (pl["completed"] as? Bool) == false {
                            item.lastError = pl["error"] as? String ?? "steps stopped"
                        }
                    }
                }
                wasHolding = now
                if Task.isCancelled { break }
                do { try await Task.sleep(nanoseconds: UInt64(interval) * 1_000_000) } catch { break }
            }
            if item.state == "running" { item.state = Task.isCancelled ? "stopped" : "done" }
        }
        if jsonBool(p["wait"]) == true, let task = item.task {
            // If the caller's time runs out the trigger keeps running (trigger.stop ends it).
            await task.value
            return Commands.ok(describe(item))
        }
        return Commands.ok(["trigger_id": id, "state": "running", "interval_ms": interval])
    }

    static func describe(_ i: Item) -> [String: Any] {
        var d: [String: Any] = ["trigger_id": i.id, "when": i.params["when"] ?? "", "state": i.state, "fires": i.fires, "checks": i.checks]
        if let a = i.account { d["account"] = a }
        if let t = i.lastCheck { d["last_check"] = ISO8601DateFormatter().string(from: t) }
        if !i.lastError.isEmpty { d["last_error"] = i.lastError }
        if let t = i.lastFire { d["last_fire"] = ISO8601DateFormatter().string(from: t) }
        return d
    }

    static func stop(_ p: [String: Any]) -> [String: Any] {
        let id = p["trigger_id"] as? String ?? ""
        var stopped: [String] = []
        for (k, i) in items where id.isEmpty || k == id {
            if i.state == "running" { i.task?.cancel(); i.state = "stopped"; stopped.append(k) }
        }
        if !id.isEmpty && items[id] == nil { return Commands.fail("no trigger \(id)") }
        return Commands.ok(["stopped": stopped])
    }

    static func list() -> [String: Any] {
        Commands.ok(["triggers": items.values.sorted { $0.id < $1.id }.map(describe)])
    }
}
