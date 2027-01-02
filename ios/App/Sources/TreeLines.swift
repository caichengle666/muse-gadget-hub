import Foundation

/// ui.tree format=lines / interactive=true and the ui.act diff, line for line the same as
/// musegadget/treelines.py (the other platforms): same roles, states, quoting, header,
/// interactive rule and diff. Both are checked against the same golden files
/// (tests/fixtures/lines/, ios/Tests/main.swift and tests/test_treelines.py).
/// Foundation only: it builds in the CI math tests on its own.
enum TreeLines {
    static let sep = " · "
    static let labelMax = 160
    static let movePx = 8
    static let fallbackShare = 0.6
    static let stateOrder = ["checked", "unchecked", "mixed", "selected", "expanded", "collapsed", "focused",
                             "editable", "disabled", "scrollable", "password", "hint", "covered", "offscreen"]

    // The same words as musegadget/treelines.py (tests/test_treelines.py compares them).
    static let specFormat = "lines = compact text: a header line (screen, app, orientation, keyboard, focus) then one line per element `[ref] role \"label\" =\"value\" @x,y states` (x,y = what ui.act/input take). Default json."
    static let specInteractive = "Only elements you can act on (tap, edit, toggle, scroll) plus the text naming an unlabelled one. Default false."
    static let specDiff = "After the action wait for the screen to settle, then return changes (+ added, - removed, ~ changed lines as ui.tree format=lines) and new_refs (old ref -> new ref); refs are renewed as by ui.tree. Whole tree_lines instead, with diff_fallback (no_baseline, settle_timeout, app_changed, large_change >60%, read_failed)."
    static let specSettle = "Wait until the screen stops changing (two equal tree reads) before returning; settle_ms_used, settled. Default false."
    static let specSettleMs = "Longest settle wait (diff / settle), default 1500, max 5000."
    static let treeDoc = "format=lines: compact text; interactive=true: actionable only."
    static let actDoc = " diff=true: what changed after it settles; settle=true: wait for it to settle."

    static let roles: [String: String] = [
        "Button": "button", "Cell": "cell", "StaticText": "text", "TextField": "field",
        "SecureTextField": "field", "TextView": "field", "SearchField": "search", "Switch": "switch",
        "Toggle": "switch", "CheckBox": "checkbox", "RadioButton": "radio", "Image": "image",
        "Icon": "icon", "Link": "link", "Tab": "tab", "TabBar": "tabs", "NavigationBar": "navbar",
        "Toolbar": "toolbar", "CollectionView": "list", "Table": "list", "ScrollView": "list",
        "WebView": "web", "Slider": "slider", "Stepper": "stepper", "SegmentedControl": "segmented",
        "PickerWheel": "picker", "Picker": "picker", "Key": "key", "Keyboard": "keyboard",
        "Alert": "alert", "Sheet": "sheet", "Dialog": "dialog", "MenuItem": "menuitem", "Menu": "menu",
        "PageIndicator": "pageindicator", "ProgressIndicator": "progress",
        "ActivityIndicator": "progress", "Other": "group", "Group": "group",
        "Application": "application", "Window": "window",
    ]
    static let actClasses: Set<String> = ["Button", "Cell", "Link", "Icon", "Tab", "MenuItem", "Key", "SegmentedControl",
                                          "Switch", "Toggle", "Stepper", "PickerWheel", "SearchField", "TextField",
                                          "SecureTextField", "TextView", "CheckBox", "RadioButton", "Slider"]
    static let checkable: Set<String> = ["Switch", "Toggle", "CheckBox"]
    static let skipClasses: Set<String> = ["Application", "Window", "Keyboard", "Key"]

    struct Elem {
        var ref: Int?
        var role: String
        var label: String
        var value: String
        var x: Int
        var y: Int
        var box: [Int]
        var states: [String]
        var act: Bool
        var edit: Bool
        var skip: Bool
        var src: Int
    }

    struct Header {
        var screen: (Int, Int)? = nil
        var app = ""
        var window = ""
        var orientation = ""
        var keyboard: Bool? = nil
        var front = ""
        var scope = ""
    }

    struct Diff {
        var changes: [String]
        var newRefs: [String: Int]
        var fallback: String?
        var share: Double
    }

    // MARK: helpers

