import SwiftUI

/* ─────────────────────────────────────────────────────────────────────────────────────────────────────────────────
 * STAGE STORYBOARD
 *
 * One cast, drawn for Relay in one hand (1.25 pt hairlines, opaque bodies, a soft shadow on the desk), re-posed for
 * each step of setup (pose to pose), springing between poses. Two camera states only: Hero (welcome, ready: the
 * stage 236 tall, the Mac at its largest) and Work (every other step: 196 tall, so each page's title sits at one
 * height). The Mac that runs Relay has a steady status light: it's on. (A light that breathes means a Mac asleep.)
 *
 * The dot is the panel's own dot, the one that marks the account everything runs on: here it's Claude's work.
 *
 *   welcome   the Mac on the left, a MacBook and an iPhone on the right; the dot leaves the Mac's light and is
 *             thrown to the MacBook's screen (0.75 s: steady across, rising and falling as a thrown thing does,
 *             slowest at the top), whose screen lights as it lands (0.3 s); 1.4 s later, to the iPhone; and again
 *   here      this Mac alone in the middle; while Relay sets it up, the dot circles it, smaller behind
 *   there     this Mac on the left, the other Mac on the right; while pairing the dot is thrown across, and
 *             once they're paired the other Mac's light comes on
 *   account   the Mac on the left, each account a chip on the right; the dot sits in the current account's
 *             chip, as in the panel; with none yet, one dashed chip waits
 *   folders   the Mac on the left, the folders chosen fanned out on the right, one more each time
 *   ready     a screen fades in (0.2 s): a desktop, its menu bar, Relay's icon among the others, a clock; the
 *             Mac stands in front of it; once all is still (0.5 s) the dot rises from the Mac's light, slowing
 *             as it arrives under Relay's icon (0.9 s), and a ring pulses out from it once (0.4 s)
 *
 * With Reduce Motion the dot stands where each pose ends and poses change without moving.
 * ───────────────────────────────────────────────────────────────────────────────────────────────────────────────── */

enum StageTiming {
    static let work = CGSize(width: 600, height: 196)
    static let hero = CGSize(width: 600, height: 236)
    /// Between poses.
    static let pose = Animation.spring(response: 0.55, dampingFraction: 0.88)
    /// The welcome's throw, the glow of the screen it lands in, and the pause before the next.
    static let throwing: Double = 0.75
    static let glow: Double = 0.3
    static let between: Double = 1.4
    /// A turn around a Mac being set up.
    static let orbit: Double = 1.6
    /// The end: the screen fades in, everything settles, the dot rises, the ring pulses.
    static let screenIn: Double = 0.2
    static let settle: Double = 0.5
    static let rise: Double = 0.9
    static let ring: Double = 0.4
    /// From wherever the dot was to where a new pose wants it.
    static let handoff: Double = 0.4
}

/// Where everything stands in one step.
struct StagePose: Equatable {
    enum Kind: Equatable {
        case welcome, here, there, account, folders, ready
        var hero: Bool { self == .welcome || self == .ready }
    }

    var kind: Kind
    /// The kind of Mac that runs Relay ("Mac mini"), and this Mac's, for pairing.
    var host: String? = "Mac mini"
    var local: String? = "MacBook Pro"
    /// Setting up or pairing is under way.
    var working = false
    /// Paired: the other Mac's light is on.
    var arrived = false
    /// The accounts' names, and which is current.
    var accounts: [String] = []
    var current: Int?
    var folders = 0
}

