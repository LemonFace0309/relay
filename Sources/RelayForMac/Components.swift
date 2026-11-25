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
    /// Liquid Glass on macOS 26 and later; before that, a thin material with a hairline.
    @ViewBuilder
    func glassSurface(cornerRadius: CGFloat, tint: Color? = nil) -> some View {
        let shape = RoundedRectangle(cornerRadius: cornerRadius, style: .continuous)
        if #available(macOS 26, *) {
            glassEffect(tint.map { Glass.regular.tint($0) } ?? .regular, in: shape)
        } else {
            background(.regularMaterial, in: shape)
                .overlay(shape.strokeBorder(tint ?? Theme.hairline))
        }
    }

    /// A bar pinned to the bottom of a scroll view. On macOS 26 rows that scroll under it get the system's soft edge
    /// blur; before that, the bar draws its own background so they can't show through.
    @ViewBuilder
    func bottomBar<Bar: View>(@ViewBuilder _ bar: () -> Bar) -> some View {
        if #available(macOS 26, *) {
            safeAreaBar(edge: .bottom, spacing: 0, content: bar)
        } else {
            safeAreaInset(edge: .bottom, spacing: 0) { bar().background(.bar) }
        }
    }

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

    func makeBody(configuration: Configuration) -> some View {
        Pill(configuration: configuration, prominent: prominent, compact: compact)
    }

    private struct Pill: View {
        let configuration: Configuration
        let prominent: Bool
        let compact: Bool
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
                .opacity(isEnabled ? 1 : 0.4)
                .scaleEffect(configuration.isPressed ? 0.97 : 1)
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

/// A press that gives a little, for buttons drawn by hand.
struct PressStyle: ButtonStyle {
    var scale: CGFloat = 0.94

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .scaleEffect(configuration.isPressed ? scale : 1)
            .animation(Theme.quick, value: configuration.isPressed)
    }
}

/// A small arc that turns while Claude works.
struct Spinner: View {
    var size: CGFloat = 10
    var lineWidth: CGFloat = 1.5
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        TimelineView(.animation(minimumInterval: 1 / 60, paused: reduceMotion)) { context in
            let turn = context.date.timeIntervalSinceReferenceDate.truncatingRemainder(dividingBy: 0.9) / 0.9
            Circle()
                .trim(from: 0, to: 0.7)
                .stroke(Theme.secondary, style: StrokeStyle(lineWidth: lineWidth, lineCap: .round))
                .rotationEffect(.degrees(reduceMotion ? 0 : turn * 360))
                .frame(width: size, height: size)
        }
        .accessibilityElement()
        .accessibilityLabel("Working")
    }
}

/// The line that's live: muted text with a soft highlight passing along it while Claude works.
struct LiveText: View {
    let text: String
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        if reduceMotion {
            Text(text).foregroundStyle(Theme.secondary)
        } else {
            TimelineView(.animation(minimumInterval: 1 / 30)) { context in
                // One pass every 1.8 s, then a beat of rest.
                let cycle = context.date.timeIntervalSinceReferenceDate.truncatingRemainder(dividingBy: 1.8) / 1.8
                let progress = min(1, cycle / 0.75)
                Text(text)
                    .foregroundStyle(Theme.muted)
                    .overlay {
                        Text(text)
                            .foregroundStyle(Theme.primary)
                            .mask {
                                GeometryReader { geometry in
                                    let band = max(56, geometry.size.width * 0.4)
                                    LinearGradient(colors: [.clear, .black, .clear], startPoint: .leading, endPoint: .trailing)
                                        .frame(width: band)
                                        .offset(x: -band + progress * (geometry.size.width + band))
                                }
                            }
                    }
            }
        }
    }
}

extension AnyTransition {
    /// Text that changes rolls: the old line lifts away as the new one rises into its place.
    /// The old line leaves faster than the new one arrives, so the two barely overlap.
    static var roll: AnyTransition {
        .asymmetric(insertion: .opacity.combined(with: .offset(y: 7)),
                    removal: .opacity.combined(with: .offset(y: -7)).animation(.easeOut(duration: 0.14)))
    }

    /// A control that hands its place to another: in with a little scale, out quickly.
    static func swap(anchor: UnitPoint) -> AnyTransition {
        .asymmetric(insertion: .opacity.combined(with: .scale(scale: 0.85, anchor: anchor)),
                    removal: .opacity.animation(.easeOut(duration: 0.1)))
    }
}

struct Dot: View {
    let color: Color
    var size: CGFloat = 7

    var body: some View {
        Circle().fill(color).frame(width: size, height: size)
    }
}
