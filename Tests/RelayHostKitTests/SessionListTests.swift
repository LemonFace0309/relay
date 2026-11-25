import Foundation
import Testing
@testable import RelayHostKit

// A fixed afternoon, Thursday 26 November 2026 at 15:00 UTC, read in a fixed calendar.
private let now = Date(timeIntervalSince1970: 1795705200)
private let utc: Calendar = {
    var calendar = Calendar(identifier: .gregorian)
    calendar.timeZone = TimeZone(identifier: "UTC")!
    calendar.locale = Locale(identifier: "en_US_POSIX")
    return calendar
}()

private enum At {
    static let todayMorning = 1795687200.0     // 26 Nov, 10:00
    static let yesterday = 1795629600.0        // 25 Nov, 18:00
    static let monday = 1795510800.0           // 24 Nov, 09:00
    static let threeDaysAgo = 1795435200.0     // 23 Nov
    static let twentyDaysAgo = 1793966400.0    // 6 Nov
    static let august = 1786363200.0           // 10 Aug 2026
    static let lastYear = 1764590400.0         // 1 Dec 2025
}

private func session(_ id: String, in project: String?, title: String? = nil, state: SessionState = .parked,
                     created: Double = At.lastYear, updated: Double, task: String? = nil) -> Session {
    Session(id: id, plan: "a", cwd: "/Users/charlesliu/Developer/\(project ?? "scratch")", project: project,
            title: title ?? id, state: state, created: created, updated: updated, scheduledTask: task)
}

private func waiting(_ id: String, since opened: Double) -> Request {
    Request(id: "\(id)-toolu", session: id, kind: .permission, tool: "Bash", input: nil, status: .open, opened: opened)
}

@MainActor private func store(_ sessions: [Session], requests: [Request] = []) -> HostStore {
    let client = APIClient(baseURL: URL(string: "http://127.0.0.1:7788")!, token: "t", transport: MockTransport())
    let store = HostStore(client: client, outboxURL: nil)
    store.load(HostState(plans: [], sessions: sessions, requests: requests, settings: HostSettings(autoTransfer: true),
                         lastSeq: 1))
    return store
}

private func shape(_ sections: [SessionSection]) -> [String] {
    sections.map { "\($0.title ?? "–"): \($0.sessions.map(\.id).joined(separator: " "))" }
}

@Test @MainActor func foldersGroupTheSessionsUnderWhatNeedsYou() {
    let list = store([
        session("onboarding", in: "gleam", updated: At.todayMorning),
        session("charisma", in: "gleam", updated: At.yesterday),       // a worktree, filed under its project
        session("races", in: "pathlete", updated: At.threeDaysAgo),
        session("cleanup", in: nil, updated: At.monday),               // the Claude app's scratch folder
        session("daily", in: "humanpost", updated: At.todayMorning, task: "gleam-humanpost-daily"),
        session("deploy", in: "relay", state: .needsYou, updated: At.monday),
        session("review", in: "Gleam-web", state: .needsYou, updated: At.yesterday),
    ], requests: [waiting("deploy", since: At.yesterday), waiting("review", since: At.threeDaysAgo)])
    #expect(shape(list.sections(.standard, now: now, calendar: utc)) == [
        "Needs you: review deploy",        // the longest wait first
        "gleam: onboarding charisma",
        "pathlete: races",
        "No folder: cleanup",
    ])
}

@Test @MainActor func scheduledRunsShowOnlyWhenAskedOrWhenTheyNeedYou() {
    let list = store([
        session("onboarding", in: "gleam", updated: At.yesterday),
        session("daily", in: "humanpost", updated: At.todayMorning, task: "gleam-humanpost-daily"),
        session("nightly", in: "claude-editing", state: .needsYou, updated: At.monday, task: "nightly-reposts"),
    ])
    #expect(shape(list.sections(.standard, now: now, calendar: utc)) == ["Needs you: nightly", "gleam: onboarding"])
    let all = SessionListOptions(showsScheduled: true)
    #expect(shape(list.sections(all, now: now, calendar: utc)) == [
        "Needs you: nightly", "gleam: onboarding", "humanpost: daily",
    ])
}

@Test @MainActor func statusPutsWhatNeedsYouFirstThenWhatsWorking() {
    let list = store([
        session("idle", in: "gleam", state: .idle, updated: At.yesterday),
        session("parked", in: "gleam", updated: At.todayMorning),
        session("running", in: "gleam", state: .running, updated: At.threeDaysAgo),
        session("starting", in: "relay", state: .starting, updated: At.monday),
        session("failed", in: "relay", state: .error, updated: At.monday),
        session("asking", in: "relay", state: .needsYou, updated: At.monday),
    ])
    let byStatus = SessionListOptions(grouping: .status)
    #expect(shape(list.sections(byStatus, now: now, calendar: utc)) == [
        "Needs you: asking", "Working: starting running", "Error: failed", "Idle: parked idle",
    ])
}

@Test @MainActor func datesGroupByTheDateTheListIsSortedBy() {
    let list = store([
        session("a", in: "gleam", created: At.lastYear, updated: At.todayMorning),
        session("b", in: "gleam", created: At.august, updated: At.yesterday),
        session("c", in: "gleam", created: At.twentyDaysAgo, updated: At.threeDaysAgo),
        session("d", in: "gleam", created: At.twentyDaysAgo, updated: At.twentyDaysAgo),
        session("e", in: "gleam", created: At.august, updated: At.august),
        session("f", in: "gleam", created: At.lastYear, updated: At.lastYear),
    ])
    #expect(shape(list.sections(SessionListOptions(grouping: .date), now: now, calendar: utc)) == [
        "Today: a", "Yesterday: b", "Previous 7 days: c", "Previous 30 days: d", "August: e", "2025: f",
    ])
    #expect(shape(list.sections(SessionListOptions(grouping: .date, sorting: .created), now: now, calendar: utc)) == [
        "Previous 30 days: c d", "August: b e", "2025: a f",
    ])
}

@Test @MainActor func oneListSortsByUpdateCreationOrName() {
    let list = store([
        session("s1", in: "gleam", title: "Checkout totals", created: At.august, updated: At.threeDaysAgo),
        session("s2", in: "relay", title: "add a plan", created: At.twentyDaysAgo, updated: At.yesterday),
        session("s3", in: "pathlete", title: "Zone 2 runs", created: At.lastYear, updated: At.todayMorning),
        Session(id: "s4", plan: "a", cwd: "/Users/charlesliu/Developer/relay", project: "relay", title: nil,
                state: .parked, created: At.monday, updated: At.monday),
    ])
    func order(_ sorting: SessionSorting) -> [String] {
        shape(list.sections(SessionListOptions(grouping: .none, sorting: sorting), now: now, calendar: utc))
    }
    #expect(order(.updated) == ["–: s3 s2 s4 s1"])
    #expect(order(.created) == ["–: s4 s2 s1 s3"])
    #expect(order(.name) == ["–: s2 s1 s3 s4"])    // untitled last
}
