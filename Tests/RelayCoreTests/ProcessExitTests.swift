import Foundation
import Testing
@testable import RelayCore

/// A quit counts once the process has exited, whatever the request to quit reported.
@Test func waitingForAProcessEndsWhenItExits() async throws {
    let process = Process()
    process.executableURL = URL(fileURLWithPath: "/bin/sleep")
    process.arguments = ["30"]
    try process.run()
    let pid = process.processIdentifier
    Task { try? await Task.sleep(for: .milliseconds(300)); process.terminate() }
    let clock = ContinuousClock()
    let started = clock.now
    #expect(await ProcessExit.wait(pid: pid, timeout: .seconds(10), interval: .milliseconds(50)))
    #expect(started.duration(to: clock.now) < .seconds(5))
}

@Test func waitingForAProcessThatKeepsRunningGivesUp() async throws {
    let process = Process()
    process.executableURL = URL(fileURLWithPath: "/bin/sleep")
    process.arguments = ["30"]
    try process.run()
    defer { process.terminate() }
    #expect(await ProcessExit.wait(pid: process.processIdentifier, timeout: .milliseconds(300), interval: .milliseconds(50)) == false)
}
