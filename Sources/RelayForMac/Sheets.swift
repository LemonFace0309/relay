import RelayHostKit
import SwiftUI

/// The host's address and this Mac's token, checked against the host before it's kept.
struct PairingView: View {
    let model: AppModel
    @Environment(\.dismiss) private var dismiss
    @State private var host = ""
    @State private var token = ""
    @State private var pairing = false
    @State private var error: String?

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            VStack(alignment: .leading, spacing: 4) {
                Text("Pair with Relay Host").font(.headline)
                Text("On the Mac mini, run `python3 -m Host pair macbook` and paste the token it prints. The token stays in this Mac's Keychain.")
                    .font(.system(size: 12))
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            Form {
                TextField("Host", text: $host, prompt: Text("https://pookie-mini.tailnet.ts.net"))
                SecureField("Token", text: $token)
            }
            if let error {
                Text(error).font(.system(size: 12)).foregroundStyle(.red).fixedSize(horizontal: false, vertical: true)
            }
            HStack {
                if pairing { ProgressView().controlSize(.small) }
                Spacer()
                Button("Cancel", role: .cancel) { dismiss() }.keyboardShortcut(.cancelAction)
                Button("Pair", action: pair)
                    .keyboardShortcut(.defaultAction)
                    .disabled(pairing || host.isEmpty || token.isEmpty)
            }
        }
        .padding(20)
        .frame(width: 480)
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

/// Starts a session in one of the mini's projects.
struct NewSessionView: View {
    let store: HostStore
    let onStart: (Session) -> Void
    @Environment(\.dismiss) private var dismiss
    @State private var list: ProjectList?
    @State private var filter = ""
    @State private var selection: String?
    @State private var starting = false
    @State private var error: String?

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text("New Session").font(.headline)
            TextField("Filter", text: $filter, prompt: Text("Filter projects"))
                .textFieldStyle(.roundedBorder)
            List(projects, selection: $selection) { project in
                VStack(alignment: .leading, spacing: 2) {
                    Text(project.name)
                    Text(project.path).font(.system(size: 11)).foregroundStyle(.secondary).lineLimit(1).truncationMode(.middle)
                }
                .tag(project.path)
            }
            .contextMenu(forSelectionType: String.self) { _ in EmptyView() } primaryAction: { paths in
                if let path = paths.first { start(path) }
            }
            .frame(height: 280)
            .overlay {
                if list == nil && error == nil {
                    ProgressView().controlSize(.small)
                } else if list != nil && projects.isEmpty {
                    Text(filter.isEmpty ? "No projects on the host" : "No matches").foregroundStyle(.secondary)
                }
            }
            if let error {
                Text(error).font(.system(size: 12)).foregroundStyle(.red).fixedSize(horizontal: false, vertical: true)
            }
            HStack {
                Text(list.map { "Folders in \($0.root)" } ?? "").font(.system(size: 11)).foregroundStyle(.secondary)
                Spacer()
                if starting { ProgressView().controlSize(.small) }
                Button("Cancel", role: .cancel) { dismiss() }.keyboardShortcut(.cancelAction)
                Button("Start Session") { if let selection { start(selection) } }
                    .keyboardShortcut(.defaultAction)
                    .disabled(selection == nil || starting)
            }
        }
        .padding(20)
        .frame(width: 500)
        .task {
            do {
                list = try await store.projects()
            } catch {
                self.error = "Couldn't list the host's projects. \(error.localizedDescription)"
            }
        }
    }

    private var projects: [Project] {
        let all = list?.projects ?? []
        return filter.isEmpty ? all : all.filter { $0.name.localizedCaseInsensitiveContains(filter) }
    }

    private func start(_ path: String) {
        starting = true
        error = nil
        Task {
            do {
                onStart(try await store.createSession(cwd: path))
                dismiss()
            } catch {
                self.error = "Couldn't start the session. \(error.localizedDescription)"
                starting = false
            }
        }
    }
}

