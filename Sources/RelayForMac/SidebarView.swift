import RelayHostKit
import SwiftUI

/// What needs you first, then every other session grouped and sorted the way the menu says, as Claude's own sidebar
/// does. Only three states earn a mark: needs you, working, and stopped by an error.
struct SidebarView: View {
    let store: HostStore
    @Binding var selection: String?
    let addPlan: () -> Void

    @AppStorage("sidebar.grouping") private var grouping = SessionListOptions.standard.grouping
    @AppStorage("sidebar.sorting") private var sorting = SessionListOptions.standard.sorting
    @AppStorage("sidebar.showsScheduled") private var showsScheduled = SessionListOptions.standard.showsScheduled

    private var options: SessionListOptions {
        SessionListOptions(grouping: grouping, sorting: sorting, showsScheduled: showsScheduled)
    }

    var body: some View {
        let options = options
        List(selection: $selection) {
            ForEach(store.sections(options)) { section in
                if let title = section.title {
                    Section(title) { rows(of: section, options: options) }
                } else {
                    Section { rows(of: section, options: options) }
                }
            }
        }
        .listStyle(.sidebar)
        .bottomBar {
            PlanFooter(store: store, addPlan: addPlan)
        }
        .toolbar {
            ToolbarItem {
                SessionListMenu(grouping: $grouping, sorting: $sorting, showsScheduled: $showsScheduled)
            }
        }
        // With no sessions, the main pane invites the first one; the sidebar stays quiet.
        .overlay {
            if !store.isLoaded {
                ProgressView().controlSize(.small)
            }
        }
    }

    private func rows(of section: SessionSection, options: SessionListOptions) -> some View {
        ForEach(section.sessions) { session in
            let activity = store.activity(of: session)
            SessionRow(session: session, activity: activity,
                       need: activity == .needsYou ? need(of: session) : nil,
                       // Runs of one task share its name, so each says when it ran.
                       ran: session.scheduledTask != nil ? session.created : nil)
                .tag(session.id)
        }
    }

    private func need(of session: Session) -> String {
        // With no request here, the wait ran out and Claude Code's own prompt is waiting in its terminal.
        guard let request = store.requests.first(where: { $0.session == session.id }) else { return "Waiting in the terminal" }
        return RequestText.need(request, in: session.cwd)
    }
}

/// Group, sort and what to show, kept between launches.
private struct SessionListMenu: View {
    @Binding var grouping: SessionGrouping
    @Binding var sorting: SessionSorting
    @Binding var showsScheduled: Bool

    private var atDefaults: Bool {
        SessionListOptions(grouping: grouping, sorting: sorting, showsScheduled: showsScheduled) == .standard
    }

    var body: some View {
        Menu {
            Picker("Group By", selection: $grouping) {
                ForEach(SessionGrouping.allCases) { Text($0.label).tag($0) }
            }
            .pickerStyle(.menu)
            Picker("Sort By", selection: $sorting) {
                ForEach(SessionSorting.allCases) { Text($0.label).tag($0) }
            }
            .pickerStyle(.menu)
            Divider()
            Toggle("Show Scheduled Runs", isOn: $showsScheduled)
            Divider()
            Button("Reset to Defaults") {
                let standard = SessionListOptions.standard
                (grouping, sorting, showsScheduled) = (standard.grouping, standard.sorting, standard.showsScheduled)
            }
            .disabled(atDefaults)
        } label: {
            Label("Group and Sort", systemImage: "line.3.horizontal.decrease")
        }
        .menuIndicator(.hidden)
        .help("Group, sort and show sessions")
    }
}

private struct SessionRow: View {
    let session: Session
    let activity: SessionActivity
    /// What Claude is waiting for, when it needs you.
    let need: String?
    /// When a scheduled run ran.
    let ran: Double?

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
            if let ran {
                Text(SessionText.when(ran))
                    .font(Theme.meta)
                    .monospacedDigit()
                    .foregroundStyle(Theme.muted)
                    .lineLimit(1)
                    .fixedSize()
            }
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