struct Stage: View {
    let pose: StagePose
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        let layout = StageLayout(pose)
        ZStack {
            if pose.kind == .ready {
                DesktopScreen(layout: layout)
                    .transition(.opacity.animation(.easeOut(duration: StageTiming.screenIn)))
            }
            if pose.kind == .welcome {
                DeviceArt(kind: .laptop, width: layout.laptop.width, lit: 0, tone: Theme.secondary)
                    .position(layout.laptop.center)
                    .transition(.asymmetric(insertion: .opacity, removal: .opacity.animation(.easeOut(duration: 0.15))))
                DeviceArt(kind: .phone, width: layout.phone.width, lit: 0, tone: Theme.secondary)
                    .position(layout.phone.center)
                    .transition(.asymmetric(insertion: .opacity, removal: .opacity.animation(.easeOut(duration: 0.15))))
            }
            if pose.kind == .there {
                DeviceArt(kind: DeviceArt.Kind(pose.local), width: layout.local.width, lit: 0, tone: Theme.secondary)
                    .position(layout.local.center)
                    .transition(.asymmetric(insertion: .opacity, removal: .opacity.animation(.easeOut(duration: 0.15))))
            }
            if pose.kind == .account { AccountChips(pose: pose, layout: layout) }
            if pose.kind == .folders { FolderFan(count: pose.folders, layout: layout) }
            DeviceArt(kind: DeviceArt.Kind(pose.host), width: layout.host.width, lit: 0, tone: Theme.primary,
                      shadow: true, light: layout.hostLit)
                .position(layout.host.center)
            LiveLayer(pose: pose, layout: layout, reduceMotion: reduceMotion)
        }
        .frame(width: StageTiming.work.width, height: layout.height)
        .animation(reduceMotion ? nil : StageTiming.pose, value: pose)
        .accessibilityHidden(true)
    }
}

// MARK: Where things stand

/// A device's place and width on the stage.
struct Placed: Equatable {
    var center: CGPoint
    var width: CGFloat
}

/// The points of a pose: the Work stage is 600 × 196, the Hero stage 600 × 236.
struct StageLayout {
    let height: CGFloat
    let host: Placed
    let hostKind: DeviceArt.Kind
    /// The host's light is on: everywhere but before pairing.
    let hostLit: Bool
    let local: Placed
    let laptop = Placed(center: CGPoint(x: 410, y: 138), width: 104)
    let phone = Placed(center: CGPoint(x: 494, y: 142), width: 30)
    let fanCenter = CGPoint(x: 404, y: 112)
    /// The desktop the end shows, Relay's icon in its menu bar, and where the dot comes to rest under it.
    let screen = CGRect(x: 120, y: 18, width: 360, height: 152)
    var menuIcon: CGPoint { CGPoint(x: screen.maxX - 150, y: screen.minY + 11) }
    var menuDot: CGPoint { CGPoint(x: menuIcon.x, y: menuIcon.y + 11) }
    private let chipTop: CGPoint

    init(_ pose: StagePose) {
        height = pose.kind.hero ? StageTiming.hero.height : StageTiming.work.height
        hostKind = DeviceArt.Kind(pose.host)
        host = switch pose.kind {
        case .welcome: Placed(center: CGPoint(x: 206, y: 150), width: 156)
        case .here: Placed(center: CGPoint(x: 300, y: 118), width: 132)
        case .there: Placed(center: CGPoint(x: 410, y: 122), width: 120)
        case .account, .folders: Placed(center: CGPoint(x: 200, y: 120), width: 116)
        case .ready: Placed(center: CGPoint(x: 300, y: 196), width: 118)
        }
        hostLit = pose.kind != .there || pose.arrived
        local = Placed(center: CGPoint(x: 190, y: 124), width: DeviceArt.Kind(pose.local) == .laptop ? 104 : 96)
        let shown = max(1, min(3, pose.accounts.count))
        chipTop = CGPoint(x: 406, y: 116 - CGFloat(shown - 1) * 19)
    }

    /// The host's status light, where the dot rests on it and leaves from.
    var light: CGPoint { DeviceArt.light(of: hostKind, at: host) }
    /// The other Mac's light, in pairing.
    func localLight(_ kind: DeviceArt.Kind) -> CGPoint { DeviceArt.light(of: kind, at: local) }

    func chip(_ index: Int) -> CGPoint { CGPoint(x: chipTop.x, y: chipTop.y + CGFloat(index) * 38) }

    /// The radio of a chip, where the dot sits for the current account.
    func radio(_ index: Int) -> CGPoint { CGPoint(x: chipTop.x - AccountChips.width / 2 + 17, y: chip(index).y) }
}

// MARK: The cast

/// Relay's own drawings of the devices: 1.25 pt hairlines over an opaque body, so nothing behind shows through, and
/// a status light on a Mac that's on.
struct DeviceArt: View {
    enum Kind: Equatable {
        case mini, studio, imac, laptop, phone

        init(_ model: String?) {
            let model = (model ?? "").lowercased()
            if model.contains("macbook") { self = .laptop }
            else if model.contains("imac") { self = .imac }
            else if model.contains("studio") || model.contains("mac pro") { self = .studio }
            else { self = .mini }
        }

