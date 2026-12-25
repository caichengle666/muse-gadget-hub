import Foundation
import UIKit

// What screen.capture draws on a screenshot so a point can be read off it, as
// the desktop and Android hubs draw it (musegadget/grid.py): grid="points"
// (default) puts a lattice of dots on the picture, each labelled with its own
// x,y; fainter tick dots every 1/4 step lie between them. grid="lines" is the
// older A1 cell grid. On iPhone the labels are in the picture's own pixels,
// which is what input.touch takes, so a label is touched as it reads.

enum ShotGrid {
    static let defaultColor = "#FF0080"
    static let defaultAlpha = 0.9
    static let defaultLabelBgAlpha = 0.6
    static let shortSideCols = 6.0
    static let minStepPx = 8.0
    static let maxPoints = 1200
    static let maxLabel = 32
    static let hint = "labels are image pixels (what input.touch takes); touch them directly"

    struct GridError: Error { let message: String }

    enum Mode: String { case points, lines, off }

    struct Options {
        var mode: Mode = .points
        var step: Double?
        var cols: Int?
        var rows: Int?
        var color: (r: Int, g: Int, b: Int) = (255, 0, 128)
        var dotSize: Double?
        var alpha = ShotGrid.defaultAlpha
        var labelSize: Double?
        var labelFormat = "{x},{y}"
        var labelBgAlpha = ShotGrid.defaultLabelBgAlpha
        var ticks = true
    }

    static let pointKeys = ["grid_step", "grid_cols", "grid_rows", "grid_color", "grid_dot_size", "grid_alpha",
                            "grid_label_size", "grid_label_format", "grid_label_bg_alpha", "grid_ticks"]

    /// The spec entries screen.capture takes (the same names as the other hubs).
    static let specs: [String: Any] = [
        "grid": ["type": "string", "description": "Overlay: \"points\" (default; true also; dots labelled with their x,y in image pixels, touch a label's numbers directly; faint ticks every 1/4 step between them), \"lines\" (A1 cell grid), \"off\"/false. Tune with grid_* (all optional); result grid gives mode, step_x/step_y, cols/rows."],
        "grid_step": ["type": "number", "description": "Point spacing in image pixels (not with grid_cols/grid_rows). Default: a round 50/100/200 giving ~6 points across the short side, raised until labels don't overlap."],
        "grid_cols": ["type": "integer", "description": "Points across (1-100); spacing = width/cols."],
        "grid_rows": ["type": "integer", "description": "Points down (1-100); default: square spacing from grid_cols."],
        "grid_color": ["type": "string", "description": "Dot colour #RRGGBB. Default #FF0080."],
        "grid_dot_size": ["type": "number", "description": "Dot diameter in picture px, 1-40."],
        "grid_alpha": ["type": "number", "description": "Dot opacity 0.05-1. Default 0.9."],
        "grid_label_size": ["type": "number", "description": "Label text px, 6-64."],
        "grid_label_format": ["type": "string", "description": "Label text: {x} {y} placeholders, or plain x and y letters (\"x,y\", the default)."],
        "grid_label_bg_alpha": ["type": "number", "description": "Label background opacity 0-1. Default 0.6."],
        "grid_ticks": ["type": "boolean", "description": "Unlabelled half-size dots every 1/4 step. Default true."],
    ]

    // MARK: options

    static func mode(_ v: Any?) throws -> Mode {
        guard let v else { return .points }
        if let b = v as? Bool { return b ? .points : .off }
        if let s = v as? String {
            let t = s.trimmingCharacters(in: .whitespaces).lowercased()
            if let m = Mode(rawValue: t) { return m }
            if ["true", "on", "yes", "1", "default"].contains(t) { return .points }
            if ["false", "none", "no", "0"].contains(t) { return .off }
        }
        if let n = v as? NSNumber { return n.boolValue ? .points : .off }
        throw GridError(message: "grid must be \"points\", \"lines\", \"off\", true or false")
    }

