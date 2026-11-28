import AppKit
import RelayHostKit
import SwiftUI

// MARK: What every sheet shares

/// A title and what the sheet is for, its content, and one row of actions.
private struct SheetLayout<Content: View, Actions: View>: View {
    let title: String
    let subtitle: String?
    var width: CGFloat = 460
    @ViewBuilder let content: Content
    @ViewBuilder let actions: Actions

    var body: some View {
        VStack(alignment: .leading, spacing: 20) {
            VStack(alignment: .leading, spacing: 6) {
                Text(title).font(Theme.title).foregroundStyle(Theme.primary)
                if let subtitle {
                    Text(subtitle)
                        .font(Theme.control)
                        .foregroundStyle(Theme.secondary)
                        .lineSpacing(2)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            content
            HStack(spacing: 8) { actions }
                .padding(.top, 4)
        }
        .padding(24)
        .frame(width: width, alignment: .leading)
    }
}

/// A labelled field on a faint well, with a soft accent ring while it has focus.
private struct Field: View {
    let label: String
    let prompt: String
    @Binding var text: String
    var secure = false
    var mono = false
    var note: String?
    @FocusState private var focused: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(label).font(Theme.meta).foregroundStyle(Theme.secondary)
            Group {
                if secure {
                    SecureField("", text: $text, prompt: Text(prompt))
                } else {
                    TextField("", text: $text, prompt: Text(prompt))
                }
            }
            .textFieldStyle(.plain)
            .font(mono ? .system(size: 13, design: .monospaced) : Theme.control)
            .focused($focused)
            .padding(.horizontal, 10)
            .frame(height: 32)
            .background(RoundedRectangle(cornerRadius: Theme.radiusRow, style: .continuous).fill(Theme.primary.opacity(0.06)))
            .overlay(RoundedRectangle(cornerRadius: Theme.radiusRow, style: .continuous)
                .strokeBorder(Color.accentColor.opacity(focused ? 0.55 : 0), lineWidth: 1))
            .animation(Theme.quick, value: focused)
            .accessibilityLabel(label)
            if let note {
                Text(note).font(Theme.small).foregroundStyle(Theme.muted)
            }
        }
    }
}

/// A command to run somewhere else, with a button that copies it.
private struct CommandChip: View {
    let command: String
    @State private var copied = false

    var body: some View {
        HStack(spacing: 10) {
            Text(command)
                .font(.system(size: 12, design: .monospaced))
                .foregroundStyle(Theme.primary)
                .textSelection(.enabled)
                .lineLimit(1)
            Spacer(minLength: 8)
            Button(action: copy) {
                Image(systemName: copied ? "checkmark" : "doc.on.doc")
                    .font(.system(size: 11, weight: .medium))
                    .foregroundStyle(Theme.secondary)
                    .contentTransition(.symbolEffect(.replace))
                    .frame(width: 24, height: 24)
                    .contentShape(Rectangle())
            }
            .buttonStyle(PressStyle())
            .help(copied ? "Copied" : "Copy the command")
            .accessibilityLabel("Copy the command")
        }
        .padding(.leading, 12)
        .padding(.trailing, 6)
        .frame(height: 36)
        .background(RoundedRectangle(cornerRadius: Theme.radiusRow, style: .continuous).fill(Theme.primary.opacity(0.06)))
    }

    private func copy() {
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(command, forType: .string)
        withAnimation(Theme.quick) { copied = true }
        Task {
            try? await Task.sleep(for: .seconds(1.6))
            withAnimation(Theme.quick) { copied = false }
        }
    }
}

private struct ProblemText: View {
    let text: String

    var body: some View {
        Text(text)
            .font(Theme.meta)
            .foregroundStyle(Theme.problem)
            .fixedSize(horizontal: false, vertical: true)
            .textSelection(.enabled)
    }
}

// MARK: Pairing

struct PairingView: View {
    let model: AppModel
    @Environment(\.dismiss) private var dismiss
    @State private var host = ""
    @State private var token = ""
    @State private var pairing = false
    @State private var error: String?

