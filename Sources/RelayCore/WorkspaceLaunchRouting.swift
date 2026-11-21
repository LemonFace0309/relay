import Darwin
import Foundation

public struct WorkspaceLaunchTarget: Sendable, Equatable {
    public let accountID: String
    public let pid: Int32
    public let executablePath: String
    public let profileDirectory: String
    public let configDirectory: String
    public let isDefault: Bool
    public let workspaceSessionID: String?

    public func matches(_ process: WorkspaceProcessContext) -> Bool {
        guard canonical(process.executablePath) == canonical(executablePath),
              process.arguments.first.map(canonical) == canonical(executablePath) else { return false }
        var profiles: [String] = []
        var index = 1
        while index < process.arguments.count {
            let argument = process.arguments[index]
            if argument.hasPrefix("--user-data-dir=") {
                profiles.append(String(argument.dropFirst("--user-data-dir=".count)))
            } else if argument == "--user-data-dir" {
                index += 1
                guard index < process.arguments.count else { return false }
                profiles.append(process.arguments[index])
            }
            index += 1
        }
        guard profiles.count <= 1, profiles.allSatisfy({ canonical($0) == canonical(profileDirectory) }) else { return false }
        if isDefault {
            return process.configDirectory == nil || process.configDirectory.map(canonical) == canonical(configDirectory)
        }
        return profiles.count == 1 && process.configDirectory.map(canonical) == canonical(configDirectory)
    }
}

public enum WorkspaceLaunchDecision: Sendable, Equatable {
    case focus(WorkspaceLaunchTarget)
    case waiting
    case fallback
}

public struct WorkspaceProcessContext: Sendable, Equatable {
    public var executablePath: String
    public var arguments: [String]
    public var configDirectory: String?

    public init(executablePath: String, arguments: [String], configDirectory: String?) {
        self.executablePath = executablePath
        self.arguments = arguments
        self.configDirectory = configDirectory
    }

    /// Read argv and retain only the configuration namespace from the environment.
    /// Credentials and other environment values are never returned or logged.
    public static func read(pid: Int32) -> Self? {
        guard pid > 0 else { return nil }
        var mib: [Int32] = [CTL_KERN, KERN_PROCARGS2, pid]
        var count = argumentLimit
        var bytes = [UInt8](repeating: 0, count: count)
        let status = bytes.withUnsafeMutableBytes { buffer in
            sysctl(&mib, u_int(mib.count), buffer.baseAddress, &count, nil, 0)
        }
        guard status == 0, count > MemoryLayout<Int32>.size else { return nil }
        let argumentCount = bytes.withUnsafeBytes { $0.loadUnaligned(as: Int32.self) }
        guard argumentCount > 0, argumentCount <= 65_536 else { return nil }
        var cursor = MemoryLayout<Int32>.size
        func nextString() -> String? {
            guard cursor < count, let end = bytes[cursor..<count].firstIndex(of: 0) else { return nil }
            defer { cursor = end + 1 }
            return String(bytes: bytes[cursor..<end], encoding: .utf8)
        }
        guard let executable = nextString(), !executable.isEmpty else { return nil }
        while cursor < count, bytes[cursor] == 0 { cursor += 1 }
        var arguments: [String] = []
        for _ in 0..<argumentCount {
            guard let argument = nextString() else { return nil }
            arguments.append(argument)
        }
        var configDirectory: String?
        while cursor < count, let value = nextString(), !value.isEmpty {
            if value.hasPrefix("CLAUDE_CONFIG_DIR=") {
                guard configDirectory == nil else { return nil }
                configDirectory = String(value.dropFirst("CLAUDE_CONFIG_DIR=".count))
            }
        }
        return Self(executablePath: executable, arguments: arguments, configDirectory: configDirectory)
    }

    private static let argumentLimit: Int = {
        var mib: [Int32] = [CTL_KERN, KERN_ARGMAX]
        var limit: Int32 = 0
        var size = MemoryLayout<Int32>.size
        guard sysctl(&mib, u_int(mib.count), &limit, &size, nil, 0) == 0, limit > 0 else { return 1_048_576 }
        return Int(limit)
    }()
}