        /// Height for a width.
        func height(_ width: CGFloat) -> CGFloat {
            switch self {
            case .mini: width * 0.36
            case .studio: width * 0.46
            case .imac: width * 0.86
            case .laptop: width * 0.68
            case .phone: width * 2.04
            }
        }
    }

    let kind: Kind
    let width: CGFloat
    /// How lit its screen is, 0 to 1: where the dot lands.
    var lit: Double
    let tone: Color
    var shadow = false
    var light = false
    @Environment(\.colorScheme) private var scheme

    private static let line: CGFloat = 1.25

    var body: some View {
        let height = kind.height(width)
        ZStack {
            if shadow {
                // On the desk: soft, wider than the Mac, never inside it.
                Ellipse()
                    .fill(Color.black.opacity(scheme == .dark ? 0.45 : 0.1))
                    .frame(width: width * 0.86, height: 8)
                    .blur(radius: 6)
                    .offset(y: height / 2 + 3)
            }
            body(width: width, height: height)
        }
        .frame(width: width, height: height)
    }

    @ViewBuilder private func body(width: CGFloat, height: CGFloat) -> some View {
        let fill = Color(nsColor: .windowBackgroundColor)
        switch kind {
        case .mini, .studio:
            ZStack {
                RoundedRectangle(cornerRadius: height * (kind == .mini ? 0.3 : 0.18), style: .continuous)
                    .fill(fill)
                    .overlay(RoundedRectangle(cornerRadius: height * (kind == .mini ? 0.3 : 0.18), style: .continuous)
                        .strokeBorder(tone, lineWidth: Self.line))
                // The front: two ports on the left, the light on the right.
                HStack(spacing: 4) {
                    ForEach(0..<2, id: \.self) { _ in
                        Capsule(style: .circular).strokeBorder(tone.opacity(0.45), lineWidth: 1)
                            .frame(width: max(3, width * 0.022), height: max(6, height * 0.2))
                    }
                }
                .position(x: width * 0.2, y: height * (kind == .mini ? 0.56 : 0.7))
                statusLight(at: CGPoint(x: width * 0.84, y: height * (kind == .mini ? 0.56 : 0.7)))
            }
        case .imac:
            let screen = height * 0.78
            ZStack(alignment: .top) {
                RoundedRectangle(cornerRadius: width * 0.03, style: .continuous).fill(fill)
                    .overlay(RoundedRectangle(cornerRadius: width * 0.03, style: .continuous)
                        .strokeBorder(tone, lineWidth: Self.line))
                    .frame(height: screen)
                screenGlow(inset: width * 0.05).frame(height: screen * 0.84).padding(.top, screen * 0.04)
                Path { path in
                    path.move(to: CGPoint(x: width * 0.42, y: screen))
                    path.addLine(to: CGPoint(x: width * 0.4, y: height))
                    path.addLine(to: CGPoint(x: width * 0.6, y: height))
                    path.addLine(to: CGPoint(x: width * 0.58, y: screen))
                }
                .stroke(tone, lineWidth: Self.line)
                statusLight(at: CGPoint(x: width / 2, y: screen * 0.93))
            }
        case .laptop:
            let screen = height * 0.9
            ZStack(alignment: .top) {
                RoundedRectangle(cornerRadius: width * 0.04, style: .continuous).fill(fill)
                    .overlay(RoundedRectangle(cornerRadius: width * 0.04, style: .continuous)
                        .strokeBorder(tone, lineWidth: Self.line))
                    .frame(width: width * 0.84, height: screen)
                screenGlow(inset: width * 0.035).frame(width: width * 0.84, height: screen)
                // The base, a little wider than the screen, with its notch.
                RoundedRectangle(cornerRadius: 2, style: .continuous)
                    .fill(fill)
                    .overlay(RoundedRectangle(cornerRadius: 2, style: .continuous).strokeBorder(tone, lineWidth: Self.line))
                    .frame(width: width, height: max(4, height * 0.08))
                    .offset(y: screen - 0.5)
                statusLight(at: CGPoint(x: width / 2, y: screen * 0.06))
            }
        case .phone:
            ZStack {
                RoundedRectangle(cornerRadius: width * 0.24, style: .continuous).fill(fill)
                    .overlay(RoundedRectangle(cornerRadius: width * 0.24, style: .continuous)
                        .strokeBorder(tone, lineWidth: Self.line))
                screenGlow(inset: width * 0.1, radius: width * 0.16)
                Capsule().fill(tone.opacity(0.45)).frame(width: width * 0.3, height: 2.5).position(x: width / 2, y: width * 0.14)
            }
        }
    }

