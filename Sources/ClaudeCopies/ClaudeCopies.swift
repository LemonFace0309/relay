import AppKit
import Darwin

/// A copy of the Claude app with a sign-in of its own, for one account.
///
/// It is the Claude app as installed, opened with a data folder of its own (`--user-data-dir`, where Claude keeps
/// everything, its sign-in among it) and a Claude Code folder of its own (`CLAUDE_CONFIG_DIR`). So it never touches
/// the sign-in of the Claude app as it usually opens, or Claude Code's on this Mac. Relay chooses the folders, and
/// never reads what Claude keeps in them.
public struct ClaudeCopy: Hashable, Sendable {
    /// The copy's own folder: Claude's data in Profile, Claude Code's in Claude Code, and Relay's record of the
    /// account it's for in relay.json.
    public let folder: URL

    /// Taken as it's spelled. (Standardizing it would drop a leading /private only once the folder exists, so one
    /// copy could be spelled two ways.)
    public init(folder: URL) {
        self.folder = folder
    }

    /// The copy for the account a plan letter names on one Mac, among the copies in `root`.
    public init(root: URL, mac: String, plan: String) {
        self.init(folder: root.appending(path: Self.folderName(mac), directoryHint: .isDirectory)
            .appending(path: Self.folderName(plan), directoryHint: .isDirectory))
    }

    public var profile: URL { folder.appending(path: "Profile", directoryHint: .isDirectory) }
    public var code: URL { folder.appending(path: "Claude Code", directoryHint: .isDirectory) }
    public var record: URL { folder.appending(path: "relay.json") }

    /// What the copy opens with, which also tells its process from every other Claude's.
    public var argument: String { Self.dataFolderFlag + profile.path }

    static let dataFolderFlag = "--user-data-dir="

    /// Whether a process opened with these arguments is this copy: its data folder is this copy's, however either
    /// path is spelled (/tmp or /private/tmp, a symlinked home).
    public func isOpened(by arguments: [String]) -> Bool {
        guard let path = arguments.first(where: { $0.hasPrefix(Self.dataFolderFlag) })?
            .dropFirst(Self.dataFolderFlag.count) else { return false }
        if path == profile.path { return true }
        guard let theirs = Self.realPath(String(path)), let ours = Self.realPath(profile.path) else { return false }
        return theirs == ours
    }

    /// The path with every symlink resolved, or nil for one that doesn't exist.
    static func realPath(_ path: String) -> String? {
        guard let resolved = realpath(path, nil) else { return nil }
        defer { free(resolved) }
        return String(cString: resolved)
    }

    /// The folder name for a Mac: "This Mac" for Relay Host here, else its address's host name
    /// ("mac-mini.tail1234.ts.net"), with its port when it has one of its own, as a development host does. A Mac
    /// keeps its address when it's renamed, so its copies stay its own.
    public static func macFolder(for url: URL, local: Bool) -> String {
        if local { return "This Mac" }
        var name = url.host(percentEncoded: false) ?? "Mac"
        if let port = url.port, port != 443, port != 80 { name += "-\(port)" }
        return name
    }

    /// A name that stays one folder, whatever a host sends: no slash, colon or leading dot.
    static func folderName(_ name: String) -> String {
        let allowed = CharacterSet.alphanumerics.union(CharacterSet(charactersIn: " ._-·"))
        let kept = String(name.unicodeScalars.map { allowed.contains($0) ? Character($0) : "-" })
        let trimmed = kept.drop { $0 == "." }
        return trimmed.isEmpty ? "-" : String(trimmed)
    }
}

// MARK: The account a copy is for

extension ClaudeCopy {
    /// Which account a copy was last made ready for, kept in its folder. Only Relay's own words: who it should be
    /// signed in as, never anything of Claude's.
    public struct Record: Codable, Equatable, Sendable {
        /// The account's name in Relay, when the record was written.
        public var account: String
        /// Who it signs in as, masked as the host shows it ("ch•••@gmail.com"). Nil while unknown.
        public var email: String?
        /// The Mac it's on, by name.
        public var mac: String

        public init(account: String, email: String?, mac: String) {
            self.account = account
            self.email = email
            self.mac = mac
        }

