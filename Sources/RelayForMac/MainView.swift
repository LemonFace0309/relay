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
    /// Shown once the connection has been down for a moment, so a quick reconnect doesn't flicker.
    @State private var showsConnection = false

    var body: some View {
        NavigationSplitView {
            SidebarView(store: store, selection: $model.selection, addPlan: { model.showsAddPlan = true })
                .navigationSplitViewColumnWidth(min: 220, ideal: 260, max: 360)
                .toolbar {
                    ToolbarItem {
                        Button { model.showsNewSession = true } label: {
                            Label("New Session", systemImage: "square.and.pencil")
                        }
                        .help("New session (⌘N)")
                    }
                }
        } detail: {
            detail
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                .background(Theme.page)
                .overlay(alignment: .top) { Toasts(store: store) }
                .navigationTitle(selectedSession.map(SessionText.title) ?? "Relay for Mac")
                .navigationSubtitle(selectedSession.map(SessionText.folder) ?? "")
                .toolbar {
                    if showsConnection {
                        ToolbarItem(placement: .primaryAction) {
                            ConnectionStatus(store: store) { model.showsPairing = true }
                        }
                    }
                }
        }
        .task(id: store.connection) {
            guard store.connection != .live else {
                showsConnection = false
                return
            }
            try? await Task.sleep(for: .seconds(1.5))
            if !Task.isCancelled { showsConnection = true }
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

    @ViewBuilder private var detail: some View {
        if let session = selectedSession {
            SessionDetailView(store: store, session: session, draft: draft(for: session.id))
                .id(session.id)
        } else {
            NoSession(hasSessions: !store.sessions.isEmpty) { model.showsNewSession = true }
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

    /// "~/Developer/gleam": where the session runs on the mini. The Claude app's scratch folders aren't worth reading.
    static func folder(_ session: Session) -> String {
        session.project == nil ? "No folder" : session.cwd.replacing(/^\/Users\/[^\/]+/, with: "~")
    }

    /// "3:00 AM" today, "Nov 24" this year, "Nov 24, 2025" before then.
    static func when(_ time: Double, now: Date = .now, calendar: Calendar = .current) -> String {
        let date = Date(timeIntervalSince1970: time)
        if calendar.isDate(date, inSameDayAs: now) {
            return date.formatted(date: .omitted, time: .shortened)
        }
        let thisYear = calendar.isDate(date, equalTo: now, toGranularity: .year)
        return date.formatted(thisYear ? .dateTime.month(.abbreviated).day() : .dateTime.month(.abbreviated).day().year())
    }
}

private struct NoSession: View {
    let hasSessions: Bool
    let newSession: () -> Void

    var body: some View {
        VStack(spacing: 14) {
            VStack(spacing: 4) {
                Text(hasSessions ? "Pick a session" : "No sessions yet")
                    .font(.system(size: 15, weight: .medium))
                    .foregroundStyle(Theme.primary)
                Text(hasSessions ? "Or start a new one in any folder on the mini." : "Start one in any folder on the mini.")
                    .font(Theme.control)
                    .foregroundStyle(Theme.muted)
            }
            Button("New Session", action: newSession)
                .buttonStyle(PillButtonStyle())
        }
        .multilineTextAlignment(.center)
    }
}

/// The connection, shown only when it isn't live.
private struct ConnectionStatus: View {
    let store: HostStore
    let pairAgain: () -> Void

    var body: some View {
        if store.connection == .unauthorized {
            Button("Pair Again…", action: pairAgain)
                .help(help)
        } else {
            HStack(spacing: 6) {
                if store.connection == .offline {
                    Dot(color: Theme.muted, size: 6)
                } else {
                    Spinner(size: 9)
                }
                Text(label).font(Theme.meta).foregroundStyle(Theme.secondary)
            }
            .padding(.horizontal, 8)
            .help(help)
            .accessibilityElement(children: .ignore)
            .accessibilityLabel("Connection")
            .accessibilityValue(label)
        }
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

    private var help: String {
        let host = store.hostURL.host() ?? store.hostURL.absoluteString
        let state = switch store.connection {
        case .live: "Receiving live events from \(host)."
        case .connecting: "Connecting to \(host)."
        case .reconnecting, .offline: "Trying \(host) again. Messages you send now wait here and go out once it answers."
        case .unauthorized: "\(host) refused this Mac's token. Pair again with a new one."
        }
        return [state, store.connectionDetail].compactMap { $0 }.joined(separator: "\n")
    }
}

/// Host notices and failed actions, as a capsule under the toolbar. Notices leave on their own; problems wait
/// to be dismissed.
private struct Toasts: View {
    let store: HostStore
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    private struct Toast: Equatable {
        let text: String
        let warn: Bool
        let sticky: Bool
        /// The notice's, or nil for a problem.
        var notice: Int?
    }

    private var toast: Toast? {
        if let problem = store.problem { return Toast(text: problem, warn: true, sticky: true) }
        if let notice = store.notices.last {
            return Toast(text: notice.text, warn: notice.level == .warn, sticky: false, notice: notice.id)
        }
        return nil
    }

    var body: some View {
        VStack {
            if let toast {
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    Image(systemName: toast.warn ? "exclamationmark.triangle.fill" : "info.circle")
                        .font(.system(size: 11, weight: .medium))
                        .foregroundStyle(toast.warn ? Theme.signal : Theme.secondary)
                        .centeredOnCapHeight(of: 12)
                    Text(toast.text)
                        .font(Theme.meta)
                        .foregroundStyle(Theme.primary)
                        .fixedSize(horizontal: false, vertical: true)
                        .textSelection(.enabled)
                    Button {
                        if let notice = toast.notice { store.dismissNotice(notice) } else { store.dismissProblem() }
                    } label: {
                        Image(systemName: "xmark")
                            .font(.system(size: 9, weight: .bold))
                            .foregroundStyle(Theme.muted)
                            .frame(width: 18, height: 18)
                            .contentShape(Rectangle())
                    }
                    .buttonStyle(PressStyle())
                    .accessibilityLabel("Dismiss")
                    .centeredOnCapHeight(of: 12)
                }
                .padding(.leading, 14)
                .padding(.trailing, 8)
                .padding(.vertical, 8)
                // The glass hugs a short notice; a long one wraps at a readable width.
                .glassSurface(cornerRadius: 18)
                .frame(maxWidth: 520)
                .transition(.opacity.combined(with: .offset(y: -8)))
                .task(id: toast) {
                    guard !toast.sticky else { return }
                    try? await Task.sleep(for: .seconds(6))
                    if !Task.isCancelled, let notice = toast.notice { store.dismissNotice(notice) }
                }
            }
        }
        .padding(.top, 12)
        .padding(.horizontal, 24)
        .animation(reduceMotion ? nil : Theme.spring, value: toast)
    }
}