    var body: some View {
        SheetLayout(title: "Connect to your Mac mini",
                    subtitle: "Relay Host on the mini keeps your Claude accounts and serves your folders. Pair this Mac with it once; the token stays in this Mac's Keychain.") {
            VStack(alignment: .leading, spacing: 16) {
                VStack(alignment: .leading, spacing: 6) {
                    Text("On the mini, run").font(Theme.meta).foregroundStyle(Theme.secondary)
                    CommandChip(command: "python3 -m Host pair macbook")
                }
                Field(label: "Host", prompt: "https://charless-mac-mini-m6.tailnet.ts.net", text: $host)
                Field(label: "Token", prompt: "Paste the token it printed", text: $token, secure: true, mono: true)
                if let error { ProblemText(text: error) }
            }
        } actions: {
            if pairing { ProgressView().controlSize(.small) }
            Spacer()
            Button("Cancel", role: .cancel) { dismiss() }
                .buttonStyle(PillButtonStyle())
                .keyboardShortcut(.cancelAction)
            Button("Pair", action: pair)
                .buttonStyle(PillButtonStyle(prominent: true))
                .keyboardShortcut(.defaultAction)
                .disabled(pairing || host.isEmpty || token.isEmpty)
        }
        .onAppear { host = model.hostURL?.absoluteString ?? "" }
        // Paired some other way meanwhile, as a development build does from its environment.
        .onChange(of: model.hostURL) { _, paired in
            if paired != nil { dismiss() }
        }
    }

    private func pair() {
        pairing = true
        error = nil
        Task {
            do {
                try await model.pair(host: host, token: token)
                dismiss()
            } catch {
                self.error = error.localizedDescription
            }
            pairing = false
        }
    }
}

// MARK: A new account, or an account's sign-in again

/// Adds an account on the mini, as a plan, and signs it in: the mini picks its ID and runs claude auth login, and you
/// open its page here. With `again`, a plan's ID, it signs that account in again instead, as when it's signed out or
/// its sign-in runs out. Whatever goes wrong, every try after the first signs in the plan it made, or signs in again,
/// with a new link: it never makes another.
struct AddPlanView: View {
    let store: HostStore
    let again: String?
    @Environment(\.dismiss) private var dismiss
    @Environment(\.openURL) private var openURL
    @State private var label = ""
    /// The plan this sheet signs in, and its sign-in once started: every try after the first signs in that plan.
    @State private var flow: PlanSignInFlow
    @State private var code = ""
    @State private var working = false
    @State private var error: String?

    init(store: HostStore, again: String? = nil) {
        self.store = store
        self.again = again
        _flow = State(initialValue: PlanSignInFlow(store: store, again: again))
    }

    var body: some View {
        SheetLayout(title: title, subtitle: subtitle) {
            VStack(alignment: .leading, spacing: 16) {
                if let page = flow.started?.signin.url {
                    Button {
                        if let url = URL(string: page) { openURL(url) }
                    } label: {
                        Label("Open the Sign-In Page", systemImage: "arrow.up.right")
                            .labelStyle(.titleAndIcon)
                    }
                    .buttonStyle(PillButtonStyle(prominent: true))
                    .help(page)
                    Field(label: "Code", prompt: "Paste the code the page shows", text: $code, mono: true)
                } else if again == nil {
                    Field(label: "Name", prompt: "work", text: $label)
                }
                if let error { ProblemText(text: error) }
            }
        } actions: {
            if working { ProgressView().controlSize(.small) }
            Spacer()
            Button("Cancel", role: .cancel) { dismiss() }
                .buttonStyle(PillButtonStyle())
                .keyboardShortcut(.cancelAction)
            if flow.started != nil {
                // A link that ended, or a code typed wrong, needs a new link for the same plan.
                Button("Sign In Again") { run { try await start() } }
                    .buttonStyle(PillButtonStyle())
                    .disabled(working)
            }
            Button(flow.started == nil ? "Start Sign-In" : "Finish") {
                run {
                    if let plan = flow.started?.plan.id {
                        try await store.submitSignInCode(code.trimmingCharacters(in: .whitespacesAndNewlines), plan: plan)
                        dismiss()
                    } else {
                        try await start()
                    }
                }
            }
            .buttonStyle(PillButtonStyle(prominent: flow.started == nil))
            .keyboardShortcut(.defaultAction)
            .disabled(working || (flow.started == nil ? name.isEmpty : code.isEmpty))
        }
        .animation(Theme.spring, value: flow.started)
        .onAppear {
            if let plan = flow.plan { label = plan.label }  // a plan signed in again keeps its name
        }
    }

    private var title: String {
        if flow.started != nil { return "Sign in to \(displayName)" }
        return again == nil ? "Add an account" : "Sign in to \(displayName) again"
    }