        /// Whether a copy made ready for this record would be signed in as someone else for an account that signs
        /// in as `email`: a host gives a removed plan's letter to the next account added. Only when both are known.
        public func isOtherAccount(than email: String?) -> Bool {
            guard let before = self.email, let email else { return false }
            return before != email
        }
    }

    public func readRecord() -> Record? {
        guard let data = try? Data(contentsOf: record) else { return nil }
        return try? JSONDecoder().decode(Record.self, from: data)
    }

    public func write(_ record: Record) throws {
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.prettyPrinted, .sortedKeys, .withoutEscapingSlashes]
        try encoder.encode(record).write(to: self.record, options: .atomic)
    }
}

// MARK: The account in use

/// The account in use on the Mac Relay follows, as Relay for Mac last saw it: the copy Claude · Relay opens.
public struct ClaudeInUse: Codable, Equatable, Sendable {
    /// The copy's folder.
    public var folder: String
    /// The account's name in Relay, and the Mac it's in use on, for what Claude · Relay says when it can't open it.
    public var account: String
    public var mac: String
    /// Who it signs in as, masked as the host shows it. Nil while unknown.
    public var email: String?

    public init(folder: String, account: String, mac: String, email: String? = nil) {
        self.folder = folder
        self.account = account
        self.mac = mac
        self.email = email
    }

    public static let fileName = "in-use.json"

    /// ~/Library/Application Support/Claude Relay/Claude apps: the copies, and in-use.json.
    public static var defaultRoot: URL {
        FileManager.default.homeDirectoryForCurrentUser
            .appending(path: "Library/Application Support/Claude Relay/Claude apps", directoryHint: .isDirectory)
    }

    /// The copies' folder, or the one RELAY_CLAUDE_APPS names, for a trial.
    public static func root(_ environment: [String: String]) -> URL {
        guard let path = environment["RELAY_CLAUDE_APPS"], !path.isEmpty else { return defaultRoot }
        return URL(fileURLWithPath: (path as NSString).expandingTildeInPath, isDirectory: true)
    }

    public static func read(in root: URL) -> ClaudeInUse? {
        guard let data = try? Data(contentsOf: root.appending(path: fileName)) else { return nil }
        return try? JSONDecoder().decode(ClaudeInUse.self, from: data)
    }

    /// Writes it, or takes the file away for none.
    public static func write(_ inUse: ClaudeInUse?, in root: URL) throws {
        let file = root.appending(path: fileName)
        guard let inUse else {
            if FileManager.default.fileExists(atPath: file.path) { try FileManager.default.removeItem(at: file) }
            return
        }
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.prettyPrinted, .sortedKeys, .withoutEscapingSlashes]
        try encoder.encode(inUse).write(to: file, options: .atomic)
    }
}

// MARK: Opening and quitting

public enum ClaudeAppError: LocalizedError, Equatable {
    case notInstalled
    case stillQuitting

    public var errorDescription: String? {
        switch self {
        case .notInstalled: "The Claude app isn't installed. Get it from claude.ai/download, then try again."
        case .stillQuitting: "That Claude is still quitting. Try again in a moment."
        }
    }
}

/// Anthropic's Claude app, as installed, and the copies of it that run.
@MainActor
public enum ClaudeApp {
    public static let bundleIdentifier = "com.anthropic.claudefordesktop"

    /// Where the Claude app is installed, or nil.
    public static var installed: URL? {
        NSWorkspace.shared.urlForApplication(withBundleIdentifier: bundleIdentifier)
    }

    /// The copy's processes while it runs. Claude as it usually opens, or opened with any other folder, is never
    /// among them.
    public static func running(_ copy: ClaudeCopy) -> [NSRunningApplication] {
        NSRunningApplication.runningApplications(withBundleIdentifier: bundleIdentifier).filter {
            !$0.isTerminated && copy.isOpened(by: ProcessArguments.of($0.processIdentifier))
        }
    }

