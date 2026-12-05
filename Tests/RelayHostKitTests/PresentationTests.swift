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

@Test func anOldReadingSaysHowOldOncePastTwiceHowOftenItsRead() {
    // The host reads the active account every 5 minutes and the others every 15, so a reading twice that old means a
    // read or more was missed: "as of 25m ago", muted. A fresh one says nothing of its age.
    let window = UsageWindow(usedPercentage: 10, resetsAt: now.timeIntervalSince1970 + 7200)
    func age(current: Bool, readAgo: Double) -> String? {
        var plan = account(five: window, seven: nil, readAgo: readAgo)
        plan.current = current
        #expect(plan.isStale(at: now) == (plan.readingAge(at: now) != nil))
        return plan.readingAge(at: now)
    }
    #expect(age(current: true, readAgo: 10 * 60) == nil)
    #expect(age(current: true, readAgo: 10 * 60 + 1) == "as of 10m ago")
    #expect(age(current: true, readAgo: 25 * 60) == "as of 25m ago")
    #expect(age(current: false, readAgo: 25 * 60) == nil)
    #expect(age(current: false, readAgo: 30 * 60) == nil)
    #expect(age(current: false, readAgo: 31 * 60) == "as of 31m ago")
    #expect(age(current: false, readAgo: 3 * 3600) == "as of 3h ago")
    var unread = account(five: nil, seven: nil)
    unread.usage = nil
    #expect(unread.readingAge(at: now) == nil)
    // The row says it, so its tooltip no longer does.
    #expect(account(five: window, seven: nil, readAgo: 3 * 3600).usageHelp(at: now)
            == "cl•••@example.com · Max\n5h resets in 2h")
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
    // The host reads another account every 15 minutes, so a reading 14 minutes old is the latest there is.
    let window = UsageWindow(usedPercentage: 10, resetsAt: now.timeIntervalSince1970 + 7200)
    #expect(!account(five: window, seven: nil, readAgo: 14 * 60).isStale(at: now))
    #expect(account(five: window, seven: nil, readAgo: 14 * 60).readingAge(at: now) == nil)
}

// MARK: Usage, as an account's row shows it: "5h ▬▬▭▭ 3%   Week ▬▬▬▭ 86%"

private func account(five: UsageWindow?, seven: UsageWindow?, models: [String: UsageWindow]? = nil,
                     status: PlanStatus = .ok, readAgo: Double = 60) -> Plan {
    Plan(id: "b", label: "client", priority: 1, current: false, signedIn: true, emailMasked: "cl•••@example.com",
         subscription: "max", status: status,
         usage: PlanUsage(fiveHour: five, sevenDay: seven, models: models,
                          observedAt: now.timeIntervalSince1970 - readAgo))
}

private func window(_ used: Double, resetsIn: Double?) -> UsageWindow {
    UsageWindow(usedPercentage: used, resetsAt: resetsIn.map { now.timeIntervalSince1970 + $0 })
}

/// "Mon 5:59 AM", or "Mon 6 AM" on the hour, in this Mac's time zone: as the row writes a reset more than a day away.
private func day(in seconds: Double) -> String {
    let date = Date(timeIntervalSince1970: now.timeIntervalSince1970 + seconds)
    let style = Date.FormatStyle.dateTime.weekday(.abbreviated).hour()
    return date.formatted(Calendar.current.component(.minute, from: date) == 0 ? style : style.minute())
}

/// The seconds from `now` to the next time this Mac's clock reads `hour`:00, at least `days` days away.
private func onTheHour(_ hour: Int, daysAway days: Int) -> Double {
    let calendar = Calendar.current
    let start = calendar.date(byAdding: .day, value: days, to: now)!
    let next = calendar.nextDate(after: start, matching: DateComponents(hour: hour, minute: 0, second: 0),
                                 matchingPolicy: .nextTime)!
    return next.timeIntervalSince(now)
}

