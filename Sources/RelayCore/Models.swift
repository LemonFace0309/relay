import Foundation

public struct Account: Codable, Identifiable, Sendable, Equatable {
    public var id: String
    public var label: String
    public var configDir: String
    public var loggedIn: Bool
    public var email: String?
    public var subscriptionType: String?
    public var plan: String?
    public var duplicateOf: String?
    public var authError: String?
    public var blockedUntil: Double?
    public var isDefault: Bool?
    public var desktopProfileDir: String?
    public var desktopPid: Int32?
    public var desktopObserved: Bool?
    public var desktopAccountUuid: String?
    public var selectedSessionId: String?
    public var selectedTitle: String?
    public var desktopVersionValidated: Bool?
    /// "log" when this Claude hides its per-conversation Remote Control switch.
    public var remoteControlMethod: String?
    public var readsRemoteControlSwitch: Bool { remoteControlMethod != "log" }
    public var backgroundWork: Bool?
    public var desktopIsolationError: Bool?
    public var desktopVersion: String?
    public var historySessionCount: Int?
    public var historyPendingReload: Bool?
    public var historyResumeSessionId: String?
    public var unsentDraft: Bool?
    /// How many other conversations a switch from this account would take along.
    public var carryCount: Int?
    public var continuityIssues: [String]?
    public var toolSetupIssue: String?
    public var remoteSetupIssue: String?

    public var planName: String {
        guard let value = plan ?? subscriptionType, !value.isEmpty else { return "Claude subscription" }
        return value.prefix(1).uppercased() + value.dropFirst()
    }

    public var maskedEmail: String? {
        guard let email, let separator = email.firstIndex(of: "@") else { return nil }
        return String(email[..<separator].prefix(2)) + "•••" + email[separator...]
    }

    public var isReady: Bool { loggedIn && duplicateOf == nil && authError == nil && desktopIsolationError != true && (continuityIssues ?? []).isEmpty && toolSetupIssue == nil && remoteSetupIssue == nil }
}

public struct UsageWindow: Codable, Sendable, Equatable {
    public var usedPercentage: Double
    public var resetsAt: Double?
    /// When Relay last read this window. A window kept from Claude's Usage dialog can be hours old.
    public var observedAt: Double? = nil

    enum CodingKeys: String, CodingKey {
        case usedPercentage = "used_percentage"
        case resetsAt = "resets_at"
        case observedAt
    }

    /// Read more than 15 minutes ago.
    public func isOld(at date: Date) -> Bool {
        guard let observedAt else { return false }
        return date.timeIntervalSince1970 - observedAt > 900
    }

    /// What the panel shows beside the amount: an old reading's age, otherwise when it resets.
    public func detail(at date: Date) -> String {
        if current(at: date) == nil { return "Awaiting report" }
        if let ago = readAgo(at: date) { return ago }
        guard resetsAt != nil else { return "" }
        return resetLabel(at: date).replacingOccurrences(of: "Resets in ", with: "Resets ")
    }

    /// "Read 2h ago" for an old reading, such as one kept from Claude's Usage dialog.
    public func readAgo(at date: Date) -> String? {
        guard isOld(at: date), let observedAt else { return nil }
        let seconds = date.timeIntervalSince1970 - observedAt
        if seconds < 3600 { return "Read \(Int(seconds / 60))m ago" }
        if seconds < 86_400 { return "Read \(Int(seconds / 3600))h ago" }
        return "Read \(Int(seconds / 86_400))d ago"
    }

    public func current(at date: Date) -> Double? {
        guard usedPercentage.isFinite else { return nil }
        if let resetsAt, resetsAt <= date.timeIntervalSince1970 { return nil }
        return min(100, max(0, usedPercentage))
    }