    /// The light: only for the Mac that runs Relay, steady while it's on.
    @ViewBuilder private func statusLight(at point: CGPoint) -> some View {
        if light {
            Circle().fill(Theme.primary).frame(width: 4, height: 4).position(point)
                .transition(.opacity)
        }
    }

    /// A screen, lit by the dot that lands in it.
    private func screenGlow(inset: CGFloat, radius: CGFloat = 2) -> some View {
        RoundedRectangle(cornerRadius: radius, style: .continuous)
            .fill(Color.accentColor.opacity(0.08 + 0.22 * lit))
            .opacity(lit > 0 ? 1 : 0)
            .padding(inset)
    }

    /// Where a device's light sits, on the stage.
    static func light(of kind: Kind, at placed: Placed) -> CGPoint {
        let height = kind.height(placed.width)
        let origin = CGPoint(x: placed.center.x - placed.width / 2, y: placed.center.y - height / 2)
        switch kind {
        case .mini: return CGPoint(x: origin.x + placed.width * 0.84, y: origin.y + height * 0.56)
        case .studio: return CGPoint(x: origin.x + placed.width * 0.84, y: origin.y + height * 0.7)
        case .imac: return CGPoint(x: placed.center.x, y: origin.y + height * 0.78 * 0.93)
        case .laptop: return CGPoint(x: placed.center.x, y: origin.y + height * 0.9 * 0.06)
        case .phone: return CGPoint(x: placed.center.x, y: origin.y + placed.width * 0.14)
        }
    }

    /// The middle of a device's screen, where a thrown dot lands.
    static func screen(of kind: Kind, at placed: Placed) -> CGPoint {
        let height = kind.height(placed.width)
        switch kind {
        case .laptop: return CGPoint(x: placed.center.x, y: placed.center.y - height / 2 + height * 0.45)
        default: return placed.center
        }
    }
}

/// Each account as the panel shows it: a radio and its name. The current account's radio is where the dot sits.
private struct AccountChips: View {
    let pose: StagePose
    let layout: StageLayout
    static let width: CGFloat = 164

    var body: some View {
        if pose.accounts.isEmpty {
            chip(nil).position(layout.chip(0)).transition(.opacity)
        }
        ForEach(Array(pose.accounts.prefix(3).enumerated()), id: \.offset) { index, name in
            chip(name)
                .position(layout.chip(index))
                .transition(.asymmetric(insertion: .scale(scale: 0.9).combined(with: .opacity), removal: .opacity))
        }
    }

    private func chip(_ name: String?) -> some View {
        HStack(spacing: 10) {
            Circle().strokeBorder(Theme.muted, lineWidth: 1).frame(width: 7, height: 7)
            Text(name ?? "Your account")
                .font(.system(size: 12.5, weight: name == nil ? .regular : .medium))
                .foregroundStyle(name == nil ? Theme.muted : Theme.primary)
                .lineLimit(1)
            Spacer(minLength: 0)
        }
        .padding(.horizontal, 13)
        .frame(width: Self.width, height: 30)
        // Round ends, fill and line alike: a continuous capsule, SwiftUI's default, draws its line with flat ends at this
        // size, a sliver standing off each end.
        .background(Capsule(style: .circular).fill(Color(nsColor: .windowBackgroundColor)))
        .overlay {
            Capsule(style: .circular).strokeBorder(Theme.primary.opacity(name == nil ? 0.3 : 0.16),
                                                   style: StrokeStyle(lineWidth: 1, dash: name == nil ? [3, 3] : []))
        }
    }
}

/// The folders chosen, fanned out like cards in a hand: one more each time one is chosen.
private struct FolderFan: View {
    let count: Int
    let layout: StageLayout

