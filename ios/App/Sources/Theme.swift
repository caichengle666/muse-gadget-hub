import SwiftUI
import UIKit

/// The app's look, same as the Android app: cards, one accent the owner picks
/// (8 choices), dark / light / follow the system, coloured status dots.
struct Accent: Identifiable {
    let id: Int
    let name: String
    let a: Color, b: Color, headA: Color, headB: Color
}

extension Color {
    init(hex: UInt32) {
        self.init(.sRGB,
                  red: Double((hex >> 16) & 0xFF) / 255,
                  green: Double((hex >> 8) & 0xFF) / 255,
                  blue: Double(hex & 0xFF) / 255,
                  opacity: 1)
    }
}

enum Palette {
    static let accents: [Accent] = [
        Accent(id: 0, name: "紫", a: Color(hex: 0x6366F1), b: Color(hex: 0xA855F7), headA: Color(hex: 0x312E81), headB: Color(hex: 0x581C87)),
        Accent(id: 1, name: "蓝", a: Color(hex: 0x3B82F6), b: Color(hex: 0x06B6D4), headA: Color(hex: 0x1E3A8A), headB: Color(hex: 0x155E75)),
        Accent(id: 2, name: "粉", a: Color(hex: 0xEC4899), b: Color(hex: 0xF43F5E), headA: Color(hex: 0x831843), headB: Color(hex: 0x881337)),
        Accent(id: 3, name: "红", a: Color(hex: 0xEF4444), b: Color(hex: 0xF97316), headA: Color(hex: 0x7F1D1D), headB: Color(hex: 0x7C2D12)),
        Accent(id: 4, name: "橙", a: Color(hex: 0xF97316), b: Color(hex: 0xF59E0B), headA: Color(hex: 0x7C2D12), headB: Color(hex: 0x78350F)),
        Accent(id: 5, name: "绿", a: Color(hex: 0x22C55E), b: Color(hex: 0x14B8A6), headA: Color(hex: 0x14532D), headB: Color(hex: 0x134E4A)),
        Accent(id: 6, name: "棕", a: Color(hex: 0xA07856), b: Color(hex: 0xC49A6C), headA: Color(hex: 0x3F2E22), headB: Color(hex: 0x5C4433)),
        Accent(id: 7, name: "石墨", a: Color(hex: 0x64748B), b: Color(hex: 0x94A3B8), headA: Color(hex: 0x1E293B), headB: Color(hex: 0x334155)),
    ]
    static let modes: [(String, String)] = [("dark", "深色"), ("light", "浅色"), ("system", "跟随系统")]

    static let ok = Color(hex: 0x22C55E)
    static let warn = Color(hex: 0xF59E0B)
    static let bad = Color(hex: 0xEF4444)

    static func accent(_ i: Int) -> Accent { accents.indices.contains(i) ? accents[i] : accents[0] }

    static func scheme(_ mode: String) -> ColorScheme? {
        switch mode {
        case "light": return .light
        case "system": return nil
        default: return .dark
        }
    }

    /// Page and card colours for the current scheme (the Android app's BG / CARD).
    static func background(_ s: ColorScheme) -> Color { s == .dark ? Color(hex: 0x0D0F14) : Color(hex: 0xF3F4F7) }
    static func card(_ s: ColorScheme) -> Color { s == .dark ? Color(hex: 0x171A21) : .white }
}

/// The owner's choice, kept across launches.
final class Look: ObservableObject {
    static let shared = Look()
    @AppStorage("look_accent") var accentIndex = 0 { willSet { objectWillChange.send() } }
    @AppStorage("look_mode") var mode = "dark" { willSet { objectWillChange.send() } }
    var accent: Accent { Palette.accent(accentIndex) }
}