    static func number(_ p: [String: Any], _ key: String, _ low: Double, _ high: Double, integer: Bool = false) throws -> Double? {
        guard let v = p[key] else { return nil }
        if v is Bool { throw GridError(message: "\(key) must be a number") }
        var n: Double?
        if let d = v as? Double { n = d } else if let i = v as? Int { n = Double(i) } else if let s = v as? String { n = Double(s) } else if let x = v as? NSNumber { n = x.doubleValue }
        guard let n, !n.isNaN else { throw GridError(message: "\(key) must be a number") }
        if integer && n != n.rounded() { throw GridError(message: "\(key) must be a whole number") }
        guard n >= low && n <= high else { throw GridError(message: "\(key) must be \(low) to \(high)") }
        return n
    }

    static func color(_ v: Any?) throws -> (Int, Int, Int) {
        guard let v else { return (255, 0, 128) }
        var t = "\(v)".trimmingCharacters(in: .whitespaces)
        if t.hasPrefix("#") { t.removeFirst() }
        if t.count == 3 { t = t.map { "\($0)\($0)" }.joined() }
        guard t.count == 6, let n = Int(t, radix: 16) else { throw GridError(message: "grid_color must be #RRGGBB (e.g. #FF0080)") }
        return ((n >> 16) & 255, (n >> 8) & 255, n & 255)
    }

    static func labelTemplate(_ v: Any?) throws -> String {
        guard let v else { return "{x},{y}" }
        guard let s = v as? String, !s.trimmingCharacters(in: .whitespaces).isEmpty else {
            throw GridError(message: "grid_label_format must be text such as \"x,y\" or \"{x}:{y}\"")
        }
        var t = s
        if !t.contains("{") && !t.contains("}") {
            t = t.replacingOccurrences(of: "x", with: "{x}").replacingOccurrences(of: "y", with: "{y}")
        }
        let stripped = t.replacingOccurrences(of: "{x}", with: "").replacingOccurrences(of: "{y}", with: "")
        if stripped.contains("{") || stripped.contains("}") { throw GridError(message: "grid_label_format: only {x} and {y} placeholders are allowed") }
        if !t.contains("{x}") || !t.contains("{y}") { throw GridError(message: "grid_label_format must show both x and y") }
        if label(t, -12345, -12345).count > maxLabel { throw GridError(message: "grid_label_format makes labels over \(maxLabel) characters") }
        return t
    }

    static func options(_ p: [String: Any]) throws -> Options {
        var o = Options()
        o.mode = try mode(p["grid"])
        if o.mode != .points {
            if o.mode == .lines {
                let extra = pointKeys.filter { p[$0] != nil }
                if !extra.isEmpty { throw GridError(message: "\(extra.joined(separator: ", ")) only apply to grid=\"points\"") }
            }
            return o
        }
        o.step = try number(p, "grid_step", 4, 100000)
        o.cols = try number(p, "grid_cols", 1, 100, integer: true).map { Int($0) }
        o.rows = try number(p, "grid_rows", 1, 100, integer: true).map { Int($0) }
        if o.step != nil && (o.cols != nil || o.rows != nil) { throw GridError(message: "give grid_step or grid_cols/grid_rows, not both") }
        if let t = p["grid_ticks"] {
            if let b = t as? Bool { o.ticks = b }
            else if let s = t as? String, ["true", "false", "1", "0"].contains(s.lowercased()) { o.ticks = ["true", "1"].contains(s.lowercased()) }
            else { throw GridError(message: "grid_ticks must be true or false") }
        }
        if let a = try number(p, "grid_alpha", 0.05, 1) { o.alpha = a }
        if let b = try number(p, "grid_label_bg_alpha", 0, 1) { o.labelBgAlpha = b }
        let c = try color(p["grid_color"])
        o.color = (c.0, c.1, c.2)
        o.dotSize = try number(p, "grid_dot_size", 1, 40)
        o.labelSize = try number(p, "grid_label_size", 6, 64)
        o.labelFormat = try labelTemplate(p["grid_label_format"])
        return o
    }