    /// Brings the copy forward while it shows a window, and opens it otherwise. Claude doesn't keep one copy to a
    /// folder by itself, so a running copy is never opened again: one with no window on the screen quits first, as
    /// only its Dock icon could ask it for a window.
    public static func open(_ copy: ClaudeCopy) async throws {
        guard let claude = installed else { throw ClaudeAppError.notInstalled }
        if let app = running(copy).first {
            if app.isHidden {
                app.unhide()
                bringForward(app)
                return
            }
            if Windows.shown(by: app.processIdentifier) {
                bringForward(app)
                return
            }
            guard await quit(copy) else { throw ClaudeAppError.stillQuitting }
        }
        try FileManager.default.createDirectory(at: copy.profile, withIntermediateDirectories: true)
        try FileManager.default.createDirectory(at: copy.code, withIntermediateDirectories: true)
        let configuration = NSWorkspace.OpenConfiguration()
        configuration.createsNewApplicationInstance = true
        configuration.arguments = [copy.argument]
        // Added to the variables Claude opens with as usual.
        configuration.environment = ["CLAUDE_CONFIG_DIR": copy.code.path]
        configuration.addsToRecentItems = false
        configuration.activates = true
        _ = try await NSWorkspace.shared.openApplication(at: claude, configuration: configuration)
    }

    /// Quits the copy as Quit in its menu does, and waits for it to finish. False if it still runs after `seconds`.
    @discardableResult
    public static func quit(_ copy: ClaudeCopy, waiting seconds: Double = 5) async -> Bool {
        let pids = running(copy).map(\.processIdentifier)
        for pid in pids { kill(pid, SIGTERM) }
        let deadline = Date.now.addingTimeInterval(seconds)
        while pids.contains(where: { kill($0, 0) == 0 }) {
            guard Date.now < deadline else { return false }
            try? await Task.sleep(for: .milliseconds(100))
        }
        return true
    }

    private static func bringForward(_ app: NSRunningApplication) {
        NSApp?.yieldActivation(to: app)
        if !app.activate(from: .current, options: []) { _ = app.activate(options: []) }
    }
}

/// The windows on the screen, by the process that owns them. Reading their size and layer needs no permission.
enum Windows {
    /// Whether a process shows a window to work in on the screen now: a normal one, bigger than the hidden strips
    /// Claude keeps.
    @MainActor
    static func shown(by pid: pid_t) -> Bool {
        let options: CGWindowListOption = [.optionOnScreenOnly, .excludeDesktopElements]
        let windows = CGWindowListCopyWindowInfo(options, kCGNullWindowID) as? [[String: Any]] ?? []
        return windows.contains { window in
            guard (window[kCGWindowOwnerPID as String] as? NSNumber)?.int32Value == pid,
                  (window[kCGWindowLayer as String] as? NSNumber)?.intValue == 0,
                  let bounds = window[kCGWindowBounds as String] as? NSDictionary,
                  let frame = CGRect(dictionaryRepresentation: bounds as CFDictionary) else { return false }
            return frame.width >= 200 && frame.height >= 200
        }
    }
}

/// A process's arguments, as the kernel keeps them for any process of this user.
public enum ProcessArguments {
    /// Its executable's arguments, the first being its path as launched. Empty for a process that has ended, or
    /// that this user can't read.
    public static func of(_ pid: pid_t) -> [String] {
        var mib: [Int32] = [CTL_KERN, KERN_ARGMAX]
        var argumentMax: Int32 = 0
        var size = MemoryLayout<Int32>.size
        guard sysctl(&mib, 2, &argumentMax, &size, nil, 0) == 0, argumentMax > 0 else { return [] }
        var buffer = [UInt8](repeating: 0, count: Int(argumentMax))
        mib = [CTL_KERN, KERN_PROCARGS2, pid]
        size = buffer.count
        guard sysctl(&mib, 3, &buffer, &size, nil, 0) == 0 else { return [] }
        return parse(Array(buffer.prefix(size)))
    }

    /// KERN_PROCARGS2's layout: the argument count as an Int32, the executable's path, NULs up to the arguments,
    /// then each argument ending in a NUL. The environment comes after them, and isn't read.
    static func parse(_ bytes: [UInt8]) -> [String] {
        let header = MemoryLayout<Int32>.size
        guard bytes.count > header else { return [] }
        let count = Int(bytes.withUnsafeBytes { $0.loadUnaligned(as: Int32.self) })
        var index = header
        while index < bytes.count, bytes[index] != 0 { index += 1 }
        while index < bytes.count, bytes[index] == 0 { index += 1 }
        var arguments: [String] = []
        while arguments.count < count, index < bytes.count {
            let start = index
            while index < bytes.count, bytes[index] != 0 { index += 1 }
            arguments.append(String(decoding: bytes[start..<index], as: UTF8.self))
            index += 1
        }
        return arguments
    }
}
