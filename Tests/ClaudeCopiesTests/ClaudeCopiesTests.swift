import AppKit
import Foundation
import Testing
@testable import ClaudeCopies

// A copy of the Claude app for each account: which folder each is, telling its process from any other Claude's, the
// account its folder was made ready for, and in-use.json for Claude · Relay. And Relay's own copy of the Claude app,
// which every account's Claude opens from.

private func temporaryFolder() throws -> URL {
    let folder = FileManager.default.temporaryDirectory.appending(path: "claude-copies-\(UUID().uuidString)",
                                                                  directoryHint: .isDirectory)
    try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
    return folder
}

/// A small app on disk, laid out as Claude's is: an Info.plist naming Claude's ID, an executable, a framework whose
/// Current is a symbolic link, and a resource. Nothing in it can run.
@discardableResult
private func fakeClaude(at app: URL) throws -> URL {
    let files = FileManager.default
    let contents = app.appending(path: "Contents", directoryHint: .isDirectory)
    let versions = contents.appending(path: "Frameworks/Claude Framework.framework/Versions",
                                      directoryHint: .isDirectory)
    for folder in ["MacOS", "Resources"].map({ contents.appending(path: $0) }) + [versions.appending(path: "A")] {
        try files.createDirectory(at: folder, withIntermediateDirectories: true)
    }
    try PropertyListSerialization.data(fromPropertyList: ["CFBundleIdentifier": ClaudeApp.bundleIdentifier],
                                       format: .xml, options: 0).write(to: contents.appending(path: "Info.plist"))
    let executable = contents.appending(path: "MacOS/Claude")
    try Data("not a program".utf8).write(to: executable)
    try files.setAttributes([.posixPermissions: 0o755], ofItemAtPath: executable.path)
    try Data("framework".utf8).write(to: versions.appending(path: "A/Claude Framework"))
    try files.createSymbolicLink(atPath: versions.appending(path: "Current").path, withDestinationPath: "A")
    try Data(repeating: 7, count: 256 * 1024).write(to: contents.appending(path: "Resources/app.asar"))
    return app
}

/// What's in the folder an app is in, the app among it.
private func items(beside app: URL) throws -> [String] {
    try FileManager.default.contentsOfDirectory(atPath: app.deletingLastPathComponent().path)
}

/// Everything in a folder, by its path there: what it is, its permissions, and its contents or where it links, with
/// when it last changed if `dates`.
private func snapshot(_ folder: URL, dates: Bool = false) throws -> [String: String] {
    let files = FileManager.default
    var items: [String: String] = [:]
    for path in try files.subpathsOfDirectory(atPath: folder.path) {
        let item = folder.appending(path: path).path
        let attributes = try files.attributesOfItem(atPath: item)
        let type = attributes[.type] as? FileAttributeType
        var description = "\(type?.rawValue ?? "?") \((attributes[.posixPermissions] as? NSNumber)?.intValue ?? -1)"
        if type == .typeSymbolicLink { description += " -> " + (try files.destinationOfSymbolicLink(atPath: item)) }
        if type == .typeRegular { description += " " + (files.contents(atPath: item)?.base64EncodedString() ?? "") }
        if dates { description += " \((attributes[.modificationDate] as? Date)?.timeIntervalSince1970 ?? 0)" }
        items[path] = description
    }
    return items
}

// MARK: Folders

@Test func eachAccountOnEachMacHasAFolderOfItsOwn() {
    let root = URL(fileURLWithPath: "/tmp/apps", isDirectory: true)
    let mini = URL(string: "https://mac-mini.tail1234.ts.net")!
    let work = ClaudeCopy(root: root, mac: ClaudeCopy.macFolder(for: mini, local: false), plan: "b")
    #expect(work.folder.path == "/tmp/apps/mac-mini.tail1234.ts.net/b")
    #expect(work.profile.path == "/tmp/apps/mac-mini.tail1234.ts.net/b/Profile")
    #expect(work.code.path == "/tmp/apps/mac-mini.tail1234.ts.net/b/Claude Code")
    #expect(work.argument == "--user-data-dir=/tmp/apps/mac-mini.tail1234.ts.net/b/Profile")
    // The same Mac and letter is the same copy, whatever the account is called now.
    #expect(ClaudeCopy(root: root, mac: "mac-mini.tail1234.ts.net", plan: "b") == work)
    #expect(ClaudeCopy(root: root, mac: "mac-mini.tail1234.ts.net", plan: "c") != work)
}

