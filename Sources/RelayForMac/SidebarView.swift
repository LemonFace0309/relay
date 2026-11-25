import RelayHostKit
import SwiftUI

/// What needs you first, then each project's sessions, most recent first. Only three states earn a mark:
/// needs you, working, and stopped by an error.
struct SidebarView: View {
    let store: HostStore
    @Binding var selection: String?
    let newSession: () -> Void
    let addPlan: () -> Void

    var body: some View {
        let waiting = waiting
        let projects = projects(excluding: Set(waiting.map(\.id)))
        List(selection: $selection) {
            if !waiting.isEmpty {
                Section("Needs you") {
                    ForEach(waiting) { session in
                        SessionRow(session: session, activity: .needsYou, need: need(of: session))
                            .tag(session.id)
                    }
                }
            }
            ForEach(projects, id: \.name) { project in
                Section(project.name) {
                    ForEach(project.sessions) { session in
                        SessionRow(session: session, activity: store.activity(of: session), need: nil)
                            .tag(session.id)
                    }
                }
            }
        }
        .listStyle(.sidebar)
        .safeAreaInset(edge: .bottom, spacing: 0) {
            PlanFooter(store: store, addPlan: addPlan)
        }
        .overlay {
            if !store.isLoaded {
                ProgressView().controlSize(.small)
            } else if store.sessions.isEmpty {
                VStack(spacing: 10) {
                    Text("No sessions yet").font(Theme.control).foregroundStyle(Theme.secondary)
                    Button("New Session", action: newSession)
                        .buttonStyle(PillButtonStyle())
                }
            }
        }
    }

    /// Sessions waiting on you, the longest-waiting first.
    private var waiting: [Session] {
        store.sessions
            .filter { store.activity(of: $0) == .needsYou }
            .sorted { waitingSince($0) < waitingSince($1) }
    }

    private func waitingSince(_ session: Session) -> Double {
        store.requests.first { $0.session == session.id }?.opened ?? session.updated
    }

    private func need(of session: Session) -> String {
        // With no request here, the wait ran out and Claude Code's own prompt is waiting in its terminal.
        guard let request = store.requests.first(where: { $0.session == session.id }) else { return "Waiting in the terminal" }
        return RequestText.need(request, in: session.cwd)
    }

    /// Projects in a steady order, and each project's sessions newest first, so nothing moves under your
    /// pointer while Claude works. Only a session that needs you moves, up into Needs you.
    private func projects(excluding waiting: Set<String>) -> [(name: String, sessions: [Session])] {
        Dictionary(grouping: store.sessions.filter { !waiting.contains($0.id) }, by: \.project)
            .map { (name: $0.key, sessions: $0.value.sorted { $0.created > $1.created }) }
            .sorted { $0.name.localizedStandardCompare($1.name) == .orderedAscending }
    }
}

private struct SessionRow: View {
    let session: Session
    let activity: SessionActivity
    /// What Claude is waiting for, in the Needs you section.
    let need: String?

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            VStack(alignment: .leading, spacing: 2) {
                Text(SessionText.title(session))
                    .foregroundStyle(session.title == nil ? Theme.secondary : Theme.primary)
                    .lineLimit(1)
                if let need {
                    Text(need)
                        .font(.system(size: 11))
                        .foregroundStyle(Theme.muted)
                        .lineLimit(1)
                        .truncationMode(.tail)
                }
            }
            Spacer(minLength: 4)
            mark.centeredOnCapHeight(of: 13)
        }
        .padding(.vertical, need == nil ? 0 : 3)
        .accessibilityElement(children: .combine)
        .accessibilityValue(activity.label)
    }

    @ViewBuilder private var mark: some View {
        switch activity {
        case .needsYou: Dot(color: Theme.signal)
        case .running, .starting: Spinner(size: 10)
        case .error: Dot(color: Theme.problem)
        default: EmptyView()
        }
    }
}
