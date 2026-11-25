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
                    subtitle: "Your sessions run on the mini under Relay Host. Pair this Mac with it once; the token stays in this Mac's Keychain.") {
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
    }

    private func pair() {
        pairing = true
        error = nil
        Task {
            do {
                try await model.pair(host: host, token: token)
            } catch {
                self.error = error.localizedDescription
            }
            pairing = false
        }
    }
}

// MARK: A new session

/// Starts a session in one of the mini's folders: type to narrow, ↑ and ↓ to choose, Return to start.
struct NewSessionView: View {
    let store: HostStore
    let onStart: (Session) -> Void
    @Environment(\.dismiss) private var dismiss
    @State private var list: ProjectList?
    @State private var filter = ""
    @State private var highlighted: String?
    @State private var starting: String?
    @State private var error: String?
    @FocusState private var searching: Bool

    var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: 10) {
                Image(systemName: "magnifyingglass")
                    .font(.system(size: 14, weight: .medium))
                    .foregroundStyle(Theme.muted)
                TextField("", text: $filter, prompt: Text("Start a session in…"))
                    .textFieldStyle(.plain)
                    .font(.system(size: 16))
                    .focused($searching)
                    .onSubmit(startHighlighted)
                    .onKeyPress(.downArrow) { move(by: 1); return .handled }
                    .onKeyPress(.upArrow) { move(by: -1); return .handled }
                    .accessibilityLabel("Find a folder")
            }
            .padding(.horizontal, 18)
            .frame(height: 54)
            Rectangle().fill(Theme.hairline).frame(height: 1)
            results.frame(height: 300)
            Rectangle().fill(Theme.hairline).frame(height: 1)
            HStack(spacing: 8) {
                Text(footnote).font(Theme.small).foregroundStyle(Theme.muted).lineLimit(1)
                Spacer()
                if let error, list != nil {
                    Text(error).font(Theme.small).foregroundStyle(Theme.problem).lineLimit(1).help(error)
                }
                Button("Cancel", role: .cancel) { dismiss() }
                    .buttonStyle(PillButtonStyle())
                    .keyboardShortcut(.cancelAction)
                Button("Start Session", action: startHighlighted)
                    .buttonStyle(PillButtonStyle(prominent: true))
                    .disabled(highlighted == nil || starting != nil)
            }
            .padding(.horizontal, 14)
            .frame(height: 54)
        }
        .frame(width: 520)
        .onAppear { searching = true }
        .onChange(of: filter) { highlighted = projects.first?.path }
        .task {
            do {
                list = try await store.projects()
                highlighted = projects.first?.path
            } catch {
                self.error = "Couldn't list the mini's folders. \(error.localizedDescription)"
            }
        }
    }

    @ViewBuilder private var results: some View {
        if let error, list == nil {
            centred(error)
        } else if list == nil {
            ProgressView().controlSize(.small).frame(maxWidth: .infinity, maxHeight: .infinity)
        } else if projects.isEmpty {
            centred(filter.isEmpty ? "No folders on the mini yet." : "No folder matches “\(filter)”.")
        } else {
            ScrollViewReader { proxy in
                ScrollView {
                    VStack(spacing: 2) {
                        ForEach(projects) { project in
                            ProjectRow(project: project, sessions: sessions(in: project),
                                       highlighted: highlighted == project.path, starting: starting == project.path)
                                .id(project.path)
                                .onTapGesture {
                                    highlighted = project.path
                                    searching = true
                                }
                                .simultaneousGesture(TapGesture(count: 2).onEnded { start(project.path) })
                        }
                    }
                    .padding(8)
                }
                .scrollIndicators(.automatic)
                .onChange(of: highlighted) {
                    guard let highlighted else { return }
                    withAnimation(Theme.quick) { proxy.scrollTo(highlighted) }
                }
            }
        }
    }

    private func centred(_ text: String) -> some View {
        Text(text)
            .font(Theme.control)
            .foregroundStyle(Theme.muted)
            .multilineTextAlignment(.center)
            .padding(24)
            .frame(maxWidth: .infinity, maxHeight: .infinity)
    }

    private var projects: [Project] {
        let all = list?.projects ?? []
        return filter.isEmpty ? all : all.filter { $0.name.localizedCaseInsensitiveContains(filter) }
    }

    private var footnote: String {
        guard let root = list?.root else { return "" }
        return "Folders in " + root.replacing(/^\/Users\/[^\/]+/, with: "~")
    }

    private func sessions(in project: Project) -> Int {
        store.sessions.count { $0.cwd == project.path }
    }

    private func move(by step: Int) {
        guard !projects.isEmpty else { return }
        let index = projects.firstIndex { $0.path == highlighted } ?? -step
        highlighted = projects[min(max(index + step, 0), projects.count - 1)].path
    }

    private func startHighlighted() {
        if let highlighted { start(highlighted) }
    }

    private func start(_ path: String) {
        guard starting == nil else { return }
        starting = path
        error = nil
        Task {
            do {
                onStart(try await store.createSession(cwd: path))
                dismiss()
            } catch {
                self.error = "Couldn't start the session. \(error.localizedDescription)"
                starting = nil
            }
        }
    }
}