@Test func aMacIsNamedByItsAddressAndThisMacByItself() {
    #expect(ClaudeCopy.macFolder(for: URL(string: "https://mini.tailnet.ts.net")!, local: false) == "mini.tailnet.ts.net")
    #expect(ClaudeCopy.macFolder(for: URL(string: "http://127.0.0.1:8899")!, local: false) == "127.0.0.1-8899")
    #expect(ClaudeCopy.macFolder(for: URL(string: "http://127.0.0.1:7788")!, local: true) == "This Mac")
}

@Test func whateverAHostSendsStaysOneFolder() {
    let root = URL(fileURLWithPath: "/tmp/apps", isDirectory: true)
    #expect(ClaudeCopy(root: root, mac: "mini", plan: "../../etc").folder.path == "/tmp/apps/mini/-..-etc")
    #expect(ClaudeCopy(root: root, mac: "..", plan: "b").folder.path == "/tmp/apps/-/b")
    #expect(ClaudeCopy(root: root, mac: "mini", plan: "a/b:c").folder.path == "/tmp/apps/mini/a-b-c")
    #expect(ClaudeCopy(root: root, mac: "mini", plan: ".hidden").folder.path == "/tmp/apps/mini/hidden")
}

// MARK: Telling a copy's process from any other Claude's

@Test func argumentsAreReadAsTheKernelLaysThemOut() {
    var bytes = withUnsafeBytes(of: Int32(3)) { Array($0) }
    bytes += Array("/Applications/Claude.app/Contents/MacOS/Claude".utf8) + [0, 0, 0, 0]
    bytes += Array("/Applications/Claude.app/Contents/MacOS/Claude".utf8) + [0]
    bytes += Array("--user-data-dir=/tmp/apps/mini/b/Profile".utf8) + [0]
    bytes += Array("--flag with space".utf8) + [0]
    bytes += Array("HOME=/Users/someone".utf8) + [0]
    #expect(ProcessArguments.parse(bytes) == [
        "/Applications/Claude.app/Contents/MacOS/Claude",
        "--user-data-dir=/tmp/apps/mini/b/Profile",
        "--flag with space",
    ])
    #expect(ProcessArguments.parse([]) == [])
    #expect(ProcessArguments.parse(withUnsafeBytes(of: Int32(2)) { Array($0) }) == [])
}

@Test func aCopyIsKnownByItsDataFolderHoweverItsPathIsSpelled() throws {
    // The temporary folder is under /var, which is /private/var: the spelling a launch used isn't always the one
    // Relay builds now.
    let root = try temporaryFolder()
    let copy = ClaudeCopy(root: root, mac: "mini", plan: "b")
    try FileManager.default.createDirectory(at: copy.profile, withIntermediateDirectories: true)
    let claude = "/Applications/Claude.app/Contents/MacOS/Claude"
    #expect(copy.isOpened(by: [claude, copy.argument]))
    let other = copy.profile.path.hasPrefix("/private/") ? String(copy.profile.path.dropFirst(8))
        : "/private" + copy.profile.path
    #expect(copy.isOpened(by: [claude, "--user-data-dir=" + other]))
    // Claude as it usually opens, another copy, or a folder that's gone, isn't it.
    #expect(!copy.isOpened(by: [claude]))
    #expect(!copy.isOpened(by: [claude, ClaudeCopy(root: root, mac: "mini", plan: "c").argument]))
    #expect(!copy.isOpened(by: [claude, "--user-data-dir=/nowhere/b/Profile"]))
}

