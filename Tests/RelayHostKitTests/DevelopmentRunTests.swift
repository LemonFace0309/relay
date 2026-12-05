import Foundation
import Testing
@testable import RelayHostKit

// MARK: How long a run of Relay for Mac lasts

@Test func theAppRunsUntilItIsQuit() {
    #expect(DevelopmentRun.lifetime(environment: [:], isApp: true) == nil)
    // Variables that only change how a run looks, or empty ones, don't make it a development run.
    #expect(DevelopmentRun.lifetime(environment: ["RELAY_FOR_MAC_APPEARANCE": "dark", "RELAY_FOR_MAC_MODEL": "MacBook Pro"],
                                    isApp: true) == nil)
    #expect(DevelopmentRun.lifetime(environment: ["RELAY_FOR_MAC_SNAPSHOTS": ""], isApp: true) == nil)
    // Nor does a span set for one: it never shortens the app's own run.
    #expect(DevelopmentRun.lifetime(environment: ["RELAY_FOR_MAC_QUIT_AFTER": "600"], isApp: true) == nil)
}

@Test func aDevelopmentRunQuitsAfterAnHour() {
    for variable in ["RELAY_FOR_MAC_HOST", "RELAY_FOR_MAC_SANDBOX", "RELAY_FOR_MAC_SNAPSHOTS", "RELAY_FOR_MAC_CAPTURE",
                     "RELAY_FOR_MAC_SETUP_TOUR"] {
        #expect(DevelopmentRun.lifetime(environment: [variable: "1"], isApp: true) == 3600, "\(variable)")
    }
    // A build run bare, from swift run, is never the app in use.
    #expect(DevelopmentRun.lifetime(environment: [:], isApp: false) == 3600)
    // The run a chat once left behind for days: a capture aimed at a host that isn't there.
    let leftBehind = ["RELAY_FOR_MAC_HOST": "http://127.0.0.1:9", "RELAY_FOR_MAC_TOKEN": "x",
                      "RELAY_FOR_MAC_SNAPSHOTS": "/tmp/directions"]
    #expect(DevelopmentRun.lifetime(environment: leftBehind, isApp: false) == 3600)
}

@Test func quitAfterSetsAnotherSpanOrNone() {
    func lifetime(_ quitAfter: String) -> TimeInterval? {
        DevelopmentRun.lifetime(environment: ["RELAY_FOR_MAC_SNAPSHOTS": "/tmp/frames", "RELAY_FOR_MAC_QUIT_AFTER": quitAfter],
                                isApp: true)
    }
    #expect(lifetime("600") == 600)
    #expect(lifetime(" 90\n") == 90)
    // 0 keeps it until it's quit, as the app's own run.
    #expect(lifetime("0") == nil)
    // Unreadable, it's the hour.
    #expect(lifetime("soon") == 3600)
    #expect(lifetime("") == 3600)
}