@Test func aRowShowsEachWindowItsAccountReportsAndLeavesOutTheRest() {
    // The personal plan reports only its week: no 5h, no dash, no "Not reported".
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
    #expect(calm.map(\.reset) == ["resets 1h", "resets " + day(in: 2 * 86_400)])  // whatever their share
    let week = account(five: window(3, resetsIn: 4 * 3600), seven: window(96, resetsIn: 2 * 86_400 + 3600))
        .meters(at: now)
    #expect(week.map(\.warns) == [false, true])
    #expect(week.map(\.reset) == ["resets 4h", "resets " + day(in: 2 * 86_400 + 3600)])
    let five = account(five: window(90, resetsIn: 2 * 3600 + 14 * 60), seven: nil).meters(at: now)
    #expect(five.map(\.reset) == ["resets 2h 14m"])
}

@Test func theFiveHourLineSaysWhenItResetsAtAnyShare() {
    // Charles asked for every expiration to show: the freelance plan's session at 38%, resetting in 3h 12m, says so, in the
    // week's form, and a session at 0% too.
    let low = account(five: window(38, resetsIn: 3 * 3600 + 12 * 60), seven: window(44, resetsIn: 3600 + 40 * 60))
        .meters(at: now)
    #expect(low.map(\.label) == ["5h", "Week"])
    #expect(low.map(\.warns) == [false, false])
    #expect(low.map(\.reset) == ["resets 3h 12m", "resets 1h 40m"])
    #expect(account(five: window(0, resetsIn: 2 * 3600 + 10 * 60), seven: nil).meters(at: now).map(\.reset)
            == ["resets 2h 10m"])
}

@Test func aFiveHourLineWithNoResetSaysNone() {
    // The client plan's session on 29 November: "0% used", and no Resets line under it.
    let idle = account(five: window(0, resetsIn: nil), seven: window(96, resetsIn: 9 * 3600 + 39 * 60)).meters(at: now)
    #expect(idle.map(\.reset) == [nil, "resets 9h 39m"])
    #expect(account(five: window(91, resetsIn: nil), seven: nil).meters(at: now).map(\.reset) == [nil])
}

@Test func aModelsWeekStillLeavesOutAResetThatIsTheWeeksAndShowsItsOwn() {
    let week = 9 * 3600 + 39 * 60.0
    func resets(fable: Double) -> [String?] {
        account(five: window(38, resetsIn: 3 * 3600 + 12 * 60), seven: window(96, resetsIn: week),
                models: ["Fable": window(12, resetsIn: fable)]).meters(at: now).map(\.reset)
    }
    #expect(resets(fable: week) == ["resets 3h 12m", "resets 9h 39m", nil])
    #expect(resets(fable: 2 * 3600) == ["resets 3h 12m", "resets 9h 39m", "resets 2h"])
}

@Test func everyAccountsWeekSaysWhenItResets() {
    // Charles's three accounts at 6:20am New York time on 29 November: the freelance plan's week at 44% resetting at 8am,
    // the client plan at 96% at 3:59pm, and the personal one at 86% on 3 December, more than a day away.
    let soon = account(five: nil, seven: window(44, resetsIn: 3600 + 40 * 60)).meters(at: now)
    #expect(soon.map(\.reset) == ["resets 1h 40m"])
    #expect(soon.map(\.warns) == [false])
    let today = account(five: window(0, resetsIn: nil), seven: window(96, resetsIn: 9 * 3600 + 39 * 60)).meters(at: now)
    #expect(today.map(\.reset) == [nil, "resets 9h 39m"])
    let later = account(five: nil, seven: window(86, resetsIn: 4 * 86_400 + 7 * 3600 + 39 * 60)).meters(at: now)
    #expect(later.map(\.reset) == ["resets " + day(in: 4 * 86_400 + 7 * 3600 + 39 * 60)])
    // On the hour it says only the hour, as Claude's own /usage does ("Resets Dec 3 at 2pm").
    let hour = onTheHour(4, daysAway: 2)
    #expect(account(five: nil, seven: window(86, resetsIn: hour)).meters(at: now).map(\.reset)
            == ["resets " + Date(timeIntervalSince1970: now.timeIntervalSince1970 + hour)
                    .formatted(.dateTime.weekday(.abbreviated).hour())])
    // A week whose reset isn't known says nothing of it.
    #expect(account(five: nil, seven: window(30, resetsIn: nil)).meters(at: now).map(\.reset) == [nil])
}