@Test func thisProcessesOwnArgumentsAreRead() {
    let arguments = ProcessArguments.of(getpid())
    #expect(arguments.count == CommandLine.arguments.count)
    #expect(arguments.first.map { $0.hasSuffix((CommandLine.arguments[0] as NSString).lastPathComponent) } == true)
    #expect(ProcessArguments.of(-1).isEmpty)
}

// MARK: The account a copy is for

@Test func aCopyMadeReadyForOneAccountIsntOpenedAsAnother() throws {
    let copy = ClaudeCopy(root: try temporaryFolder(), mac: "mini", plan: "b")
    #expect(copy.readRecord() == nil)
    try copy.write(ClaudeCopy.Record(account: "Work", email: "ch•••@gmail.com", mac: "Mac mini"))
    let record = try #require(copy.readRecord())
    #expect(record.account == "Work")
    // Renamed in Relay, or signed out on the Mac for now: the same account.
    #expect(!record.isOtherAccount(than: "ch•••@gmail.com"))
    #expect(!record.isOtherAccount(than: nil))
    // The Mac gave this letter to another account.
    #expect(record.isOtherAccount(than: "wo•••@studio.com"))
    #expect(!ClaudeCopy.Record(account: "Work", email: nil, mac: "Mac mini").isOtherAccount(than: "wo•••@studio.com"))
}

// MARK: The account in use, for Claude · Relay

@Test func inUseIsWrittenReadAndTakenAway() throws {
    let root = try temporaryFolder().appending(path: "Claude apps", directoryHint: .isDirectory)
    #expect(ClaudeInUse.read(in: root) == nil)
    let inUse = ClaudeInUse(folder: "/tmp/apps/mini/b", account: "Work", mac: "Mac mini", email: "ch•••@gmail.com")
    try ClaudeInUse.write(inUse, in: root)
    #expect(ClaudeInUse.read(in: root) == inUse)
    try ClaudeInUse.write(nil, in: root)
    #expect(ClaudeInUse.read(in: root) == nil)
    try ClaudeInUse.write(nil, in: root)
}

@Test func theAccountASwitchLeftWhileRelayWasClosedIsTheOneInUseBefore() {   // 2026-12-03
    // Relay for Mac was closed while everything moved from C137 to superhappy, so C137's Claude stayed open. At its
    // next start, in-use.json still names C137's copy: that's the one to quit once superhappy's opens.
    let root = URL(fileURLWithPath: "/tmp/apps", isDirectory: true)
    let superhappy = ClaudeCopy(root: root, mac: "mini.ts.net", plan: "a")
    let before = ClaudeInUse(folder: "/tmp/apps/mini.ts.net/e", account: "C137", mac: "Mac mini")
    #expect(before.left(for: superhappy)?.folder.path == "/tmp/apps/mini.ts.net/e")
    #expect(ClaudeInUse(folder: "/tmp/apps/mini.ts.net/a/", account: "superhappy", mac: "Mac mini")
        .left(for: superhappy) == nil)  // no switch
    #expect(ClaudeInUse(folder: "/tmp/apps/other.ts.net/e", account: "C137", mac: "Other")
        .left(for: superhappy) == nil)  // another Mac's, which this one's switch didn't leave
}

@Test func aTrialKeepsItsCopiesWhereItSays() {
    #expect(ClaudeInUse.root([:]) == ClaudeInUse.defaultRoot)
    #expect(ClaudeInUse.root(["RELAY_CLAUDE_APPS": ""]) == ClaudeInUse.defaultRoot)
    #expect(ClaudeInUse.root(["RELAY_CLAUDE_APPS": "/tmp/trial/claude-apps"]).path == "/tmp/trial/claude-apps")
    #expect(ClaudeInUse.defaultRoot.path.hasSuffix("Library/Application Support/Claude Relay/Claude apps"))
}

// MARK: Relay's copy of the Claude app

