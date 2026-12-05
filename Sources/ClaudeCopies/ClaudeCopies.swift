import AppKit
import Darwin
import os

/// A copy of the Claude app with a sign-in of its own, for one account.
///
/// It is Relay's copy of the Claude app (`ClaudeApp.relayCopy`), opened with a data folder of its own
/// (`--user-data-dir`, where Claude keeps everything, its sign-in among it) and a Claude Code folder of its own
/// (`CLAUDE_CONFIG_DIR`). So it never touches the sign-in of the Claude app as it usually opens, or Claude Code's on
/// this Mac. Relay chooses the folders, and never reads what Claude keeps in them.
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
        /// Who it signs in as, masked as the host shows it ("pe•••@example.com"). Nil while unknown.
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

    /// The copy a switch left while Relay for Mac wasn't open to follow it: the one this record names, when it's
    /// another account's on the same Mac as `going`, the account in use now. Nil when it's `going`, or on another Mac.
    public func left(for going: ClaudeCopy) -> ClaudeCopy? {
        let named = URL(fileURLWithPath: folder, isDirectory: true).standardizedFileURL
        let now = going.folder.standardizedFileURL
        guard named.path != now.path,
              named.deletingLastPathComponent().path == now.deletingLastPathComponent().path else { return nil }
        return ClaudeCopy(folder: URL(fileURLWithPath: folder, isDirectory: true))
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

/// Anthropic's Claude app: the user's own, as installed; Relay's copy of it, which every account's Claude opens from;
/// and the account's Claudes that run.
///
/// Relay's copy keeps the user's own Claude an app of its own. macOS tells apps with one ID apart by their path, as it
/// does Xcode and Xcode-beta, so opening Claude from the Dock, Spotlight or a shortcut opens the user's own, never an
/// account's, and an account's Claude has a Dock icon of its own.
@MainActor
public enum ClaudeApp {
    nonisolated public static let bundleIdentifier = "com.anthropic.claudefordesktop"

    /// Relay's copy of the Claude app. Finder shows this name, and the Dock and ⌘-Tab show the app's own, Claude:
    /// nothing inside the copy may change, or its signature breaks.
    nonisolated public static let copyName = "Claude (Relay).app"

    /// The copy's folder, in the copies' folder. Spotlight skips a folder whose name ends in .noindex, so it never
    /// lists the copy as a second Claude, which it could rank above the user's own once the copy has opened often.
    nonisolated static let copyFolder = "App.noindex"

    /// Relay's copy made, or why it wasn't, for a later `log show`.
    nonisolated private static let log = Logger(subsystem: "com.charles.relayformac", category: "claude-app")

    /// The user's own Claude app, as installed, or nil: the one macOS opens for Claude unless that's Relay's copy,
    /// which macOS knows by Claude's ID too, else the first other one macOS knows. Never Relay's copy, or anything in
    /// the copies' folder, `root`.
    public static func installed(outside root: URL) -> URL? {
        installed(preferred: NSWorkspace.shared.urlForApplication(withBundleIdentifier: bundleIdentifier),
                  all: NSWorkspace.shared.urlsForApplications(withBundleIdentifier: bundleIdentifier), root: root)
    }

    /// `preferred`, the one macOS opens for Claude's ID, unless it's Relay's; else the first of `all`, every app macOS
    /// knows by that ID, that isn't.
    nonisolated static func installed(preferred: URL?, all: [URL], root: URL) -> URL? {
        let own = { (app: URL) in !isRelays(app, root: root) }
        if let preferred, own(preferred) { return preferred }
        return all.first(where: own)
    }

    /// Whether an app is Relay's: a copy Relay made, wherever its copies' folder is (a trial's has its own), or
    /// anything in `root`.
    nonisolated static func isRelays(_ app: URL, root: URL) -> Bool {
        app.lastPathComponent == copyName || isInside(app, root)
    }

    /// Whether `item` is `folder` or in it, however either path is spelled (/tmp or /private/tmp, a symlinked home).
    nonisolated static func isInside(_ item: URL, _ folder: URL) -> Bool {
        let within = { (item: String, folder: String) in
            URL(fileURLWithPath: item).standardizedFileURL.pathComponents
                .starts(with: URL(fileURLWithPath: folder).standardizedFileURL.pathComponents)
        }
        if within(item.path, folder.path) { return true }
        guard let item = ClaudeCopy.realPath(item.path), let folder = ClaudeCopy.realPath(folder.path) else {
            return false
        }
        return within(item, folder)
    }

    /// Relay's copy of the Claude app for the copies in `root`: one for every account and every Mac, each opening it
    /// with its own folders. It's in App.noindex, beside the Macs' folders and in-use.json, where neither Spotlight
    /// nor a launcher that lists the Applications folders comes across it.
    nonisolated public static func relayCopy(in root: URL) -> URL {
        root.appending(path: copyFolder, directoryHint: .isDirectory)
            .appending(path: copyName, directoryHint: .isDirectory)
    }

    /// The app an account's Claude opens from: Relay's copy, made from the Claude app installed when it's missing;
    /// the Claude app installed itself when the copy can't be made, as on a volume without clones, or isn't Claude's
    /// app just now. Nil with neither.
    ///
    /// Relay never edits, replaces or deletes its copy once it's made. Claude's own updater keeps it current, macOS
    /// can refuse changes to another developer's app once it has opened, and replacing it could break one that runs.
    /// Copies left half made beside it go once it's there (`clearLeftovers`).
    nonisolated static func appToOpen(in root: URL, installed: URL?, now: Date = .now,
                                      clone: (URL, URL) throws -> Void) -> URL? {
        let copy = relayCopy(in: root)
        if isClaude(copy) {
            clearLeftovers(beside: copy, now: now)
            return copy
        }
        guard let installed else { return nil }
        if FileManager.default.fileExists(atPath: copy.path) {
            log.error("\(copy.path, privacy: .public) isn't Claude's app just now, so it's left as it is and \(installed.path, privacy: .public) opens")
            return installed
        }
        do {
            try make(copy, from: installed, clone: clone)
            return copy
        } catch {
            log.error("Couldn't make \(copy.path, privacy: .public) from \(installed.path, privacy: .public), so that opens: \(error, privacy: .public)")
            return installed
        }
    }

    /// Clones `installed` to `copy`, under a temporary name beside it and then renamed, so a copy half made is never
    /// opened, and one Relay's other app made meanwhile is never replaced.
    nonisolated static func make(_ copy: URL, from installed: URL, clone: (URL, URL) throws -> Void) throws {
        let folder = copy.deletingLastPathComponent()
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        // Hidden, and with no .app at its end, so macOS never takes it for an app.
        let making = folder.appending(path: ".\(copyName)-\(UUID().uuidString)\(makingEnd)",
                                      directoryHint: .isDirectory)
        do {
            try clone(installed, making)
            guard renamex_np(making.path, copy.path, UInt32(RENAME_EXCL)) == 0 else {
                throw POSIXError(POSIXErrorCode(rawValue: errno) ?? .EIO)
            }
            log.notice("Made \(copy.path, privacy: .public), a clone of \(installed.path, privacy: .public)")
        } catch {
            try? FileManager.default.removeItem(at: making)
            // Made meanwhile, as by Claude · Relay while Relay for Mac made it too: that one stands.
            guard isClaude(copy) else { throw error }
            log.notice("\(copy.path, privacy: .public) was made meanwhile, and stands")
        }
    }

    /// How the name of a copy being made ends.
    nonisolated static let makingEnd = ".making"

    /// How long a copy can take to make, at most: longer than any clone takes, or a rename after it.
    nonisolated static let makingTime: TimeInterval = 10 * 60

    /// Takes away copies left half made beside `copy`, as by Relay stopping between a clone and its rename: each keeps
    /// the Claude app it was cloned from, about 650 MB once Claude updates. One changed in the last 10 minutes may be
    /// Relay's other app making the copy now, and stays. Its creation date can't tell, as a clone keeps the
    /// original's, so it's judged by when its attributes last changed, which a clone can't keep.
    nonisolated static func clearLeftovers(beside copy: URL, now: Date) {
        let folder = copy.deletingLastPathComponent()
        guard let names = try? FileManager.default.contentsOfDirectory(atPath: folder.path) else { return }
        for name in names where name.hasPrefix(".") && name.hasSuffix(makingEnd) {
            let leftover = folder.appending(path: name, directoryHint: .isDirectory)
            guard let changed = try? leftover.resourceValues(forKeys: [.attributeModificationDateKey])
                    .attributeModificationDate,
                  now.timeIntervalSince(changed) > makingTime else { continue }
            do {
                try FileManager.default.removeItem(at: leftover)
                log.notice("Took away \(leftover.path, privacy: .public), a copy left half made")
            } catch {
                log.error("Couldn't take away \(leftover.path, privacy: .public), a copy left half made: \(error, privacy: .public)")
            }
        }
    }

    /// An APFS clone of a whole app (clonefile(2)): its data is the original's until either changes, so it takes no
    /// space and no time. Throws where clones can't be made, as across volumes or on one that isn't APFS, and never
    /// copies instead.
    nonisolated static func clone(_ source: URL, to destination: URL) throws {
        guard clonefile(source.path, destination.path, 0) == 0 else {
            throw POSIXError(POSIXErrorCode(rawValue: errno) ?? .EIO)
        }
    }

    /// Whether an app is Claude's, by the ID its Info.plist names.
    nonisolated static func isClaude(_ app: URL) -> Bool {
        NSDictionary(contentsOf: app.appending(path: "Contents/Info.plist"))?["CFBundleIdentifier"] as? String
            == bundleIdentifier
    }

    /// The copy's processes while it runs, opened from Relay's copy of the Claude app or, before there was one, from
    /// the Claude app installed. Claude as it usually opens, or opened with any other folder, is never among them.
    public static func running(_ copy: ClaudeCopy) -> [NSRunningApplication] {
        NSRunningApplication.runningApplications(withBundleIdentifier: bundleIdentifier).filter {
            !$0.isTerminated && copy.isOpened(by: ProcessArguments.of($0.processIdentifier))
        }
    }

    /// Brings the copy forward while it shows a window, and opens it otherwise, from Relay's copy of the Claude app in
    /// `root`. Claude doesn't keep one copy to a folder by itself, so a running copy is never opened again: one with
    /// no window on the screen quits first, as only its Dock icon could ask it for a window.
    public static func open(_ copy: ClaudeCopy, in root: URL) async throws {
        try await open(copy, in: root, installed: installed(outside: root), clone: clone(_:to:)) { app, configuration in
            _ = try await NSWorkspace.shared.openApplication(at: app, configuration: configuration)
        }
    }

    /// `open`, given what it touches of the Mac: the Claude app installed, how a clone is made, and how an app opens.
    static func open(_ copy: ClaudeCopy, in root: URL, installed: URL?, clone: (URL, URL) throws -> Void,
                     launch: (URL, NSWorkspace.OpenConfiguration) async throws -> Void) async throws {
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
        guard let claude = appToOpen(in: root, installed: installed, clone: clone) else {
            throw ClaudeAppError.notInstalled
        }
        try FileManager.default.createDirectory(at: copy.profile, withIntermediateDirectories: true)
        try FileManager.default.createDirectory(at: copy.code, withIntermediateDirectories: true)
        let configuration = NSWorkspace.OpenConfiguration()
        // Every account's Claude opens from the one copy, and two run at once while a switch goes from one to another.
        configuration.createsNewApplicationInstance = true
        configuration.arguments = [copy.argument]
        // Added to the variables Claude opens with as usual.
        configuration.environment = ["CLAUDE_CONFIG_DIR": copy.code.path]
        configuration.addsToRecentItems = false
        configuration.activates = true
        try await launch(claude, configuration)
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
