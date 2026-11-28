import Foundation
import Testing
@testable import RelayHostKit

private let now = Date(timeIntervalSince1970: 1_764_020_000)

// MARK: Usage, read the way Relay 0.3's usage rows read it

@Test func aWindowPastItsResetIsUnknownNotZero() {
    let window = UsageWindow(usedPercentage: 100, resetsAt: now.timeIntervalSince1970 - 1)
    #expect(window.percent(at: now) == nil)
    #expect(UsageWindow(usedPercentage: 140, resetsAt: nil).percent(at: now) == 100)
    #expect(UsageWindow(usedPercentage: .nan, resetsAt: nil).percent(at: now) == nil)
}

@Test func anOldReadingSaysHowOldItIs() {
    let window = UsageWindow(usedPercentage: 10, resetsAt: now.timeIntervalSince1970 + 7200)
    func help(readAgo: Double) -> String { account(five: window, seven: nil, readAgo: readAgo).usageHelp(at: now) }
    #expect(help(readAgo: 50 * 60) == "c5•••@gmail.com · Max\n5h resets in 2h\nRead 50m ago")
    #expect(help(readAgo: 5 * 3600) == "c5•••@gmail.com · Max\n5h resets in 2h\nRead 5h ago")
    #expect(help(readAgo: 60) == "c5•••@gmail.com · Max\n5h resets in 2h")
    #expect(PlanUsage(fiveHour: window, sevenDay: nil, observedAt: now.timeIntervalSince1970 - 50 * 60).isStale(at: now))
    #expect(!PlanUsage(fiveHour: window, sevenDay: nil, observedAt: now.timeIntervalSince1970 - 60).isStale(at: now))
}

@Test func howLongAgoReadsInItsLargestWholeUnit() {
    #expect(shortAgo(60) == "1m ago")
    #expect(shortAgo(59 * 60 + 59) == "59m ago")
    #expect(shortAgo(3600) == "1h ago")
    #expect(shortAgo(23 * 3600 + 3599) == "23h ago")
    #expect(shortAgo(86_400) == "1d ago")
    #expect(shortAgo(9 * 86_400 + 1) == "9d ago")
}

@Test func aReadingFromTheLastUsageProbeIsCurrent() {
    // The host asks every plan for /usage every 30 minutes, so a reading that old is the latest there is.
    let window = UsageWindow(usedPercentage: 10, resetsAt: now.timeIntervalSince1970 + 7200)
    #expect(account(five: window, seven: nil, readAgo: 32 * 60).usageHelp(at: now)
            == "c5•••@gmail.com · Max\n5h resets in 2h")
    #expect(!PlanUsage(fiveHour: window, sevenDay: nil, observedAt: now.timeIntervalSince1970 - 32 * 60).isStale(at: now))
}

// MARK: Usage, as an account's row shows it: "5h ▬▬▭▭ 3%   Week ▬▬▬▭ 86%"

private func account(five: UsageWindow?, seven: UsageWindow?, status: PlanStatus = .ok, readAgo: Double = 60) -> Plan {
    Plan(id: "b", label: "c597liu", priority: 1, current: false, signedIn: true, emailMasked: "c5•••@gmail.com",
         subscription: "max", status: status,
         usage: PlanUsage(fiveHour: five, sevenDay: seven, observedAt: now.timeIntervalSince1970 - readAgo))
}

private func window(_ used: Double, resetsIn: Double?) -> UsageWindow {
    UsageWindow(usedPercentage: used, resetsAt: resetsIn.map { now.timeIntervalSince1970 + $0 })
}

/// "Mon", as the row writes a reset more than a day away.
private func weekday(in seconds: Double) -> String {
    Date(timeIntervalSince1970: now.timeIntervalSince1970 + seconds).formatted(.dateTime.weekday(.abbreviated))
}

@Test func aRowShowsEachWindowItsAccountReportsAndLeavesOutTheRest() {
    // Charles's superhappy reports only its week: no 5h, no dash, no "Not reported".
    let week = account(five: nil, seven: window(77, resetsIn: 5 * 86_400)).meters(at: now)
    #expect(week.map(\.window) == [.sevenDay])
    #expect(week.map(\.label) == ["Week"])
    #expect(week.map(\.amount) == ["77%"])
    #expect(week.map(\.percent) == [77])
    let both = account(five: window(3.6, resetsIn: 4 * 3600), seven: window(86, resetsIn: 2 * 86_400)).meters(at: now)
    #expect(both.map(\.label) == ["5h", "Week"])
    // Rounded down, as Claude's own /usage does.
    #expect(both.map(\.amount) == ["3%", "86%"])
    // A window that has reset since it was read is unknown until the next reading, not 0.
    #expect(account(five: window(64, resetsIn: -60), seven: window(86, resetsIn: 86_400)).meters(at: now).map(\.label)
            == ["Week"])
    #expect(account(five: nil, seven: nil).meters(at: now).isEmpty)
    var unread = account(five: nil, seven: nil)
    unread.usage = nil
    #expect(unread.meters(at: now).isEmpty)
}