@Test func aModelsOwnWeekShowsUnderTheWeekInItsStyle() {
    let reset = 9 * 3600 + 39 * 60.0
    func fable(_ used: Double, resetsIn: Double? = reset) -> [String: UsageWindow] {
        ["Fable": window(used, resetsIn: resetsIn)]
    }
    let lines = account(five: window(0, resetsIn: nil), seven: window(96, resetsIn: reset), models: fable(12))
        .meters(at: now)
    #expect(lines.map(\.label) == ["5h", "Week", "Fable"])
    #expect(lines.map(\.window) == [.fiveHour, .sevenDay, .model("Fable")])
    #expect(lines.map(\.amount) == ["0%", "96%", "12%"])
    #expect(lines.map(\.warns) == [false, true, false])
    // Its reset is the week's, which the line above says.
    #expect(lines.map(\.reset) == [nil, "resets 9h 39m", nil])
    // Amber from 90%, as the week's line.
    #expect(account(five: nil, seven: window(51, resetsIn: reset), models: fable(93)).meters(at: now).map(\.warns)
            == [false, true])
    // A reset of its own shows; one within a minute of the week's is the week's: a status line gives the week's to
    // the second, and /usage the minute.
    #expect(account(five: nil, seven: window(51, resetsIn: reset), models: fable(30, resetsIn: 2 * 3600))
                .meters(at: now).map(\.reset) == ["resets 9h 39m", "resets 2h"])
    #expect(account(five: nil, seven: window(51, resetsIn: reset - 59), models: fable(30)).meters(at: now)
                .map(\.reset).last == .some(nil))
    // With no week shown, nothing above says when it resets.
    #expect(account(five: nil, seven: nil, models: fable(30)).meters(at: now).map(\.reset) == ["resets 9h 39m"])
    #expect(account(five: nil, seven: window(51, resetsIn: -60), models: fable(30, resetsIn: 3600)).meters(at: now)
                .map(\.reset) == ["resets 1h"])
}

@Test func everyOtherModelsWeekShowsTheSameWayUnderItsOwnName() {
    let week = window(40, resetsIn: 2 * 86_400)
    let both = account(five: nil, seven: week, models: ["Sonnet only": window(7, resetsIn: 2 * 86_400),
                                                        "Fable": window(51, resetsIn: 2 * 86_400)])
    #expect(both.meters(at: now).map(\.label) == ["Week", "Fable", "Sonnet only"])
    #expect(both.meters(at: now).map(\.amount) == ["40%", "51%", "7%"])
}

@Test func anAccountWithNoModelsWeekShowsNoLineForOne() {
    let week = window(40, resetsIn: 2 * 86_400)
    #expect(account(five: nil, seven: week, models: [:]).meters(at: now).map(\.label) == ["Week"])
    #expect(account(five: nil, seven: week, models: nil).meters(at: now).map(\.label) == ["Week"])
    // One that has reset since its reading is unknown until the next, as any window is.
    #expect(account(five: nil, seven: week, models: ["Fable": window(85, resetsIn: -1)]).meters(at: now)
                .map(\.label) == ["Week"])
}

