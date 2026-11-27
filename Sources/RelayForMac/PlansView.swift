import RelayHostKit
import SwiftUI

/// One plan: who it signs in as and what keeps it from everyday use, both usage windows, and Current or Move
/// everything here. A plan signed out, or whose sign-in runs out within a week, offers Sign in again…: in Move
/// everything here's place when it can't take a move, else beside what its sign-in says. Its text sits on the edge
/// it's placed at; the current plan's fill reaches past it, as a menu's highlight does.
struct PlanRow: View {
    let store: HostStore
    let plan: Plan
    let now: Date
    let signIn: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            VStack(alignment: .leading, spacing: 2) {
                HStack(alignment: .center, spacing: 8) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(plan.displayName)
                            .font(.system(size: 13, weight: .medium))
                            .foregroundStyle(plan.signedIn ? Theme.primary : Theme.secondary)
                            .lineLimit(1)
                        if let account = plan.account {
                            Text(account).font(Theme.meta).foregroundStyle(Theme.secondary).lineLimit(1)
                        }
                        // What keeps it from everyday use gets a line of its own, so a pill beside it never cuts it
                        // off.
                        if !signsInBeside, let standing = plan.standing(at: now) {
                            Text(standing.label).font(Theme.meta).foregroundStyle(Theme.signal).lineLimit(1)
                        }
                    }
                    Spacer(minLength: 8)
                    trailing
                }
                // With Sign in again… beside it, the line takes the row's whole width, under the pill.
                if signsInBeside, let said = plan.standing(at: now).map({ Text($0.label).foregroundStyle(Theme.signal) })
                    ?? plan.signInNote(at: now).map({ Text($0).foregroundStyle(Theme.muted) }) {
                    signInLine(said)
                }
            }
            if plan.signedIn {
                VStack(alignment: .leading, spacing: 6) {
                    WindowLine(label: "5 hours", window: plan.usage?.fiveHour, usage: plan.usage, now: now)
                    WindowLine(label: "7 days", window: plan.usage?.sevenDay, usage: plan.usage, now: now)
                }
            }
        }
        .padding(.vertical, 10)
        .background {
            if plan.current {
                RoundedRectangle(cornerRadius: Theme.radiusRow, style: .continuous)
                    .fill(Theme.primary.opacity(0.05))
                    .padding(.horizontal, -8)
            }
        }
        .accessibilityElement(children: .contain)
    }

    @ViewBuilder private var trailing: some View {
        if plan.current {
            Label("Current", systemImage: "checkmark")
                .labelStyle(.titleAndIcon)
                .font(Theme.small)
                .foregroundStyle(Theme.secondary)
        } else if store.move?.target == plan.id {
            HStack(spacing: 6) {
                Spinner(size: 9)
                Text("Moving here…").font(Theme.small).foregroundStyle(Theme.secondary)
            }
        } else if plan.takesMoves(at: now) {
            Button("Move everything here") { Task { await store.transferAll(to: plan.id) } }
                .buttonStyle(PillButtonStyle(compact: true))
                .disabled(store.waitReason != nil)
                .help(store.waitReason ?? "Stops every chat and starts the folders again on \(plan.displayName). "
                      + "Chats from the last day carry on there, replies that were cut off included.")
        } else if plan.wantsSignIn(at: now) {
            Button("Sign in again…", action: signIn)
                .buttonStyle(PillButtonStyle(compact: true))
                .disabled(store.connection != .live)
                .help(signInHelp)
        }
    }

    /// Sign in again… goes beside what its sign-in says, as the pill's place holds Current or a move.
    private var signsInBeside: Bool {
        plan.wantsSignIn(at: now) && (plan.current || store.move?.target == plan.id || plan.takesMoves(at: now))
    }

    /// What keeps it from everyday use, or when its sign-in runs out, then Sign in again….
    private func signInLine(_ text: Text) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 4) {
            text.lineLimit(1)
            Text(verbatim: "·").foregroundStyle(Theme.muted)
            Button("Sign in again…", action: signIn)
                .buttonStyle(QuietButtonStyle(font: Theme.meta))
                .fixedSize()
                .disabled(store.connection != .live)
                .help(signInHelp)
        }
        .font(Theme.meta)
    }

    private var signInHelp: String {
        "Sign \(plan.displayName) in again with its Claude account. It keeps its name and place."
    }
}

/// One usage window: label, bar, amount and when it resets.
struct WindowLine: View {
    let label: String
    let window: UsageWindow?
    let usage: PlanUsage?
    let now: Date

    var body: some View {
        let value = window?.percent(at: now)
        HStack(spacing: 10) {
            Text(label).font(Theme.small).foregroundStyle(Theme.muted).frame(width: 44, alignment: .leading)
            Bar(value: value, stale: usage?.isStale(at: now) == true).frame(height: 4)
            Text(value.map { "\(Int($0.rounded(.down)))%" } ?? "–")
                .font(.system(size: 11, weight: .medium))
                .monospacedDigit()
                .foregroundStyle(Theme.primary)
                .lineLimit(1)
                .frame(width: 36, alignment: .trailing)
            // Wide enough for the longest, "Resets Wed 12:02 PM".
            Text(window?.detail(observedAt: usage?.observedAt, at: now) ?? "Not reported")
                .font(Theme.small)
                .foregroundStyle(Theme.muted)
                .lineLimit(1)
                .frame(width: 116, alignment: .trailing)
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(label)
        .accessibilityValue(value.map { "\(Int($0.rounded(.down))) percent used" } ?? "Not reported")
    }
}

/// A usage bar. Amber from 90%, where it's close to running out.
struct Bar: View {
    let value: Double?
    let stale: Bool

    var body: some View {
        GeometryReader { geometry in
            ZStack(alignment: .leading) {
                Capsule().fill(Color.primary.opacity(0.1))
                Capsule()
                    .fill(fill)
                    .frame(width: max(0, geometry.size.width * min(100, value ?? 0) / 100))
            }
        }
        .animation(Theme.spring, value: value)
    }

    private var fill: Color {
        if (value ?? 0) >= 90 { return Theme.signal }
        return Theme.secondary.opacity(stale ? 0.5 : 1)
    }
}
