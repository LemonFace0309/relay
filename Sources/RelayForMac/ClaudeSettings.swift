import AppKit
import RelayHostKit
import SwiftUI

/// Settings › Claude app: Claude as each account, opened as the one in use, so changing account never means signing
/// out of Claude.
struct ClaudeSettings: View {
    let model: AppModel
    private var apps: ClaudeApps { model.claudeApps }

    var body: some View {
        PaneLayout {
            PaneTitle(title: "Claude app", subtitle: "A copy of Claude for each account, so switching never signs you out.")
        } content: {
            SettingsGroup {
                SettingRow(title: "Open Claude when you switch",
                           detail: apps.claude == nil ? "Install the Claude app first, from claude.ai/download" : nil,
                           warns: apps.claude == nil) {
                    RowSwitch(label: "Open Claude when you switch", isOn: Binding(get: { apps.isOn }, set: { apps.set($0) }))
                        .disabled(apps.claude == nil && !apps.isOn)
                }
            }
            if apps.isOn {
                accounts
                if apps.hasLauncher { launcher }
            }
            if let problem = apps.problem { ProblemText(text: problem) }
        }
        .onAppear { apps.lookForClaude() }
    }

    @ViewBuilder private var accounts: some View {
        if let store = model.store, store.isLoaded, !store.plans.isEmpty {
            SettingsGroup(title: "Accounts on \(model.activeHost?.isLocal == true ? "this Mac" : model.activeName)") {
                ForEach(store.plans) { plan in
                    ClaudeAccountRow(plan: plan, opened: apps.hasOpened(plan)) {
                        Task { await apps.open(plan) }
                    }
                }
            }
        } else {
            Text("Show a Mac in the menu bar to see its accounts here.")
                .font(.system(size: 12.5)).foregroundStyle(Theme.secondary)
        }
    }

    private var launcher: some View {
        SettingsGroup {
            HStack(spacing: 12) {
                Image(nsImage: NSWorkspace.shared.icon(forFile: apps.launcher.path))
                    .resizable()
                    .frame(width: 32, height: 32)
                    .accessibilityHidden(true)
                VStack(alignment: .leading, spacing: 2) {
                    Text("Claude · Relay").font(.system(size: 13)).foregroundStyle(Theme.primary)
                    Text("Opens the account in use. Give it your Spotlight or Raycast shortcut.")
                        .font(.system(size: 11.5)).foregroundStyle(Theme.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
                Spacer(minLength: 12)
                Button("Show in Finder") { NSWorkspace.shared.activateFileViewerSelecting([apps.launcher]) }
                    .buttonStyle(RowButtonStyle())
            }
            .padding(.vertical, 9)
        }
    }
}

/// An account, and its Claude: its dot, its name, whether its copy is signed in, and Open.
private struct ClaudeAccountRow: View {
    let plan: Plan
    let opened: Bool
    let open: () -> Void

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 0) {
            ZStack {
                Circle().strokeBorder(Theme.muted, lineWidth: 1).opacity(plan.current ? 0 : 1)
                if plan.current { Circle().fill(Theme.primary) }
            }
            .frame(width: 7, height: 7)
            .centeredOnCapHeight(of: 13)
            .frame(width: 20, alignment: .leading)
            .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 2) {
                Text(plan.displayName).font(.system(size: 13, weight: plan.current ? .medium : .regular))
                    .foregroundStyle(Theme.primary)
                Text(line).font(.system(size: 11.5)).foregroundStyle(Theme.secondary)
            }
            Spacer(minLength: 12)
            Button("Open", action: open)
                .buttonStyle(RowButtonStyle())
                .help(opened ? "Open Claude as \(plan.displayName)"
                      : "Open Claude as \(plan.displayName), then sign in as \(plan.emailMasked ?? "that account")")
                .accessibilityLabel("Open Claude as \(plan.displayName)")
        }
        .padding(.vertical, 8)
    }

    /// Who to sign in as, until its copy has been opened once.
    private var line: String {
        guard opened else { return plan.emailMasked.map { "Open once, and sign in as \($0)" } ?? "Open once, and sign in" }
        return [plan.emailMasked, plan.current ? "In use" : nil].compactMap { $0 }.joined(separator: " · ")
    }
}