    static func str(_ v: Any?) -> String {
        var s: String
        switch v {
        case let x as String: s = x
        case let n as NSNumber:
            // A JSON true/false is an NSNumber of type "c": no text (as Python's bool).
            if String(cString: n.objCType) == "c" { return "" }
            s = n.stringValue
        case is Bool: return ""
        case let i as Int: s = String(i)
        default: return ""
        }
        s = s.replacingOccurrences(of: "\r\n", with: "\n").replacingOccurrences(of: "\r", with: "\n")
        return s.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    static func int(_ v: Any?) -> Int {
        switch v {
        case let i as Int: return i
        case let d as Double: return Int(d)
        case let n as NSNumber: return n.intValue
        case let s as String: return Int(s) ?? Int(Double(s) ?? 0)
        default: return 0
        }
    }

    static func floorHalf(_ a: Int) -> Int { a >= 0 ? a / 2 : -((-a + 1) / 2) }

    static func joinLabel(_ parts: [Any?]) -> String {
        var seen: [String] = []
        for p in parts {
            let s = str(p)
            if !s.isEmpty && !seen.contains(s) { seen.append(s) }
        }
        return seen.joined(separator: " / ")
    }

    static func quote(_ text: String) -> String {
        var t = text
        let scalars = Array(t.unicodeScalars)
        if scalars.count > labelMax {
            var u = String.UnicodeScalarView()
            u.append(contentsOf: scalars[0..<(labelMax - 1)])
            t = String(u) + "…"
        }
        t = t.replacingOccurrences(of: "\\", with: "\\\\").replacingOccurrences(of: "\"", with: "\\\"")
            .replacingOccurrences(of: "\n", with: "\\n").replacingOccurrences(of: "\t", with: " ")
        return "\"" + t + "\""
    }

    static func ordered(_ found: Set<String>) -> [String] { stateOrder.filter { found.contains($0) } }

    static func elem(ref: Int?, role: String, label: String, value: String, box: [Int], states: Set<String>,
                     act: Bool, edit: Bool, skip: Bool, src: Int, center: [Int]?) -> Elem {
        let b = (box + [0, 0, 0, 0]).prefix(4).map { $0 }
        let (x, y) = center.map { $0.count >= 2 ? ($0[0], $0[1]) : (floorHalf(b[0] + b[2]), floorHalf(b[1] + b[3])) }
            ?? (floorHalf(b[0] + b[2]), floorHalf(b[1] + b[3]))
        let l = str(label)
        var v = str(value)
        if v == l { v = "" }
        var st = states
        if edit && role != "field" && role != "search" { st.insert("editable") }
        return Elem(ref: ref, role: role, label: l, value: v, x: x, y: y, box: Array(b), states: ordered(st),
                    act: act || edit, edit: edit, skip: skip, src: src)
    }

    // MARK: normalize (CommandsMore.describe nodes, plus selected / focused)

    static func element(_ i: Int, _ n: [String: Any]) -> Elem {
        let cls = n["class"] as? String ?? ""
        let actions = (n["actions"] as? [Any] ?? []).map { "\($0)" }
        let role = roles[cls] ?? (cls.isEmpty ? "group" : cls.lowercased())
        var value = str(n["value"])
        var st = Set<String>()
        if checkable.contains(cls) && (value == "0" || value == "1") {
            st.insert(value == "1" ? "checked" : "unchecked")
            value = ""
        }
        if (n["selected"] as? Bool) == true { st.insert("selected") }
        if (n["focused"] as? Bool) == true { st.insert("focused") }
        if (n["enabled"] as? Bool) == false { st.insert("disabled") }
        if actions.contains("scroll") { st.insert("scrollable") }
        if cls == "SecureTextField" { st.insert("password") }
        if (n["offscreen"] as? Bool) == true { st.insert("offscreen") }
        let box = (n["bounds"] as? [Any] ?? []).map { int($0) }
        let center = (n["center"] as? [Any]).map { $0.map { int($0) } }
        let ref: Int? = n["ref"] == nil ? nil : int(n["ref"])
        return elem(ref: ref, role: role, label: joinLabel([n["text"], n["desc"]]), value: value, box: box, states: st,
                    act: actClasses.contains(cls), edit: actions.contains("edit"), skip: skipClasses.contains(cls),
                    src: i, center: center)
    }

    static func normalize(_ payload: [String: Any]) -> (Header, [Elem]) {
        let nodes = (payload["nodes"] as? [Any] ?? []).compactMap { $0 as? [String: Any] }
        let elems = nodes.enumerated().map { element($0.offset, $0.element) }
        var h = Header()
        h.app = str(payload["app"])
        let w = int(payload["image_width"]), hh = int(payload["image_height"])
        if w > 0 && hh > 0 { h.screen = (w, hh) }
        h.orientation = str(payload["orientation"])
        h.keyboard = nodes.contains { ($0["class"] as? String) == "Keyboard" }
        h.scope = h.app
        let front = str(payload["front_state"])
        if !front.isEmpty && front != "app" { h.front = front }
        return (h, elems)
    }

    // MARK: choose and write

    static func informative(_ e: Elem) -> Bool { !e.label.isEmpty || !e.value.isEmpty || e.act || !e.states.isEmpty }

    static func inside(_ e: Elem, _ b: [Int]) -> Bool { b[0] <= e.x && e.x <= b[2] && b[1] <= e.y && e.y <= b[3] }

    static func select(_ elems: [Elem], interactive: Bool) -> [Elem] {
        let shown = elems.filter { !$0.skip && informative($0) }
        if !interactive { return shown }
        var keep: [Int] = []
        var taken = Set<Int>()
        for (i, e) in shown.enumerated() {
            let scroll = e.states.contains("scrollable")
            if !(e.act || scroll) { continue }
            if !taken.contains(i) { keep.append(i); taken.insert(i) }
            if !e.label.isEmpty || (scroll && !e.act) { continue }
            var j = i + 1
            while j < shown.count {
                let t = shown[j]
                if !inside(t, e.box) { break }
                if !taken.contains(j) && !t.act && !t.states.contains("scrollable") && !t.label.isEmpty {
                    keep.append(j); taken.insert(j)
                }
                j += 1
            }
        }
        return keep.sorted().map { shown[$0] }
    }

    static func line(_ e: Elem, ref: Bool = true) -> String {
        var parts: [String] = []
        if ref { parts.append(e.ref.map { "[\($0)]" } ?? "[-]") }
        parts.append(e.role)
        if !e.label.isEmpty { parts.append(quote(e.label)) }
        if !e.value.isEmpty { parts.append("=" + quote(e.value)) }
        parts.append("@\(e.x),\(e.y)")
        parts.append(contentsOf: e.states)
        return parts.joined(separator: " ")
    }

    static func headerLine(_ h: Header, _ shown: [Elem]) -> String {
        var t: [String] = []
        if let s = h.screen { t.append("screen \(s.0)x\(s.1)") }
        if !h.app.isEmpty { t.append("app \(h.app)") }
        if !h.window.isEmpty { t.append("window \(quote(h.window))") }
        if !h.orientation.isEmpty { t.append(h.orientation) }
        if let k = h.keyboard { t.append(k ? "keyboard shown" : "keyboard hidden") }
        if !h.front.isEmpty { t.append("front \(h.front)") }
        if let f = shown.first(where: { $0.states.contains("focused") }), let r = f.ref { t.append("focus [\(r)]") }
        return t.isEmpty ? "ui" : t.joined(separator: sep)
    }

    static func ocrLines(_ payload: [String: Any]) -> [String] {
        var out: [String] = []
        for case let item as [String: Any] in payload["ocr_items"] as? [Any] ?? [] {
            let x: Int, y: Int
            if let c = item["center"] as? [String: Any] { x = int(c["x"]); y = int(c["y"]) }
            else if let c = item["center"] as? [Any], c.count >= 2 { x = int(c[0]); y = int(c[1]) }
            else { continue }
            let text = str(item["text"])
            if !text.isEmpty { out.append("ocr \(quote(text)) @\(x),\(y)") }
        }
        return out
    }

    static func render(_ h: Header, _ elems: [Elem], interactive: Bool, payload: [String: Any]? = nil) -> (String, [Elem]) {
        let shown = select(elems, interactive: interactive)
        var rows = [headerLine(h, shown)] + shown.map { line($0) }
        if let payload { rows += ocrLines(payload) }
        return (rows.joined(separator: "\n"), shown)
    }

    static func signature(_ shown: [Elem]) -> [String] { shown.map { line($0, ref: false) } }

    static func golden(_ payload: [String: Any], interactive: Bool = false) -> String {
        let (h, e) = normalize(payload)
        return render(h, e, interactive: interactive, payload: payload).0
    }

    // MARK: the diff

    static func changed(_ a: Elem, _ b: Elem) -> Bool {
        a.value != b.value || a.states != b.states || abs(a.x - b.x) > movePx || abs(a.y - b.y) > movePx
    }

    static func diff(_ old: [Elem], _ new: [Elem], oldScope: String = "", newScope: String = "") -> Diff {
        if oldScope != newScope { return Diff(changes: [], newRefs: [:], fallback: "app_changed", share: 1.0) }
        var pending: [String: [Int]] = [:]
        func key(_ e: Elem) -> String { e.role + "\u{1}" + e.label }
        for (i, e) in old.enumerated() { pending[key(e), default: []].append(i) }
        var matched: [Int: Int] = [:]
        for (j, e) in new.enumerated() {
            if var q = pending[key(e)], !q.isEmpty {
                matched[j] = q.removeFirst()
                pending[key(e)] = q
            }
        }
        let used = Set(matched.values)
        var changes: [String] = []
        let removed = old.indices.filter { !used.contains($0) }
        for i in removed { changes.append("- " + line(old[i])) }
        var refs: [String: Int] = [:]
        var count = removed.count
        for (j, e) in new.enumerated() {
            guard let oi = matched[j] else { changes.append("+ " + line(e)); count += 1; continue }
            let o = old[oi]
            if changed(o, e) { changes.append("~ " + line(e)); count += 1 }
            if let a = o.ref, let b = e.ref, a != b { refs[String(a)] = b }
        }
        let share = Double(count) / Double(max(old.count, new.count, 1))
        return Diff(changes: changes, newRefs: refs, fallback: share > fallbackShare ? "large_change" : nil,
                    share: (share * 1000).rounded() / 1000)
    }

    // MARK: settle (shared by ui.act settle / diff)

    /// settle_ms as ui.act takes it: default 1500, 0...5000.
    static func settleMs(_ v: Any?) -> Int {
        guard v != nil, !(v is Bool) else { return 1500 }
        return max(0, min(int(v), 5000))
    }

    /// What ui.act asked for: (diff, settle).
    static func wants(_ p: [String: Any]) -> (Bool, Bool) {
        let diff = (p["diff"] as? Bool) == true
        let settle = (p["settle"] as? Bool) == true || (p["settle_ms"] != nil && !(p["settle_ms"] is Bool))
        return (diff, settle)
    }
}
