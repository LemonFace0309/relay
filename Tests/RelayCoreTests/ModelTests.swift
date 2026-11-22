import Foundation
import Testing
@testable import RelayCore

@Test func resetDoesNotInventZeroUsage() throws {
    let window = try JSONDecoder().decode(UsageWindow.self, from: Data(#"{"used_percentage":100,"resets_at":100}"#.utf8))
    #expect(window.current(at: Date(timeIntervalSince1970: 101)) == nil)
    #expect(window.current(at: Date(timeIntervalSince1970: 99)) == 100)
}

@Test func weeklyLimitIsIndependentOfSessionLimit() throws {
    let usage = try JSONDecoder().decode(Usage.self, from: Data(#"{"five_hour":{"used_percentage":10},"seven_day":{"used_percentage":100}}"#.utf8))
    #expect(usage.isLimited(at: Date()))
}

@Test func missingUsageIsUnknownAndStale() throws {
    let usage = try JSONDecoder().decode(Usage.self, from: Data("{}".utf8))
    #expect(usage.fiveHour == nil)
    #expect(usage.sevenDay == nil)
    #expect(usage.isStale(at: Date()))
    #expect(usage.freshness(at: Date()) == "Waiting for a usage report")
}

@Test func duplicateAccountIsNotReady() throws {
    let account = try JSONDecoder().decode(Account.self, from: Data(#"{"id":"b","label":"Second","configDir":"/tmp/test","loggedIn":true,"duplicateOf":"a"}"#.utf8))
    #expect(!account.isReady)
}

@Test func desktopUsageOnlyComesFromTheOfficialControl() {
    #expect(DesktopUsageParser.parse("The model said Weekly: 100%").isEmpty)
    let windows = DesktopUsageParser.parse("Usage: Session: 24%, Weekly · all models: 72%, Resets Fri 6:00 PM")
    #expect(windows["five_hour"]?.usedPercentage == 24)
    #expect(windows["seven_day"]?.usedPercentage == 72)
}

@Test func missingDesktopWindowRemainsUnknown() {
    let windows = DesktopUsageParser.parse("Usage: Weekly · all models: 100%, Resets Fri 6:00 PM")
    #expect(windows["five_hour"] == nil)
    #expect(windows["seven_day"]?.usedPercentage == 100)
}

@Test func desktopSixUsageFormatIncludesZero() {
    let windows = DesktopUsageParser.parse("Usage: 0% of 5-hour limit")
    #expect(windows["five_hour"]?.usedPercentage == 0)
    #expect(windows["seven_day"] == nil)
}

@Test func desktopResetUsesTheExplicitWeekdayAndLocalTime() throws {
    var calendar = Calendar(identifier: .gregorian)
    calendar.timeZone = TimeZone(secondsFromGMT: 0)!
    let now = calendar.date(from: DateComponents(year: 2026, month: 11, day: 19, hour: 12))!
    let expected = calendar.date(from: DateComponents(year: 2026, month: 11, day: 20, hour: 18))!
    let windows = DesktopUsageParser.parse("Usage: Weekly · all models: 100%, Resets Fri 6:00 PM", now: now, calendar: calendar)
    #expect(windows["seven_day"]?.resetsAt == expected.timeIntervalSince1970)
}

@Test func desktopSixSessionResetUsesTheReportedClock() {
    var calendar = Calendar(identifier: .gregorian)
    calendar.timeZone = TimeZone(secondsFromGMT: 0)!
    let now = calendar.date(from: DateComponents(year: 2026, month: 11, day: 19, hour: 13, minute: 20))!
    let expected = calendar.date(from: DateComponents(year: 2026, month: 11, day: 19, hour: 18, minute: 20))!
    let windows = DesktopUsageParser.parse("Usage: 0% of 5-hour limit, Resets at 6:20 PM", now: now, calendar: calendar)
    #expect(windows["five_hour"]?.resetsAt == expected.timeIntervalSince1970)
}

@Test func unchangedDesktopLabelDoesNotRollExpiredUsageIntoAnotherWeek() {
    var calendar = Calendar(identifier: .gregorian)
    calendar.timeZone = TimeZone(secondsFromGMT: 0)!
    let before = calendar.date(from: DateComponents(year: 2026, month: 11, day: 20, hour: 17))!
    let after = before.addingTimeInterval(7200)
    var reading = DesktopUsageReading()
    let label = "Usage: Weekly · all models: 100%, Resets Fri 6:00 PM"
    let initial = reading.update(label, now: before, calendar: calendar)
    let unchanged = reading.update(label, now: after, calendar: calendar)
    #expect(initial["seven_day"]?.resetsAt == unchanged["seven_day"]?.resetsAt)
    #expect(unchanged["seven_day"]?.current(at: after) == nil)
}

private func routingAccount(_ id: String, extra: [String: Any] = [:]) throws -> Account {
    var data: [String: Any] = ["id": id, "label": id, "configDir": "/profiles/" + id, "loggedIn": true]
    data.merge(extra) { _, new in new }
    return try JSONDecoder().decode(Account.self, from: JSONSerialization.data(withJSONObject: data))
}

private func routingUsage(_ percentage: Double, now: Date, stale: Bool = false) throws -> Usage {
    try JSONDecoder().decode(Usage.self, from: JSONSerialization.data(withJSONObject: [
        "updatedAt": now.timeIntervalSince1970 - (stale ? 3600 : 5),
        "five_hour": ["used_percentage": percentage, "resets_at": now.timeIntervalSince1970 + 600]
    ]))
}

@Test func routingCanReachFifthAccountAfterEarlierLimitsAndFailures() throws {
    let now = Date()
    let accounts = try (1...5).map { try routingAccount("account\($0)") }
    let usage = try ["account1": routingUsage(100, now: now), "account2": routingUsage(100, now: now),
                     "account3": routingUsage(20, now: now), "account5": routingUsage(50, now: now)]
    let target = AccountRouting.destination(accounts: accounts, usage: usage, source: "account1",
        preferred: "account2", excluded: ["account3", "account4"], at: now)
    #expect(target?.id == "account5")
}

@Test func freshKnownUsagePrecedesUnknownOrStalePreferredDestination() throws {
    let now = Date()
    let accounts = try [routingAccount("source"), routingAccount("unknown"), routingAccount("stale"), routingAccount("ready")]
    let usage = try ["stale": routingUsage(10, now: now, stale: true), "ready": routingUsage(80, now: now)]
    #expect(AccountRouting.destination(accounts: accounts, usage: usage, source: "source", preferred: "unknown", at: now)?.id == "ready")
}

@Test func routingRejectsMemoryConflictDuplicateAndBlockedAccount() throws {
    let now = Date()
    let accounts = try [routingAccount("source"), routingAccount("conflict", extra: ["continuityIssues": ["projects"]]),
        routingAccount("duplicate", extra: ["duplicateOf": "source"]),
        routingAccount("blocked", extra: ["blockedUntil": now.timeIntervalSince1970 + 60])]
    #expect(AccountRouting.destination(accounts: accounts, usage: [:], source: "source", preferred: nil, at: now) == nil)
}

@Test func launchQueueCoalescesRequestsAndWaitsForInitializationAndHandoff() {
    var queue = AppOpenQueue()
    queue.request()
    queue.request()
    let beforeInitialization = queue.takeIfReady(initialized: false, busy: false, moving: false)
    let whileBusy = queue.takeIfReady(initialized: true, busy: true, moving: false)
    let whileMoving = queue.takeIfReady(initialized: true, busy: false, moving: true)
    let firstReady = queue.takeIfReady(initialized: true, busy: false, moving: false)
    let duplicateReady = queue.takeIfReady(initialized: true, busy: false, moving: false)
    #expect(!beforeInitialization && !whileBusy && !whileMoving)
    #expect(firstReady && !duplicateReady)
}

@Test func launchURLAcceptsOnlyTheFixedOpenAction() {
    #expect(LaunchIntent.accepts(URL(string: "claude-relay://open")!))
    for text in ["claude://resume?session=x", "claude-relay://open?prompt=hello", "claude-relay://open/path",
                 "claude-relay://run", "claude-relay://user@open", "claude-relay://open#fragment"] {
        #expect(!LaunchIntent.accepts(URL(string: text)!))
    }
}

@Test func loginAndBackgroundLaunchesDoNotOpenClaudeWindows() {
    #expect(LaunchIntent.opensWorkspace(arguments: [], loginItem: false))
    #expect(!LaunchIntent.opensWorkspace(arguments: [], loginItem: true))
    #expect(!LaunchIntent.opensWorkspace(arguments: ["--background"], loginItem: false))
    #expect(!LaunchIntent.opensWorkspace(arguments: ["--show"], loginItem: false))
    #expect(!LaunchIntent.opensWorkspace(arguments: ["--preview", "five"], loginItem: false))
}

@Test func panelReadsTheSwitchTargetAndVersionNoticeFromLocalState() throws {
    // The panel re-reads state.json every 3 seconds; both values must survive that path.
    let directory = FileManager.default.temporaryDirectory.appending(path: UUID().uuidString)
    try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
    defer { try? FileManager.default.removeItem(at: directory) }
    let state = #"{"accounts":[{"id":"a","label":"First","configDir":"/tmp/a","loggedIn":true,"selectedSessionId":"local_1","selectedTitle":"Remote relay service"}],"automaticSwitching":false,"automaticSwitchingPaused":true,"desktopVersionIssue":"Claude 6.29001.1 hasn’t been checked with Relay yet."}"#
    try Data(state.utf8).write(to: directory.appending(path: "state.json"))
    let snapshot = try Snapshot.load(directory: directory)
    #expect(snapshot.accounts.first?.selectedTitle == "Remote relay service")
    #expect(snapshot.desktopVersionIssue?.contains("6.29001.1") == true)
    #expect(snapshot.automaticSwitchingPaused == true)
}

@Test func unvalidatedClaudeBlocksOnlyMovesThatInvolveIt() throws {
    // Account C is closed on an unchecked copy; A and B must still be able to switch.
    let json = #"{"accounts":[{"id":"a","label":"A","configDir":"/tmp/a","loggedIn":true,"desktopVersionValidated":true},{"id":"b","label":"B","configDir":"/tmp/b","loggedIn":true,"desktopVersionValidated":true},{"id":"c","label":"C","configDir":"/tmp/c","loggedIn":true,"desktopVersionValidated":false}],"automaticSwitching":false,"usage":{},"runs":[],"claudeInstalled":true,"root":"/tmp","desktop":{"version":"6.28899.6","versionValidated":true,"accessibilityEnabled":true,"handoffVerified":true,"integrationInstalled":true}}"#
    var snapshot = try JSONDecoder().decode(Snapshot.self, from: Data(json.utf8))
    #expect(!HandoffGate.blockedByUnvalidatedClaude(snapshot, source: "a", target: "b"))
    #expect(HandoffGate.blockedByUnvalidatedClaude(snapshot, source: "a", target: "c"))
    #expect(HandoffGate.blockedByUnvalidatedClaude(snapshot, source: "c", target: "b"))
    snapshot.desktop?.versionValidated = false
    #expect(HandoffGate.blockedByUnvalidatedClaude(snapshot, source: "a", target: "b"))
}

@Test func switchlessClaudeSkipsTheRemoteControlSwitch() throws {
    let account = try JSONDecoder().decode(Account.self, from: Data(#"{"id":"a","label":"A","configDir":"/tmp/a","loggedIn":true,"remoteControlMethod":"log"}"#.utf8))
    #expect(!account.readsRemoteControlSwitch)
    let older = try JSONDecoder().decode(Account.self, from: Data(#"{"id":"b","label":"B","configDir":"/tmp/b","loggedIn":true,"remoteControlMethod":"switch"}"#.utf8))
    #expect(older.readsRemoteControlSwitch)
}