    public func resetLabel(at date: Date) -> String {
        guard let resetsAt else { return "Reset time unavailable" }
        let interval = resetsAt - date.timeIntervalSince1970
        guard interval > 0 else { return "Awaiting next report" }
        if interval < 60 { return "Resets in <1m" }
        if interval < 3600 { return "Resets in \(Int(ceil(interval / 60)))m" }
        if interval < 86_400 {
            let hours = Int(interval) / 3600
            let minutes = (Int(interval) % 3600) / 60
            return "Resets in \(hours)h" + (minutes > 0 ? " \(minutes)m" : "")
        }
        return "Resets " + Date(timeIntervalSince1970: resetsAt).formatted(.dateTime.weekday(.abbreviated).hour().minute())
    }
}

public struct Usage: Codable, Sendable, Equatable {
    public var accountId: String?
    public var updatedAt: Double?
    public var fiveHour: UsageWindow?
    public var sevenDay: UsageWindow?
    /// The windows Claude's Usage dialog listed last time Relay read it.
    public var listed: [String]?
    /// That dialog's windows, kept for showing until they reset. Switching never relies on them.
    public var dialog: [String: UsageWindow]?

    enum CodingKeys: String, CodingKey {
        case accountId, updatedAt, listed, dialog
        case fiveHour = "five_hour"
        case sevenDay = "seven_day"
    }

    /// False only when Claude's Usage dialog lists the account's limits and this window isn't one of them.
    public func lists(_ key: String) -> Bool {
        listed.map { $0.contains(key) } ?? true
    }

    /// What the panel shows for a window: the current reading, else the last Usage dialog's.
    public func shown(_ key: String) -> UsageWindow? {
        (key == "five_hour" ? fiveHour : key == "seven_day" ? sevenDay : nil) ?? dialog?[key]
    }

    public func isStale(at date: Date) -> Bool {
        guard let updatedAt else { return true }
        return date.timeIntervalSince1970 - updatedAt > 900
    }

    public func isLimited(at date: Date) -> Bool {
        [fiveHour, sevenDay].compactMap { $0?.current(at: date) }.contains { $0 >= 100 }
    }

    public func freshness(at date: Date) -> String {
        guard let updatedAt else { return "Waiting for a usage report" }
        let seconds = max(0, date.timeIntervalSince1970 - updatedAt)
        if seconds < 60 { return "Reported just now" }
        if seconds < 3600 { return "Reported \(Int(seconds / 60))m ago" }
        if seconds < 86_400 { return "Reported \(Int(seconds / 3600))h ago" }
        return "Reported \(Int(seconds / 86_400))d ago"
    }
}

public struct SessionRun: Codable, Identifiable, Sendable, Equatable {
    public var id: String
    public var pid: Int32?
    public var cwd: String
    public var sessionId: String?
    public var phase: String
    public var accountId: String?
    public var updatedAt: Double?
    public var switchCount: Int?
    public var message: String?

    public var projectName: String { URL(fileURLWithPath: cwd).lastPathComponent }
    public var isActive: Bool { phase != "closed" }
    public var statusText: String {
        switch phase {
        case "working": "Working"
        case "ready": "Ready"
        case "limited": "At limit"
        case "switching": "Switching"
        case "needsAttention": "Check terminal"
        case "closed": "Saved"
        default: "Starting"
        }
    }
}

public struct Snapshot: Codable, Sendable {
    public var accounts: [Account]
    public var preferredAccountId: String?
    public var automaticSwitching: Bool
    public var usage: [String: Usage]
    public var runs: [SessionRun]
    public var claudeInstalled: Bool
    public var root: String
    public var createdAccountId: String?
    public var installedCommand: String?
    public var desktop: DesktopCapabilities?
    public var handoff: DesktopHandoff?
    public var workspace: WorkspacePointer?
    public var launchAccountId: String?
    public var launchSessionId: String?
    public var launchNeedsReady: Bool?
    public var sharedTools: SharedToolsStatus?
    public var remoteAccess: RemoteAccessPolicy?
    public var desktopVersionIssue: String?
    public var automaticSwitchingPaused: Bool?
    public var moveAll: MoveAllResult?
    /// Conversations a restart of that account's Claude app would interrupt.
    public var reloadBlockers: [String]?

    public var connectedCount: Int { accounts.filter(\.isReady).count }
    public var activeRuns: [SessionRun] { runs.filter(\.isActive) }

