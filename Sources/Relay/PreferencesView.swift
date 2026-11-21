import AppKit
import ServiceManagement
import SwiftUI
import RelayCore

struct PreferencesView: View {
    @ObservedObject var model: AppModel
    @State private var startAtLogin = SMAppService.mainApp.status == .enabled
    @State private var showsTools = false

    var body: some View {
        Form {
            // Errors lead the form: at the bottom they scroll out of sight on a fixed-height window.
            if let error = model.error {
                Section {
                    Label {
                        Text(error).fixedSize(horizontal: false, vertical: true)
                    } icon: {
                        Image(systemName: "exclamationmark.triangle.fill").foregroundStyle(.orange)
                    }
                    .font(.system(size: 12)).foregroundStyle(.primary)
                    .accessibilityElement(children: .combine)
                }
            }
            Section("General") {
                Toggle("Start Relay at login", isOn: $startAtLogin)
                    .onChange(of: startAtLogin) { _, enabled in
                        guard enabled != (SMAppService.mainApp.status == .enabled) else { return }
                        do {
                            if enabled { try SMAppService.mainApp.register() }
                            else { try SMAppService.mainApp.unregister() }
                        } catch {
                            model.error = "macOS couldn’t change login items. Try Relay in System Settings."
                            startAtLogin = SMAppService.mainApp.status == .enabled
                        }
                    }
                Toggle("Switch at usage limit", isOn: Binding(
                    get: { model.snapshot?.automaticSwitching == true && model.desktopVerified },
                    set: model.automatic)).disabled(!model.desktopVerified)
                if !model.desktopVerified {
                    Text("Make one switch from the menu bar to enable automatic switching.")
                        .font(.system(size: 12)).foregroundStyle(.secondary)
                }
            }
            Section {
                LabeledContent("Local memory", value: (model.snapshot?.accounts.contains { !($0.continuityIssues ?? []).isEmpty } == true) ? "Needs review" : "Shared across accounts")
            } header: { Text("Workspace") } footer: {
                if let count = model.snapshot?.desktop?.sharedProjectMemoryCount {
                    Text("\(count) project memory folders, plus instructions and agent memory.")
                        .font(.system(size: 12)).foregroundStyle(.secondary)
                }
            }
            Section {
                if let issue = model.snapshot?.sharedTools?.issue {
                    Text(issue).font(.system(size: 12)).foregroundStyle(.orange)
                        .fixedSize(horizontal: false, vertical: true)
                }
                LabeledContent("Shared tools") {
                    Text("\(model.snapshot?.sharedTools?.tools.filter(\.enabled).count ?? 0)")
                        .foregroundStyle(.secondary).monospacedDigit()
                    Menu("Sync from…") {
                        ForEach(model.snapshot?.accounts ?? []) { account in
                            Button(account.label) { model.syncSharedTools(from: account.id) }
                        }
                    }.fixedSize()
                }
                if let shared = model.snapshot?.sharedTools, !shared.tools.isEmpty {
                    DisclosureGroup(isExpanded: $showsTools) {
                        ForEach(shared.tools) { tool in
                            Toggle(isOn: Binding(get: { tool.enabled }, set: { model.setSharedTool(tool, enabled: $0) })) {
                                VStack(alignment: .leading, spacing: 3) {
                                    Text(tool.label)
                                    if !tool.conflictAccountIds.isEmpty {
                                        Text("An account has its own configuration")
                                            .font(.system(size: 11)).foregroundStyle(.secondary)
                                    } else if tool.enabled && tool.configuredAccountIds.count != shared.accountCount {
                                        Text("Configured in \(tool.configuredAccountIds.count) of \(shared.accountCount) accounts")
                                            .font(.system(size: 11)).foregroundStyle(.secondary)
                                    }
                                }
                            }
                            .accessibilityLabel(tool.label)
                            .accessibilityIdentifier("shared-tool-" + tool.id)
                            .accessibilityHint(tool.conflictAccountIds.isEmpty
                                ? "Configured in \(tool.configuredAccountIds.count) of \(shared.accountCount) accounts"
                                : "An account has its own configuration")
                            .padding(.vertical, 3)
                        }
                    } label: {
                        Text("Manage tools")
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .contentShape(Rectangle())
                            .onTapGesture { showsTools.toggle() }
                    }
                }
            } header: { Text("Tools") } footer: {
                Text("Aside keeps your browser tabs. Other tools may need a provider sign-in.")
                    .font(.system(size: 12)).foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            Section {
                Toggle("Connect new Code sessions", isOn: Binding(
                    get: { model.snapshot?.remoteAccess?.enabled == true }, set: model.remoteAccess))
            } header: { Text("Remote Control") } footer: {
                Text("Use the conversation’s account in Claude on your phone.")
                    .font(.system(size: 12)).foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            Section("Accounts") {
                ForEach(model.snapshot?.accounts ?? []) { account in
                    HStack {
                        VStack(alignment: .leading, spacing: 4) {
                            Text(account.label).fontWeight(.medium)
                            Text(account.email ?? (account.loggedIn ? "Connected" : "Sign-in needed")).font(.system(size: 12))
                                .foregroundStyle(.secondary).textSelection(.enabled)
                            if let issues = account.continuityIssues, !issues.isEmpty {
                                Text("Shared folders need review: " + issues.joined(separator: ", "))
                                    .font(.system(size: 12)).foregroundStyle(.orange)
                            }
                            if let issue = account.toolSetupIssue ?? account.remoteSetupIssue {
                                Text(issue).font(.system(size: 12)).foregroundStyle(.orange)
                                    .fixedSize(horizontal: false, vertical: true)
                            }
                        }
                        Spacer()
                        Menu {
                            Button("Rename…") { model.rename(account) }
                            Button("Reconnect…") { model.launchLogin(account.id) }
                            Button("Remove from Relay…", role: .destructive) { model.remove(account) }
                        } label: {
                            Image(systemName: "ellipsis").font(.system(size: 12)).foregroundStyle(.secondary)
                                .frame(width: 28, height: 28).contentShape(Rectangle())
                        }
                        .menuStyle(.borderlessButton).menuIndicator(.hidden).fixedSize()
                        .accessibilityLabel("\(account.label) options")
                        .padding(.trailing, -7)
                    }.padding(.vertical, 4)
                }
                Button("Add account…", action: model.addAccount)
            }
            Section("Claude Desktop") {
                HStack {
                    Text("Desktop access")
                    Spacer()
                    if DesktopAccess.isTrusted {
                        Label("Allowed", systemImage: "checkmark").foregroundStyle(.secondary)
                    } else {
                        Button("Allow…", action: model.enableDesktopAccess)
                    }
                }
                Text("Relay waits for the current turn and running tools to finish before switching accounts.")
                    .font(.system(size: 12)).foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            Section {
                HStack {
                    Text("Terminal command")
                    Spacer()
                    Button("Install…", action: model.installCommand)
                }
            } header: { Text("Optional") } footer: {
                Text("Terminal accounts sign in separately from the desktop app.").font(.system(size: 12))
            }
        }
        .formStyle(.grouped)
        .frame(width: 480, height: 520)
        .disabled(model.isBusy)
    }
}
