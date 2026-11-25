import RelayHostKit
import SwiftUI

struct MainView: View {
    @Bindable var model: AppModel

    var body: some View {
        Group {
            if let store = model.store {
                SessionsView(model: model, store: store)
            } else {
                ContentUnavailableView {
                    Label("Not Paired", systemImage: "link")
                } description: {
                    Text("Pair this Mac with Relay Host on your Mac mini to see its sessions.")
                } actions: {
                    Button("Pair with Host…") { model.showsPairing = true }
                }
            }
        }
        .sheet(isPresented: $model.showsPairing) { PairingView(model: model) }
    }
}

struct SessionsView: View {
    @Bindable var model: AppModel
    let store: HostStore

    var body: some View {
        NavigationSplitView {
            SidebarView(store: store, selection: $model.selection)
                .navigationSplitViewColumnWidth(min: 220, ideal: 270, max: 380)
                .toolbar {
                    ToolbarItem {
                        Button { model.showsNewSession = true } label: {
                            Label("New Session", systemImage: "square.and.pencil")
                        }
                        .help("New session (⌘N)")
                    }
                }
        } detail: {
            VStack(spacing: 0) {
                UsageStrip(store: store)
                StatusLines(model: model, store: store)
                Divider()
                if let session = selectedSession {
                    SessionDetailView(store: store, session: session, draft: draft(for: session.id))
                        .id(session.id)
                } else {
                    ContentUnavailableView(store.sessions.isEmpty ? "No Sessions" : "No Session Selected",
                                           systemImage: "text.bubble",
                                           description: Text(store.sessions.isEmpty ? "Start one with New Session." : "Choose a session in the sidebar."))
                        .frame(maxHeight: .infinity)
                }
            }
            .navigationTitle(selectedSession.map(SessionText.title) ?? "Relay for Mac")
            .navigationSubtitle(selectedSession.map { SessionText.place($0, plan: store.plan($0.plan)) } ?? "")
            .toolbar {
                ToolbarItem(placement: .primaryAction) { ConnectionIndicator(store: store) }
            }
        }
        .sheet(isPresented: $model.showsNewSession) {
            NewSessionView(store: store) { model.selection = $0.id }
        }
        .sheet(isPresented: $model.showsAddPlan) { AddPlanView(store: store) }
        .sheet(isPresented: $model.showsChecks) { HostChecksView(store: store) }
        .onChange(of: store.requests.map(\.id)) { old, new in
            for id in Set(old).subtracting(new) { model.notifier.requestClosed(id) }
            NSApp.dockTile.badgeLabel = new.isEmpty ? nil : String(new.count)
        }
    }

    private var selectedSession: Session? {
        model.selection.flatMap(store.session)
    }

    private func draft(for id: String) -> Binding<String> {
        Binding(get: { model.drafts[id] ?? "" }, set: { model.drafts[id] = $0 })
    }
}

enum SessionText {
    static func title(_ session: Session) -> String {
        session.title ?? "New session"
    }

    /// "~/Developer/gleam · Plan B": where the session runs on the mini.
    static func place(_ session: Session, plan: Plan?) -> String {
        let path = session.cwd.replacing(/^\/Users\/[^\/]+/, with: "~")
        return [path, plan?.displayName].compactMap { $0 }.joined(separator: " · ")
    }
}

/// Lines under the usage strip for what needs saying: a refused token, a failed action, a host notice.
private struct StatusLines: View {
    let model: AppModel
    let store: HostStore

    var body: some View {
        if store.connection == .unauthorized {
            StatusLine(symbol: "exclamationmark.triangle.fill", tint: .orange,
                       text: "The host didn't accept this Mac's token.") {
                Button("Pair Again…") { model.showsPairing = true }
            }
        }
        if let problem = store.problem {
            StatusLine(symbol: "exclamationmark.triangle.fill", tint: .orange, text: problem) {
                DismissButton(label: "Dismiss", action: store.dismissProblem)
            }
        }
        if let notice = store.notice {
            StatusLine(symbol: "info.circle", tint: notice.level == .warn ? .orange : .secondary, text: notice.text) {
                DismissButton(label: "Dismiss notice", action: store.dismissNotice)
            }
        }
    }
}

private struct StatusLine<Trailing: View>: View {
    let symbol: String
    let tint: Color
    let text: String
    @ViewBuilder let trailing: Trailing

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            Image(systemName: symbol).foregroundStyle(tint)
            Text(text).fixedSize(horizontal: false, vertical: true).textSelection(.enabled)
            Spacer(minLength: 8)
            trailing
        }
        .font(.system(size: 12))
        .padding(.horizontal, 16)
        .padding(.vertical, 6)
        .accessibilityElement(children: .contain)
    }
}

private struct DismissButton: View {
    let label: String
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            Image(systemName: "xmark").font(.system(size: 10, weight: .semibold)).foregroundStyle(.secondary)
                .frame(width: 22, height: 22).contentShape(Rectangle())
        }
        .buttonStyle(.borderless)
        .accessibilityLabel(label)
        .help(label)
    }
}

struct ConnectionIndicator: View {
    let store: HostStore

    var body: some View {
        HStack(spacing: 6) {
            Circle().fill(tint).frame(width: 7, height: 7)
            Text(label).font(.system(size: 12)).foregroundStyle(.secondary).fixedSize()
        }
        .padding(.horizontal, 4)
        .help(help)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("Connection")
        .accessibilityValue(label)
    }

    private var label: String {
        switch store.connection {
        case .live: "Live"
        case .connecting: "Connecting…"
        case .reconnecting: "Reconnecting…"
        case .offline: "Offline"
        case .unauthorized: "Token refused"
        }
    }

    private var tint: Color {
        switch store.connection {
        case .live: .green
        case .connecting, .reconnecting: .orange
        case .offline: .secondary
        case .unauthorized: .red
        }
    }

    private var help: String {
        let host = store.hostURL.host() ?? store.hostURL.absoluteString
        let state = switch store.connection {
        case .live: "Receiving live events from \(host)."
        case .connecting: "Connecting to \(host)."
        case .reconnecting, .offline: "Trying \(host) again. Prompts you send now wait here and go out once it answers."
        case .unauthorized: "\(host) refused this Mac's token. Pair again from the Host menu."
        }
        return [state, store.connectionDetail].compactMap { $0 }.joined(separator: "\n")
    }
}
