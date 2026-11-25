import AppKit
import SwiftUI

/// Relay for Mac's tokens. One graphite ramp in both appearances, the system accent for selection and the
/// primary action, and one amber signal for what needs you. See docs/superpowers/specs/2026-11-25-relay-for-mac-design.md.
enum Theme {
    // MARK: Surfaces and text

    /// The timeline's page: the surface Claude's replies sit on.
    static let page = adaptive(light: 0xFBFBFC, dark: 0x141415)
    /// One step up from the page: your prompts, the composer, code wells.
    static let raised = adaptive(light: 0xF0F0F2, dark: 0x232324)
    /// A step above raised, for a control resting on a raised surface.
    static let raisedHigh = adaptive(light: 0xE6E6E9, dark: 0x2C2C2E)
    static let primary = adaptive(light: 0x1A1A1C, dark: 0xEBEBEE)
    static let secondary = adaptive(light: 0x525255, dark: 0xA4A4A7)
    static let muted = adaptive(light: 0x6E6E72, dark: 0x8D8D90)
    /// Hairlines: primary text at 8%.
    static let hairline = Color.primary.opacity(0.08)

    // MARK: Signals

    /// Claude is waiting on you.
    static let signal = adaptive(light: 0x9A5F0C, dark: 0xE8B04B)
    /// The signal as an edge: brighter in light, softer in dark, so a 1-pt ring reads as gold, not brown.
    static let signalEdge = adaptive(light: 0xD39A35, dark: 0xB88A3E)
    static let problem = adaptive(light: 0xB3412F, dark: 0xE8776A)

    // MARK: Type (SF Pro and SF Mono, as Relay 0.3 uses)

    static let title = Font.system(size: 17, weight: .medium)
    static let body = Font.system(size: 14)
    static let control = Font.system(size: 13)
    static let meta = Font.system(size: 12)
    static let small = Font.system(size: 11)
    static let code = Font.system(size: 12, design: .monospaced)

    // MARK: Shape and measure

    static let radiusSmall: CGFloat = 6
    static let radiusRow: CGFloat = 8
    static let radiusCard: CGFloat = 12
    static let radiusBubble: CGFloat = 14
    /// The timeline's column: a readable line for Claude's replies.
    static let column: CGFloat = 700
    /// Inline code inside a reply.
    static let codeFill = Color.primary.opacity(0.07)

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