@Test func relaysCopyOfClaudeIsOneForEveryAccountWhereSpotlightAndLaunchersDontLook() {
    let root = URL(fileURLWithPath: "/tmp/apps", isDirectory: true)
    #expect(ClaudeApp.relayCopy(in: root).path == "/tmp/apps/App.noindex/Claude (Relay).app")
    let copy = ClaudeApp.relayCopy(in: ClaudeInUse.defaultRoot)
    #expect(copy.path.hasSuffix("Library/Application Support/Claude Relay/Claude apps/App.noindex/Claude (Relay).app"))
    // Spotlight skips a folder whose name ends in .noindex, so it never lists the copy as a second Claude.
    #expect(copy.deletingLastPathComponent().pathExtension == "noindex")
    // Launchers that list the apps in the Applications folders never come across it.
    let home = FileManager.default.homeDirectoryForCurrentUser
    for applications in ["/Applications", "/System/Applications", home.appending(path: "Applications").path] {
        #expect(!ClaudeApp.isInside(copy, URL(fileURLWithPath: applications, isDirectory: true)))
    }
    // An account's folder is never it, whatever a host or an account is called.
    #expect(ClaudeCopy(root: root, mac: ClaudeApp.copyFolder, plan: ClaudeApp.copyName).folder.path
        == "/tmp/apps/App.noindex/Claude -Relay-.app")
}

@Test func theClaudeAppInstalledIsTheUsersOwnAndNeverRelays() {
    let root = URL(fileURLWithPath: "/tmp/apps", isDirectory: true)
    let own = URL(fileURLWithPath: "/Applications/Claude.app", isDirectory: true)
    let another = URL(fileURLWithPath: "/Users/someone/Applications/Claude.app", isDirectory: true)
    let relays = ClaudeApp.relayCopy(in: root)
    let inCopies = URL(fileURLWithPath: "/tmp/apps/mini/b/Claude.app", isDirectory: true)
    let trials = ClaudeApp.relayCopy(in: URL(fileURLWithPath: "/tmp/trial/claude-apps", isDirectory: true))
    // The one macOS opens for Claude's ID, while it's the user's own.
    #expect(ClaudeApp.installed(preferred: own, all: [relays, another, own], root: root) == own)
    // Relay's, as while its copy is a version ahead: the first other one macOS knows.
    let all = [relays, inCopies, trials, another, own]
    #expect(ClaudeApp.installed(preferred: relays, all: all, root: root) == another)
    #expect(ClaudeApp.installed(preferred: inCopies, all: [inCopies, own], root: root) == own)
    #expect(ClaudeApp.installed(preferred: nil, all: [own], root: root) == own)
    // Only Relay's, or none.
    #expect(ClaudeApp.installed(preferred: relays, all: [relays, inCopies, trials], root: root) == nil)
    #expect(ClaudeApp.installed(preferred: nil, all: [], root: root) == nil)
    // A folder whose name only starts as the copies' folder's isn't in it.
    let beside = URL(fileURLWithPath: "/tmp/apps 2/Claude.app", isDirectory: true)
    #expect(ClaudeApp.installed(preferred: beside, all: [beside], root: root) == beside)
}

@Test func anAppInTheCopiesFolderIsRelaysHoweverItsPathIsSpelled() throws {
    // macOS names an app by its real path, /private/var for the temporary folder, while Relay builds the copies'
    // folder from the home folder, or a trial's from /tmp.
    let root = try temporaryFolder()
    defer { try? FileManager.default.removeItem(at: root) }
    let app = root.appending(path: "mini/b/Claude.app", directoryHint: .isDirectory)
    try FileManager.default.createDirectory(at: app, withIntermediateDirectories: true)
    let spelled = URL(fileURLWithPath: app.path.hasPrefix("/private/") ? String(app.path.dropFirst(8))
                                           : "/private" + app.path, isDirectory: true)
    #expect(ClaudeApp.installed(preferred: spelled, all: [], root: root) == nil)
    #expect(ClaudeApp.installed(preferred: nil, all: [spelled], root: root) == nil)
}

