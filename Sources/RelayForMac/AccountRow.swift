import RelayHostKit
import SwiftUI

/// One account: a dot that says whether everything runs on it, its name, and a line for each usage window, or why it
/// can't be used. An old reading says how old beside the name. Pointing at it offers Switch; while everything moves
/// to it, it says Switching…. Who it signs in as and when each window resets are in its tooltip.
struct AccountRow: View {
    let store: HostStore
    let plan: Plan
    let now: Date
    /// Where the current account's dot travels from row to row.
    let dots: Namespace.ID
    let signIn: () -> Void
    @State private var hovering = false
    /// Switch was clicked here and the host hasn't answered yet: Switching… shows at once, not after the answer.
    @State private var requested = false
    @FocusState private var switchFocused: Bool

    var body: some View {
        let offer = requested && !plan.current ? .switching : store.switchOffer(for: plan, at: now)
        VStack(alignment: .leading, spacing: 3) {
            // Switch sits on the name's line, so the usage lines have the row's whole width.
            HStack(alignment: .center, spacing: 8) {
                HStack(alignment: .firstTextBaseline, spacing: 0) {
                    SpineMark { radio }
                        .centeredOnCapHeight(of: 13)
                    Text(plan.displayName)
                        .font(.system(size: 13, weight: plan.current ? .medium : .regular))
                        .foregroundStyle(plan.signedIn ? Theme.primary : Theme.secondary)
                        .lineLimit(1)
                        .accessibilityValue(plan.current ? "Current account" : "")
                    // "as of 25m ago": every line below is that old. The week's line has no room for it.
                    if let age = readingAge {
                        Text(age)
                            .font(Theme.small)
                            .foregroundStyle(Theme.muted)
                            .monospacedDigit()
                            .fixedSize()
                            .padding(.leading, 6)
                    }
                }
                Spacer(minLength: 8)
                // Taller than the name's line, it reaches past it rather than making it taller.
                trailing(offer)
                    .frame(height: 16)
            }
            detail
                .padding(.leading, PanelGrid.spine)
        }
        .padding(.vertical, 6)
        .frame(minHeight: 44)
        .contentShape(Rectangle())
        .onHover { hovering = $0 }
        .tourTarget("panel.row.\(plan.id)")
        .help(plan.usageHelp(at: now))
        .accessibilityElement(children: .contain)
        // Switch shows only under the pointer, so VoiceOver gets it from the row as well.
        .accessibilityActions {
            if offer == .available {
                Button("Switch to \(plan.displayName)", action: switchHere)
            }
        }
    }

    /// Filled for the account everything runs on, hollow for the rest. The filled dot is one dot that travels.
    private var radio: some View {
        ZStack {
            Circle()
                .strokeBorder(Theme.muted, lineWidth: 1)
                .opacity(plan.current ? 0 : 1)
            if plan.current {
                // Its leaving and arriving copies travel together at full strength, so one solid dot moves: the
                // default fade would dim it by a fifth halfway. A transition that changes nothing keeps the glide.
                Circle()
                    .fill(Theme.primary)
                    .matchedGeometryEffect(id: "current", in: dots)
                    .transition(.scale(scale: 1))
            }
        }
        .frame(width: PanelGrid.mark, height: PanelGrid.mark)
        .accessibilityHidden(true)
    }

    /// How old its reading is, while its usage shows and the reading is old enough to say so.
    private var readingAge: String? {
        if let note = plan.note(at: now), note.replacesUsage { return nil }
        return plan.meters(at: now).isEmpty ? nil : plan.readingAge(at: now)
    }

    /// Its usage, or why it can't be read, and when its sign-in runs out.
    @ViewBuilder private var detail: some View {
        let note = plan.note(at: now)
        if let note, note.replacesUsage {
            noteLine(note)
        } else {
            // "Limited" in amber, or "No usage reported yet", when neither the session nor the week shows.
            if let empty = plan.usageNote(at: now) {
                Text(empty.text)
                    .font(Theme.small)
                    .foregroundStyle(empty.warns ? Theme.signal : Theme.muted)
            }
            let meters = plan.meters(at: now)
            if !meters.isEmpty {
                UsageLine(meters: meters, stale: plan.isStale(at: now))
            }
            if let note { noteLine(note) }
        }
    }

