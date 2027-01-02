import Foundation
import UIKit

// Typing ASCII by tapping the on-screen keyboard's own keys, for fields that
// drop their focus when XCTest's text input attaches its virtual hardware
// keyboard (iOS then hides the on-screen keyboard and some custom input bars
// take that as "editing ended"). Key reading, candidate-bar detection and the
// list of keys that must never be pressed (Return, Send, Search, Go...) are
// adapted from iCTRL's SoftKeyboardTyper.swift (https://github.com/OpenMinis/iCTRL),
// Copyright OpenMinis, Apache License 2.0. Changed: ASCII only (no pinyin),
// reads this app's own tree dictionaries, taps through XCTest (HID as fallback).

enum SoftKeys {
    struct Key {
        var label: String
        var identifier: String
        var frame: CGRect
        var isCandidate = false
        var center: CGPoint { CGPoint(x: frame.midX, y: frame.midY) }
    }

    /// A tree node's frame dictionary as a rect (screen points).
    static func rect(_ v: Any?) -> CGRect {
        guard let d = v as? [String: Any] else { return .zero }
        func n(_ k: String) -> CGFloat { CGFloat((d[k] as? NSNumber)?.doubleValue ?? 0) }
        return CGRect(x: n("x"), y: n("y"), width: n("width"), height: n("height"))
    }

    /// Candidates are the labeled keys above the key rows (the input method's
    /// candidate bar): the rows are one-character ASCII keys.
    static func markCandidates(_ keys: [Key]) -> [Key] {
        var rowTop = CGFloat.greatestFiniteMagnitude
        for k in keys where k.identifier.hasPrefix("key_pos_") || (k.label.count == 1 && (k.label.first?.isASCII ?? false)) {
            rowTop = min(rowTop, k.frame.minY)
        }
        return keys.map { k in
            var k = k
            k.isCandidate = !k.label.isEmpty && k.frame.maxY <= rowTop + 1
            return k
        }
    }

    static let submitLabels: Set<String> = ["return", "send", "search", "go", "done", "next", "join", "route", "continue", "emergency call",
        "发送", "發送", "傳送", "搜索", "搜尋", "前往", "完成", "换行", "換行", "下一项", "下一項",
        "回车键", "回車鍵", "返回", "确定", "確定", "确认", "確認", "加入", "继续", "繼續"]

    /// Keys that act on the field: never pressed while typing.
    static func isSubmitKey(_ k: Key) -> Bool {
        let i = k.identifier.lowercased()
        if i.contains("action") || i.contains("return") || i.contains("enter") { return true }
        return submitLabels.contains(k.label.lowercased())
    }

    static func labeled(_ keys: [Key], _ labels: [String]) -> Key? {
        keys.first { k in !k.isCandidate && labels.contains(k.label.lowercased()) }
    }

    static func spaceKey(_ keys: [Key]) -> Key? {
        if let k = labeled(keys, ["space", "空格", "空格鍵", "空格键", "空白鍵", "空白键"]) { return k }
        return keys.first { $0.identifier.lowercased().contains("space") }
    }
    static func shiftKey(_ keys: [Key]) -> Key? {
        keys.first { $0.label.lowercased().contains("shift") || $0.label == "上档键" || $0.label == "上檔鍵" }
    }
    static func deleteKey(_ keys: [Key]) -> Key? { labeled(keys, ["delete", "删除", "刪除"]) }
    static func numbersKey(_ keys: [Key]) -> Key? { labeled(keys, ["123", "more, numbers", "numbers", "更多，数字", "更多，數字", "数字", "數字"]) }
    static func symbolsKey(_ keys: [Key]) -> Key? { labeled(keys, ["#+=", "more, symbols", "symbols", "更多，符号", "更多，符號", "符号", "符號"]) }
    static func lettersKey(_ keys: [Key]) -> Key? { labeled(keys, ["abc", "more, letters", "letters", "更多，字母", "字母"]) }

    /// A pinyin (or other) composition is open: the letters went to an input method.
    static func isComposing(_ keys: [Key]) -> Bool {
        if labeled(keys, ["确认", "確認", "confirm"]) != nil { return true }
        return keys.contains { $0.isCandidate }
    }

    static func exact(_ c: Character, _ keys: [Key]) -> Key? {
        if c == " " { return spaceKey(keys) }
        let s = String(c)
        return keys.first { !$0.isCandidate && $0.label == s }
    }

