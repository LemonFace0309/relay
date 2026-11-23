import AppKit
import SwiftUI
import RelayCore

struct PopoverView: View {
    @ObservedObject var model: AppModel

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            if let snapshot = model.snapshot {
                VStack(alignment: .leading, spacing: 16) {
                    if snapshot.accounts.isEmpty {
                        VStack(alignment: .leading, spacing: 6) {
                            Text("No accounts connected").fontWeight(.medium)
                            Text("Add your Claude subscription to get started.").foregroundStyle(.secondary)
                            Button("Add account…", action: model.addAccount).buttonStyle(.bordered)
                        }.font(.system(size: 13)).padding(.vertical, 8)
                    } else {
                        accountList(snapshot)
                    }
                    if snapshot.accounts.count == 1 {
                        Button(action: model.addAccount) { Label("Add second account…", systemImage: "plus") }
                            .buttonStyle(.borderless).font(.system(size: 13)).disabled(model.isBusy)
                    }
                    if snapshot.handoff?.phase == "preparing" && !model.isBusy {
                        VStack(alignment: .leading, spacing: 8) {
                            Text("The switch didn’t finish").font(.system(size: 13, weight: .medium))
                            Button("Return to \(sourceName(snapshot))", action: model.recoverHandoff).buttonStyle(.bordered)
                        }
                    } else if model.desktopPermissionNeeded {
                        HStack(alignment: .center, spacing: 12) {
                            Text("Allow access to read Claude usage").font(.system(size: 12)).foregroundStyle(.secondary)
                            Spacer(minLength: 0)
                            Button("Allow…", action: model.enableDesktopAccess).buttonStyle(.bordered)
                        }
                    } else if snapshot.connectedCount >= 2 {
                        HStack {
                            Text("Switch at usage limit").font(.system(size: 13))
                            Spacer()
                            Toggle("Switch at usage limit", isOn: Binding(
                                get: { snapshot.automaticSwitching && model.desktopVerified },
                                set: model.automatic))
                                .labelsHidden().toggleStyle(.switch).controlSize(.small)
                                .disabled(model.isBusy || !model.desktopVerified)
                        }
                        .help(model.desktopVerified ? "Waits for the open local conversation to finish its turn before switching" : "Complete one switch below to enable automatic switching")
                        if snapshot.automaticSwitchingPaused == true && !snapshot.automaticSwitching {
                            Text("Paused after failed switches. It turns back on after your next successful switch to an account with usage left.")
                                .font(.system(size: 11)).foregroundStyle(.secondary)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                    }
                    if model.isBusy, let status = model.handoffStatus {
                        HStack(spacing: 8) {
                            ProgressView().controlSize(.small)
                            Text(status).font(.system(size: 12)).foregroundStyle(.secondary)
                            Spacer(minLength: 0)
                            if model.canCancelHandoff {
                                Button("Cancel", action: model.cancelHandoff).buttonStyle(.borderless).font(.system(size: 12))
                            }
                        }.frame(minHeight: 28)
                    } else if let target = model.nextDesktopAccount, model.currentDesktopAccount?.isReady == true, !model.desktopPermissionNeeded {
                        VStack(alignment: .leading, spacing: 8) {
                            if !model.desktopVerified {
                                Text("Your first switch enables automation").font(.system(size: 12)).foregroundStyle(.secondary)
                            }
                            Button(action: model.firstDesktopHandoff) {
                                Text("Switch to \(target.label)").frame(maxWidth: .infinity, minHeight: 20)
                            }
                            .font(.system(size: 13, weight: .medium))
                            .buttonStyle(.bordered).buttonBorderShape(.roundedRectangle(radius: 6))
                            .controlSize(.regular).disabled(model.isBusy || HandoffGate.blockedByUnvalidatedClaude(snapshot,
                                source: model.currentDesktopAccount?.id ?? "", target: target.id))
                            .help("Move the conversation on screen from \(model.currentDesktopAccount?.label ?? "the current account") to \(target.label), then its other idle conversations")
                            if let title = model.currentDesktopAccount?.selectedTitle {
                                // A switch moves the conversation in front; name it before you click.
                                Text("Moves “\(title)”")
                                    .font(.system(size: 11)).foregroundStyle(.secondary)
                                    .lineLimit(1).truncationMode(.middle)
                            }
                            if let hold = model.holdReason {
                                Text(hold)
                                    .font(.system(size: 11)).foregroundStyle(.secondary)
                                    .fixedSize(horizontal: false, vertical: true)
                            }
                        }
                    }
                    if let issue = snapshot.desktopVersionIssue {
                        HStack(alignment: .top, spacing: 8) {
                            Image(systemName: "exclamationmark.triangle.fill").foregroundStyle(.orange)
                            Text(issue).fixedSize(horizontal: false, vertical: true)
                        }
                        .font(.system(size: 12)).foregroundStyle(.primary)
                        .accessibilityElement(children: .combine)
                    }
                    if let error = model.error {
                        HStack(alignment: .top, spacing: 8) {
                            Image(systemName: "exclamationmark.triangle.fill").foregroundStyle(.orange)
                            Text(error).fixedSize(horizontal: false, vertical: true)
                        }
                        .font(.system(size: 12)).foregroundStyle(.primary)
                        .accessibilityElement(children: .combine)
                    }
                    if let notice = model.notice {
                        HStack(alignment: .top, spacing: 8) {
                            Image(systemName: "info.circle").foregroundStyle(.secondary)
                            Text(notice).fixedSize(horizontal: false, vertical: true)
                        }
                        .font(.system(size: 12)).foregroundStyle(.secondary)
                        .accessibilityElement(children: .combine)
                    }
                }
                .padding(.horizontal, 16).padding(.top, 12).padding(.bottom, 8)
            } else {
                HStack(spacing: 8) {
                    if model.error == nil { ProgressView().controlSize(.small) }
                    Text(model.error ?? "Reading Claude accounts…").font(.system(size: 13)).foregroundStyle(.secondary)
                    if model.error != nil { Button("Retry", action: model.refresh).buttonStyle(.borderless) }
                }.padding(16)
            }

            HStack {
                if let toast = model.toast, model.error == nil {
                    Text(toast).font(.system(size: 12)).foregroundStyle(.secondary).lineLimit(1).help(toast)
                } else if model.isPreview {
                    Text("Sample data").font(.system(size: 12)).foregroundStyle(.secondary)
                } else {
                    Button("Open Claude", action: model.chooseProject)
                        .buttonStyle(.borderless).font(.system(size: 12))
                        .keyboardShortcut("o", modifiers: .command).disabled(model.isBusy)
                }
                Spacer(minLength: 8)
                HStack(spacing: 0) {
                    Button(action: model.refresh) {
                        Group {
                            if model.isRefreshing { ProgressView().controlSize(.mini) }
                            else { Image(systemName: "arrow.clockwise") }
                        }
                        .frame(width: 28, height: 28).contentShape(Rectangle())
                    }
                    .buttonStyle(.borderless).font(.system(size: 12)).foregroundStyle(.secondary)
                    .accessibilityLabel("Refresh Claude usage").help("Read the latest usage controls in your Claude windows")
                    .keyboardShortcut("r", modifiers: .command).disabled(model.isBusy || model.isRefreshing)
                    Menu {
                        Button("Settings…") { model.closePopover?(); model.showPreferences?() }.keyboardShortcut(",", modifiers: .command)
                        Button("Add account…", action: model.addAccount)
                        Divider()
                        Button("Quit Relay") { NSApp.terminate(nil) }.keyboardShortcut("q", modifiers: .command)
                    } label: {
                        Image(systemName: "gearshape").font(.system(size: 12)).foregroundStyle(.secondary)
                            .frame(width: 28, height: 28).contentShape(Rectangle())
                    }
                    .menuStyle(.borderlessButton).menuIndicator(.hidden).fixedSize()
                    .accessibilityLabel("Relay settings")
                }
                // The glyphs sit inside 28 pt hit areas; pull the group out so the gear's
                // right edge lines up with the reset text and the switch button above.
                .padding(.trailing, -7)
            }
            .frame(height: 28).padding(.horizontal, 16).padding(.bottom, 8)
        }
        .frame(width: 352)
        .background(PopoverMaterial())
    }

    @ViewBuilder private func accountList(_ snapshot: Snapshot) -> some View {
        let plansDiffer = Set(snapshot.accounts.map(\.planName)).count > 1
        if snapshot.accounts.count > 3 {
            ScrollView { rows(snapshot, showPlans: plansDiffer) }.frame(maxHeight: 320)
        } else {
            rows(snapshot, showPlans: plansDiffer)
        }
    }

    private func rows(_ snapshot: Snapshot, showPlans: Bool) -> some View {
        VStack(spacing: 12) {
            ForEach(snapshot.accounts) { account in
                CompactAccountRow(account: account, usage: snapshot.usage[account.id],
                    current: model.currentDesktopAccount?.id == account.id, showPlan: showPlans,
                    preferred: snapshot.preferredAccountId == account.id, now: model.now,
                    open: { model.launchLogin(account.id) }, prefer: { model.select(account) },
                    rename: { model.rename(account) }, remove: { model.remove(account) },
                    reloadHistory: { model.reloadHistory(account) },
                    switchHere: { model.moveConversation(to: account) },
                    canMoveAll: account.isReady && snapshot.accounts.contains { $0.id != account.id && $0.desktopProfileDir != nil }
                        && !snapshot.accounts.contains { $0.id != account.id &&
                            HandoffGate.blockedByUnvalidatedClaude(snapshot, source: $0.id, target: account.id) },
                    moveAll: { model.moveAll(to: account) },
                    reviewContinuity: { model.closePopover?(); model.showPreferences?() })
                    .disabled(model.isBusy)
            }
        }
    }

    private func sourceName(_ snapshot: Snapshot) -> String {
        snapshot.accounts.first(where: { $0.id == snapshot.handoff?.source })?.label ?? "the original account"
    }
}

