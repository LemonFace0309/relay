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

@Test func resetTimesReadLikeRelay03() {
    func reset(in seconds: Double) -> String {
        UsageWindow(usedPercentage: 10, resetsAt: now.timeIntervalSince1970 + seconds).detail(observedAt: nil, at: now)
    }
    #expect(reset(in: 30) == "Resets <1m")
    #expect(reset(in: 600) == "Resets 10m")
    #expect(reset(in: 3 * 3600 + 20 * 60) == "Resets 3h 20m")
    #expect(reset(in: 2 * 3600) == "Resets 2h")
    let later = reset(in: 3 * 86_400)
    #expect(later.hasPrefix("Resets ") && !later.contains("h ") && later.count > "Resets ".count)
    #expect(UsageWindow(usedPercentage: 10, resetsAt: nil).detail(observedAt: nil, at: now) == "")
    #expect(UsageWindow(usedPercentage: 10, resetsAt: now.timeIntervalSince1970 - 5).detail(observedAt: nil, at: now) == "Awaiting report")
}

@Test func anOldReadingSaysHowOldItIs() {
    let window = UsageWindow(usedPercentage: 10, resetsAt: now.timeIntervalSince1970 + 7200)
    #expect(window.detail(observedAt: now.timeIntervalSince1970 - 50 * 60, at: now) == "Read 50m ago")
    #expect(window.detail(observedAt: now.timeIntervalSince1970 - 5 * 3600, at: now) == "Read 5h ago")
    #expect(window.detail(observedAt: now.timeIntervalSince1970 - 60, at: now) == "Resets 2h")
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
    #expect(window.detail(observedAt: now.timeIntervalSince1970 - 32 * 60, at: now) == "Resets 2h")
    #expect(!PlanUsage(fiveHour: window, sevenDay: nil, observedAt: now.timeIntervalSince1970 - 32 * 60).isStale(at: now))
}
