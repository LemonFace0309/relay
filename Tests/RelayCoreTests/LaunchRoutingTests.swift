import Darwin
import Foundation
import Testing
@testable import RelayCore

private let launchSession = "aac7c8cc-968a-44e8-87c1-0908de7ebf9b"
private let launchNative = "local_b1038dca-f0d8-4ee0-bbca-c0b9eaa2c948"
private let personalIdentity = "7657a648-218f-45ac-8d3c-dbb76efe7665"
private let studioIdentity = "e5e6df60-b6f6-48ab-85a1-236803c02da9"

private struct LaunchFixture {
    let directory: URL
    var router: WorkspaceLaunchRouter { WorkspaceLaunchRouter(directory: directory) }

    init() throws {
        directory = FileManager.default.temporaryDirectory.appending(path: UUID().uuidString)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        try Data().write(to: directory.appending(path: "handoff.lock"))
        for (id, identity) in [("personal", personalIdentity), ("studio", studioIdentity)] {
            try write(["lastKnownAccountUuid": identity], to: "desktop-profiles/\(id)/config.json")
        }
        try state()
    }

    func remove() { try? FileManager.default.removeItem(at: directory) }
    func config(_ id: String) -> String { directory.appending(path: "profiles/\(id)").path }
    func profile(_ id: String) -> String { directory.appending(path: "desktop-profiles/\(id)").path }
    func executable(_ id: String) -> String {
        directory.appending(path: "app-bundles/\(id)/Claude.app/Contents/MacOS/Claude").path
    }

    func state(pointer: String = "personal", selectedStudio: String? = launchNative,
               session: String? = launchSession, studioLoggedIn: Bool = true) throws {
        var workspace: [String: Any] = ["accountId": pointer, "nativeSessionId": launchNative]
        if let session { workspace["cliSessionId"] = session }
        try write(["workspace": workspace, "preferredAccountId": "studio", "accounts": [
            ["id": "personal", "configDir": config("personal"), "loggedIn": true,
             "desktopPid": 111, "desktopExecutable": executable("personal"),
             "desktopProfileDir": profile("personal"), "desktopAccountUuid": personalIdentity,
             "selectedSessionId": launchNative, "unsentDraft": true, "blockedUntil": 9_999_999_999],
            ["id": "studio", "configDir": config("studio"), "loggedIn": studioLoggedIn,
             "desktopPid": 222, "desktopExecutable": executable("studio"),
             "desktopProfileDir": profile("studio"), "desktopAccountUuid": studioIdentity,
             "selectedSessionId": selectedStudio as Any? ?? NSNull()]
        ]], to: "state.json")
    }

    func guardFile(phase: String, owner: String, handoff: Bool = false) throws {
        try write(["phase": phase, "sessionId": launchSession, "permittedConfig": config(owner)],
                  to: handoff ? "handoff.json" : "conversation-guards/\(launchSession).json")
    }

    func write(_ object: [String: Any], to path: String) throws {
        let url = directory.appending(path: path)
        try FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
        try JSONSerialization.data(withJSONObject: object).write(to: url, options: .atomic)
    }

    func target() throws -> WorkspaceLaunchTarget {
        let decision = router.withDecision { $0 }
        guard case .focus(let target) = decision else {
            Issue.record("Expected a verified warm focus route, got \(decision)")
            throw CocoaError(.fileReadCorruptFile)
        }
        return target
    }
}

@Test func warmLaunchKeepsTheWorkspaceAccountWithItsDraftEvenWhenBlocked() throws {
    let fixture = try LaunchFixture()
    defer { fixture.remove() }
    let target = try fixture.target()
    #expect(target.accountID == "personal")
    #expect(target.pid == 111)
}

@Test(arguments: [false, true])
func completedConversationGuardOverridesTheStaleSourcePointer(handoff: Bool) throws {
    let fixture = try LaunchFixture()
    defer { fixture.remove() }
    try fixture.guardFile(phase: "complete", owner: "studio", handoff: handoff)
    #expect(try fixture.target().accountID == "studio")
}