    // MARK: plan (the same math as grid.py, origin 0 and scale 1)

    static func label(_ template: String, _ x: Double, _ y: Double) -> String {
        template.replacingOccurrences(of: "{x}", with: String(Int(x.rounded())))
            .replacingOccurrences(of: "{y}", with: String(Int(y.rounded())))
    }

    static func niceStep(_ raw: Double) -> Double {
        let r = max(1, raw)
        let exp = pow(10, floor(log10(r)))
        var choices: [Double] = []
        for m in [0.1, 1, 10] { for n in [1.0, 2, 5] where n * exp * m >= 1 { choices.append(n * exp * m) } }
        let best = choices.min { abs(log($0 / r)) < abs(log($1 / r)) } ?? r
        return best.rounded()
    }

    static func nextNice(_ step: Double) -> Double {
        let exp = pow(10, floor(log10(step)))
        for n in [1.0, 2, 5, 10] where n * exp > step + 1e-9 { return (n * exp).rounded() }
        return (10 * exp).rounded()
    }

    static func textWidth(_ text: String, _ size: Double) -> Double {
        let narrow = Set(",.:;!|'()[] -")
        return size * text.reduce(0) { $0 + (narrow.contains($1) ? 0.36 : 0.62) }
    }

    struct Style {
        var dot: Double, halo: Double, tickDot: Double, tickAlpha: Double
        var labelSize: Double, labelPad: Double, labelH: Double, gap: Double
    }

    struct Plan {
        var mode: Mode
        var width: Double, height: Double
        var stepX = 0.0, stepY = 0.0
        var xs: [Double] = [], ys: [Double] = []
        var points: [CGPoint] = []
        var labels: [(CGRect, String)] = []
        var ticks: [CGPoint] = []
        var ticksOn = false
        var every = (1, 1)
        var style = Style(dot: 4, halo: 1, tickDot: 2, tickAlpha: 0.5, labelSize: 12, labelPad: 3, labelH: 18, gap: 2)
        var cell = 0.0, cols = 0, rows = 0      // lines
    }

    static func style(_ w: Double, _ h: Double, _ o: Options) -> Style {
        let long = max(w, h)
        let dot = o.dotSize ?? min(10, max(4, (long / 300).rounded()))
        let size = o.labelSize ?? min(24, max(12, (long / 96).rounded()))
        let halo = max(1, (dot / 4 * 10).rounded() / 10)
        let pad = max(2, (size * 0.22).rounded())
        return Style(dot: dot, halo: halo, tickDot: max(1.5, dot / 2), tickAlpha: o.alpha * 0.55,
                     labelSize: size, labelPad: pad, labelH: (size + 2 * pad).rounded(), gap: 2)
    }

    static func axisStep(_ length: Double, _ step: Double) -> [Double] {
        var out: [Double] = []
        var k = 1.0
        while k * step < length - 1e-9 { out.append(k * step); k += 1 }
        return out
    }

    static func axisCount(_ length: Double, _ count: Int) -> [Double] {
        (0..<count).map { (Double($0) + 0.5) * length / Double(count) }
    }

    static func tickCoords(_ length: Double, _ mains: [Double], _ step: Double) -> [Double] {
        guard let base = mains.first else { return [] }
        let q = step / 4
        let low = Int(ceil((0 - base) / q - 1e-9)), high = Int(floor((length - base) / q + 1e-9))
        guard low <= high else { return [] }
        return (low...high).compactMap { m in
            let v = base + Double(m) * q
            return (m % 4 != 0 && v > 0 && v < length) ? v : nil
        }
    }

