import Foundation

/// How the sidebar groups sessions, as Claude's own sidebar does.
public enum SessionGrouping: String, CaseIterable, Identifiable, Sendable {
    case status, date, folder, none

    public var id: Self { self }

    public var label: String {
        switch self {
        case .status: "Status"
        case .date: "Date"
        case .folder: "Folder"
        case .none: "None"
        }
    }
}

/// How the sidebar orders the sessions in each group.
public enum SessionSorting: String, CaseIterable, Identifiable, Sendable {
    case updated, created, name

    public var id: Self { self }

    public var label: String {
        switch self {
        case .updated: "Last Updated"
        case .created: "Date Created"
        case .name: "Name"
        }
    }
}

public struct SessionListOptions: Equatable, Sendable {
    public var grouping: SessionGrouping
    public var sorting: SessionSorting
    /// Scheduled runs crowd out the conversations you started, so they show only when asked for.
    public var showsScheduled: Bool

    public init(grouping: SessionGrouping = .folder, sorting: SessionSorting = .updated, showsScheduled: Bool = false) {
        self.grouping = grouping
        self.sorting = sorting
        self.showsScheduled = showsScheduled
    }

    public static let standard = SessionListOptions()
}

public struct SessionSection: Identifiable, Equatable, Sendable {
    public var id: String
    /// The header, or nil for the one list when nothing groups the sessions.
    public var title: String?
    public var sessions: [Session]
}

extension HostStore {
    /// The sidebar: what needs you first, the longest wait at the top, then everything else grouped and ordered as
    /// asked. A scheduled run shows when asked for, or when it needs you.
    public func sections(_ options: SessionListOptions, now: Date = .now, calendar: Calendar = .current) -> [SessionSection] {
        let activities = Dictionary(sessions.map { ($0.id, activity(of: $0)) }, uniquingKeysWith: { first, _ in first })
        let needsYou = { (session: Session) in activities[session.id] == .needsYou }
        let shown = sessions.filter { options.showsScheduled || $0.scheduledTask == nil || needsYou($0) }

        var sections: [SessionSection] = []
        let waiting = shown.filter(needsYou).sorted { (waitingSince($0), $0.id) < (waitingSince($1), $1.id) }
        if !waiting.isEmpty {
            sections.append(SessionSection(id: "needs-you", title: "Needs you", sessions: waiting))
        }
        let rest = shown.filter { !needsYou($0) }.sorted(by: options.sorting.orders)

        switch options.grouping {
        case .status:
            for group in StatusGroup.allCases {
                let members = rest.filter { StatusGroup(activities[$0.id]) == group }
                if !members.isEmpty {
                    sections.append(SessionSection(id: "status-\(group.rawValue)", title: group.title, sessions: members))
                }
            }
        case .date:
            let day = { (session: Session) in
                DateGroup(Date(timeIntervalSince1970: options.sorting == .created ? session.created : session.updated),
                          now: now, calendar: calendar)
            }
            let groups = Dictionary(grouping: rest, by: day)
            for group in groups.keys.sorted() {
                sections.append(SessionSection(id: "date-\(group.id)", title: group.title(calendar), sessions: groups[group] ?? []))
            }
        case .folder:
            let groups = Dictionary(grouping: rest, by: \.project)
            let named = groups.keys.compactMap { $0 }.sorted { $0.localizedStandardCompare($1) == .orderedAscending }
            for project in named {
                sections.append(SessionSection(id: "folder-\(project)", title: project, sessions: groups[project] ?? []))
            }
            if let loose = groups[nil] {
                sections.append(SessionSection(id: "folder-none", title: "No folder", sessions: loose))
            }
        case .none:
            if !rest.isEmpty {
                sections.append(SessionSection(id: "all", title: nil, sessions: rest))
            }
        }
        return sections
    }

    private func waitingSince(_ session: Session) -> Double {
        requests.first { $0.session == session.id }?.opened ?? session.updated
    }
}

extension SessionSorting {
    /// Newest first by date, and A to Z by name with untitled sessions last; ties keep a steady order.
    func orders(_ a: Session, _ b: Session) -> Bool {
        switch self {
        case .updated:
            return (a.updated, a.created) != (b.updated, b.created) ? (a.updated, a.created) > (b.updated, b.created) : a.id < b.id
        case .created:
            return a.created != b.created ? a.created > b.created : a.id < b.id
        case .name:
            switch (a.title, b.title) {
            case (let x?, let y?):
                let order = x.localizedStandardCompare(y)
                return order != .orderedSame ? order == .orderedAscending : SessionSorting.updated.orders(a, b)
            case (.some, nil): return true
            case (nil, .some): return false
            case (nil, nil): return SessionSorting.updated.orders(a, b)
            }
        }
    }
}

/// Claude's status groups, less the ones Relay can't tell apart: a session waiting for its next message is idle
/// whether or not its program is still running.
private enum StatusGroup: String, CaseIterable {
    case working, error, idle

    init(_ activity: SessionActivity?) {
        switch activity {
        case .running, .starting, .queued: self = .working
        case .error: self = .error
        default: self = .idle
        }
    }

    var title: String {
        switch self {
        case .working: "Working"
        case .error: "Error"
        case .idle: "Idle"
        }
    }
}

/// Today, yesterday, the week and month before, then each earlier month of this year, then each earlier year.
private enum DateGroup: Hashable, Comparable {
    case today, yesterday, week, month
    case inMonth(year: Int, month: Int)
    case inYear(Int)

    init(_ date: Date, now: Date, calendar: Calendar) {
        let days = calendar.dateComponents([.day], from: calendar.startOfDay(for: date), to: calendar.startOfDay(for: now)).day ?? 0
        let year = calendar.component(.year, from: date)
        switch days {
        case ...0: self = .today
        case 1: self = .yesterday
        case 2...7: self = .week
        case 8...30: self = .month
        default:
            self = year == calendar.component(.year, from: now)
                ? .inMonth(year: year, month: calendar.component(.month, from: date))
                : .inYear(year)
        }
    }

    /// Newest first.
    private var rank: (Int, Int) {
        switch self {
        case .today: (0, 0)
        case .yesterday: (1, 0)
        case .week: (2, 0)
        case .month: (3, 0)
        case .inMonth(let year, let month): (4, -(year * 12 + month))
        case .inYear(let year): (5, -year)
        }
    }

    static func < (a: DateGroup, b: DateGroup) -> Bool { a.rank < b.rank }

    var id: String {
        switch self {
        case .today: "today"
        case .yesterday: "yesterday"
        case .week: "week"
        case .month: "month"
        case .inMonth(let year, let month): "\(year)-\(month)"
        case .inYear(let year): "\(year)"
        }
    }

    func title(_ calendar: Calendar) -> String {
        switch self {
        case .today: "Today"
        case .yesterday: "Yesterday"
        case .week: "Previous 7 days"
        case .month: "Previous 30 days"
        case .inMonth(_, let month): calendar.standaloneMonthSymbols[month - 1]
        case .inYear(let year): String(year)
        }
    }
}