/// Adds a plan on the mini and signs it in: the host starts claude auth login, you open its page here.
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
        VStack(alignment: .leading, spacing: 14) {
            Text("Add Plan").font(.headline)
            if let signIn {
                Text("Open the sign-in page, sign in with this plan's Claude account, then paste the code it shows.")
                    .font(.system(size: 12)).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                HStack {
                    Text(signIn).font(.system(size: 11, design: .monospaced)).lineLimit(1).truncationMode(.middle).textSelection(.enabled)
                    Spacer()
                    Button("Open Sign-In Page") { if let url = URL(string: signIn) { openURL(url) } }
                }
                Form { TextField("Code", text: $code) }
            } else {
                Text("The mini signs the plan in with claude auth login. Give it a short ID and a name.")
                    .font(.system(size: 12)).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                Form {
                    TextField("ID", text: $id, prompt: Text("c"))
                    TextField("Name", text: $label, prompt: Text("work"))
                }
            }
            if let error {
                Text(error).font(.system(size: 12)).foregroundStyle(.red).fixedSize(horizontal: false, vertical: true)
            }
            HStack {
                if working { ProgressView().controlSize(.small) }
                Spacer()
                Button("Cancel", role: .cancel) { dismiss() }.keyboardShortcut(.cancelAction)
                Button(signIn == nil ? "Start Sign-In" : "Finish", action: next)
                    .keyboardShortcut(.defaultAction)
                    .disabled(working || (signIn == nil ? id.isEmpty || label.isEmpty : code.isEmpty))
            }
        }
        .padding(20)
        .frame(width: 480)
    }

    private func next() {
        working = true
        error = nil
        Task {
            do {
                if signIn == nil {
                    signIn = try await store.addPlan(id: id.trimmingCharacters(in: .whitespaces), label: label)
                } else {
                    try await store.submitSignInCode(code.trimmingCharacters(in: .whitespacesAndNewlines), plan: id)
                    dismiss()
                }
            } catch {
                self.error = error.localizedDescription
            }
            working = false
        }
    }
}

/// The host's own health checks.
struct HostChecksView: View {
    let store: HostStore
    @Environment(\.dismiss) private var dismiss
    @State private var report: DoctorReport?
    @State private var error: String?

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text("Host Checks").font(.headline)
            if let report {
                ForEach(Array(report.checks.enumerated()), id: \.offset) { _, check in
                    HStack(alignment: .firstTextBaseline, spacing: 8) {
                        Image(systemName: check.ok ? "checkmark.circle.fill" : "exclamationmark.triangle.fill")
                            .foregroundStyle(check.ok ? .green : .orange)
                        VStack(alignment: .leading, spacing: 2) {
                            Text(check.name)
                            if let detail = check.detail {
                                Text(detail).font(.system(size: 12)).foregroundStyle(.secondary)
                            }
                        }
                    }
                    .accessibilityElement(children: .combine)
                }
            } else if let error {
                Text(error).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            } else {
                ProgressView().controlSize(.small)
            }
            HStack {
                if let host = store.host {
                    Text("API \(host.version)" + (host.claudeVersion.map { " · Claude Code \($0)" } ?? ""))
                        .font(.system(size: 11)).foregroundStyle(.secondary)
                }
                Spacer()
                Button("Check Again") { Task { await load() } }
                Button("Done") { dismiss() }.keyboardShortcut(.defaultAction)
            }
        }
        .padding(20)
        .frame(width: 460)
        .task { await load() }
    }

    private func load() async {
        error = nil
        do {
            report = try await store.doctor()
        } catch {
            self.error = "Couldn't run the checks. \(error.localizedDescription)"
        }
    }
}

struct SettingsView: View {
    let model: AppModel
    @Environment(\.openWindow) private var openWindow

    var body: some View {
        Form {
            LabeledContent("Host") {
                Text(model.hostURL?.absoluteString ?? "Not paired").textSelection(.enabled)
            }
            if let host = model.store?.host {
                LabeledContent("Relay Host") {
                    Text("API \(host.version)" + (host.claudeVersion.map { " · Claude Code \($0)" } ?? ""))
                }
            }
            HStack {
                Button("Pair Again…") {
                    openWindow(id: "main")
                    model.showsPairing = true
                }
                Button("Forget Token", role: .destructive) { model.unpair() }
                    .disabled(model.store == nil)
                    .help("Removes this Mac's token from the Keychain and disconnects.")
            }
        }
        .formStyle(.grouped)
        .frame(width: 460)
    }
}
