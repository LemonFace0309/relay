import Foundation
import Testing
@testable import RelayCore

/// Control layouts recorded from Claude itself (see the fixtures' notes).
private struct ControlsFixture: Decodable {
    struct Item: Decodable { var role: String; var label: String; var value: String?; var mark: String? }
    struct Menu: Decodable { var container: String?; var group: String; var items: [Item] }
    var claude: String
    var buttons: [String: String]
    var modelMenu: Menu
    var effortMenu: Menu?
    var permissionMenu: Menu
    var usageDialog: [UsageDialogItem]
}

private func fixture(_ version: String) throws -> ControlsFixture {
    let url = try #require(Bundle.module.url(forResource: "claude-\(version)-controls", withExtension: "json", subdirectory: "Fixtures"))
    return try JSONDecoder().decode(ControlsFixture.self, from: Data(contentsOf: url))
}

private let session = "local_3d497ee5-f852-404d-8ee1-9ab57cf4050d"
private let frame = "https://claude.ai/epitaxy/local_3d497ee5-f852-404d-8ee1-9ab57cf4050d"

private var toronto: Calendar {
    var calendar = Calendar(identifier: .gregorian)
    calendar.timeZone = TimeZone(identifier: "America/Toronto")!
    return calendar
}

/// Monday 23 November 2026, 18:00 in Toronto: when the fixtures were recorded.
private func date(_ day: Int, _ hour: Int, _ minute: Int = 0) -> Date {
    toronto.date(from: DateComponents(year: 2026, month: 11, day: day, hour: hour, minute: minute))!
}

// MARK: Effort

@Test func effortChoicesKeepTheirLevelWhenClaudeAddsAUsageNote() {
    #expect(EffortReading.choiceLevel(label: "Max 3.5× or more usage") == .max)
    #expect(EffortReading.choiceLevel(label: "Low Less usage") == .low)
    #expect(EffortReading.choiceLevel(label: "Medium Recommended") == .medium)
    #expect(EffortReading.choiceLevel(label: "Ultracode") == nil)
    #expect(EffortReading.currentLevel(effortLabel: "Effort Max") == .max)
    #expect(EffortReading.currentLevel(effortLabel: "Effort Extra") == .xhigh)
    #expect(EffortReading.currentLevel(effortLabel: "Effort Ultracode") == nil)
    #expect(EffortReading.currentLevel(effortLabel: "Max") == nil)
}

@Test func anUnmarkedEffortMenuTakesTheCurrentLevelFromItsEffortItem() throws {
    let recorded = try fixture("6.28899.6")
    let effort = try #require(recorded.effortMenu)
    let choices = effort.items.map {
        EffortReading.Choice(role: $0.role, label: $0.label, value: $0.value, enabled: true, frameURL: frame, inEffortMenu: true)
    }
    let selection = try #require(EffortReading.selection(choices: choices, selectedSessionIDs: [session],
                                                         expectedSessionID: session, currentLabel: effort.group))
    #expect(selection.current == .max)
    #expect(selection.available == [.low, .medium, .high, .xhigh, .max])
    #expect(EffortReading.restorationSteps(requested: "high", selection: selection) == [.high])
    #expect(EffortReading.displayedEffort(modelLabel: recorded.buttons["model"]!) == .max)
}

@Test func anUnmarkedEffortMenuWithoutAReadableEffortItemIsNotTrusted() throws {
    let effort = try #require(try fixture("6.28899.6").effortMenu)
    let choices = effort.items.map {
        EffortReading.Choice(role: $0.role, label: $0.label, value: $0.value, enabled: true, frameURL: frame, inEffortMenu: true)
    }
    #expect(EffortReading.selection(choices: choices, selectedSessionIDs: [session], expectedSessionID: session) == nil)
    #expect(EffortReading.selection(choices: choices, selectedSessionIDs: [session], expectedSessionID: session,
                                    currentLabel: "Effort Ultracode") == nil)
    // The current level must be one of the choices on offer.
    let withoutMax = choices.filter { EffortReading.choiceLevel(label: $0.label) != .max }
    #expect(EffortReading.selection(choices: withoutMax, selectedSessionIDs: [session], expectedSessionID: session,
                                    currentLabel: effort.group) == nil)
}