@Test func relaysCopyIsMadeWhenMissingByACloneUnderATemporaryNameThenRenamed() throws {
    let folder = try temporaryFolder()
    defer { try? FileManager.default.removeItem(at: folder) }
    let root = folder.appending(path: "Claude apps", directoryHint: .isDirectory)
    let installed = try fakeClaude(at: folder.appending(path: "Applications/Claude.app", directoryHint: .isDirectory))
    let copy = ClaudeApp.relayCopy(in: root)
    var clones: [(source: URL, destination: URL)] = []
    let app = ClaudeApp.appToOpen(in: root, installed: installed) { source, destination in
        clones.append((source, destination))
        // Never straight to the copy's own name, where a copy half made could be opened.
        #expect(!FileManager.default.fileExists(atPath: copy.path))
        try FileManager.default.copyItem(at: source, to: destination)
    }
    #expect(app == copy)
    #expect(clones.count == 1)
    let clone = try #require(clones.first)
    #expect(clone.source == installed)
    // Beside it, out of Spotlight too, under a name macOS never takes for an app, and renamed.
    #expect(clone.destination.deletingLastPathComponent().path == copy.deletingLastPathComponent().path)
    #expect(clone.destination.lastPathComponent != ClaudeApp.copyName)
    #expect(clone.destination.pathExtension != "app")
    #expect(try items(beside: copy) == [ClaudeApp.copyName])
    #expect(try snapshot(copy) == snapshot(installed))
    // Made once: the next time, it's opened as it is.
    #expect(ClaudeApp.appToOpen(in: root, installed: installed) { _, _ in Issue.record("Cloned again") } == copy)
}

@Test func aCloneThatFailsOpensTheClaudeAppInstalledAndLeavesNothingHalfMade() throws {
    let folder = try temporaryFolder()
    defer { try? FileManager.default.removeItem(at: folder) }
    let root = folder.appending(path: "Claude apps", directoryHint: .isDirectory)
    let installed = try fakeClaude(at: folder.appending(path: "Applications/Claude.app", directoryHint: .isDirectory))
    let app = ClaudeApp.appToOpen(in: root, installed: installed) { _, destination in
        // Partway, then refused, as across volumes or on one without clones.
        try FileManager.default.createDirectory(at: destination.appending(path: "Contents"),
                                                withIntermediateDirectories: true)
        throw POSIXError(.EXDEV)
    }
    #expect(app == installed)
    #expect(!FileManager.default.fileExists(atPath: ClaudeApp.relayCopy(in: root).path))
    #expect(try items(beside: ClaudeApp.relayCopy(in: root)).isEmpty)
    // Tried again the next time.
    var tried = false
    #expect(ClaudeApp.appToOpen(in: root, installed: installed) { _, _ in
        tried = true
        throw POSIXError(.ENOTSUP)
    } == installed)
    #expect(tried)
    // With neither the copy nor the Claude app, nothing to open.
    #expect(ClaudeApp.appToOpen(in: root, installed: nil) { _, _ in Issue.record("Cloned nothing") } == nil)
}

@Test func relaysCopyOnceMadeIsNeverTouchedAgain() throws {
    let folder = try temporaryFolder()
    defer { try? FileManager.default.removeItem(at: folder) }
    let root = folder.appending(path: "Claude apps", directoryHint: .isDirectory)
    let installed = try fakeClaude(at: folder.appending(path: "Applications/Claude.app", directoryHint: .isDirectory))
    let copy = try fakeClaude(at: ClaudeApp.relayCopy(in: root))
    // As Claude's own updater left it, a version ahead of the Claude app installed.
    try Data("updated".utf8).write(to: copy.appending(path: "Contents/Resources/app.asar"))
    let before = try snapshot(copy, dates: true)
    #expect(ClaudeApp.appToOpen(in: root, installed: installed) { _, _ in Issue.record("Cloned over it") } == copy)
    #expect(try snapshot(copy, dates: true) == before)
    // One that isn't Claude's app just now, as partway through an update, is left as it is too, and the Claude app
    // installed opens instead.
    try FileManager.default.removeItem(at: copy.appending(path: "Contents/Info.plist"))
    let partway = try snapshot(copy, dates: true)
    #expect(ClaudeApp.appToOpen(in: root, installed: installed) { _, _ in Issue.record("Cloned over it") } == installed)
    #expect(try snapshot(copy, dates: true) == partway)
}