    var body: some View {
        let shown = max(1, min(4, count))
        ForEach(0..<shown, id: \.self) { index in
            let spread = CGFloat(index) - CGFloat(shown - 1) / 2
            FolderArt(empty: count == 0)
                .rotationEffect(.degrees(Double(spread) * 5))
                .position(x: layout.fanCenter.x + spread * 46, y: layout.fanCenter.y + abs(spread) * 4)
                .transition(.scale(scale: 0.6).combined(with: .opacity))
        }
    }
}

/// A folder in the cast's hand: a hairline over an opaque body.
private struct FolderArt: View {
    let empty: Bool

    var body: some View {
        let shape = FolderShape()
        shape.fill(Color(nsColor: .windowBackgroundColor))
            .overlay(shape.stroke(empty ? Theme.muted : Theme.primary,
                                  style: StrokeStyle(lineWidth: 1.25, dash: empty ? [3, 3] : [])))
            .frame(width: 44, height: 34)
    }
}

nonisolated private struct FolderShape: Shape {
    func path(in rect: CGRect) -> Path {
        let tab = rect.width * 0.4, lip = rect.height * 0.16, r: CGFloat = 4
        var path = Path()
        path.move(to: CGPoint(x: rect.minX, y: rect.minY + r))
        path.addQuadCurve(to: CGPoint(x: rect.minX + r, y: rect.minY), control: CGPoint(x: rect.minX, y: rect.minY))
        path.addLine(to: CGPoint(x: rect.minX + tab - r, y: rect.minY))
        path.addQuadCurve(to: CGPoint(x: rect.minX + tab + lip * 0.6, y: rect.minY + lip),
                          control: CGPoint(x: rect.minX + tab, y: rect.minY))
        path.addLine(to: CGPoint(x: rect.maxX - r, y: rect.minY + lip))
        path.addQuadCurve(to: CGPoint(x: rect.maxX, y: rect.minY + lip + r), control: CGPoint(x: rect.maxX, y: rect.minY + lip))
        path.addLine(to: CGPoint(x: rect.maxX, y: rect.maxY - r))
        path.addQuadCurve(to: CGPoint(x: rect.maxX - r, y: rect.maxY), control: CGPoint(x: rect.maxX, y: rect.maxY))
        path.addLine(to: CGPoint(x: rect.minX + r, y: rect.maxY))
        path.addQuadCurve(to: CGPoint(x: rect.minX, y: rect.maxY - r), control: CGPoint(x: rect.minX, y: rect.maxY))
        path.closeSubpath()
        return path
    }
}

/// The end's screen: a desktop with its menu bar, Relay's icon among the others and the time, for the dot to come to
/// rest in.
private struct DesktopScreen: View {
    let layout: StageLayout

    var body: some View {
        let screen = layout.screen
        ZStack(alignment: .top) {
            RoundedRectangle(cornerRadius: 10, style: .continuous)
                .fill(LinearGradient(colors: [Color.accentColor.opacity(0.16), Theme.primary.opacity(0.05)],
                                     startPoint: .topLeading, endPoint: .bottomTrailing))
                .overlay(RoundedRectangle(cornerRadius: 10, style: .continuous)
                    .strokeBorder(Theme.primary.opacity(0.85), lineWidth: 1.25))
            // The menu bar: translucent, as macOS draws it over the desktop. Its icons stand at set places, so the dot
            // lands under Relay's whatever the clock says.
            ZStack(alignment: .topLeading) {
                Rectangle().fill(Theme.primary.opacity(0.06)).frame(height: 22)
                // Menu titles, as shapes: the menu bar is anyone's, so it carries no one's logo or words.
                HStack(spacing: 9) {
                    ForEach([16, 22, 18, 20], id: \.self) { width in
                        Capsule().fill(Theme.secondary.opacity(0.35)).frame(width: CGFloat(width), height: 4)
                    }
                }
                .frame(height: 22)
                .padding(.leading, 14)
                let relay = layout.menuIcon.x - screen.minX
                Image(systemName: "macmini").font(.system(size: 11, weight: .medium)).foregroundStyle(Theme.primary)
                    .position(x: relay, y: 11)
                ForEach(Array(["wifi", "switch.2"].enumerated()), id: \.offset) { index, symbol in
                    Image(systemName: symbol).font(.system(size: 10, weight: .medium)).foregroundStyle(Theme.secondary)
                        .position(x: relay + CGFloat(index + 1) * 26, y: 11)
                }
                Text(Date.now.formatted(.dateTime.weekday(.abbreviated).hour().minute()))
                    .font(.system(size: 10.5, weight: .medium)).monospacedDigit()
                    .foregroundStyle(Theme.secondary)
                    .frame(width: screen.width - 12, height: 22, alignment: .trailing)
            }
            .frame(width: screen.width, height: 22)
            .clipShape(UnevenRoundedRectangle(topLeadingRadius: 9.5, topTrailingRadius: 9.5, style: .continuous))
        }
        .frame(width: screen.width, height: screen.height)
        .position(x: screen.midX, y: screen.midY)
    }
}

