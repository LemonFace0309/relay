import Foundation

public enum AccountRouting {
    public static func destination(accounts: [Account], usage: [String: Usage], source: String?,
                                   preferred: String?, excluded: Set<String> = [], at now: Date) -> Account? {
        let candidates = accounts.filter {
            $0.id != source && $0.isReady && !excluded.contains($0.id) &&
            ($0.blockedUntil ?? 0) <= now.timeIntervalSince1970 && usage[$0.id]?.isLimited(at: now) != true
        }
        let reported = candidates.filter { account in
            guard let report = usage[account.id], !report.isStale(at: now) else { return false }
            return [report.fiveHour, report.sevenDay].contains { $0?.current(at: now) != nil }
        }
        let pool = reported.isEmpty ? candidates : reported
        return pool.first { $0.id == preferred } ?? pool.first
    }
}

public struct AppOpenQueue: Sendable {
    private var pending = false
    public init() {}
    public mutating func request() { pending = true }
    public mutating func takeIfReady(initialized: Bool, busy: Bool, moving: Bool) -> Bool {
        guard pending, initialized, !busy, !moving else { return false }
        pending = false
        return true
    }
}

public enum LaunchIntent {
    public static func accepts(_ url: URL) -> Bool {
        url.scheme?.lowercased() == "claude-relay" && url.host?.lowercased() == "open" &&
        ["", "/"].contains(url.path) && url.query == nil && url.fragment == nil &&
        url.user == nil && url.password == nil && url.port == nil
    }
    public static func opensWorkspace(arguments: [String], loginItem: Bool) -> Bool {
        !loginItem && !arguments.contains { ["--background", "--show", "--preview"].contains($0) }
    }
}
