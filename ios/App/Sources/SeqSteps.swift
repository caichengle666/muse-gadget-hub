import Foundation

/// input.sequence / trigger steps: the whole list checked before anything is sent,
/// with Android's wording (musegadget/platforms/android/droidsteps.py), so the same
/// launch / act steps and the same mistakes read the same on both phones.
/// Pure (Foundation only): compiled into the CI math tests (ios/Tests/main.swift).
enum SeqSteps {
    static let pointer = ["tap", "double", "long", "swipe", "drag"]
    static let kinds = pointer + ["key", "type", "wait", "launch", "act"]
    /// ui.act's actions on the iPhone (CommandsMore.uiAct).
    static let actions = ["click", "long_click", "set_text", "clear", "focus", "scroll_forward",
                          "scroll_backward", "check", "select", "show_on_screen"]
    static let common: Set<String> = ["do", "repeat", "gap_ms", "expect"]
    static let fields: [String: Set<String>] = [
        "launch": ["package", "name", "uri"],
        "act": ["ref", "find_text", "role", "action", "text"],
    ]
    static let expectKinds = ["text", "element", "image", "window"]
    /// After a launch step: up to startChecks x startPollNs for the app to be in front
    /// (Android's app.start: START_CHECKS 10 x START_POLL_S 0.2).
    static let startChecks = 10
    static let startPollNs: UInt64 = 200_000_000

    static func text(_ v: Any?) -> String? {
        guard let s = v as? String, !s.isEmpty else { return nil }
        return s
    }

    /// A JSON whole number (not a bool: NSNumber bridges both).
    static func whole(_ v: Any?) -> Bool {
        guard let n = v as? NSNumber, CFGetTypeID(n) != CFBooleanGetTypeID() else { return false }
        return n.doubleValue == n.doubleValue.rounded()
    }

    /// Why the steps cannot run, or nil. `allowMatch` (trigger steps): a pointer step
    /// without x/y acts on the matched point.
    static func problem(_ steps: [[String: Any]], allowMatch: Bool) -> String? {
        if steps.isEmpty { return "steps must be a non-empty array of step objects" }
        for (i, step) in steps.enumerated() {
            if let why = problem(step, allowMatch: allowMatch) { return "step \(i): \(why)" }
        }
        return nil
    }

    static func problem(_ step: [String: Any], allowMatch: Bool) -> String? {
        var kind = ((step["do"] as? String) ?? "").lowercased()
        if kind == "click" { kind = "tap" }     // the iPhone's old spelling of tap
        guard kinds.contains(kind) else { return "do must be one of \(kinds.joined(separator: ", "))" }
        if let allowed = fields[kind] {
            let unknown = Set(step.keys).subtracting(common).subtracting(allowed).sorted()
            if !unknown.isEmpty {
                return "\(kind) does not take \(unknown.joined(separator: ", ")) (it takes \(allowed.sorted().joined(separator: ", ")))"
            }
        }
        if let raw = step["expect"] {
            guard let e = raw as? [String: Any] else { return "expect must be an object like {\"when\": \"element\", ...}" }
            if let why = expectProblem(e) { return why }
        }
        switch kind {
        case "launch":
            let given = ["package", "name", "uri"].compactMap { step[$0] }.filter { !(($0 as? String)?.isEmpty ?? false) }
            if given.isEmpty || !given.allSatisfy({ $0 is String }) { return "launch needs package, name or uri (text)" }
        case "act":
            let hasRef = step["ref"] != nil && !(step["ref"] is NSNull)
            let hasFind: Bool
            if let f = step["find_text"] as? String { hasFind = !f.isEmpty } else { hasFind = step["find_text"] != nil && !(step["find_text"] is NSNull) }
            if hasRef == hasFind { return "act needs ref or find_text (one of them)" }
            let action = (step["action"] as? String) ?? "click"
            if !actions.contains(action) { return "action must be one of \(actions.joined(separator: ", "))" }
            if action == "set_text", !(step["text"] is String) { return "set_text needs text" }
            if hasRef, !whole(step["ref"]) { return "ref: must be a whole number" }
            if hasFind, !(step["find_text"] is String) { return "find_text must be text" }
            for k in ["role", "text"] where step[k] != nil && !(step[k] is NSNull) {
                if !(step[k] is String) { return "\(k) must be text" }
            }
        case "type":
            if text(step["text"]) == nil { return "type needs text" }
        default:
            if pointer.contains(kind), step["x"] == nil, step["direction"] == nil, step["expect"] == nil, !allowMatch {
                return "\(kind) needs x and y (or an expect to act where it matched)"
            }
        }
        return nil
    }

    /// The expect object: the iPhone's own shape ({text} / {element: {...}} / {image} /
    /// {package}) or Android's ({when: text/element/image/window, ...}).
    static func expectProblem(_ e: [String: Any]) -> String? {
        if let when = (e["when"] as? String)?.lowercased(), !when.isEmpty {
            guard expectKinds.contains(when) else { return "expect.when must be one of \(expectKinds.joined(separator: ", "))" }
            switch when {
            case "text": if text(e["text"]) == nil { return "expect: text needs text" }
            case "element":
                if ["text", "desc", "id", "class_name"].allSatisfy({ text(e[$0]) == nil }) { return "expect: element needs text, desc, id or class_name" }
            case "image": if text(e["template"]) == nil && text(e["image"]) == nil { return "expect: image needs template" }
            default: if text(e["window"]) == nil && text(e["package"]) == nil { return "expect: window needs window (a bundle id)" }
            }
            return nil
        }
        if e["text"] != nil || e["element"] != nil || e["image"] != nil || e["package"] != nil { return nil }
        return "expect needs when (text, element, image, window) or text, element, image or package"
    }

    /// Below 27, set_text / clear empties the field with XCTest delete keys (no HID there):
    /// one per character of its value, at most 200 (an empty field's value is its
    /// placeholder; a delete in an empty field does nothing).
    static func legacyDeletes(_ value: String) -> Int { min(value.count, 200) }
}
