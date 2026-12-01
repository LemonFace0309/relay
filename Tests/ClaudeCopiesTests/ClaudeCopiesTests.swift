import Foundation
import Testing
@testable import ClaudeCopies

// A copy of the Claude app for each account: which folder each is, telling its process from any other Claude's, the
// account its folder was made ready for, and in-use.json for Claude · Relay.

private func temporaryFolder() throws -> URL {
    let folder = FileManager.default.temporaryDirectory.appending(path: "claude-copies-\(UUID().uuidString)",
                                                                  directoryHint: .isDirectory)
    try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
    return folder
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

@Test func aTrialKeepsItsCopiesWhereItSays() {
    #expect(ClaudeInUse.root([:]) == ClaudeInUse.defaultRoot)
    #expect(ClaudeInUse.root(["RELAY_CLAUDE_APPS": ""]) == ClaudeInUse.defaultRoot)
    #expect(ClaudeInUse.root(["RELAY_CLAUDE_APPS": "/tmp/trial/claude-apps"]).path == "/tmp/trial/claude-apps")
    #expect(ClaudeInUse.defaultRoot.path.hasSuffix("Library/Application Support/Claude Relay/Claude apps"))
}
