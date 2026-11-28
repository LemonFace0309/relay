import AppKit
import RelayHostKit
import SwiftUI

/// Whether scroll bars take room beside content (a mouse is attached, or Show scroll bars is set to Always), so
/// views outside a scroll view can line up with what's inside it.
@Observable
final class Scrollers {
    static let shared = Scrollers()
    private(set) var takeRoom = NSScroller.preferredScrollerStyle == .legacy

    /// The room a scroll bar takes, or nothing when scroll bars float over content.
    var width: CGFloat { takeRoom ? NSScroller.scrollerWidth(for: .regular, scrollerStyle: .legacy) : 0 }

    private init() {
        NotificationCenter.default.addObserver(forName: NSScroller.preferredScrollerStyleDidChangeNotification,
                                               object: nil, queue: .main) { [weak self] _ in
            MainActor.assumeIsolated { self?.takeRoom = NSScroller.preferredScrollerStyle == .legacy }
        }
    }
}

extension View {
    /// Centres a mark on the cap height of `size`-point text it sits beside on a first-baseline row.
    func centeredOnCapHeight(of size: CGFloat) -> some View {
        alignmentGuide(.firstTextBaseline) { $0.height / 2 + size * 0.35 }
    }
}

/// A filled capsule: the accent for the one thing to do, a quiet fill for its alternative.
struct PillButtonStyle: ButtonStyle {
    var prominent = false
    /// A smaller pill for an action inside a row.
    var compact = false
    /// Points above and below the pill that take a click too, for a small one on a short line. A button takes a click
    /// anywhere in its own frame, so they're part of it, and the caller lays the pill out no taller than its line.
    var reach: CGFloat = 0

    func makeBody(configuration: Configuration) -> some View {
        Pill(configuration: configuration, prominent: prominent, compact: compact, reach: reach)
    }

    private struct Pill: View {
        let configuration: Configuration
        let prominent: Bool
        let compact: Bool
        let reach: CGFloat
        @Environment(\.isEnabled) private var isEnabled
        @State private var hovering = false

        var body: some View {
            configuration.label
                .font(.system(size: compact ? 11 : 13, weight: .medium))
                .foregroundStyle(prominent ? AnyShapeStyle(Color.white) : AnyShapeStyle(Theme.primary))
                .padding(.horizontal, compact ? 10 : 14)
                .frame(height: compact ? 22 : 28)
                .background(Capsule().fill(fill))
                .contentShape(Capsule())
                // Keyboard focus follows the pill's own shape.
                .contentShape(.focusEffect, Capsule())
                .padding(.vertical, reach)
                .opacity(isEnabled ? 1 : 0.4)
                .scaleEffect(configuration.isPressed ? 0.96 : 1)
                .animation(Theme.quick, value: configuration.isPressed)
                .animation(Theme.quick, value: hovering)
                .onHover { hovering = $0 }
        }

        private var fill: Color {
            if prominent { return Color.accentColor.opacity(hovering && isEnabled ? 0.88 : 1) }
            return Theme.primary.opacity(hovering && isEnabled ? 0.12 : 0.07)
        }
    }
}

/// Text that acts, for adding or a quiet next step: `rest` at rest, primary under the pointer.
struct QuietButtonStyle: ButtonStyle {
    var font = Theme.control
    var rest = Theme.secondary

    func makeBody(configuration: Configuration) -> some View {
        Quiet(label: configuration.label, font: font, rest: rest, pressed: configuration.isPressed)
    }

    struct Quiet<Label: View>: View {
        let label: Label
        var font = Theme.control
        var rest = Theme.secondary
        var pressed = false
        @Environment(\.isEnabled) private var isEnabled
        @State private var hovering = false

        var body: some View {
            label
                .font(font)
                .foregroundStyle(hovering && isEnabled ? Theme.primary : rest)
                .opacity(isEnabled ? (pressed ? 0.7 : 1) : 0.4)
                .contentShape(Rectangle())
                .onHover { hovering = $0 }
                .animation(.easeOut(duration: 0.15), value: hovering)
        }
    }
}

/// A press that gives a little, for buttons drawn by hand.
struct PressStyle: ButtonStyle {
    var scale: CGFloat = 0.94

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .scaleEffect(configuration.isPressed ? scale : 1)
            .animation(Theme.quick, value: configuration.isPressed)
    }
}

/// A small arc that turns while Claude works, once every 0.9 seconds, and holds still with Reduce Motion. One animated
/// change turns it for ever, so its body isn't evaluated again for each frame.
struct Spinner: View {
    var size: CGFloat = 10
    var lineWidth: CGFloat = 1.5
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var turning = false

    var body: some View {
        Circle()
            .trim(from: 0, to: 0.7)
            .stroke(Theme.secondary, style: StrokeStyle(lineWidth: lineWidth, lineCap: .round))
            .rotationEffect(.degrees(turning ? 360 : 0))
            .frame(width: size, height: size)
            .onAppear { turn(!reduceMotion) }
            .onDisappear { turning = false }
            .onChange(of: reduceMotion) { _, reduce in turn(!reduce) }
            .accessibilityElement()
            .accessibilityLabel("Working")
    }

    /// Starts the turn, or stops it where it rests.
    private func turn(_ on: Bool) {
        if on {
            withAnimation(.linear(duration: 0.9).repeatForever(autoreverses: false)) { turning = true }
        } else {
            turning = false
        }
    }
}

struct Dot: View {
    let color: Color
    var size: CGFloat = 7

    var body: some View {
        Circle().fill(color).frame(width: size, height: size)
    }
}
