import RelayHostKit
import SwiftUI

/// Sessions grouped by project, newest first, each with its state.
struct SidebarView: View {
    let store: HostStore
    @Binding var selection: String?

    var body: some View {
        List(selection: $selection) {
            ForEach(projects, id: \.name) { project in
                Section(project.name) {
                    ForEach(project.sessions) { session in
                        SessionRow(title: SessionText.title(session), titled: session.title != nil,
                                   activity: store.activity(of: session))
                            .tag(session.id)
                    }
                }
            }
        }
        .listStyle(.sidebar)
        .overlay {
            if !store.isLoaded {
                ProgressView().controlSize(.small)
            } else if store.sessions.isEmpty {
                Text("No sessions yet").font(.system(size: 12)).foregroundStyle(.secondary)
            }
        }
    }

    private var projects: [(name: String, sessions: [Session])] {
        Dictionary(grouping: store.sessions, by: \.project)
            .map { (name: $0.key, sessions: $0.value.sorted { $0.created > $1.created }) }
            .sorted { $0.name.localizedStandardCompare($1.name) == .orderedAscending }
    }
}

private struct SessionRow: View {
    let title: String
    let titled: Bool
    let activity: SessionActivity

    var body: some View {
        HStack(spacing: 8) {
            Text(title)
                .lineLimit(1)
                .foregroundStyle(titled ? .primary : .secondary)
            Spacer(minLength: 6)
            Text(activity.label)
                .font(.system(size: 11, weight: activity == .needsYou ? .semibold : .regular))
                .foregroundStyle(tint)
                .fixedSize()
        }
        .accessibilityElement(children: .combine)
    }

    private var tint: AnyShapeStyle {
        switch activity {
        case .needsYou: AnyShapeStyle(.orange)
        case .error: AnyShapeStyle(.red)
        case .running, .starting: AnyShapeStyle(.primary)
        default: AnyShapeStyle(.secondary)
        }
    }
}
