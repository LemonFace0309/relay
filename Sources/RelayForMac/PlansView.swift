import RelayHostKit
import SwiftUI

/// The current plan at the foot of the sidebar: its name and both windows, at a glance. Clicking it shows every
/// plan, where each other plan can take every session.
struct PlanFooter: View {
    let store: HostStore
    let addPlan: () -> Void
    @State private var showsPlans = false
    @State private var hovering = false

    var body: some View {
        TimelineView(.periodic(from: .now, by: 30)) { context in
            Button { showsPlans.toggle() } label: {
                HStack(spacing: 10) {
                    VStack(alignment: .leading, spacing: 7) {
                        Text(headline)
                            .font(.system(size: 12, weight: .medium))
                            .foregroundStyle(Theme.primary)
                            .lineLimit(1)
                            .contentTransition(.opacity)
                        if let plan = store.currentPlan, plan.signedIn {
                            HStack(spacing: 12) {
                                Meter(label: "5h", value: plan.usage?.fiveHour?.percent(at: context.date))
                                Meter(label: "7d", value: plan.usage?.sevenDay?.percent(at: context.date))
                            }
                        }
                    }
                    Spacer(minLength: 0)
                    Image(systemName: "chevron.up.chevron.down")
                        .font(.system(size: 9, weight: .semibold))
                        .foregroundStyle(Theme.muted)
                }
                .padding(.horizontal, 10)
                .padding(.vertical, 9)
                .background(RoundedRectangle(cornerRadius: Theme.radiusRow, style: .continuous)
                    .fill(Color.primary.opacity(hovering || showsPlans ? 0.06 : 0)))
                .contentShape(RoundedRectangle(cornerRadius: Theme.radiusRow, style: .continuous))
            }
            .buttonStyle(.plain)
            .onHover { hovering = $0 }
            .animation(Theme.quick, value: hovering)
            .padding(.horizontal, 10)
            .padding(.bottom, 10)
            // Opens upward from the foot of the sidebar, over the list, rather than hanging off the window.
            .popover(isPresented: $showsPlans, arrowEdge: .top) {
                PlansPopover(store: store, now: context.date) {
                    showsPlans = false
                    addPlan()
                }
            }
            .help("Your plans and their usage")
            .accessibilityLabel("Current plan")
            .accessibilityValue(headline)
        }
    }

    private var headline: String {
        if let transfer = store.transfer {
            return "Moving to \(store.plan(transfer.target)?.displayName ?? transfer.target)…"
        }
        return store.currentPlan?.displayName ?? (store.isLoaded ? "No plan yet" : "Loading…")
    }
}

/// Every plan: its two windows, and Move everything here for the others.
private struct PlansPopover: View {
    let store: HostStore
    let now: Date
    let addPlan: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            VStack(alignment: .leading, spacing: 4) {
                ForEach(store.plans) { plan in
                    PlanRow(store: store, plan: plan, now: now)
                }
                if store.plans.isEmpty {
                    Text("No plans on this host yet.")
                        .font(Theme.control)
                        .foregroundStyle(Theme.secondary)
                        .padding(12)
                }
            }
            .padding(8)
            Rectangle().fill(Theme.hairline).frame(height: 1)
            VStack(alignment: .leading, spacing: 12) {
                Toggle(isOn: Binding(get: { store.settings.autoTransfer },
                                     set: { on in Task { await store.setAutoTransfer(on) } })) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text("Move automatically at the limit").font(Theme.control).foregroundStyle(Theme.primary)
                        Text("When a plan runs out, every session moves to the next plan with room.")
                            .font(Theme.small)
                            .foregroundStyle(Theme.muted)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
                .toggleStyle(.switch)
                .controlSize(.mini)
                .disabled(!store.isLoaded)
                Button(action: addPlan) {
                    Label("Add plan…", systemImage: "plus")
                        .font(Theme.control)
                        .foregroundStyle(Theme.secondary)
                }
                .buttonStyle(.plain)
            }
            .padding(16)
        }
        .frame(width: 320)
        // The popover hands its first control keyboard focus as it opens; its ring reads as a stray box.
        .focusEffectDisabled()
    }
}

private struct PlanRow: View {
    let store: HostStore
    let plan: Plan
    let now: Date
    @State private var hovering = false

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Text(plan.displayName)
                    .font(.system(size: 13, weight: .medium))
                    .foregroundStyle(plan.signedIn ? Theme.primary : Theme.secondary)
                    .lineLimit(1)
                Spacer(minLength: 8)
                trailing
            }
            if plan.signedIn {
                VStack(alignment: .leading, spacing: 6) {
                    WindowLine(label: "5 hours", window: plan.usage?.fiveHour, usage: plan.usage, now: now)
                    WindowLine(label: "7 days", window: plan.usage?.sevenDay, usage: plan.usage, now: now)
                }
            }
        }
        .padding(12)
        .background(RoundedRectangle(cornerRadius: Theme.radiusRow, style: .continuous)
            .fill(Color.primary.opacity(plan.current ? 0.05 : hovering ? 0.03 : 0)))
        .onHover { hovering = $0 }
        .help([plan.emailMasked, plan.subscription.map { "\($0.capitalized) subscription" }].compactMap { $0 }
            .joined(separator: "\n"))
    }

    @ViewBuilder private var trailing: some View {
        if plan.current {
            Label("Current", systemImage: "checkmark")
                .labelStyle(.titleAndIcon)
                .font(Theme.small)
                .foregroundStyle(Theme.secondary)
        } else if !plan.signedIn {
            Text("Signed out").font(Theme.small).foregroundStyle(Theme.muted)
        } else if store.transfer?.target == plan.id {
            Text("Moving here…").font(Theme.small).foregroundStyle(Theme.secondary)
        } else {
            Button("Move everything here") { Task { await store.transferAll(to: plan.id) } }
                .buttonStyle(PillButtonStyle(compact: true))
                .disabled(store.transfer != nil || store.connection != .live)
                .help("Stops every session, replies in progress included, and resumes each on \(plan.displayName). Replies that were cut off carry on by themselves.")
        }
    }
}

/// One window in the popover: label, bar, amount and when it resets.
private struct WindowLine: View {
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
                .frame(width: 32, alignment: .trailing)
            Text(window?.detail(observedAt: usage?.observedAt, at: now) ?? "Not reported")
                .font(Theme.small)
                .foregroundStyle(Theme.muted)
                .lineLimit(1)
                .frame(width: 96, alignment: .trailing)
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(label)
        .accessibilityValue(value.map { "\(Int($0.rounded(.down))) percent used" } ?? "Not reported")
    }
}

/// A compact window for the footer: "5h", a short bar, the amount.
private struct Meter: View {
    let label: String
    let value: Double?

    var body: some View {
        HStack(spacing: 6) {
            Text(label).font(Theme.small).foregroundStyle(Theme.muted)
            Bar(value: value, stale: false).frame(width: 36, height: 3)
            Text(value.map { "\(Int($0.rounded(.down)))%" } ?? "–")
                .font(Theme.small)
                .monospacedDigit()
                .foregroundStyle(Theme.secondary)
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(label == "5h" ? "5 hours" : "7 days")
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
