import RelayHostKit
import SwiftUI

/// Every plan's 5-hour and 7-day usage in Relay 0.3's row layout, with the current plan marked,
/// and Transfer all to… and the Transfer at usage limit switch beside them.
struct UsageStrip: View {
    let store: HostStore

    var body: some View {
        // Reset times count down, so redraw every half minute.
        TimelineView(.periodic(from: .now, by: 30)) { context in
            ViewThatFits(in: .horizontal) {
                HStack(alignment: .top, spacing: 24) {
                    plans(at: context.date)
                    Spacer(minLength: 0)
                    VStack(alignment: .trailing, spacing: 6) {
                        TransferMenu(store: store)
                        autoTransfer
                    }
                    .fixedSize()
                }
                VStack(alignment: .leading, spacing: 10) {
                    ScrollView(.horizontal) { plans(at: context.date) }
                        .scrollIndicators(.never)
                    HStack(spacing: 20) {
                        TransferMenu(store: store)
                        autoTransfer
                    }
                    .fixedSize()
                }
            }
            .font(.system(size: 12))
        }
        .padding(.horizontal, 16)
        .padding(.vertical, 10)
    }

    @ViewBuilder private func plans(at now: Date) -> some View {
        if store.plans.isEmpty {
            Text(store.isLoaded ? "No plans on this host yet. Add one from the Host menu." : "Loading plans…")
                .font(.system(size: 12))
                .foregroundStyle(.secondary)
        } else {
            HStack(alignment: .top, spacing: 20) {
                ForEach(store.plans) { plan in
                    PlanColumn(plan: plan, now: now).frame(width: 224)
                }
            }
        }
    }

    private var autoTransfer: some View {
        Toggle("Transfer at usage limit", isOn: Binding(
            get: { store.settings.autoTransfer },
            set: { on in Task { await store.setAutoTransfer(on) } }))
            .toggleStyle(.switch)
            .controlSize(.small)
            .disabled(!store.isLoaded)
            .help("When the current plan runs out, move every session to the next plan with room. Replies that were cut off carry on by themselves.")
    }
}

private struct PlanColumn: View {
    let plan: Plan
    let now: Date

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack(alignment: .firstTextBaseline, spacing: 6) {
                Text(plan.displayName).font(.system(size: 13, weight: .semibold)).lineLimit(1)
                if plan.current {
                    Text("Current").font(.system(size: 12)).foregroundStyle(.secondary).fixedSize()
                }
                if let note {
                    Text(note).font(.system(size: 12)).foregroundStyle(.orange).fixedSize()
                }
            }
            if plan.signedIn {
                UsageRow(label: "5h", spokenLabel: "5 hours", window: plan.usage?.fiveHour, usage: plan.usage, now: now)
                UsageRow(label: "7d", spokenLabel: "7 days", window: plan.usage?.sevenDay, usage: plan.usage, now: now)
            } else {
                Text("Signed out").font(.system(size: 12)).foregroundStyle(.secondary).frame(height: 18)
            }
        }
        .help([plan.emailMasked, plan.subscription.map { "\($0.capitalized) subscription" }].compactMap { $0 }.joined(separator: "\n"))
        .accessibilityElement(children: .contain)
        .accessibilityLabel(plan.displayName + (plan.current ? ", current plan" : ""))
    }

    private var note: String? {
        switch plan.status {
        case .limited: "Limited"
        case .cooling: "Cooling down"
        default: nil
        }
    }
}

/// One window's row, as in Relay 0.3: label, bar, amount, and when it resets.
private struct UsageRow: View {
    let label: String
    let spokenLabel: String
    let window: UsageWindow?
    let usage: PlanUsage?
    let now: Date

    private var value: Double? { window?.percent(at: now) }
    private var stale: Bool { usage?.isStale(at: now) == true }
    private var detail: String { window?.detail(observedAt: usage?.observedAt, at: now) ?? "Not reported" }

    var body: some View {
        HStack(spacing: 8) {
            Text(label).foregroundStyle(.secondary).frame(width: 18, alignment: .leading)
            GeometryReader { geometry in
                ZStack(alignment: .leading) {
                    Rectangle().fill(.primary.opacity(0.09))
                    Rectangle()
                        .fill((value ?? 0) >= 90 ? Color.orange : Color.primary.opacity(stale ? 0.32 : 0.56))
                        .frame(width: geometry.size.width * (value ?? 0) / 100)
                }
                .clipShape(RoundedRectangle(cornerRadius: 2))
            }
            .frame(height: 4)
            Text(value.map { "\(Int($0.rounded(.down)))%" } ?? "—")
                .fontWeight(.medium)
                .monospacedDigit()
                .foregroundStyle(stale ? .secondary : .primary)
                .frame(width: 34, alignment: .trailing)
            Text(detail)
                .foregroundStyle(.secondary)
                .lineLimit(1)
                .minimumScaleFactor(0.9)
                .frame(width: 106, alignment: .trailing)
        }
        .font(.system(size: 12))
        .frame(height: 18)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(spokenLabel)
        .accessibilityValue(value.map { "\(Int($0.rounded(.down))) percent used. \(detail)" } ?? "Usage not reported")
    }
}

private struct TransferMenu: View {
    let store: HostStore

    var body: some View {
        if let transfer = store.transfer {
            HStack(spacing: 6) {
                ProgressView().controlSize(.small)
                Text("Transferring to \(store.plan(transfer.target)?.displayName ?? transfer.target)…")
            }
        } else {
            Menu("Transfer all to…") {
                ForEach(targets) { plan in
                    Button(title(for: plan)) { Task { await store.transferAll(to: plan.id) } }
                        .disabled(!plan.signedIn)
                }
            }
            .controlSize(.small)
            .fixedSize()
            .disabled(targets.isEmpty || store.connection != .live)
            .help("Stops every session, replies in progress included, and resumes each one on the plan you choose. Replies that were cut off carry on by themselves.")
        }
    }

    private var targets: [Plan] { store.plans.filter { !$0.current } }

    /// "Plan C · 5h 8% · 7d 40%", or with its status when it can't take sessions well.
    private func title(for plan: Plan) -> String {
        let status: String? = switch plan.status {
        case .limited: "limited"
        case .cooling: "cooling down"
        case .signedOut: "signed out"
        default: nil
        }
        let usage = [("5h", plan.usage?.fiveHour), ("7d", plan.usage?.sevenDay)].compactMap { label, window in
            window?.percent(at: .now).map { "\(label) \(Int($0.rounded(.down)))%" }
        }
        return ([plan.displayName] + [status].compactMap { $0 } + usage).joined(separator: " · ")
    }
}