    static func planPoints(_ w: Double, _ h: Double, _ o: Options) throws -> Plan {
        var plan = Plan(mode: .points, width: w, height: h)
        let st = style(w, h, o)
        plan.style = st
        let r = st.dot / 2 + st.halo
        let off = r + st.gap
        let needY = off + st.labelH + r + 2
        func widest(_ xs: [Double], _ ys: [Double]) -> Double {
            guard let x0 = xs.first, let x1 = xs.last, let y0 = ys.first, let y1 = ys.last else { return 0 }
            var m = 0.0
            for a in [x0, x1] { for b in [y0, y1] { m = max(m, textWidth(label(o.labelFormat, a, b), st.labelSize)) } }
            return m + 2 * st.labelPad
        }
        var xs: [Double] = [], ys: [Double] = []
        var stepX = 0.0, stepY = 0.0
        if o.cols != nil || o.rows != nil {
            var sx = o.cols.map { w / Double($0) } ?? h / Double(o.rows ?? 1)
            var sy = o.rows.map { h / Double($0) } ?? sx
            let cols = o.cols ?? max(1, Int((w / sx).rounded()))
            let rows = o.rows ?? max(1, Int((h / sy).rounded()))
            sx = w / Double(cols); sy = h / Double(rows)
            xs = axisCount(w, cols).map { $0.rounded() }
            ys = axisCount(h, rows).map { $0.rounded() }
            stepX = sx; stepY = sy
            if min(sx, sy) < minStepPx { throw GridError(message: "too many grid_cols/grid_rows: points would be under \(Int(minStepPx)) px apart") }
        } else {
            var step = o.step ?? niceStep(min(w, h) / shortSideCols)
            let auto = o.step == nil
            if auto {
                while true {
                    xs = axisStep(w, step); ys = axisStep(h, step)
                    if step >= widest(xs, ys) + 4 && step >= needY { break }
                    if step >= max(w, h) { break }
                    step = nextNice(step)
                }
            }
            if step < minStepPx { throw GridError(message: "grid_step \(step) is under \(Int(minStepPx)) px apart; use a larger grid_step") }
            xs = axisStep(w, step); ys = axisStep(h, step)
            stepX = step; stepY = step
            if xs.isEmpty || ys.isEmpty {
                if auto {
                    if xs.isEmpty { xs = [(w / 2).rounded()] }
                    if ys.isEmpty { ys = [(h / 2).rounded()] }
                } else {
                    throw GridError(message: "grid_step \(step) leaves no point inside this \(Int(w))x\(Int(h)) picture; use a smaller grid_step")
                }
            }
        }
        if xs.count * ys.count > maxPoints {
            throw GridError(message: "grid would have \(xs.count * ys.count) points (max \(maxPoints)); use a larger grid_step or fewer grid_cols/grid_rows")
        }
        let everyX = max(1, Int(ceil((widest(xs, ys) + 4) / stepX)))
        let everyY = max(1, Int(ceil(needY / stepY)))
        let dots = ys.flatMap { y in xs.map { x in CGPoint(x: x, y: y) } }
        var placed: [CGRect] = []
        for (j, y) in ys.enumerated() {
            for (i, x) in xs.enumerated() {
                plan.points.append(CGPoint(x: x, y: y))
                if i % everyX != 0 || j % everyY != 0 { continue }
                let text = label(o.labelFormat, x, y)
                let lw = textWidth(text, st.labelSize) + 2 * st.labelPad
                let box = place(x, y, lw, st.labelH, off, w, h, placed, dots, r)
                placed.append(box)
                plan.labels.append((box, text))
            }
        }
        let spacing = min(stepX, stepY) / 4
        plan.ticksOn = o.ticks && spacing >= st.tickDot + 2
        if plan.ticksOn {
            let tx = tickCoords(w, xs, stepX), ty = tickCoords(h, ys, stepY)
            for y in ys { for x in tx { plan.ticks.append(CGPoint(x: x, y: y)) } }
            for x in xs { for y in ty { plan.ticks.append(CGPoint(x: x, y: y)) } }
        }
        plan.stepX = stepX; plan.stepY = stepY
        plan.xs = xs; plan.ys = ys
        plan.every = (everyX, everyY)
        return plan
    }

    static func hits(_ a: CGRect, _ b: CGRect, _ pad: CGFloat = 1) -> Bool {
        if a.minX >= b.maxX + pad || b.minX >= a.maxX + pad { return false }
        return a.minY < b.maxY + pad && b.minY < a.maxY + pad
    }