@Test func aCopyLeftHalfMadeIsTakenAwayOnceTheCopyIsReadyUnlessItMayStillBeMaking() throws {
    let folder = try temporaryFolder()
    defer { try? FileManager.default.removeItem(at: folder) }
    let root = folder.appending(path: "Claude apps", directoryHint: .isDirectory)
    let installed = try fakeClaude(at: folder.appending(path: "Applications/Claude.app", directoryHint: .isDirectory))
    var making: URL?
    let copy = try #require(ClaudeApp.appToOpen(in: root, installed: installed) { source, destination in
        making = destination
        try FileManager.default.copyItem(at: source, to: destination)
    })
    // As if Relay had stopped between a clone and its rename: the copy it was making is still there.
    let leftover = try fakeClaude(at: try #require(making))
    try Data().write(to: copy.deletingLastPathComponent().appending(path: ".DS_Store"))
    let before = try snapshot(copy, dates: true)
    // Within 10 minutes it may be Relay's other app making the copy now, so it stays.
    #expect(ClaudeApp.appToOpen(in: root, installed: installed, now: .now.addingTimeInterval(5 * 60)) { _, _ in
        Issue.record("Cloned again")
    } == copy)
    #expect(FileManager.default.fileExists(atPath: leftover.path))
    // After that, it's taken away, and nothing else is.
    #expect(ClaudeApp.appToOpen(in: root, installed: installed, now: .now.addingTimeInterval(11 * 60)) { _, _ in
        Issue.record("Cloned again")
    } == copy)
    #expect(!FileManager.default.fileExists(atPath: leftover.path))
    #expect(try items(beside: copy).sorted() == [".DS_Store", ClaudeApp.copyName])
    #expect(try snapshot(copy, dates: true) == before)
}

@Test func aCopyMadeMeanwhileByAnotherOfRelaysAppsIsKept() throws {
    let folder = try temporaryFolder()
    defer { try? FileManager.default.removeItem(at: folder) }
    let root = folder.appending(path: "Claude apps", directoryHint: .isDirectory)
    let installed = try fakeClaude(at: folder.appending(path: "Applications/Claude.app", directoryHint: .isDirectory))
    let copy = ClaudeApp.relayCopy(in: root)
    let theirs = copy.appending(path: "Contents/Resources/made by")
    let app = ClaudeApp.appToOpen(in: root, installed: installed) { source, destination in
        try FileManager.default.copyItem(at: source, to: destination)
        // Claude · Relay made it first.
        try fakeClaude(at: copy)
        try Data("Claude · Relay".utf8).write(to: theirs)
    }
    #expect(app == copy)
    #expect(FileManager.default.contents(atPath: theirs.path) == Data("Claude · Relay".utf8))
    #expect(try items(beside: copy) == [ClaudeApp.copyName])
}

@Test func aRealCloneOfAnAppIsWholeWithItsLinksAndModes() throws {
    let folder = try temporaryFolder()
    defer { try? FileManager.default.removeItem(at: folder) }
    let root = folder.appending(path: "Claude apps", directoryHint: .isDirectory)
    let installed = try fakeClaude(at: folder.appending(path: "Applications/Claude.app", directoryHint: .isDirectory))
    let copy = ClaudeApp.relayCopy(in: root)
    #expect(ClaudeApp.appToOpen(in: root, installed: installed, clone: ClaudeApp.clone) == copy)
    #expect(try snapshot(copy) == snapshot(installed))
    let current = copy.appending(path: "Contents/Frameworks/Claude Framework.framework/Versions/Current")
    #expect(try FileManager.default.destinationOfSymbolicLink(atPath: current.path) == "A")
    #expect(FileManager.default.isExecutableFile(atPath: copy.appending(path: "Contents/MacOS/Claude").path))
    #expect(try items(beside: copy) == [ClaudeApp.copyName])
    // A clone never lands on anything already there.
    #expect(throws: POSIXError(.EEXIST)) { try ClaudeApp.clone(installed, to: copy) }
}