private struct ProjectRow: View {
    let project: Project
    let sessions: Int
    let highlighted: Bool
    let starting: Bool
    @State private var hovering = false

    var body: some View {
        HStack(spacing: 10) {
            Image(systemName: "folder")
                .font(.system(size: 13))
                .foregroundStyle(highlighted ? Theme.secondary : Theme.muted)
                .frame(width: 18)
            Text(project.name)
                .font(.system(size: 13, weight: .medium))
                .foregroundStyle(Theme.primary)
                .lineLimit(1)
            Spacer(minLength: 8)
            if starting {
                Spinner(size: 10)
            } else if sessions > 0 {
                Text(sessions == 1 ? "1 session" : "\(sessions) sessions")
                    .font(Theme.small)
                    .foregroundStyle(Theme.muted)
            }
        }
        .padding(.horizontal, 10)
        .frame(height: 34)
        .background(RoundedRectangle(cornerRadius: Theme.radiusRow, style: .continuous)
            .fill(Theme.primary.opacity(highlighted ? 0.1 : hovering ? 0.05 : 0)))
        .contentShape(Rectangle())
        .onHover { hovering = $0 }
        .animation(Theme.quick, value: hovering)
        .accessibilityElement(children: .combine)
        .accessibilityAddTraits(highlighted ? [.isButton, .isSelected] : .isButton)
        .help(project.path)
    }
}

// MARK: A new plan

/// Adds a plan on the mini and signs it in: the mini runs claude auth login, and you open its page here.
struct AddPlanView: View {
    let store: HostStore
    @Environment(\.dismiss) private var dismiss
    @Environment(\.openURL) private var openURL
    @State private var id = ""
    @State private var label = ""
    @State private var signIn: String?
    @State private var code = ""
    @State private var working = false
    @State private var error: String?

    var body: some View {
        SheetLayout(title: signIn == nil ? "Add a plan" : "Sign in to \(label)", subtitle: subtitle) {
            VStack(alignment: .leading, spacing: 16) {
                if let signIn {
                    Button {
                        if let url = URL(string: signIn) { openURL(url) }
                    } label: {
                        Label("Open the Sign-In Page", systemImage: "arrow.up.right")
                            .labelStyle(.titleAndIcon)
                    }
                    .buttonStyle(PillButtonStyle(prominent: true))
                    .help(signIn)
                    Field(label: "Code", prompt: "Paste the code the page shows", text: $code, mono: true)
                } else {
                    Field(label: "Name", prompt: "work", text: $label)
                    Field(label: "ID", prompt: suggestedID, text: $id, note: "A short ID for the mini's commands, such as \(suggestedID).")
                }
                if let error { ProblemText(text: error) }
            }
        } actions: {
            if working { ProgressView().controlSize(.small) }
            Spacer()
            Button("Cancel", role: .cancel) { dismiss() }
                .buttonStyle(PillButtonStyle())
                .keyboardShortcut(.cancelAction)
            Button(signIn == nil ? "Start Sign-In" : "Finish", action: next)
                .buttonStyle(PillButtonStyle(prominent: signIn == nil))
                .keyboardShortcut(.defaultAction)
                .disabled(working || (signIn == nil ? label.isEmpty : code.isEmpty))
        }
        .animation(Theme.spring, value: signIn)
    }

    private var subtitle: String {
        signIn == nil
            ? "The mini signs it in with claude auth login, under the Claude account you choose."
            : "Sign in with this plan's Claude account, then paste the code the page shows."
    }

    /// The first letter no plan uses yet.
    private var suggestedID: String {
        let taken = Set(store.plans.map(\.id))
        return "abcdefghijklmnopqrstuvwxyz".map(String.init).first { !taken.contains($0) } ?? "plan"
    }

    private func next() {
        working = true
        error = nil
        let planID = id.trimmingCharacters(in: .whitespaces).isEmpty ? suggestedID : id.trimmingCharacters(in: .whitespaces)
        Task {
            do {
                if signIn == nil {
                    signIn = try await store.addPlan(id: planID, label: label.trimmingCharacters(in: .whitespaces))
                    id = planID
                } else {
                    try await store.submitSignInCode(code.trimmingCharacters(in: .whitespacesAndNewlines), plan: planID)
                    dismiss()
                }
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
                    Button("Pair Again…") {
                        openWindow(id: "main")
                        model.showsPairing = true
                    }
                    Spacer()
                    Button("Forget Token", role: .destructive) { model.unpair() }
                        .disabled(model.store == nil)
                        .help("Removes this Mac's token from the Keychain and disconnects.")
                }
            }
        }
        .formStyle(.grouped)
        .frame(width: 460)
    }
}
