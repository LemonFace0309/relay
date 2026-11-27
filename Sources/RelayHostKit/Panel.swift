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

    /// Its row offers Sign in again… this long before its sign-in runs out.
    static let renewal: Double = 7 * 86_400

    /// Whether its row offers Sign in again…: it's signed out, or its sign-in runs out within a week, or has.
    public func wantsSignIn(at date: Date) -> Bool {
        if !signedIn || status == .signedOut { return true }
        guard let loginExpiresAt else { return false }
        return loginExpiresAt - date.timeIntervalSince1970 < Self.renewal
    }

    /// When its sign-in runs out, said beside Sign in again… on a row whose standing doesn't say it already: "Sign-in
    /// expires in 5 days". Nil when its standing says something, or it offers no sign-in.
    public func signInNote(at date: Date) -> String? {
        guard standing(at: date) == nil, wantsSignIn(at: date), let loginExpiresAt else { return nil }
        return PlanStanding.signInExpiring(seconds: loginExpiresAt - date.timeIntervalSince1970).label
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
        guard connection == .live else { return "Not connected to the mini." }
        guard let transfer else { return nil }
        if transfer.isUpdate { return "Claude Code is starting everything again for its update." }
        if transfer.reason == "settings" { return "Relay is starting the folders again for a settings change." }
        if transfer.isRelaunch { return "Relay is starting everything again." }
        return "A move is under way."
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

// MARK: Claude Code

/// What Relay's last look for a newer Claude Code found that's worth a line of its own.
public struct ReleaseNews: Hashable, Sendable {
    public enum Tone: Hashable, Sendable {
        /// A release that didn't pass, or a check that couldn't run.
        case attention
        /// Charles's own doing, or what a newer host says.
        case quiet
    }

    /// "2.1.340 didn't pass Relay's checks: moving a chat to another plan".
    public var headline: String
    /// The host's own words, shown as they are.
    public var detail: String?
    public var tone: Tone

    public init(headline: String, detail: String?, tone: Tone) {
        self.headline = headline
        self.detail = detail
        self.tone = tone
    }
}

extension ClaudeStatus {
    /// "Checked just now", "Checked 12m ago", "Checked 3h ago", "Checked 2d ago", or "Not checked yet" before Relay's
    /// first look.
    public func lastCheck(at date: Date) -> String {
        guard let checkedAt else { return "Not checked yet" }
        let seconds = date.timeIntervalSince1970 - checkedAt
        if seconds < 60 { return "Checked just now" }
        if seconds < 3600 { return "Checked \(Int(seconds / 60))m ago" }
        if seconds < 86_400 { return "Checked \(Int(seconds / 3600))h ago" }
        return "Checked \(Int(seconds / 86_400))d ago"
    }

    /// A release that didn't pass, one Charles went back from, or a check that couldn't run. Nil while Relay is up to
    /// date, and before its first look.
    public var news: ReleaseNews? {
        let release = candidate ?? "The latest release"
        switch result {
        case nil, .current, .passed:
            return nil
        case .failed:
            let check = step.map { ": " + Self.words(forStep: $0) } ?? ""
            return ReleaseNews(headline: "\(release) didn't pass Relay's checks\(check)", detail: detail,
                               tone: .attention)
        case .held:
            let back = version.map { ": you went back to \($0)" } ?? ""
            return ReleaseNews(headline: "\(release) is held\(back)", detail: nil, tone: .quiet)
        case .error:
            let what = candidate.map { "Couldn't check \($0) yet" } ?? "Couldn't check for a new release"
            return ReleaseNews(headline: what, detail: detail, tone: .attention)
        default:
            return detail.map { ReleaseNews(headline: $0, detail: nil, tone: .quiet) }
        }
    }

    /// The step of Relay's release test, for a person: "moving a chat to another plan" for `move`.
    static func words(forStep step: String) -> String {
        switch step {
        case "server": "serving a folder"
        case "chat": "running a chat"
        case "move": "moving a chat to another plan"
        case "usage": "reading usage"
        default: step.replacingOccurrences(of: "_", with: " ")
        }
    }
}

// MARK: Commands in the host's words

/// The host's words, with the command to run on the mini that they end with, if any, apart: "Try again on the mini
/// with:" and "python3 -m Host resume 7f3c9a1e". A command that a sentence follows stays part of the words.
public struct HostText: Hashable, Sendable {
    public var prose: String
    public var command: String?

    public init(prose: String, command: String?) {
        self.prose = prose
        self.command = command
    }

    public init(_ text: String) {
        guard let start = text.range(of: "python3 -m Host ", options: .backwards)?.lowerBound,
              !text[start...].contains(". "), !text[start...].contains("\n") else {
            self.init(prose: text, command: nil)
            return
        }
        let prose = text[..<start].replacing(/\s+$/, with: "")
        self.init(prose: String(prose), command: String(text[start...]))
    }
}

extension String {
    /// The text with its last two words joined by a no-break space, so a wrapped paragraph never ends on one word
    /// alone: "…on the mini with:" keeps "mini with:" together.
    public func joiningItsLastTwoWords() -> String {
        guard let space = lastIndex(of: " ") else { return self }
        return replacingCharacters(in: space...space, with: "\u{00A0}")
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