@Test func cancelledConversationGuardRoutesBackToItsPermittedOwner() throws {
    let fixture = try LaunchFixture()
    defer { fixture.remove() }
    try fixture.state(pointer: "studio")
    try fixture.guardFile(phase: "cancelled", owner: "personal")
    #expect(try fixture.target().accountID == "personal")
}

@Test(arguments: [false, true])
func preparingConversationNeverFocusesEitherAccount(handoff: Bool) throws {
    let fixture = try LaunchFixture()
    defer { fixture.remove() }
    try fixture.guardFile(phase: "preparing", owner: "studio", handoff: handoff)
    #expect(fixture.router.withDecision { $0 } == .waiting)
}

@Test func disconnectedGuardOwnerDoesNotFallThroughToAnotherAccount() throws {
    let fixture = try LaunchFixture()
    defer { fixture.remove() }
    try fixture.state(studioLoggedIn: false)
    try fixture.guardFile(phase: "complete", owner: "studio")
    #expect(fixture.router.withDecision { $0 } == .fallback)
}

@Test func stalePointerNeedsTheColdResumePathWhenTheOwnerHasAnotherConversationOpen() throws {
    let fixture = try LaunchFixture()
    defer { fixture.remove() }
    try fixture.state(selectedStudio: "local_770bd673-2f91-44b0-a26f-724777aaca7c")
    try fixture.guardFile(phase: "complete", owner: "studio")
    #expect(fixture.router.withDecision { $0 } == .fallback)
    let restoration = fixture.router.withDecision(restoringAccountID: "studio") { $0 }
    guard case .focus(let target) = restoration else {
        Issue.record("The guarded cold route must be able to restore the permitted owner")
        return
    }
    #expect(target.accountID == "studio")
}

@Test func firstLaunchCanValidateTheEngineSelectedAccountWithoutAWarmWorkspacePointer() throws {
    let fixture = try LaunchFixture()
    defer { fixture.remove() }
    let path = fixture.directory.appending(path: "state.json")
    var state = try #require(JSONSerialization.jsonObject(with: Data(contentsOf: path)) as? [String: Any])
    state.removeValue(forKey: "workspace")
    try fixture.write(state, to: "state.json")
    #expect(fixture.router.withDecision { $0 } == .fallback)
    let restoration = fixture.router.withDecision(restoringAccountID: "personal") { $0 }
    guard case .focus(let target) = restoration else {
        Issue.record("First launch must validate the exact engine-selected account")
        return
    }
    #expect(target.accountID == "personal")
}

@Test func invalidSessionCannotEscapeTheConversationGuardDirectory() throws {
    let fixture = try LaunchFixture()
    defer { fixture.remove() }
    try fixture.state(session: "../../other")
    #expect(fixture.router.withDecision { $0 } == .fallback)
}

@Test func aHeldHandoffLockQueuesActivationInsteadOfBlockingOrRacingCommit() throws {
    let fixture = try LaunchFixture()
    defer { fixture.remove() }
    let descriptor = open(fixture.directory.appending(path: "handoff.lock").path, O_RDONLY)
    defer { close(descriptor) }
    #expect(flock(descriptor, LOCK_EX | LOCK_NB) == 0)
    #expect(fixture.router.withDecision { $0 } == .waiting)
}

@Test func changedDesktopAccountNamespaceRequiresValidationInsteadOfWarmFocus() throws {
    let fixture = try LaunchFixture()
    defer { fixture.remove() }
    try fixture.write(["lastKnownAccountUuid": studioIdentity], to: "desktop-profiles/personal/config.json")
    #expect(fixture.router.withDecision { $0 } == .fallback)
}