/// Accent swatches and dark / light / system, like the Android "外观" card.
struct LookPicker: View {
    @ObservedObject var look = Look.shared

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text("主题色").font(.caption).foregroundStyle(.secondary)
            LazyVGrid(columns: Array(repeating: GridItem(.flexible(), spacing: 10), count: 4), spacing: 12) {
                ForEach(Palette.accents) { acc in
                    Button {
                        look.accentIndex = acc.id
                    } label: {
                        VStack(spacing: 4) {
                            ZStack {
                                Circle()
                                    .fill(LinearGradient(colors: [acc.a, acc.b], startPoint: .topLeading, endPoint: .bottomTrailing))
                                    .frame(width: 34, height: 34)
                                if acc.id == look.accentIndex {
                                    Circle().stroke(Color.primary, lineWidth: 2).frame(width: 42, height: 42)
                                    Image(systemName: "checkmark").font(.system(size: 13, weight: .bold)).foregroundStyle(.white)
                                }
                            }
                            .frame(width: 44, height: 44)
                            Text(acc.name).font(.caption2).foregroundStyle(.secondary)
                        }
                    }
                    .buttonStyle(.plain)
                }
            }
            Text("外观").font(.caption).foregroundStyle(.secondary)
            HStack(spacing: 8) {
                ForEach(Palette.modes.indices, id: \.self) { i in
                    let key = Palette.modes[i].0
                    let label = Palette.modes[i].1
                    let on = look.mode == key
                    Button { look.mode = key } label: {
                        Text(label).font(.subheadline.weight(.semibold))
                            .frame(maxWidth: .infinity).padding(.vertical, 8)
                            .foregroundStyle(on ? Color.white : Color.primary)
                            .background(
                                RoundedRectangle(cornerRadius: 11)
                                    .fill(on ? AnyShapeStyle(LinearGradient(colors: [look.accent.a, look.accent.b], startPoint: .topLeading, endPoint: .bottomTrailing))
                                             : AnyShapeStyle(Color.secondary.opacity(0.12)))
                            )
                    }
                    .buttonStyle(.plain)
                }
            }
        }
        .padding(.vertical, 6)
    }
}

/// Gradient header card: name, version, online pill, what is up, and the big
/// 上线 / 下线 button (the Android app's run button).
struct HeaderCard: View {
    @ObservedObject var look = Look.shared
    @ObservedObject var online: Online
    @ObservedObject var accounts: Accounts
    @ObservedObject var lab: Lab

    private var version: String {
        (Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String) ?? ""
    }

    var body: some View {
        let acc = look.accent
        VStack(alignment: .leading, spacing: 14) {
            HStack(spacing: 14) {
                ZStack {
                    RoundedRectangle(cornerRadius: 14).fill(Color.white.opacity(0.16)).frame(width: 52, height: 52)
                    Image(systemName: "iphone.radiowaves.left.and.right").font(.system(size: 24, weight: .semibold)).foregroundStyle(.white)
                }
                VStack(alignment: .leading, spacing: 2) {
                    Text("Muse Gadget").font(.system(size: 21, weight: .bold)).foregroundStyle(.white)
                    Text("让 Muse 操作这台 \(thisDevice)\(version.isEmpty ? "" : " · v\(version)")")
                        .font(.caption).foregroundStyle(.white.opacity(0.8))
                }
                Spacer(minLength: 4)
                Text(pill).font(.caption.weight(.bold)).foregroundStyle(.white)
                    .padding(.horizontal, 10).padding(.vertical, 5)
                    .background(Capsule().fill(pillColor.opacity(0.85)))
            }
            HStack(spacing: 14) {
                dot("VPN", lab.vpn == .on || lab.connected)
                dot("配对", lab.paired)
                dot("服务", lab.connected)
                dot("DDI", lab.ddiMounted)
                dot("Muse", accounts.anyConnected)
            }
            Text(lab.vpn == .on || lab.connected ? accounts.summary : LoopbackVPN.hint(lab.vpn))
                .font(.caption).foregroundStyle(.white.opacity(0.8)).lineLimit(2)
            Button {
                online.set(!online.on)
            } label: {
                Text(online.on ? "下线" : (accounts.anyPaired ? "上线" : "先添加账号（导入配对或蓝牙配对）"))
                    .font(.system(size: 16, weight: .bold))
                    .foregroundStyle(acc.headA)
                    .frame(maxWidth: .infinity).padding(.vertical, 15)
                    .background(RoundedRectangle(cornerRadius: 16).fill(Color.white))
            }
            .buttonStyle(.plain)
            .disabled(!accounts.anyPaired)
            .opacity(accounts.anyPaired ? 1 : 0.6)
        }
        .padding(20)
        .background(
            RoundedRectangle(cornerRadius: 24)
                .fill(LinearGradient(colors: [acc.headA, acc.headB], startPoint: .topLeading, endPoint: .bottomTrailing))
        )
    }

    private var pill: String { accounts.anyConnected ? "在线" : (online.on ? "连接中" : "离线") }
    private var pillColor: Color { accounts.anyConnected ? Palette.ok : (online.on ? Palette.warn : Color.white.opacity(0.25)) }

    private func dot(_ name: String, _ on: Bool) -> some View {
        HStack(spacing: 5) {
            Circle().fill(on ? Palette.ok : Color.white.opacity(0.35)).frame(width: 8, height: 8)
            Text(name).font(.caption.weight(.medium)).foregroundStyle(.white.opacity(0.9))
        }
    }
}