// MARK: Permission mode

@Test func permissionButtonsAndMenuItemsMapToClaudesModes() throws {
    for version in ["6.28899.6", "6.6395.1"] {
        let recorded = try fixture(version)
        #expect(PermissionReading.mode(label: recorded.buttons["permission"]!) == "bypassPermissions")
        #expect(recorded.permissionMenu.items.compactMap { PermissionReading.mode(menuItem: $0.label) }
                == ["default", "auto", "plan", "acceptEdits", "bypassPermissions"])
    }
    #expect(PermissionReading.mode(label: "Manual") == "default")
    #expect(PermissionReading.mode(label: "Accept edits") == "acceptEdits")
    #expect(PermissionReading.mode(label: "Ask permissions") == "default")  // older Claude
    #expect(PermissionReading.mode(label: "Plan mode") == "plan")
    #expect(PermissionReading.mode(label: "Usage: Weekly · all models: 36%") == nil)
    #expect(PermissionReading.mode(menuItem: "Planner") == nil)
    #expect(PermissionReading.name(mode: "default") == "Manual")
    #expect(PermissionReading.name(mode: "bypassPermissions") == "Bypass permissions")
}

@Test func thePermissionMessageUsesClaudesCurrentNames() {
    #expect(SettingsRepair.permissionMessage(mode: "default", target: "B", title: "X")
            == "Pick “Manual” in B’s copy of “X”, then switch again. Claude didn’t keep it when it opened the conversation there.")
}

// MARK: Usage dialog

@Test func theUsageDialogReadsEveryWindowClaudeLists() throws {
    let reading = try #require(UsageDialogParser.parse(try fixture("6.6395.1").usageDialog, now: date(23, 18), calendar: toronto))
    #expect(reading.listed == ["five_hour", "seven_day"])
    #expect(reading.windows["five_hour"]?.usedPercentage == 0)
    #expect(reading.windows["five_hour"]?.resetsAt == nil)  // "Starts with your first message"
    #expect(reading.windows["seven_day"]?.usedPercentage == 0)
    #expect(reading.windows["seven_day"]?.resetsAt == date(30, 5).timeIntervalSince1970)
}

@Test func aUsageDialogWithoutAFiveHourLimitListsOnlyTheWeek() throws {
    let reading = try #require(UsageDialogParser.parse(try fixture("6.28899.6").usageDialog, now: date(23, 18), calendar: toronto))
    #expect(reading.listed == ["seven_day"])
    #expect(reading.windows["five_hour"] == nil)
    #expect(reading.windows["seven_day"]?.usedPercentage == 36)
    #expect(reading.windows["seven_day"]?.resetsAt == date(27, 18).timeIntervalSince1970)
}

@Test func eachResetLineStaysWithItsOwnRowWhereverItSits() throws {
    let items: [UsageDialogItem] = [
        .init(kind: .text, value: "5-hour limit"), .init(kind: .text, value: "Resets at 9:40 PM"),
        .init(kind: .meter, label: "5-hour limit", value: "12% used"),
        .init(kind: .text, value: "Weekly · all models"), .init(kind: .meter, label: "Weekly · all models", value: "40% used"),
        .init(kind: .text, value: "Resets Fri 6:00 PM"),
    ]
    let reading = try #require(UsageDialogParser.parse(items, now: date(23, 18), calendar: toronto))
    #expect(reading.windows["five_hour"]?.usedPercentage == 12)
    #expect(reading.windows["five_hour"]?.resetsAt == date(23, 21, 40).timeIntervalSince1970)
    #expect(reading.windows["seven_day"]?.resetsAt == date(27, 18).timeIntervalSince1970)
}