    private var subtitle: String {
        if flow.started != nil { return "Sign in with its Claude account, then paste the code the page shows." }
        if again != nil { return "Sign in with its Claude account again. It keeps its name and its place." }
        return "Name it, then sign in with its Claude account."
    }

    private var name: String { label.trimmingCharacters(in: .whitespaces) }

    private var displayName: String { flow.plan?.displayName ?? name }

    /// Starts the sign-in, or starts it again with a new link, for the plan this sheet signs in (PlanSignInFlow).
    private func start() async throws {
        try await flow.start(label: name)
        code = ""
    }

    private func run(_ step: @escaping () async throws -> Void) {
        working = true
        error = nil
        Task {
            do {
                try await step()
            } catch {
                self.error = error.localizedDescription
            }
            working = false
        }
    }
}

// MARK: Host checks

/// The mini's own health checks. Only what's wrong gets colour.
struct HostChecksView: View {
    let store: HostStore
    @Environment(\.dismiss) private var dismiss
    @State private var report: DoctorReport?
    @State private var error: String?
    @State private var checking = false

    var body: some View {
        SheetLayout(title: "Host checks", subtitle: version) {
            VStack(alignment: .leading, spacing: 0) {
                if let report {
                    ForEach(Array(report.checks.enumerated()), id: \.offset) { _, check in
                        HStack(alignment: .firstTextBaseline, spacing: 10) {
                            Image(systemName: check.ok ? "checkmark" : "exclamationmark.triangle.fill")
                                .font(.system(size: 11, weight: .semibold))
                                .foregroundStyle(check.ok ? Theme.muted : Theme.signal)
                                .frame(width: 16)
                                .centeredOnCapHeight(of: 13)
                            VStack(alignment: .leading, spacing: 2) {
                                Text(check.name).font(Theme.control).foregroundStyle(Theme.primary)
                                if let detail = check.detail {
                                    Text(detail)
                                        .font(Theme.meta)
                                        .foregroundStyle(check.ok ? Theme.muted : Theme.secondary)
                                        .fixedSize(horizontal: false, vertical: true)
                                        .textSelection(.enabled)
                                }
                            }
                        }
                        .padding(.vertical, 7)
                        .accessibilityElement(children: .combine)
                        .accessibilityValue(check.ok ? "Passed" : "Needs attention")
                    }
                } else if let error {
                    ProblemText(text: error)
                } else {
                    ProgressView().controlSize(.small)
                }
            }
        } actions: {
            if checking { ProgressView().controlSize(.small) }
            Spacer()
            Button("Check Again") { Task { await load() } }
                .buttonStyle(PillButtonStyle())
                .disabled(checking)
            Button("Done") { dismiss() }
                .buttonStyle(PillButtonStyle(prominent: true))
                .keyboardShortcut(.defaultAction)
        }
        .task { await load() }
    }

    private var version: String? {
        store.host.map { "Relay Host API \($0.version)" + ($0.claudeVersion.map { " · Claude Code \($0)" } ?? "") }
    }

    private func load() async {
        checking = true
        error = nil
        do {
            report = try await store.doctor()
        } catch {
            self.error = "Couldn't run the checks. \(error.localizedDescription)"
        }
        checking = false
    }
}

// MARK: Settings

struct SettingsView: View {
    let model: AppModel
    @Environment(\.openWindow) private var openWindow

    var body: some View {
        Form {
            Section {
                LabeledContent("Host") {
                    Text(model.hostURL?.absoluteString ?? "Not paired").textSelection(.enabled)
                }
                if let host = model.store?.host {
                    LabeledContent("Relay Host") {
                        Text("API \(host.version)" + (host.claudeVersion.map { " · Claude Code \($0)" } ?? ""))
                    }
                }
            }
            Section {
                HStack {
                    Button("Pair Again…", action: openPairing)
                    Spacer()
                    Button("Forget Token", role: .destructive) {
                        model.unpair()
                        openPairing()
                    }
                    // Only a pairing typed in has a token here: Relay Host keeps the mini's own.
                    .disabled(model.link?.source != .paired)
                    .help(model.link?.source == .local ? "Relay Host on this Mac keeps its token, so there's none here."
                          : "Removes this Mac's token from the Keychain and disconnects.")
                }
            }
        }
        .formStyle(.grouped)
        .frame(width: 460)
    }

    private func openPairing() {
        openWindow(id: PanelWindow.pairing)
        NSApp.activate()
    }
}