private func currentProcessStart() throws -> String {
    let process = Process(), output = Pipe()
    process.executableURL = URL(fileURLWithPath: "/bin/ps")
    process.arguments = ["-p", String(getpid()), "-o", "lstart="]
    process.environment = ["TZ": "UTC", "LC_ALL": "C"]
    process.standardOutput = output
    try process.run()
    let data = output.fileHandleForReading.readDataToEndOfFile()
    process.waitUntilExit()
    return String(decoding: data, as: UTF8.self).trimmingCharacters(in: .whitespacesAndNewlines)
}

@Test func liveConversationWriterOverridesAnUnguardedStalePointer() throws {
    let fixture = try LaunchFixture()
    defer { fixture.remove() }
    try fixture.write(["sessionId": launchSession, "pid": getpid(), "procStart": currentProcessStart(), "status": "working"],
                      to: "profiles/studio/sessions/writer.json")
    #expect(try fixture.target().accountID == "studio")
}

@Test func reusedWriterPIDCannotStealOwnershipFromTheWorkspace() throws {
    let fixture = try LaunchFixture()
    defer { fixture.remove() }
    try fixture.write(["sessionId": launchSession, "pid": getpid(), "procStart": "Thu Jan 1 00:00:00 1970", "status": "working"],
                      to: "profiles/studio/sessions/stale.json")
    #expect(try fixture.target().accountID == "personal")
}

@Test func writerWithoutAProcessStartCannotClaimConversationOwnership() throws {
    let fixture = try LaunchFixture()
    defer { fixture.remove() }
    try fixture.write(["sessionId": launchSession, "pid": getpid(), "status": "working"],
                      to: "profiles/studio/sessions/unverified.json")
    #expect(fixture.router.withDecision { $0 } == .fallback)
}

@Test func unknownGuardPhaseRequiresReviewInsteadOfFocusingAStaleSource() throws {
    let fixture = try LaunchFixture()
    defer { fixture.remove() }
    try fixture.guardFile(phase: "invalid", owner: "studio")
    #expect(fixture.router.withDecision { $0 } == .fallback)
}

@Test func twoBusyConversationOwnersRequireTheReviewPath() throws {
    let fixture = try LaunchFixture()
    defer { fixture.remove() }
    let start = try currentProcessStart()
    for id in ["personal", "studio"] {
        try fixture.write(["sessionId": launchSession, "pid": getpid(), "procStart": start, "status": "working"],
                          to: "profiles/\(id)/sessions/writer.json")
    }
    #expect(fixture.router.withDecision { $0 } == .fallback)
}

@Test func exactProcessValidationRejectsSharedBundleIDWithTheWrongExecutableOrNamespace() throws {
    let fixture = try LaunchFixture()
    defer { fixture.remove() }
    let target = try fixture.target()
    let context = WorkspaceProcessContext(executablePath: fixture.executable("personal"),
        arguments: [fixture.executable("personal"), "--user-data-dir=" + fixture.profile("personal")],
        configDirectory: fixture.config("personal"))
    #expect(target.matches(context))
    var other = context
    other.executablePath = fixture.executable("studio")
    #expect(!target.matches(other))
    other = context
    other.arguments = [fixture.executable("personal"), "--user-data-dir=" + fixture.profile("studio")]
    #expect(!target.matches(other))
    other = context
    other.configDirectory = fixture.config("studio")
    #expect(!target.matches(other))
    other = context
    other.arguments.append("--user-data-dir=" + fixture.profile("studio"))
    #expect(!target.matches(other))
}

@Test func processArgumentReadKeepsOnlyTheRuntimeNamespace() throws {
    let context = try #require(WorkspaceProcessContext.read(pid: getpid()))
    #expect(!context.executablePath.isEmpty)
    #expect(!context.arguments.isEmpty)
    #expect(context.configDirectory == ProcessInfo.processInfo.environment["CLAUDE_CONFIG_DIR"])
    #expect(WorkspaceProcessContext.read(pid: -1) == nil)
}