public struct WorkspaceLaunchRouter: Sendable {
    public let directory: URL
    public init(directory: URL) { self.directory = directory }

    public static var defaultDirectory: URL {
        let parent = ProcessInfo.processInfo.environment["RELAY_HOME"].map { URL(fileURLWithPath: $0) } ??
            FileManager.default.homeDirectoryForCurrentUser.appending(path: "Library/Application Support/Claude Relay")
        return parent.appending(path: "Desktop")
    }

    /// Keep the handoff journal stable through the caller's synchronous activation.
    /// Contention queues the open request; it never adds a blocking wait to a hotkey.
    public func withDecision<Result>(restoringAccountID: String? = nil,
                                     _ body: (WorkspaceLaunchDecision) throws -> Result) rethrows -> Result {
        let descriptor = open(directory.appending(path: "handoff.lock").path, O_RDONLY | O_CLOEXEC)
        guard descriptor >= 0 else { return try body(.fallback) }
        defer { close(descriptor) }
        guard flock(descriptor, LOCK_SH | LOCK_NB) == 0 else { return try body(.waiting) }
        return try body((try? resolve(restoringAccountID: restoringAccountID)) ?? .fallback)
    }

    private func resolve(restoringAccountID: String?) throws -> WorkspaceLaunchDecision {
        let decoder = JSONDecoder()
        let state = try decoder.decode(LaunchState.self, from: Data(contentsOf: directory.appending(path: "state.json")))
        let handoff: LaunchGuard? = try readOptional(directory.appending(path: "handoff.json"))
        if handoff?.phase == "preparing" { return .waiting }
        guard let pointer = state.workspace ?? restoringAccountID.map({ WorkspacePointer(accountId: $0) }) else { return .fallback }
        var owner: LaunchAccount?
        if let rawSession = pointer.cliSessionId {
            guard let uuid = UUID(uuidString: rawSession) else { return .fallback }
            let session = uuid.uuidString.lowercased()
            let sessionGuard: LaunchGuard? = try readOptional(directory.appending(path: "conversation-guards/\(session).json"))
            let guardRecord = handoff?.sessionId.flatMap(UUID.init(uuidString:)) == uuid ? handoff : sessionGuard
            if guardRecord?.phase == "preparing" { return .waiting }
            if let guardRecord, !["complete", "cancelled"].contains(guardRecord.phase) { return .fallback }
            if let guardRecord, ["complete", "cancelled"].contains(guardRecord.phase) {
                guard let config = guardRecord.permittedConfig,
                      let account = state.accounts.first(where: { canonical($0.configDir) == canonical(config) }) else { return .fallback }
                owner = account
            } else {
                let writers = try liveWriters(accounts: state.accounts, session: uuid)
                let busy = writers.filter { $0.status != "idle" }
                guard Set(busy.map(\.accountID)).count <= 1 else { return .fallback }
                if let writer = (busy.isEmpty ? writers : busy).min(by: {
                    $0.started == $1.started ? $0.pid < $1.pid : $0.started < $1.started
                }) {
                    owner = state.accounts.first { $0.id == writer.accountID }
                }
            }
        }
        owner = owner ?? state.accounts.first { $0.id == pointer.accountId }
        guard let account = owner, account.loggedIn, account.duplicateOf == nil,
              account.desktopIsolationError != true, let pid = account.desktopPid, pid > 0,
              let profile = account.desktopProfileDir, profile.hasPrefix("/"),
              let identity = account.desktopAccountUuid.flatMap(UUID.init(uuidString:)) else { return .fallback }
        // An ownership change may require navigation. Leave that to the guarded
        // cold path, which also protects a destination's unsent composer.
        if account.id != pointer.accountId, restoringAccountID != account.id {
            guard let native = pointer.nativeSessionId, account.selectedSessionId == native else { return .fallback }
        }
        let profileConfig = try decoder.decode(ProfileIdentity.self, from: Data(contentsOf: URL(fileURLWithPath: profile).appending(path: "config.json")))
        guard profileConfig.lastKnownAccountUuid.flatMap(UUID.init(uuidString:)) == identity else { return .fallback }
        let executable = account.desktopExecutable ?? (account.isDefault == true ? "/Applications/Claude.app/Contents/MacOS/Claude" : "")
        guard executable.hasPrefix("/"), account.configDir.hasPrefix("/") else { return .fallback }
        return .focus(WorkspaceLaunchTarget(accountID: account.id, pid: pid, executablePath: executable,
            profileDirectory: profile, configDirectory: account.configDir, isDefault: account.isDefault == true,
            workspaceSessionID: pointer.cliSessionId))
    }

