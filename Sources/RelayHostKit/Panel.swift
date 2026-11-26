import Foundation

// How the menu bar panel reads the host: who each plan signs in as and what keeps a move away from it, how each
// folder's server is doing, and the connection.

// MARK: Plans

/// What stands between a plan and its everyday use, the most pressing first.
public enum PlanStanding: Hashable, Sendable {
    case signedOut
    /// A window is at 100% and hasn't reset.
    case limited
    /// The sign-in runs out in `seconds`, or already has at 0 or less.
    case signInExpiring(seconds: Double)

    public var label: String {
        switch self {
        case .signedOut: "Signed out"
        case .limited: "Limited"
        case .signInExpiring(let seconds) where seconds <= 0: "Sign-in expired"
        case .signInExpiring(let seconds) where seconds < 86_400:
            "Sign-in expires in \(max(1, Int((seconds / 3600).rounded(.up))))h"
        case .signInExpiring(let seconds):
            Int(seconds / 86_400) == 1 ? "Sign-in expires in 1 day" : "Sign-in expires in \(Int(seconds / 86_400)) days"
        }
    }
}

extension Plan {
    /// The host's own checks warn this long before a sign-in runs out.
    static let expiryWarning: Double = 3 * 86_400

    /// "ch•••@gmail.com · Max": who it signs in as, and on what subscription.
    public var account: String? {
        let parts = [emailMasked, subscription.map(sentenceCase)].compactMap { $0 }.filter { !$0.isEmpty }
        return parts.isEmpty ? nil : parts.joined(separator: " · ")
    }

    /// Nil while the plan is fine.
    public func standing(at date: Date) -> PlanStanding? {
        if !signedIn || status == .signedOut { return .signedOut }
        if status == .limited { return .limited }
        if let loginExpiresAt {
            let left = loginExpiresAt - date.timeIntervalSince1970
            if left < Self.expiryWarning { return .signInExpiring(seconds: left) }
        }
        return nil
    }

    /// Move everything here can go to it: it's signed in, its sign-in hasn't run out, and it isn't limited.
    public func takesMoves(at date: Date) -> Bool {
        guard signedIn, status != .signedOut, status != .limited else { return false }
        if let loginExpiresAt, loginExpiresAt <= date.timeIntervalSince1970 { return false }
        return true
    }
}

extension TransferProgress {
    /// A Claude Code update starting everything again on the current plan: nothing moves.
    public var isUpdate: Bool { reason == "update" }

    /// Everything starting again on the current plan, for a Claude Code update or a settings change: nothing moves.
    /// A host from before `relaunch` says so only for an update.
    public var isRelaunch: Bool { relaunch ?? isUpdate }
}

extension HostStore {
    /// The move under way: a transfer that isn't everything starting again where it is.
    public var move: TransferProgress? {
        transfer.flatMap { $0.isRelaunch ? nil : $0 }
    }

    /// Why a move, or a change to the folders, has to wait. Nil when it can go ahead.
    public var waitReason: String? {
        if connection != .live { return "Not connected to the mini." }
        if transfer?.isUpdate == true { return "Claude Code is starting everything again for its update." }
        if transfer?.isRelaunch == true { return "Relay is starting the folders again for a settings change." }
        if transfer != nil { return "A move is under way." }
        return nil
    }

    /// The mini's folders Relay doesn't serve yet.
    public func addableProjects(in list: ProjectList) -> [Project] {
        let served = Set(folders.map(\.path))
        return list.projects.filter { !served.contains($0.path) }
    }
}

// MARK: Folders

/// How a folder's server is doing, for its mark.
public enum FolderTone: Hashable, Sendable {
    case serving, starting, blocked, stopped, error
}

extension ServedFolder {
    public var tone: FolderTone {
        switch state {
        case "serving": .serving
        case "starting": .starting
        case "blocked": .blocked
        case "error": .error
        default: .stopped
        }
    }

    /// "Serving", "Starting…", "Blocked", "Stopped", "Error", or a state this client doesn't know, in words.
    public var stateLabel: String {
        switch state {
        case "serving": "Serving"
        case "starting": "Starting…"
        case "blocked": "Blocked"
        case "stopped": "Stopped"
        case "error": "Error"
        default: sentenceCase(state)
        }
    }

    /// The host's sentence about it: what to turn off for a blocked folder, what went wrong for one in error. The
    /// mini's home reads as ~.
    public var note: String? {
        guard let detail, !detail.trimmingCharacters(in: .whitespaces).isEmpty else { return nil }
        return detail.replacing(/\/Users\/[^\/\s]+/, with: "~")
    }

    /// Its environment in Claude, from the server running now. Every start of a server makes a new one.
    public var environmentURL: URL? {
        guard let url, !url.isEmpty else { return nil }
        return URL(string: url)
    }
}

/// "claude_team" as "Claude team".
private func sentenceCase(_ raw: String) -> String {
    let words = raw.replacingOccurrences(of: "_", with: " ")
    return words.prefix(1).uppercased() + words.dropFirst()
}

// MARK: The connection

extension HostStore {
    /// The host's own name: "charless-mac-mini-m6" from its tailnet address, and an IP address or bare name whole.
    nonisolated public static func shortName(of url: URL) -> String {
        guard let host = url.host(), !host.isEmpty else { return url.absoluteString }
        if host.allSatisfy({ $0.isNumber || $0 == "." || $0 == ":" }) { return host }
        return String(host.split(separator: ".").first ?? Substring(host))
    }

    public var hostName: String { Self.shortName(of: hostURL) }
}

extension HostStore.Connection {
    /// "Connected to charless-mac-mini-m6", "Can't reach charless-mac-mini-m6", and so on.
    public func summary(host: String) -> String {
        switch self {
        case .live: "Connected to \(host)"
        case .connecting: "Connecting to \(host)…"
        case .reconnecting: "Reconnecting to \(host)…"
        case .offline: "Can't reach \(host)"
        case .unauthorized: "\(host) refused this Mac's token"
        }
    }

    /// The same in a word or two, where there's no room for the host's name.
    public var label: String {
        switch self {
        case .live: "Connected"
        case .connecting: "Connecting…"
        case .reconnecting: "Reconnecting…"
        case .offline: "Offline"
        case .unauthorized: "Token refused"
        }
    }
}