    /// "Signed out · Sign in again…".
    private func noteLine(_ note: AccountNote) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 4) {
            Text(note.text)
                .foregroundStyle(note.warns ? Theme.signal : Theme.muted)
            Text(verbatim: "·")
                .foregroundStyle(Theme.muted)
            // The main way back for an account: it takes a click 24 points tall, 5 above and below its words, which are
            // part of its frame, and is laid out as tall as they are, so the line stays as it was.
            Button(action: signIn) {
                Text("Sign in again…").padding(.vertical, 5)
            }
                .buttonStyle(QuietButtonStyle(font: Theme.small))
                .fixedSize()
                .padding(.vertical, -5)
                .disabled(store.connection != .live)
                .help("Sign \(plan.displayName) in again with its Claude account. It keeps its name and place.")
        }
        .font(Theme.small)
        .lineLimit(1)
    }

    /// Switch under the pointer, in room kept for it whether it shows or not, or Switching… while all moves here.
    @ViewBuilder private func trailing(_ offer: SwitchOffer) -> some View {
        switch offer {
        case .switching:
            HStack(spacing: 6) {
                Spinner(size: 9)
                Text("Switching…")
                    .font(Theme.small)
                    .foregroundStyle(Theme.secondary)
            }
            .transition(.opacity)
        case .available, .unavailable:
            let shown = hovering || switchFocused || SetupTour.state.hoverPlan == plan.id
            // It takes a click 28 points tall, the panel's height to click, from the row's top edge down.
            Button("Switch", action: switchHere)
                .buttonStyle(PillButtonStyle(compact: true, reach: 3))
                .disabled(offer != .available)
                .focused($switchFocused)
                .opacity(shown ? 1 : 0)
                .animation(.easeOut(duration: 0.15), value: shown)
                .help(switchHelp(offer))
                .accessibilityLabel("Switch to \(plan.displayName)")
                .tourTarget("panel.switch.\(plan.id)")
        case .current, .signIn:
            EmptyView()
        }
    }

    /// From here on the host's own move says Switching…, on this Mac and any other; a refusal leaves Switch, and
    /// says why at the top.
    private func switchHere() {
        requested = true
        Task {
            await store.transferAll(to: plan.id)
            requested = false
        }
    }

    private func switchHelp(_ offer: SwitchOffer) -> String {
        if case .unavailable(let reason) = offer { return reason }
        return "Stops every chat and starts the folders again on \(plan.displayName). Chats from the last three days "
            + "carry on there, replies that were cut off included."
    }
}

/// "5h ▬▬▭▭ 3%   Week ▬▬▬▭ 86%": each window the account reports, on one line while it has room. When it hasn't, as
/// once the week says when it resets, or when a model's own week goes under the week, a line each, the meters in a
/// column:
///
///     5h     ▭▭▭▭ 0%
///     Week   ▬▬▬▬ 96% · resets 9h 39m
///     Fable  ▬▭▭▭ 12%
struct UsageLine: View {
    let meters: [UsageMeter]
    let stale: Bool

    var body: some View {
        Group {
            if meters.contains(where: \.window.isModel) {
                lines
            } else {
                ViewThatFits(in: .horizontal) {
                    HStack(spacing: 16) {
                        ForEach(meters) { meter in
                            HStack(spacing: 6) {
                                label(meter)
                                Meter(meter: meter, stale: stale)
                                amount(meter)
                            }
                            .usageAccessibility(meter)
                        }
                    }
                    lines
                }
            }
        }
        .font(Theme.small)
        .monospacedDigit()
        .lineLimit(1)
    }

    private var lines: some View {
        Grid(alignment: .leading, horizontalSpacing: 6, verticalSpacing: 3) {
            ForEach(meters) { meter in
                GridRow {
                    label(meter)
                    Meter(meter: meter, stale: stale)
                    amount(meter)
                }
                .usageAccessibility(meter)
            }
        }
    }

    private func label(_ meter: UsageMeter) -> some View {
        Text(meter.label).foregroundStyle(Theme.muted)
    }

    /// "86% · resets Fri 3:59 AM", or "96% · resets 9h 39m" in amber.
    private func amount(_ meter: UsageMeter) -> some View {
        Text(meter.amount + (meter.reset.map { " · \($0)" } ?? ""))
            .foregroundStyle(meter.warns ? Theme.signal : Theme.secondary)
    }
}

private extension View {
    func usageAccessibility(_ meter: UsageMeter) -> some View {
        accessibilityElement(children: .ignore)
            .accessibilityLabel(meter.window == .fiveHour ? "5 hours" : meter.label)
            .accessibilityValue("\(meter.amount) used" + (meter.reset.map { ", \($0)" } ?? ""))
    }
}

/// A short usage meter: a neutral fill, amber once the window is nearly used up, and fainter on an old reading.
struct Meter: View {
    let meter: UsageMeter
    let stale: Bool
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    private static let length: CGFloat = 44
    private static let thickness: CGFloat = 3

    var body: some View {
        Capsule()
            .fill(Theme.primary.opacity(0.12))
            .overlay(alignment: .leading) {
                Capsule()
                    .fill(meter.warns ? Theme.signal : Theme.primary.opacity(stale ? 0.2 : 0.35))
                    .frame(width: filled)
            }
            .frame(width: Self.length, height: Self.thickness)
            .motion(Theme.spring, value: meter.percent, reduce: reduceMotion)
    }

    /// A little use shows as a dot, not a sliver.
    private var filled: CGFloat {
        meter.percent > 0 ? max(Self.thickness, Self.length * meter.percent / 100) : 0
    }
}