@Test func aModelsWeekNeverHoldsALimitedAccount() {
    // A model's week used up leaves the account's other models working, so only the session or the week holds it.
    let limited = account(five: window(20, resetsIn: 3600), seven: window(85, resetsIn: 2 * 86_400),
                          models: ["Fable": window(99, resetsIn: 3 * 86_400)], status: .limited).meters(at: now)
    #expect(limited.map(\.label) == ["5h", "Week", "Fable"])
    #expect(limited.map(\.warns) == [false, true, true])
    #expect(limited[1].reset == "resets " + day(in: 2 * 86_400))
    // With neither the session nor the week to show, it says Limited above the model's line.
    let reset = account(five: window(100, resetsIn: -60), seven: window(90, resetsIn: -60),
                        models: ["Fable": window(40, resetsIn: 86_400 * 2)], status: .limited)
    #expect(reset.meters(at: now).map(\.label) == ["Fable"])
    #expect(reset.usageNote(at: now) == UsageNote(text: "Limited", warns: true))
    #expect(account(five: nil, seven: nil, models: ["Fable": window(40, resetsIn: 86_400)]).usageNote(at: now) == nil)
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
    #expect(earlier.last?.reset == "resets " + day(in: 2 * 86_400))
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
    #expect(reset(in: 2 * 86_400) == "resets " + day(in: 2 * 86_400))
    #expect(UsageWindow(usedPercentage: 95, resetsAt: nil).shortReset(at: now) == nil)
}

@Test func aRowsTooltipSaysWhoItSignsInAsAndWhenEachWindowResets() {
    let mondayMorning = 2 * 86_400 + 3600
    let resets = day(in: Double(mondayMorning))
    let monday = window(86, resetsIn: Double(mondayMorning))
    let plan = account(five: window(3, resetsIn: 4 * 3600 + 44 * 60), seven: monday,
                       models: ["Fable": window(51, resetsIn: Double(mondayMorning))])
    #expect(plan.usageHelp(at: now)
            == "cl•••@example.com · Max\n5h resets in 4h 44m\nWeek resets \(resets)\nFable resets \(resets)")
    // A window that has reset since its reading waits for the next, and says nothing.
    let old = account(five: window(64, resetsIn: -60), seven: monday, readAgo: 50 * 60)
    #expect(old.usageHelp(at: now) == "cl•••@example.com · Max\nWeek resets \(resets)")
    var bare = account(five: nil, seven: nil)
    bare.emailMasked = nil
    bare.subscription = nil
    #expect(bare.usageHelp(at: now) == "")
}

// MARK: Claude as each account, on Settings › Claude app

private func claudeAccount(_ email: String?, current: Bool = false) -> Plan {
    Plan(id: "b", label: "work", priority: 1, current: current, signedIn: true, emailMasked: email)
}

@Test func anAccountsClaudeSaysWhetherItIsSignedInAfterItsEmail() {
    #expect(claudeAccount("cl•••@example.com").claudeAppRow(opened: true)
            == ClaudeAppRow(detail: "cl•••@example.com · Signed in", action: "Open"))
    #expect(claudeAccount("wo•••@example.com").claudeAppRow(opened: false)
            == ClaudeAppRow(detail: "wo•••@example.com · Needs signing in", action: "Sign In…"))
    #expect(claudeAccount("wo•••@example.com", current: true).claudeAppRow(opened: true)
            == ClaudeAppRow(detail: "wo•••@example.com · Signed in · In use", action: "Open"))
}

@Test func anAccountsClaudeWithNoEmailKnownSaysItsStateAlone() {
    #expect(claudeAccount(nil).claudeAppRow(opened: true).detail == "Signed in")
    #expect(claudeAccount(nil).claudeAppRow(opened: false).detail == "Needs signing in")
    #expect(claudeAccount("").claudeAppRow(opened: false).detail == "Needs signing in")
    #expect(claudeAccount(nil, current: true).claudeAppRow(opened: false)
            == ClaudeAppRow(detail: "Needs signing in · In use", action: "Sign In…"))
}
