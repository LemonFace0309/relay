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

@Test func aReadingFromTheLastUsageProbeIsCurrent() {
    // The host asks every plan for /usage every 30 minutes, so a reading that old is the latest there is.
    let window = UsageWindow(usedPercentage: 10, resetsAt: now.timeIntervalSince1970 + 7200)
    #expect(window.detail(observedAt: now.timeIntervalSince1970 - 32 * 60, at: now) == "Resets 2h")
    #expect(!PlanUsage(fiveHour: window, sevenDay: nil, observedAt: now.timeIntervalSince1970 - 32 * 60).isStale(at: now))
}

// MARK: Markdown, split into blocks a native Text can draw

@Test func markdownSplitsIntoBlocks() {
    let reply = """
    ## What changed

    The discount applied **twice** when a saved cart
    was restored. See `cart.ts`.

    - Fixed the restore path
    - Added a test:
      it restores a cart twice
    1. Run `bun test`
    > Note: no migration needed.

    ```ts
    const total = cart.total()
    ```

    | File | Change |
    |---|---|
    | cart.ts | +12 −4 |

    ---
    Done.
    """
    #expect(Markdown.blocks(reply) == [
        .heading(level: 2, text: "What changed"),
        .paragraph("The discount applied **twice** when a saved cart\nwas restored. See `cart.ts`."),
        .listItem(marker: "•", text: "Fixed the restore path", indent: 0),
        .listItem(marker: "•", text: "Added a test: it restores a cart twice", indent: 0),
        .listItem(marker: "1.", text: "Run `bun test`", indent: 0),
        .quote("Note: no migration needed."),
        .code(language: "ts", text: "const total = cart.total()"),
        .table(["| File | Change |", "|---|---|", "| cart.ts | +12 −4 |"]),
        .rule,
        .paragraph("Done.")
    ])
}

@Test func anUnclosedCodeFenceRunsToTheEnd() {
    #expect(Markdown.blocks("Look:\n```\nline 1\n\nline 3") == [
        .paragraph("Look:"),
        .code(language: nil, text: "line 1\n\nline 3")
    ])
}

@Test func nestedListsKeepTheirDepth() {
    #expect(Markdown.blocks("- one\n  - two\n    3. three") == [
        .listItem(marker: "•", text: "one", indent: 0),
        .listItem(marker: "•", text: "two", indent: 1),
        .listItem(marker: "3.", text: "three", indent: 2)
    ])
}
