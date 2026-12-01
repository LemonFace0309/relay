import AppKit
import RelayHostKit
import SwiftUI

/// Settings › Claude: Claude as each account, opened as the one in use, so changing account never means signing out
/// of Claude.
struct ClaudeSettings: View {
    let model: AppModel
    private var apps: ClaudeApps { model.claudeApps }

    var body: some View {
        Form {
            Section {
                Toggle("Open Claude when you switch", isOn: Binding(get: { apps.isOn }, set: { apps.set($0) }))
                    .disabled(apps.claude == nil && !apps.isOn)
            } footer: {
                Text(intro).font(.system(size: 11.5)).foregroundStyle(.secondary)
            }
            if apps.isOn {
                accounts
                if apps.hasLauncher { launcher }
            }
            if let problem = apps.problem {
                Section {
                    Text(problem).font(.system(size: 12)).foregroundStyle(Theme.problem).textSelection(.enabled)
                }
            }
        }
        .formStyle(.grouped)
        .frame(height: ProcessInfo.processInfo.environment["RELAY_FOR_MAC_SETTINGS_HEIGHT"].flatMap { Double($0) } ?? 500)
        .onAppear { apps.lookForClaude() }
    }

    private var intro: String {
        guard apps.claude != nil else { return "Install the Claude app first, from claude.ai/download." }
        return "Each account gets its own copy of the Claude app, signed in once, so you never sign out to change "
            + "account. Switching opens the new account's Claude and quits the old one. Your own Claude app isn't "
            + "touched."
    }

    @ViewBuilder private var accounts: some View {
        if let store = model.store, store.isLoaded, !store.plans.isEmpty {
            Section {
                ForEach(store.plans) { plan in
                    ClaudeAccountRow(plan: plan, opened: apps.hasOpened(plan)) {
                        Task { await apps.open(plan) }
                    }
                }
            } header: {
                Text("Accounts on \(model.activeName)")
            } footer: {
                Text("Open each one once and sign in to Claude as that account. It stays signed in from then on.")
                    .font(.system(size: 11.5)).foregroundStyle(.secondary)
            }
        } else {
            Section {
                Text("Show a Mac in the menu bar to see its accounts here.")
                    .font(.system(size: 12)).foregroundStyle(.secondary)
            }
        }
    }

    private var launcher: some View {
        Section {
            HStack(spacing: 12) {
                Image(nsImage: NSWorkspace.shared.icon(forFile: apps.launcher.path))
                    .resizable()
                    .frame(width: 36, height: 36)
                    .accessibilityHidden(true)
                VStack(alignment: .leading, spacing: 2) {
                    Text("Claude · Relay").font(.system(size: 13))
                    Text("Opens Claude as the account in use, whichever it is, so one shortcut in Spotlight or "
                        + "Raycast always opens the right one.")
                        .font(.system(size: 11)).foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
                Spacer()
                Button("Show in Finder") { NSWorkspace.shared.activateFileViewerSelecting([apps.launcher]) }
            }
            .padding(.vertical, 2)
        } header: {
            Text("In Applications")
        }
    }
}

/// An account, and its Claude: "Work · ch•••@gmail.com · In use", with Open.
private struct ClaudeAccountRow: View {
    let plan: Plan
    let opened: Bool
    let open: () -> Void

    var body: some View {
        HStack(spacing: 10) {
            Circle().fill(plan.current ? Color.primary : .clear)
                .overlay(Circle().strokeBorder(Color.secondary, lineWidth: plan.current ? 0 : 1))
                .frame(width: 7, height: 7)
            VStack(alignment: .leading, spacing: 1) {
                Text(plan.displayName).font(.system(size: 13, weight: plan.current ? .medium : .regular))
                Text(line).font(.system(size: 11)).foregroundStyle(.secondary)
            }
            Spacer()
            Button("Open", action: open)
                .help(opened ? "Open Claude as \(plan.displayName)"
                      : "Open Claude as \(plan.displayName), then sign in as \(plan.emailMasked ?? "that account")")
                .accessibilityLabel("Open Claude as \(plan.displayName)")
        }
    }

    private var line: String {
        guard opened else {
            return ["Not opened yet", plan.emailMasked.map { "sign in as \($0)" }].compactMap { $0 }
                .joined(separator: " · ")
        }
        return [plan.emailMasked, plan.current ? "In use" : nil].compactMap { $0 }.joined(separator: " · ")
    }
}