    /// Lower-right of the dot if it fits, else lower-left, upper-right,
    /// upper-left; inside the picture and never over a dot.
    static func place(_ px: Double, _ py: Double, _ w: Double, _ h: Double, _ off: Double, _ pw: Double, _ ph: Double,
                      _ placed: [CGRect], _ dots: [CGPoint], _ r: Double) -> CGRect {
        let candidates = [(px + off, py + off), (px - off - w, py + off), (px + off, py - off - h), (px - off - w, py - off - h)]
        var fallback: CGRect?
        for (left, top) in candidates {
            if left < 0 || top < 0 || left + w > pw || top + h > ph { continue }
            let box = CGRect(x: left, y: top, width: w, height: h)
            let overDot = dots.contains { d in
                let dx = Double(d.x), dy = Double(d.y)
                if abs(dx - px) >= w + off + r + 2 || abs(dy - py) >= h + off + r + 2 { return false }
                return hits(box, CGRect(x: dx - r, y: dy - r, width: 2 * r, height: 2 * r), 0)
            }
            if overDot { continue }
            if fallback == nil { fallback = box }
            if !placed.contains(where: { hits(box, $0) }) { return box }
        }
        if let fallback { return fallback }
        let left = min(max(0, px + off), max(0, pw - w))
        let top = py + off + h <= ph ? py + off : max(0, py - off - h)
        return CGRect(x: left, y: top, width: w, height: h)
    }

    /// Lines: about a button (44 pt) per cell on the whole screen, at least 28 px.
    static func planLines(_ w: Double, _ h: Double, screenScale: Double) -> Plan {
        var plan = Plan(mode: .lines, width: w, height: h)
        var cell = max(28, min(44 * screenScale, min(w, h) / 8))
        cell = max(cell, h / 26, w / 99)
        plan.cell = cell
        plan.cols = Int(ceil(w / cell - 1e-9))
        plan.rows = Int(ceil(h / cell - 1e-9))
        return plan
    }

    static func rowLabel(_ index: Int) -> String {
        var n = index + 1
        var s = ""
        let letters = Array("ABCDEFGHIJKLMNOPQRSTUVWXYZ")
        while n > 0 { n -= 1; s = String(letters[n % 26]) + s; n /= 26 }
        return s
    }

    /// What the reply's grid says.
    static func describe(_ plan: Plan) -> [String: Any] {
        if plan.mode == .lines {
            return ["mode": "lines", "cell": (plan.cell * 100).rounded() / 100, "cols": plan.cols, "rows": plan.rows,
                    "labels": "A1-\(rowLabel(plan.rows - 1))\(plan.cols)"]
        }
        var d: [String: Any] = ["mode": "points", "step_x": (plan.stepX * 100).rounded() / 100, "step_y": (plan.stepY * 100).rounded() / 100,
                                "origin": ["x": 0, "y": 0], "cols": plan.xs.count, "rows": plan.ys.count,
                                "ticks": plan.ticksOn ? (min(plan.stepX, plan.stepY) / 4 * 100).rounded() / 100 : 0,
                                "hint": hint + (plan.ticksOn ? "; ticks are 1/4 step apart" : "")]
        if plan.every != (1, 1) { d["labels_every"] = [plan.every.0, plan.every.1] }
        return d
    }

    // MARK: drawing (in the image's own pixels; the context is 1 px per point)