@Test func anAccountsClaudeIsKnownWhicheverAppItOpenedFrom() {
    let root = URL(fileURLWithPath: "/tmp/apps", isDirectory: true)
    let account = ClaudeCopy(root: root, mac: "mini", plan: "b")
    let fromCopy = ClaudeApp.relayCopy(in: root).appending(path: "Contents/MacOS/Claude").path
    // Opened from the Claude app installed, before Relay had its copy, or from the copy since: found, and brought
    // forward or quit, either way.
    #expect(account.isOpened(by: ["/Applications/Claude.app/Contents/MacOS/Claude", account.argument]))
    #expect(account.isOpened(by: [fromCopy, account.argument]))
    // Claude opened from the copy with no folder of an account's isn't one.
    #expect(!account.isOpened(by: [fromCopy]))
}

@MainActor @Test func anAccountsClaudeOpensFromRelaysCopyAsItDidFromTheClaudeApp() async throws {
    let folder = try temporaryFolder()
    defer { try? FileManager.default.removeItem(at: folder) }
    let root = folder.appending(path: "Claude apps", directoryHint: .isDirectory)
    let installed = try fakeClaude(at: folder.appending(path: "Applications/Claude.app", directoryHint: .isDirectory))
    let account = ClaudeCopy(root: root, mac: "mini", plan: "b")
    var opened: [(app: URL, configuration: NSWorkspace.OpenConfiguration)] = []
    // The first time, made and opened.
    try await ClaudeApp.open(account, in: root, installed: installed,
                             clone: { try FileManager.default.copyItem(at: $0, to: $1) }) { opened.append(($0, $1)) }
    // Ready, so opened as it is.
    try await ClaudeApp.open(account, in: root, installed: installed,
                             clone: { _, _ in Issue.record("Cloned again") }) { opened.append(($0, $1)) }
    #expect(opened.map(\.app) == [ClaudeApp.relayCopy(in: root), ClaudeApp.relayCopy(in: root)])
    // With the account's own folders, as a new instance each time, as before.
    for configuration in opened.map(\.configuration) {
        #expect(configuration.arguments == [account.argument])
        #expect(configuration.environment == ["CLAUDE_CONFIG_DIR": account.code.path])
        #expect(configuration.createsNewApplicationInstance)
        #expect(configuration.activates)
        #expect(!configuration.addsToRecentItems)
    }
    #expect(FileManager.default.fileExists(atPath: account.profile.path))
    #expect(FileManager.default.fileExists(atPath: account.code.path))
}

@MainActor @Test func withoutRelaysCopyAnAccountsClaudeOpensFromTheClaudeAppOrNotAtAll() async throws {
    let folder = try temporaryFolder()
    defer { try? FileManager.default.removeItem(at: folder) }
    let root = folder.appending(path: "Claude apps", directoryHint: .isDirectory)
    let installed = try fakeClaude(at: folder.appending(path: "Applications/Claude.app", directoryHint: .isDirectory))
    let account = ClaudeCopy(root: root, mac: "mini", plan: "b")
    var opened: [URL] = []
    try await ClaudeApp.open(account, in: root, installed: installed,
                             clone: { _, _ in throw POSIXError(.EXDEV) }) { app, _ in opened.append(app) }
    #expect(opened == [installed])
    await #expect(throws: ClaudeAppError.notInstalled) {
        try await ClaudeApp.open(account, in: root, installed: nil,
                                 clone: { _, _ in Issue.record("Cloned nothing") }) { _, _ in Issue.record("Opened") }
    }
}