// MARK: The dot

/// What moves on its own: the dot, by the pose's choreography, and the screen it lights. Each frame is a function of
/// the time since the pose began, read from a clock that resets in the render that first sees a new pose, so no
/// frame is ever drawn by the last pose's clock; and the stage's spring between poses never carries the dot.
private struct LiveLayer: View {
    let pose: StagePose
    let layout: StageLayout
    let reduceMotion: Bool
    @State private var clock = Clock()
    @Environment(\.colorScheme) private var scheme

    var body: some View {
        TimelineView(.animation(minimumInterval: 1 / 120, paused: reduceMotion)) { context in
            let elapsed = reduceMotion ? 60 : clock.elapsed(for: Self.beat(pose), at: context.date)
            let dot = place(at: elapsed)
            let _ = clock.drew(dot.point)
            ZStack {
                // The screen the dot lands in, lit a moment as it arrives.
                if pose.kind == .welcome, let landing = landing(at: elapsed) {
                    DeviceArt(kind: landing.kind, width: landing.placed.width, lit: landing.lit, tone: Theme.secondary)
                        .position(landing.placed.center)
                }
                if let ring = dot.ring {
                    Circle()
                        .strokeBorder(Theme.primary.opacity(0.5 * (1 - ring)), lineWidth: 1)
                        .frame(width: 6 + 22 * ring, height: 6 + 22 * ring)
                        .position(dot.point)
                }
                Circle()
                    .fill(Theme.primary)
                    .frame(width: 7, height: 7)
                    .shadow(color: Theme.primary.opacity(scheme == .dark ? 0.5 : 0), radius: 5)
                    .scaleEffect(dot.scale)
                    .opacity(dot.opacity)
                    .position(dot.point)
            }
        }
        // Its own clock moves the dot: the stage's spring between poses never carries it.
        .transaction { $0.animation = nil }
    }

    /// What starts the choreography over: a new kind of pose, or what's under way in it changing.
    private static func beat(_ pose: StagePose) -> [AnyHashable] {
        [String(describing: pose.kind), pose.working, pose.arrived, pose.current ?? -1, pose.accounts.count]
    }

    private final class Clock {
        private var beat: [AnyHashable]?
        private var began = Date.now
        private var last: CGPoint?
        private(set) var from: CGPoint?

        func elapsed(for beat: [AnyHashable], at date: Date) -> Double {
            if beat != self.beat {
                if self.beat != nil { from = last }
                self.beat = beat
                began = date
            }
            return date.timeIntervalSince(began)
        }

        func drew(_ point: CGPoint) { last = point }
    }

    private struct Dot {
        var point: CGPoint
        var opacity: Double = 1
        var scale: CGFloat = 1
        /// The pulse's progress, 0 to 1, when one is going out.
        var ring: Double?
    }

    private func place(at t: Double) -> Dot {
        var dot = choreography(at: t)
        if let from = clock.from, t < StageTiming.handoff, dot.opacity > 0 {
            let u = smooth(t / StageTiming.handoff)
            dot.point = CGPoint(x: from.x + (dot.point.x - from.x) * u, y: from.y + (dot.point.y - from.y) * u)
        }
        return dot
    }

    /// The welcome's throws alternate: the MacBook, then the iPhone.
    private func target(_ throwIndex: Int) -> (kind: DeviceArt.Kind, placed: Placed) {
        throwIndex.isMultiple(of: 2) ? (.laptop, layout.laptop) : (.phone, layout.phone)
    }