private struct CompactAccountRow: View {
    var account: Account
    var usage: Usage?
    var current: Bool
    var showPlan: Bool
    var preferred: Bool
    var now: Date
    var open: () -> Void
    var prefer: () -> Void
    var rename: () -> Void
    var remove: () -> Void
    var reloadHistory: () -> Void
    var switchHere: () -> Void
    var canMoveAll: Bool
    var moveAll: () -> Void
    var reviewContinuity: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack(spacing: 0) {
                HStack(alignment: .firstTextBaseline, spacing: 6) {
                    Text(account.label).font(.system(size: 13, weight: .semibold)).lineLimit(1)
                    if current && account.isReady { Text("In use").font(.system(size: 12)).foregroundStyle(.secondary).fixedSize() }
                    else if showPlan && (account.plan != nil || account.subscriptionType != nil) { Text(account.planName).font(.system(size: 12)).foregroundStyle(.secondary).fixedSize() }
                }
                Spacer(minLength: 8)
                if account.isReady {
                    Button(action: open) {
                        Text("Open").font(.system(size: 12)).padding(.horizontal, 8)
                            .frame(height: 28).contentShape(Rectangle())
                    }
                    .buttonStyle(.borderless)
                    .accessibilityLabel("Open \(account.label)")
                    .help("Open this Claude account")
                }
                Menu {
                    if let email = account.email { Text(email) }
                    if let count = account.historySessionCount { Text("\(count) saved Code sessions") }
                    if account.isReady && !current { Button("Move current conversation here…", action: switchHere) }
                    if canMoveAll {
                        Button("Move all conversations here…", action: moveAll)
                            .help("Hand every idle conversation in your other accounts to this one. Conversations with running work stay where they are.")
                    }
                    if account.historyPendingReload == true {
                        Button("Reload shared history…", action: reloadHistory)
                            .help("Reopen this account to load new history. Claude will ask before stopping active work.")
                    }
                    Button(preferred ? "Opens by default ✓" : "Open by default", action: prefer)
                    Button("Rename…", action: rename)
                    Divider()
                    Button("Remove from Relay…", role: .destructive, action: remove)
                } label: {
                    Image(systemName: "ellipsis").font(.system(size: 12)).foregroundStyle(.secondary)
                        .frame(width: 28, height: 28).contentShape(Rectangle())
                }
                .menuStyle(.borderlessButton).menuIndicator(.hidden).fixedSize()
                .accessibilityLabel("\(account.label) options")
            }
            // Pull the 28 pt hit areas past the margin so the ellipsis glyph shares the
            // right edge with the reset times below it.
            .padding(.trailing, -7)
            if account.isReady {
                UsageLine(label: "5h", spokenLabel: "5 hours", window: usage?.shown("five_hour"),
                          listed: usage?.lists("five_hour") ?? true, unlisted: "No 5-hour limit", usage: usage, now: now)
                UsageLine(label: "7d", spokenLabel: "7 days", window: usage?.shown("seven_day"),
                          listed: usage?.lists("seven_day") ?? true, unlisted: "No weekly limit", usage: usage, now: now)
            } else if !(account.continuityIssues ?? []).isEmpty {
                Text("Shared memory needs review").font(.system(size: 12)).foregroundStyle(.secondary)
                Button("Review…", action: reviewContinuity).buttonStyle(.bordered)
            } else {
                Text(account.desktopIsolationError == true ? "Claude needs reopening in its separate profile" :
                    account.duplicateOf != nil ? "This subscription is already connected" : account.authError ?? "Sign in to this account")
                    .font(.system(size: 12)).foregroundStyle(.secondary)
                Button(account.desktopIsolationError == true ? "Reopen Claude…" : "Sign in…", action: open).buttonStyle(.bordered)
            }
        }
        .padding(.vertical, 4)
        .help([account.email, usage?.freshness(at: now)].compactMap { $0 }.joined(separator: "\n"))
        .accessibilityElement(children: .contain)
    }
}