@Test func aUsageDialogWithAMeterRelayCannotReadIsRejected() {
    let unreadable: [UsageDialogItem] = [.init(kind: .text, value: "Weekly · all models"),
                                         .init(kind: .meter, label: "Weekly · all models", value: "about a third")]
    #expect(UsageDialogParser.parse(unreadable, now: date(23, 18), calendar: toronto) == nil)
    let creditsOnly: [UsageDialogItem] = [.init(kind: .text, value: "Usage credits"),
                                          .init(kind: .meter, label: "Usage credits", value: "$12.50 of $500.00")]
    #expect(UsageDialogParser.parse(creditsOnly, now: date(23, 18), calendar: toronto) == nil)
    // A reset that can't belong to a 5-hour window is dropped rather than guessed.
    let farReset: [UsageDialogItem] = [.init(kind: .text, value: "5-hour limit"),
                                       .init(kind: .meter, label: "5-hour limit", value: "50% used"),
                                       .init(kind: .text, value: "Resets Fri 6:00 PM")]
    #expect(UsageDialogParser.parse(farReset, now: date(23, 18), calendar: toronto)?.windows["five_hour"]?.resetsAt == nil)
}

@Test func usageRemembersWhichWindowsClaudeListsAndWhenEachWasRead() throws {
    let usage = try JSONDecoder().decode(Usage.self, from: Data(#"""
    {"accountId":"default","updatedAt":1795400000,"listed":["seven_day"],
     "dialog":{"seven_day":{"used_percentage":36,"resets_at":1795820400,"observedAt":1795396000}}}
    """#.utf8))
    #expect(usage.lists("seven_day"))
    #expect(!usage.lists("five_hour"))
    #expect(usage.sevenDay == nil)  // too old to steer switching
    let shown = try #require(usage.shown("seven_day"))
    #expect(shown.usedPercentage == 36)
    #expect(shown.isOld(at: Date(timeIntervalSince1970: 1_795_400_000)))
    #expect(!shown.isOld(at: Date(timeIntervalSince1970: 1_795_396_100)))
    #expect(usage.shown("five_hour") == nil)
    let unlisted = try JSONDecoder().decode(Usage.self, from: Data(#"{"updatedAt":1}"#.utf8))
    #expect(unlisted.lists("five_hour") && unlisted.lists("seven_day"))
}

@Test func anOldReadingSaysHowLongAgoRelayReadIt() {
    let read = 1_795_396_000.0
    let window = UsageWindow(usedPercentage: 36, resetsAt: nil, observedAt: read)
    #expect(window.readAgo(at: Date(timeIntervalSince1970: read + 100)) == nil)
    #expect(window.readAgo(at: Date(timeIntervalSince1970: read + 30 * 60)) == "Read 30m ago")
    #expect(window.readAgo(at: Date(timeIntervalSince1970: read + 2 * 3600 + 60)) == "Read 2h ago")
    #expect(window.readAgo(at: Date(timeIntervalSince1970: read + 3 * 86_400)) == "Read 3d ago")
    #expect(UsageWindow(usedPercentage: 36, resetsAt: nil).readAgo(at: Date()) == nil)
}

@Test func aCurrentReadingIsShownBeforeAnOlderDialogOne() throws {
    let usage = try JSONDecoder().decode(Usage.self, from: Data(#"""
    {"updatedAt":1795400000,"five_hour":{"used_percentage":10,"observedAt":1795400000},
     "dialog":{"five_hour":{"used_percentage":0,"observedAt":1795390000}}}
    """#.utf8))
    #expect(usage.shown("five_hour")?.usedPercentage == 10)
}

// MARK: Review findings

@Test func thePermissionMenuIsFoundByItsModeGroupOrItsNamedContainer() throws {
    for version in ["6.28899.6", "6.6395.1"] {
        let menu = try fixture(version).permissionMenu
        #expect(PermissionReading.isMenuGroup(label: menu.group))
        #expect(PermissionReading.isMenuGroup(label: try #require(menu.container)))
    }
    #expect(!PermissionReading.isMenuGroup(label: "Model: Opus 5.5 Max 3.5× or more usage"))
    #expect(!PermissionReading.isMenuGroup(label: "Usage"))
}

@Test func relayOpensTheUsageDialogOnlyInAnIdleWindowInFront() {
    func may(active: Bool = true, drafts: [Bool] = [false], busy: Bool = false, background: Bool = false,
             press: Bool = true, age: TimeInterval? = nil) -> Bool {
        UsageDialogPolicy.mayOpen(appActive: active, drafts: drafts, busy: busy, background: background,
                                  offersPress: press, lastReadAge: age)
    }
    #expect(may())
    #expect(may(age: 600))
    #expect(!may(active: false))
    #expect(!may(drafts: [true]))
    #expect(!may(drafts: []))
    #expect(!may(busy: true))
    #expect(!may(background: true))
    #expect(!may(press: false))  // "show menu" would open a different menu
    #expect(!may(age: 60))       // read less than two minutes ago
}

@Test func relayClosesWhatItOpenedEvenWhenNothingDrew() {
    #expect(UsageDialogPolicy.needsClosing(openedByRelay: true, expanded: true, dialogPresent: false))
    #expect(UsageDialogPolicy.needsClosing(openedByRelay: true, expanded: false, dialogPresent: true))
    #expect(!UsageDialogPolicy.needsClosing(openedByRelay: true, expanded: false, dialogPresent: false))
    #expect(!UsageDialogPolicy.needsClosing(openedByRelay: false, expanded: true, dialogPresent: true))
}

@Test func aUsageDialogReadingCountsOnlyOnceTwoReadsAgree() {
    let week = UsageDialogReading(windows: ["seven_day": UsageWindow(usedPercentage: 36, resetsAt: 1)], listed: ["seven_day"])
    let both = UsageDialogReading(windows: ["five_hour": UsageWindow(usedPercentage: 2, resetsAt: nil),
                                            "seven_day": UsageWindow(usedPercentage: 36, resetsAt: 1)],
                                  listed: ["five_hour", "seven_day"])
    #expect(UsageDialogPolicy.settled(previous: nil, current: week) == nil)
    #expect(UsageDialogPolicy.settled(previous: week, current: both) == nil)
    #expect(UsageDialogPolicy.settled(previous: both, current: both) == both)
}

@Test func aBareMeterNumberCountsOnlyWhenItsScaleIsClear() {
    func read(_ value: String, maximum: String? = nil) -> Double? {
        UsageDialogParser.parse([.init(kind: .text, value: "Weekly · all models"),
                                 .init(kind: .meter, label: "Weekly · all models", value: value, maximum: maximum)],
                                now: date(23, 18), calendar: toronto)?.windows["seven_day"]?.usedPercentage
    }
    #expect(read("0") == 0)
    #expect(read("73") == 73)
    #expect(read("0.73") == nil)  // 73% as a fraction, or 0.73%?
    #expect(read("1") == nil)     // 1%, or all of it?
    #expect(read("0.73", maximum: "1") == 73)
    #expect(read("1", maximum: "100") == 1)
    #expect(read("36% used", maximum: "1") == 36)
}

@Test func aClockOnlyResetNeverBecomesTheWeeksReset() throws {
    let items: [UsageDialogItem] = [.init(kind: .text, value: "Weekly · all models"),
                                    .init(kind: .meter, label: "Weekly · all models", value: "40% used"),
                                    .init(kind: .text, value: "Resets at 9:40 PM")]
    let reading = try #require(UsageDialogParser.parse(items, now: date(23, 18), calendar: toronto))
    #expect(reading.windows["seven_day"]?.usedPercentage == 40)
    #expect(reading.windows["seven_day"]?.resetsAt == nil)
}

@Test func theDialogKeepsTheButtonsResetWhenItHasNoneOfItsOwn() {
    let dialog = UsageDialogReading(windows: ["five_hour": UsageWindow(usedPercentage: 12, resetsAt: nil)], listed: ["five_hour"])
    let button = ["five_hour": UsageWindow(usedPercentage: 12, resetsAt: 1_795_420_000)]
    #expect(dialog.merged(withButton: button).windows["five_hour"]?.resetsAt == 1_795_420_000)
    // A button showing a different amount is from another moment; the dialog's reading stands.
    let other = ["five_hour": UsageWindow(usedPercentage: 40, resetsAt: 1_795_420_000)]
    #expect(dialog.merged(withButton: other).windows["five_hour"]?.resetsAt == nil)
    #expect(dialog.merged(withButton: other).listed == ["five_hour"])
}

@Test func anUnmarkedEffortMenuConfirmsARestoreByTheModelButton() {
    let unmarked = ["Low", "Medium Recommended", "High", "Extra", "Max 3.5× or more usage"].map {
        EffortReading.Choice(role: "AXMenuItem", label: $0, value: nil, enabled: true, frameURL: frame, inEffortMenu: true)
    }
    func confirms(_ level: EffortReading.Level, button: String, choices: [EffortReading.Choice], current: String?) -> Bool {
        EffortReading.confirms(level: level, modelLabel: button, choices: choices, selectedSessionIDs: [session],
                               expectedSessionID: session, currentLabel: current)
    }
    // The open menu's "Effort …" label can lag; the Model button is what Claude saved.
    #expect(confirms(.high, button: "Model: Opus 5.5 High", choices: unmarked, current: "Effort Max"))
    #expect(!confirms(.high, button: "Model: Opus 5.5 Max 3.5× or more usage", choices: unmarked, current: "Effort High"))
    #expect(confirms(.high, button: "Model: Opus 5.5 High", choices: [], current: nil))
    let marked = ["Low", "High", "Max"].map {
        EffortReading.Choice(role: "AXMenuItem", label: $0, value: $0 == "Max" ? "1" : "0", enabled: true, frameURL: frame, inEffortMenu: true)
    }
    // A marked menu must agree with the button.
    #expect(!confirms(.high, button: "Model: Opus 5.5 High", choices: marked, current: nil))
}

@Test func anOldReadingShowsItsAgeWhereItsResetWouldBe() {
    let read = 1_795_396_000.0
    let window = UsageWindow(usedPercentage: 36, resetsAt: read + 4 * 86_400, observedAt: read)
    let fresh = Date(timeIntervalSince1970: read + 60)
    #expect(window.detail(at: fresh) == window.resetLabel(at: fresh).replacingOccurrences(of: "Resets in ", with: "Resets "))
    #expect(window.detail(at: Date(timeIntervalSince1970: read + 7200)) == "Read 2h ago")
    #expect(UsageWindow(usedPercentage: 36, resetsAt: nil).detail(at: fresh) == "")
    #expect(UsageWindow(usedPercentage: 36, resetsAt: read).detail(at: fresh) == "Awaiting report")
}

@Test func aFiveHourButtonWhoseResetTimeHasPassedHasReset() throws {
    // A background window still showed this nine hours after 4:10 AM.
    let stale = try #require(DesktopUsageParser.parse("Usage: 100% of 5-hour limit, Resets at 4:10 AM",
                                                      now: date(23, 13), calendar: toronto)["five_hour"])
    #expect(stale.resetsAt == date(23, 4, 10).timeIntervalSince1970)
    #expect(stale.current(at: date(23, 13)) == nil)
    let ahead = DesktopUsageParser.parse("Usage: 80% of 5-hour limit, Resets at 4:10 PM", now: date(23, 13), calendar: toronto)
    #expect(ahead["five_hour"]?.resetsAt == date(23, 16, 10).timeIntervalSince1970)
}