    /// The screen being lit in the welcome, and how much.
    private func landing(at t: Double) -> (kind: DeviceArt.Kind, placed: Placed, lit: Double)? {
        let cycle = StageTiming.throwing + StageTiming.between
        let index = Int(t / cycle)
        let phase = t - Double(index) * cycle - StageTiming.throwing
        guard phase > 0, phase < StageTiming.glow * 2 else { return nil }
        // Up as it lands, then down again: 35% → 100% → 35%, then off.
        let u = phase / (StageTiming.glow * 2)
        let lit = u < 0.5 ? 0.35 + 0.65 * smooth(u * 2) : 0.35 + 0.65 * (1 - smooth((u - 0.5) * 2))
        let device = target(index)
        return (device.kind, device.placed, phase < StageTiming.glow * 1.8 ? lit : lit * (1 - (phase - StageTiming.glow * 1.8) / (StageTiming.glow * 0.2)))
    }

    private func choreography(at t: Double) -> Dot {
        switch pose.kind {
        case .welcome:
            let cycle = StageTiming.throwing + StageTiming.between
            let index = Int(t / cycle)
            let phase = t - Double(index) * cycle
            let device = target(index)
            let to = DeviceArt.screen(of: device.kind, at: device.placed)
            guard phase < StageTiming.throwing else { return Dot(point: to, opacity: 0) }
            return thrown(from: layout.light, to: to, apex: 70, at: phase / StageTiming.throwing)
        case .there:
            let leaving = layout.localLight(DeviceArt.Kind(pose.local))
            if pose.arrived { return Dot(point: layout.light, opacity: 0) }
            guard pose.working else { return Dot(point: leaving, opacity: 0) }
            let cycle = StageTiming.throwing + 0.5
            let phase = t.truncatingRemainder(dividingBy: cycle)
            guard phase < StageTiming.throwing else { return Dot(point: layout.light, opacity: 0) }
            return thrown(from: leaving, to: layout.light, apex: 44, at: phase / StageTiming.throwing)
        case .here:
            guard pose.working else { return Dot(point: layout.light, opacity: 0) }
            // A turn around the Mac, on an ellipse level with it, smaller and fainter as it passes behind.
            let angle = t * 2 * .pi / StageTiming.orbit - .pi / 2
            let point = CGPoint(x: layout.host.center.x + cos(angle) * layout.host.width * 0.62,
                                y: layout.host.center.y + sin(angle) * layout.host.width * 0.16)
            let front = (sin(angle) + 1) / 2
            return Dot(point: point, opacity: 0.4 + 0.6 * front, scale: 0.75 + 0.35 * front)
        case .account:
            guard let current = pose.current, current < 3 else { return Dot(point: layout.light, opacity: 0) }
            return Dot(point: layout.radio(current))
        case .folders:
            return Dot(point: layout.light, opacity: 0)
        case .ready:
            let waited = t - StageTiming.screenIn - StageTiming.settle
            guard waited > 0 else { return Dot(point: layout.light, opacity: 0) }
            let u = min(1, waited / StageTiming.rise)
            // Straight up and over, slowing as it arrives (slow out), from the Mac's light to under the icon.
            let eased = 1 - pow(1 - u, 3)
            let from = layout.light, to = layout.menuDot
            let point = CGPoint(x: from.x + (to.x - from.x) * smooth(u), y: from.y + (to.y - from.y) * eased)
            let ringPhase = waited - StageTiming.rise
            let ring = ringPhase > 0 && ringPhase < StageTiming.ring ? ringPhase / StageTiming.ring : nil
            return Dot(point: point, opacity: min(1, u / 0.08), scale: 1 - 0.3 * eased, ring: ring)
        }
    }

    /// A thrown dot: steady across, rising and falling under gravity, so it's slowest at the top. It shows as it
    /// leaves the light and fades into the screen it lands in.
    private func thrown(from: CGPoint, to: CGPoint, apex: CGFloat, at u: Double) -> Dot {
        let u = min(max(u, 0), 1)
        let x = from.x + (to.x - from.x) * u
        let y = from.y + (to.y - from.y) * u - 4 * apex * u * (1 - u)
        return Dot(point: CGPoint(x: x, y: y), opacity: min(1, u / 0.06, (1 - u) / 0.12))
    }

    private func smooth(_ x: Double) -> Double {
        let x = min(max(x, 0), 1)
        return x * x * (3 - 2 * x)
    }
}