@Test func aWindowNinetyPercentUsedTurnsAmberAndSaysWhenItResets() {
    let calm = account(five: window(89.9, resetsIn: 3600), seven: window(86, resetsIn: 2 * 86_400)).meters(at: now)
    #expect(calm.map(\.warns) == [false, false])
    #expect(calm.map(\.reset) == [nil, nil])
    let week = account(five: window(3, resetsIn: 4 * 3600), seven: window(96, resetsIn: 2 * 86_400 + 3600))
        .meters(at: now)
    #expect(week.map(\.warns) == [false, true])
    #expect(week.map(\.reset) == [nil, "resets " + weekday(in: 2 * 86_400 + 3600)])
    let five = account(five: window(90, resetsIn: 2 * 3600 + 14 * 60), seven: nil).meters(at: now)
    #expect(five.map(\.reset) == ["resets 2h 14m"])
}

@Test func aLimitedAccountSaysWhenItHasRoomAgain() {
    // The window that holds it shows its reset.
    let limited = account(five: window(100, resetsIn: 44 * 60), seven: window(40, resetsIn: 3 * 86_400),
                          status: .limited).meters(at: now)
    #expect(limited.map(\.warns) == [true, false])
    #expect(limited.map(\.amount) == ["100%", "40%"])
    #expect(limited.first?.reset == "resets 44m")
    // With a reading from before it ran out, the fuller window is the one to watch.
    let earlier = account(five: window(70, resetsIn: 3600), seven: window(85, resetsIn: 2 * 86_400), status: .limited)
        .meters(at: now)
    #expect(earlier.map(\.warns) == [false, true])
    #expect(earlier.last?.reset == "resets " + weekday(in: 2 * 86_400))
}

@Test func aLimitedAccountWithNoMeterToShowSaysLimitedInAmber() {
    // A usage limit that still counts, whose windows have all reset since their reading: no meter shows, and the line
    // says why the account can't take a switch, rather than that it has no usage.
    let reset = account(five: window(100, resetsIn: -60), seven: window(40, resetsIn: -60), status: .limited)
    #expect(reset.meters(at: now).isEmpty)
    #expect(reset.usageNote(at: now) == UsageNote(text: "Limited", warns: true))
    var unread = account(five: nil, seven: nil, status: .limited)
    unread.usage = nil
    #expect(unread.usageNote(at: now) == UsageNote(text: "Limited", warns: true))
    // An account that isn't limited, with nothing to show, says so quietly.
    #expect(account(five: window(64, resetsIn: -60), seven: nil).usageNote(at: now)
            == UsageNote(text: "No usage reported yet", warns: false))
    // A meter that shows says the rest, in amber when it's the window that holds the account.
    #expect(account(five: window(100, resetsIn: 3600), seven: nil, status: .limited).usageNote(at: now) == nil)
    #expect(account(five: window(3, resetsIn: 3600), seven: nil).usageNote(at: now) == nil)
}

@Test func onlyTheHostSaysAnAccountIsLimited() {
    // The host decides "limited" itself (a usage-limit failure that still counts, or its /usage screen at 100%), and a
    // chat's status line at 100% alone doesn't make an account full: its row warns, but it can still take a switch.
    let full = account(five: window(100, resetsIn: 3600), seven: window(100, resetsIn: 2 * 86_400))
    #expect(full.takesMoves(at: now))
    #expect(full.meters(at: now).map(\.warns) == [true, true])
    #expect(full.usageNote(at: now) == nil)
    // And the host's word holds whatever the reading: limited at 40% takes no switch.
    #expect(!account(five: window(40, resetsIn: 3600), seven: nil, status: .limited).takesMoves(at: now))
}

@Test func aResetSaysHowLongWithinADayAndWhichDayAfterThat() {
    func reset(in seconds: Double) -> String? { window(95, resetsIn: seconds).shortReset(at: now) }
    #expect(reset(in: 30) == "resets <1m")
    #expect(reset(in: 44 * 60) == "resets 44m")
    #expect(reset(in: 2 * 3600) == "resets 2h")
    #expect(reset(in: 4 * 3600 + 44 * 60) == "resets 4h 44m")
    #expect(reset(in: 23 * 3600 + 59 * 60) == "resets 23h 59m")
    #expect(reset(in: 2 * 86_400) == "resets " + weekday(in: 2 * 86_400))
    #expect(UsageWindow(usedPercentage: 95, resetsAt: nil).shortReset(at: now) == nil)
}

@Test func aRowsTooltipSaysWhoItSignsInAsAndWhenEachWindowResets() {
    let mondayMorning = 2 * 86_400 + 3600
    let resets = Date(timeIntervalSince1970: now.timeIntervalSince1970 + Double(mondayMorning))
        .formatted(.dateTime.weekday(.abbreviated).hour().minute())
    let monday = window(86, resetsIn: Double(mondayMorning))
    let plan = account(five: window(3, resetsIn: 4 * 3600 + 44 * 60), seven: monday)
    #expect(plan.usageHelp(at: now) == "c5•••@gmail.com · Max\n5h resets in 4h 44m\nWeek resets \(resets)")
    // An old reading says how old, and a window that has reset since says it's waiting for the next.
    let old = account(five: window(64, resetsIn: -60), seven: monday, readAgo: 50 * 60)
    #expect(old.usageHelp(at: now) == "c5•••@gmail.com · Max\nWeek resets \(resets)\nRead 50m ago")
    var bare = account(five: nil, seven: nil)
    bare.emailMasked = nil
    bare.subscription = nil
    #expect(bare.usageHelp(at: now) == "")
}