    static func draw(_ plan: Plan, _ o: Options, in ctx: CGContext) {
        if plan.mode == .lines { drawLines(plan, ctx); return }
        let st = plan.style
        let base = UIColor(red: CGFloat(o.color.r) / 255, green: CGFloat(o.color.g) / 255, blue: CGFloat(o.color.b) / 255, alpha: 1)
        func disc(_ c: CGPoint, _ radius: Double, _ color: UIColor) {
            let rr = CGFloat(radius)
            ctx.setFillColor(color.cgColor)
            ctx.fillEllipse(in: CGRect(x: c.x - rr, y: c.y - rr, width: 2 * rr, height: 2 * rr))
        }
        let tick = st.tickDot / 2
        for t in plan.ticks {
            disc(t, tick + 0.6, UIColor.white.withAlphaComponent(CGFloat(st.tickAlpha * 0.8)))
            disc(t, tick, base.withAlphaComponent(CGFloat(st.tickAlpha)))
        }
        let rad = st.dot / 2
        for p in plan.points {
            disc(p, rad + st.halo, UIColor.white.withAlphaComponent(CGFloat(min(1, o.alpha + 0.05))))
            disc(p, rad, base.withAlphaComponent(CGFloat(o.alpha)))
        }
        let font = UIFont.monospacedDigitSystemFont(ofSize: CGFloat(st.labelSize), weight: .semibold)
        let pad = CGFloat(st.labelPad)
        let pw = CGFloat(plan.width), ph = CGFloat(plan.height)
        let attrs: [NSAttributedString.Key: Any] = [.font: font, .foregroundColor: UIColor.white]
        for (box, text) in plan.labels {
            let size = (text as NSString).size(withAttributes: attrs)
            var b = box
            let need: CGFloat = size.width + 2 * pad
            b.size.width = max(b.width, need)
            let maxX: CGFloat = max(0, pw - b.width)
            let maxY: CGFloat = max(0, ph - b.height)
            b.origin.x = min(max(0, b.minX), maxX)
            b.origin.y = min(max(0, b.minY), maxY)
            ctx.setFillColor(UIColor.black.withAlphaComponent(CGFloat(o.labelBgAlpha)).cgColor)
            ctx.fill(b)
            let at = CGPoint(x: b.minX + pad, y: b.minY + (b.height - size.height) / 2)
            (text as NSString).draw(at: at, withAttributes: attrs)
        }
    }

    static func drawLines(_ plan: Plan, _ ctx: CGContext) {
        let line = UIColor(red: 1, green: 0, blue: 96.0 / 255, alpha: 110.0 / 255)
        ctx.setStrokeColor(line.cgColor)
        ctx.setLineWidth(1)
        for c in 1..<max(1, plan.cols) {
            let x = (Double(c) * plan.cell).rounded()
            ctx.move(to: CGPoint(x: x, y: 0.0)); ctx.addLine(to: CGPoint(x: x, y: plan.height))
        }
        for r in 1..<max(1, plan.rows) {
            let y = (Double(r) * plan.cell).rounded()
            ctx.move(to: CGPoint(x: 0.0, y: y)); ctx.addLine(to: CGPoint(x: plan.width, y: y))
        }
        ctx.strokePath()
        let size: Double = max(10, min(16, (plan.cell * 0.4).rounded(.down)))
        let font = UIFont.monospacedDigitSystemFont(ofSize: CGFloat(size), weight: .semibold)
        let attrs: [NSAttributedString.Key: Any] = [.font: font, .foregroundColor: UIColor.white.withAlphaComponent(0.9)]
        let pw = CGFloat(plan.width), ph = CGFloat(plan.height)
        func tag(_ text: String, _ cx: Double, _ cy: Double) {
            let s = (text as NSString).size(withAttributes: attrs)
            let w: CGFloat = s.width + 4, h: CGFloat = s.height + 2
            let left: CGFloat = min(max(0, CGFloat(cx) - w / 2), pw - w)
            let top: CGFloat = min(max(0, CGFloat(cy) - h / 2), ph - h)
            ctx.setFillColor(UIColor.black.withAlphaComponent(150.0 / 255).cgColor)
            ctx.fill(CGRect(x: left, y: top, width: w, height: h))
            (text as NSString).draw(at: CGPoint(x: left + 2, y: top + 1), withAttributes: attrs)
        }
        for c in 0..<plan.cols { tag(String(c + 1), (Double(c) + 0.5) * plan.cell, size / 2 + 1) }
        for r in 0..<plan.rows { tag(rowLabel(r), size / 2 + 3, max((Double(r) + 0.5) * plan.cell, size * 1.8)) }
    }
}