private struct UsageLine: View {
    var label: String
    var spokenLabel: String
    var window: UsageWindow?
    /// False when Claude's Usage dialog doesn't list this limit for the account at all.
    var listed: Bool
    var unlisted: String
    var usage: Usage?
    var now: Date

    private var value: Double? { listed ? window?.current(at: now) : nil }
    private var stale: Bool { usage?.isStale(at: now) == true || window?.isOld(at: now) == true }
    private var reset: String {
        guard listed else { return unlisted }
        guard let window else { return "Not reported" }
        guard window.current(at: now) != nil else { return "Awaiting report" }
        guard window.resetsAt != nil else { return window.readAgo(at: now) ?? "" }
        return window.resetLabel(at: now).replacingOccurrences(of: "Resets in ", with: "Resets ")
    }
    private var help: String {
        guard listed else { return "Claude’s Usage panel lists no such limit for this account" }
        guard let window else { return "Claude hasn’t reported this usage window" }
        return [window.resetLabel(at: now), window.readAgo(at: now).map { $0 + " from Claude’s Usage panel" }]
            .compactMap { $0 }.joined(separator: "\n")
    }

    var body: some View {
        HStack(spacing: 8) {
            Text(label).foregroundStyle(.secondary).frame(width: 20, alignment: .leading)
            GeometryReader { geometry in
                ZStack(alignment: .leading) {
                    Rectangle().fill(.primary.opacity(0.09))
                    Rectangle().fill((value ?? 0) >= 90 ? Color.orange : Color.primary.opacity(stale ? 0.32 : 0.56))
                        .scaleEffect(x: (value ?? 0) / 100, anchor: .leading)
                }.clipShape(RoundedRectangle(cornerRadius: 2))
                    .frame(width: geometry.size.width, height: 4)
            }.frame(height: 4)
            Text(value.map { "\(Int(floor($0)))%" } ?? "—")
                .fontWeight(.medium).monospacedDigit().foregroundStyle(stale ? Color.secondary : Color.primary)
                .frame(width: 36, alignment: .trailing)
            Text(reset).font(.system(size: 12)).foregroundStyle(.secondary)
                .frame(width: 132, alignment: .trailing).lineLimit(1).minimumScaleFactor(0.95)
        }
        .font(.system(size: 12)).frame(height: 18)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(spokenLabel)
        .accessibilityValue(value.map { "\(Int(floor($0))) percent used." + (reset.isEmpty ? "" : " \(reset).") + (stale ? " Older report." : "") }
                            ?? (listed ? "Usage not reported" : unlisted))
        .help(help)
    }
}

private struct PopoverMaterial: NSViewRepresentable {
    func makeNSView(context: Context) -> NSVisualEffectView {
        let view = NSVisualEffectView()
        view.material = .popover
        view.blendingMode = .behindWindow
        view.state = .active
        return view
    }
    func updateNSView(_ nsView: NSVisualEffectView, context: Context) {}
}
