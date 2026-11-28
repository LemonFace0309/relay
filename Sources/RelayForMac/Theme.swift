import AppKit
import SwiftUI

/// Relay for Mac's tokens. One graphite ramp in both appearances, the system accent for selection and the
/// primary action, and one amber signal for what needs you. See docs/superpowers/specs/2026-11-25-relay-for-mac-design.md.
enum Theme {
    // MARK: Text

    static let primary = adaptive(light: 0x1A1A1C, dark: 0xEBEBEE)
    static let secondary = adaptive(light: 0x525255, dark: 0xA4A4A7)
    static let muted = adaptive(light: 0x6E6E72, dark: 0x8D8D90)
    /// Hairlines: primary text at 8%.
    static let hairline = Color.primary.opacity(0.08)

    // MARK: Signals

    /// What needs you.
    static let signal = adaptive(light: 0x9A5F0C, dark: 0xE8B04B)
    /// The signal as a fill or an edge: brighter in light, softer in dark, so it reads as amber, not brown.
    static let signalEdge = adaptive(light: 0xD39A35, dark: 0xB88A3E)
    static let problem = adaptive(light: 0xB3412F, dark: 0xE8776A)

    // MARK: Type (SF Pro and SF Mono, as Relay 0.3 uses)

    static let title = Font.system(size: 17, weight: .medium)
    static let control = Font.system(size: 13)
    static let meta = Font.system(size: 12)
    static let small = Font.system(size: 11)

    // MARK: Shape

    static let radiusRow: CGFloat = 8

    // MARK: Motion

    /// Layout changes: interruptible, settles without overshoot.
    static let spring = Animation.spring(response: 0.35, dampingFraction: 0.86)
    /// Small things: a press, a symbol swap.
    static let quick = Animation.spring(response: 0.25, dampingFraction: 0.9)

    private static func adaptive(light: UInt32, dark: UInt32) -> Color {
        Color(nsColor: NSColor(name: nil) { appearance in
            appearance.bestMatch(from: [.darkAqua, .aqua]) == .darkAqua ? NSColor(hex: dark) : NSColor(hex: light)
        })
    }
}

private extension NSColor {
    convenience init(hex: UInt32) {
        self.init(srgbRed: CGFloat((hex >> 16) & 0xFF) / 255, green: CGFloat((hex >> 8) & 0xFF) / 255,
                  blue: CGFloat(hex & 0xFF) / 255, alpha: 1)
    }
}

extension View {
    /// An animation that steps aside for Reduce Motion.
    func motion<V: Equatable>(_ animation: Animation, value: V, reduce: Bool) -> some View {
        self.animation(reduce ? nil : animation, value: value)
    }
}