    public static func load(directory: URL) throws -> Snapshot {
        let decoder = JSONDecoder()
        var object = try JSONSerialization.jsonObject(with: Data(contentsOf: directory.appending(path: "state.json"))) as? [String: Any] ?? [:]
        var usages: [String: Any] = [:]
        let accounts = object["accounts"] as? [[String: Any]] ?? []
        for account in accounts {
            guard let id = account["id"] as? String,
                  let data = try? Data(contentsOf: directory.appending(path: "usage/\(id).json")),
                  let value = try? JSONSerialization.jsonObject(with: data) else { continue }
            usages[id] = value
        }
        var runs: [[String: Any]] = []
        let files = (try? FileManager.default.contentsOfDirectory(at: directory.appending(path: "runs"), includingPropertiesForKeys: nil)) ?? []
        for file in files where file.pathExtension == "json" {
            guard let data = try? Data(contentsOf: file),
                  var run = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { continue }
            if let pid = run["pid"] as? Int32, kill(pid, 0) != 0 { run["phase"] = "closed" }
            runs.append(run)
        }
        runs.sort { ($0["updatedAt"] as? Double ?? 0) > ($1["updatedAt"] as? Double ?? 0) }
        object["usage"] = usages
        object["runs"] = Array(runs.prefix(20))
        object["root"] = directory.path
        if let handoffData = try? Data(contentsOf: directory.appending(path: "handoff.json")),
           let handoff = try? JSONSerialization.jsonObject(with: handoffData) { object["handoff"] = handoff }
        object["claudeInstalled"] = [".local/bin/claude", "/opt/homebrew/bin/claude", "/usr/local/bin/claude"].contains {
            FileManager.default.isExecutableFile(atPath: $0.hasPrefix("/") ? $0 : FileManager.default.homeDirectoryForCurrentUser.appending(path: $0).path)
        }
        return try decoder.decode(Snapshot.self, from: JSONSerialization.data(withJSONObject: object))
    }
}

public struct DesktopCapabilities: Codable, Sendable {
    public var version: String?
    public var versionValidated: Bool?
    public var accessibilityEnabled: Bool
    public var handoffVerified: Bool
    public var integrationInstalled: Bool
    public var sharedProjectMemoryCount: Int?
}

public struct SharedToolsStatus: Codable, Sendable {
    public var version: Int
    public var tools: [SharedTool]
    public var accountCount: Int
    public var skippedNames: [String]
    public var issue: String?
}

public struct SharedTool: Codable, Identifiable, Sendable {
    public var id: String
    public var label: String
    public var enabled: Bool
    public var transport: String
    public var coordinated: Bool
    public var configuredAccountIds: [String]
    public var conflictAccountIds: [String]
    public var optOutAccountIds: [String]
}

public struct RemoteAccessPolicy: Codable, Sendable {
    public var version: Int
    public var enabled: Bool
}

public struct WorkspacePointer: Codable, Sendable {
    public var accountId: String
    public var nativeSessionId: String?
    public var cliSessionId: String?
}

public struct DesktopHandoff: Codable, Sendable {
    public var id: String
    public var phase: String
    public var sessionId: String
    public var nativeSessionId: String
    public var sourceNativeSessionId: String?
    public var sourceRemoteWasEnabled: Bool?
    public var source: String
    public var target: String
    public var effort: String?
    public var permissionMode: String?
    public var importReady: Bool?
    public var targetToolsNeedRefresh: Bool?
    public var settingsReady: Bool?
    /// Which of model, effort and permission mode the destination's copy still lacks.
    public var settingsMismatch: [String]?
}

public enum HandoffGate {
    /// A move needs the Claude app in Applications, the source and the target on checked builds.
    /// Unknown (unreadable) versions don't block here; prepare decides and explains.
    public static func blockedByUnvalidatedClaude(_ snapshot: Snapshot, source: String, target: String) -> Bool {
        if snapshot.desktop?.versionValidated == false { return true }
        return snapshot.accounts.contains { [source, target].contains($0.id) && $0.desktopVersionValidated == false }
    }
}