    private func readOptional<Value: Decodable>(_ url: URL) throws -> Value? {
        do { return try JSONDecoder().decode(Value.self, from: Data(contentsOf: url)) }
        catch CocoaError.fileReadNoSuchFile { return nil }
    }

    private func liveWriters(accounts: [LaunchAccount], session: UUID) throws -> [LaunchWriter] {
        var writers: [LaunchWriter] = []
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.timeZone = TimeZone(secondsFromGMT: 0)
        formatter.dateFormat = "EEE MMM d HH:mm:ss yyyy"
        for account in accounts {
            let root = URL(fileURLWithPath: account.configDir).appending(path: "sessions")
            let files: [URL]
            do { files = try FileManager.default.contentsOfDirectory(at: root, includingPropertiesForKeys: nil) }
            catch CocoaError.fileReadNoSuchFile { continue }
            // This is a runtime directory, never a conversation/history crawl.
            guard files.count <= 512 else { throw CocoaError(.fileReadTooLarge) }
            for file in files where file.pathExtension == "json" {
                guard let record: WriterRecord = try readOptional(file),
                      record.sessionId.flatMap(UUID.init(uuidString:)) == session,
                      let pid = record.pid, let started = processStart(pid: pid) else { continue }
                guard let recordedStart = record.procStart else { throw CocoaError(.fileReadCorruptFile) }
                let normalized = recordedStart.split(whereSeparator: \.isWhitespace).joined(separator: " ")
                guard let expected = formatter.date(from: normalized) else { throw CocoaError(.fileReadCorruptFile) }
                guard floor(expected.timeIntervalSince1970) == floor(started.timeIntervalSince1970) else { continue }
                writers.append(LaunchWriter(accountID: account.id, pid: pid, started: started, status: record.status))
            }
        }
        return writers
    }
}

private func canonical(_ path: String) -> String {
    URL(fileURLWithPath: path).standardizedFileURL.resolvingSymlinksInPath().path
}

private func processStart(pid: Int32) -> Date? {
    guard pid > 0 else { return nil }
    var info = proc_bsdinfo()
    let size = Int32(MemoryLayout<proc_bsdinfo>.size)
    guard proc_pidinfo(pid, PROC_PIDTBSDINFO, 0, &info, size) == size, info.pbi_start_tvsec > 0,
          info.pbi_status != SZOMB else { return nil }
    return Date(timeIntervalSince1970: Double(info.pbi_start_tvsec) + Double(info.pbi_start_tvusec) / 1_000_000)
}

private struct LaunchState: Decodable {
    let accounts: [LaunchAccount]
    let workspace: WorkspacePointer?
}

private struct LaunchAccount: Decodable {
    let id: String
    let configDir: String
    let loggedIn: Bool
    let duplicateOf: String?
    let isDefault: Bool?
    let desktopPid: Int32?
    let desktopExecutable: String?
    let desktopProfileDir: String?
    let desktopAccountUuid: String?
    let desktopIsolationError: Bool?
    let selectedSessionId: String?
}

private struct ProfileIdentity: Decodable { let lastKnownAccountUuid: String? }
private struct LaunchGuard: Decodable {
    let phase: String
    let sessionId: String?
    let permittedConfig: String?
}
private struct WriterRecord: Decodable {
    let sessionId: String?
    let pid: Int32?
    let procStart: String?
    let status: String?
}
private struct LaunchWriter {
    let accountID: String
    let pid: Int32
    let started: Date
    let status: String?
}