    /// Tap a point (UI points, ScreenGeo): XCTest first (works in the background), else HID.
    static func tap(_ p: CGPoint) async -> String? {
        await ScreenGeo.refresh(open: false)
        let xct: String?
        if XCTSession.path == .modern {
            xct = await Bridge.run { () -> String? in MGXCT.tap(at: p) }
        } else {
            // Below 27: the one conversion (Orient.eventPoint), no second one in MGXCT.
            let (e, o) = await MainActor.run { (ScreenGeo.eventPoint(p), ScreenGeo.recordOrientation) }
            xct = await Bridge.run { () -> String? in MGXCT.tap(at: e, recordOrientation: o) }
        }
        if xct == nil { return nil }
        if let x = xct, x.hasPrefix("unknown:") { return x }      // may have tapped: not again
        let size = await MainActor.run { ScreenGeo.ui }
        guard size.width > 0, size.height > 0 else { return xct }
        let fx = Double(p.x / size.width), fy = Double(p.y / size.height)
        let r = await Bridge.run { Bridge.tap(fx, fy) }
        return (r["ok"] as? Bool) == true ? nil : "\(xct ?? ""); hid: \(r["error"] as? String ?? "failed")"
    }

    static func press(_ k: Key) async -> String? {
        if isSubmitKey(k) { return "stopped before pressing \"\(k.label)\" (it would send or submit)" }
        if let e = await tap(k.center) { return "tap: \(e)" }
        try? await Task.sleep(nanoseconds: 120_000_000)
        return nil
    }

    /// The on-screen keys now, from the app in front (and SpringBoard's side).
    static func keys() async -> [Key] {
        let front = await Commands.lastFrontPid
        let pid = Int32(front)
        var found: [Key] = []
        let order: [Int32] = pid > 0 ? [pid, 0] : [0]
        for p in order {
            let read = await Bridge.run { () -> [String: Any] in
                var err: NSString?
                if let root = MGXCT.tree(ofPid: p, timeout: 2, error: &err) { return ["root": root] }
                return [:]
            }
            guard let root = read["root"] as? [String: Any] else { continue }
            func walk(_ d: [String: Any]) {
                if (d["type"] as? NSNumber)?.intValue == 20 {
                    let r = rect(d["frame"])
                    if r.width > 0, r.height > 0 {
                        found.append(Key(label: d["label"] as? String ?? "", identifier: d["identifier"] as? String ?? "", frame: r))
                    }
                }
                for c in d["children"] as? [[String: Any]] ?? [] { walk(c) }
            }
            walk(root)
            if !found.isEmpty { break }
        }
        // Key frames in UI points, the space taps take (turned when this tree came in
        // portrait points in landscape).
        let read = found
        let turned = await MainActor.run { () -> [Key] in
            let space = ScreenGeo.space(of: read.map(\.frame), windows: [])
            guard space == "portrait" else { return read }
            return read.map { Key(label: $0.label, identifier: $0.identifier, frame: ScreenGeo.fromPortrait($0.frame)) }
        }
        return markCandidates(turned)
    }

    /// Focus the field again (tap its middle), wait for the keyboard, and type
    /// `text` (ASCII) key by key. Never presses a key that would submit the
    /// field. nil = typed, else why it stopped. Bounded: 2 s for the keyboard,
    /// 200 characters at most, and nothing more is pressed after `until`.
    static func type(_ text: String, field: CGRect, until: Date) async -> String? {
        guard text.count <= 200 else { return "too long for the on-screen keys (200 max)" }
        let raw = field
        let box = await MainActor.run { ScreenGeo.uiRect(raw) }     // the tree's frame in UI points
        if let e = await tap(CGPoint(x: box.midX, y: box.midY)) { return "refocus: \(e)" }
        var current: [Key] = []
        let deadline = Date().addingTimeInterval(2)
        while Date() < deadline {
            try? await Task.sleep(nanoseconds: 250_000_000)
            current = await keys()
            if current.filter({ $0.label.count == 1 && ($0.label.first?.isLetter ?? false) }).count >= 10 { break }
        }
        if current.isEmpty { return "the on-screen keyboard did not come back" }
        var typed = 0
        for c in text {
            if Task.isCancelled { return "cancelled after \(typed) characters" }
            if Date() >= until { return "out of time after \(typed) characters" }
            var done = false
            var toggles = 0
            while !done && toggles < 4 {
                if let k = exact(c, current) {
                    if let e = await press(k) { return "\(e) after \(typed) characters" }
                    done = true
                    break
                }
                var toggle: Key? = nil
                if c.isLetter {
                    if let l = lettersKey(current) {
                        toggle = l
                    } else if current.contains(where: { !$0.isCandidate && $0.label.lowercased() == String(c).lowercased() }) {
                        toggle = shiftKey(current)
                    }
                } else if toggles == 0 || toggles == 2 {
                    toggle = numbersKey(current) ?? symbolsKey(current)
                } else {
                    toggle = symbolsKey(current) ?? lettersKey(current)
                }
                guard let t = toggle else { break }
                if let e = await press(t) { return "\(e) after \(typed) characters" }
                toggles += 1
                current = await keys()
            }
            if !done { return "no key for \"\(c)\" on this keyboard after \(typed) characters" }
            typed += 1
            current = await keys()
            if typed == 1, c.isLetter, isComposing(current) {
                if let d = deleteKey(current) { _ = await press(d) }
                return "the keyboard is an input method (pinyin...): switch to the English keyboard"
            }
        }
        return nil
    }
}
