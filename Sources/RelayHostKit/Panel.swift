import Foundation

// How the menu bar panel reads the host: what each account's row says and offers, how each folder's server is doing,
// what's news about Claude Code, and the connection.

// MARK: Accounts

/// What an account's row says about its sign-in, before Sign in again…: "Signed out" in place of its usage, or when
/// its sign-in runs out, under it.
public struct AccountNote: Hashable, Sendable {
    /// "Signed out", "Sign-in expired", "Sign-in expires in 2 days".
    public var text: String
    /// Amber: signed out, past its sign-in, or within three days of it.
    public var warns: Bool
    /// Its usage can't be read until it's signed in again, so the note takes the usage's line.
    public var replacesUsage: Bool
}

extension Plan {
    /// The host's own checks warn this long before a sign-in runs out.
    static let expiryWarning: Double = 3 * 86_400
    /// Its row offers Sign in again… this long before its sign-in runs out.
    static let renewal: Double = 7 * 86_400

    /// "ch•••@gmail.com · Max": who it signs in as, and on what subscription.
    public var account: String? {
        let parts = [emailMasked, subscription.map(sentenceCase)].compactMap { $0 }.filter { !$0.isEmpty }
        return parts.isEmpty ? nil : parts.joined(separator: " · ")
    }

    /// Signed out, or its sign-in runs out within a week or has. Nil while its sign-in is fine. A limit is its usage
    /// line's to say, with when the window resets.
    public func note(at date: Date) -> AccountNote? {
        if !signedIn || status == .signedOut {
            return AccountNote(text: "Signed out", warns: true, replacesUsage: true)
        }
        guard let loginExpiresAt else { return nil }
        let left = loginExpiresAt - date.timeIntervalSince1970
        guard left < Self.renewal else { return nil }
        return AccountNote(text: Self.expiry(left), warns: left < Self.expiryWarning, replacesUsage: left <= 0)
    }

    /// "Sign-in expired", "Sign-in expires in 5h", "Sign-in expires in 1 day", "Sign-in expires in 5 days".
    private static func expiry(_ seconds: Double) -> String {
        if seconds <= 0 { return "Sign-in expired" }
        if seconds < 86_400 { return "Sign-in expires in \(max(1, Int((seconds / 3600).rounded(.up))))h" }
        let days = Int(seconds / 86_400)
        return days == 1 ? "Sign-in expires in 1 day" : "Sign-in expires in \(days) days"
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

/// What an account's row offers for moving everything to it.
public enum SwitchOffer: Hashable, Sendable {
    /// Everything runs on it now.
    case current
    /// Everything is moving to it, from this Mac or another.
    case switching
    case available
    /// Switch, held back, and why.
    case unavailable(String)
    /// Signed out: its row offers Sign in again… instead.
    case signIn
}

extension HostStore {
    /// The move under way: a transfer that isn't everything starting again where it is.
    public var move: TransferProgress? {
        transfer.flatMap { $0.isRelaunch ? nil : $0 }
    }

    /// The account Claude opens as: the one a move goes to, from when the host takes the move on, else the one
    /// everything runs on. A switch opens it, and so does a click on a chat's notification.
    public var accountInUse: Plan? {
        move.flatMap { plan($0.target) } ?? currentPlan
    }

    /// Whether Switch can move everything to `plan` now, and why not.
    public func switchOffer(for plan: Plan, at date: Date) -> SwitchOffer {
        if plan.current { return .current }
        if move?.target == plan.id { return .switching }
        if !plan.signedIn || plan.status == .signedOut { return .signIn }
        if !plan.takesMoves(at: date) {
            return .unavailable(plan.status == .limited ? "\(plan.displayName) has no room until its usage resets."
                                : "\(plan.displayName)'s sign-in expired. Sign in to it again first.")
        }
        return waitReason.map(SwitchOffer.unavailable) ?? .available
    }

    /// Why a move, or a change to the folders, has to wait. Nil when it can go ahead.
    public var waitReason: String? {
        guard connection == .live else { return "Not connected to \(place)." }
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

/// What a folder's row says under its name when it isn't serving: "Starting…", or "Blocked" and the host's words.
public struct FolderStatus: Hashable, Sendable {
    public var tone: FolderTone
    /// "Starting…", "Blocked", "Error", "Stopped".
    public var label: String
    /// The host's words after it: what to turn off for a blocked folder, what went wrong for one in error.
    public var note: String?

    /// Amber: blocked or in error.
    public var warns: Bool { tone == .blocked || tone == .error }
}

extension ServedFolder {
    /// Nil while it serves: a serving folder's row is just its name.
    public var status: FolderStatus? {
        tone == .serving ? nil : FolderStatus(tone: tone, label: stateLabel, note: note)
    }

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

    /// What it says, which tells one piece of news from another: its headline, and the host's words after it.
    var words: String {
        [headline, detail].compactMap { $0 }.joined(separator: "\n")
    }
}

extension ClaudeStatus {
    /// "Relay looked for a newer Claude Code 4h ago", or "just now", or before Relay's first look, that it hasn't.
    public func lastCheck(at date: Date) -> String {
        guard let checkedAt else { return "Relay hasn't looked for a newer Claude Code yet" }
        let seconds = date.timeIntervalSince1970 - checkedAt
        return "Relay looked for a newer Claude Code " + (seconds < 60 ? "just now" : shortAgo(seconds))
    }

    /// A release that didn't pass, one Charles went back from, or a check that couldn't run, said among the panel's
    /// notices. Nil while Relay is up to date, and before its first look.
    public var news: ReleaseNews? {
        let release = candidate.map { "Claude Code \($0)" } ?? "Claude Code's latest release"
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
            // A check waiting for what it needs, such as a plan with room for its move, which Charles can give it.
            if let candidate {
                return ReleaseNews(headline: "Relay couldn't check Claude Code \(candidate) yet", detail: detail,
                                   tone: .attention)
            }
            // The look itself failed, as when the release server can't be reached: Relay looks again by itself.
            return ReleaseNews(headline: detail ?? "Relay couldn't look for a new Claude Code", detail: nil,
                               tone: .quiet)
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

    /// Whether the host runs on this Mac, as on the mini itself, where the panel reaches its own Relay Host over
    /// loopback.
    nonisolated public static func isLocal(_ url: URL) -> Bool {
        guard let host = url.host()?.lowercased().trimmingCharacters(in: CharacterSet(charactersIn: "[]")) else {
            return false
        }
        if host == "localhost" || host == "::1" { return true }
        let octets = host.split(separator: ".", omittingEmptySubsequences: false)
        return octets.count == 4 && octets[0] == "127" && octets.allSatisfy { UInt8($0) != nil }
    }

    /// "charless-mac-mini-m6", or "Relay Host" for the one on this Mac.
    public var hostName: String { Self.isLocal(hostURL) ? "Relay Host" : Self.shortName(of: hostURL) }

    /// "the mini", or the Mac's name in the list (hostLabel), or "Relay Host" on the Mac it runs on, where a name
    /// would be this Mac.
    var place: String { Self.isLocal(hostURL) ? "Relay Host" : hostLabel ?? "the mini" }

    /// What to do while the host can't be reached, or refuses this Mac. Nil while connected.
    public var connectionAdvice: String? {
        switch connection {
        case .live, .connecting: nil
        case .reconnecting, .offline:
            Self.isLocal(hostURL) ? "Check that Relay Host is running on this Mac. Relay for Mac keeps trying."
                : "Check that \(place) is awake and on your tailnet. Relay for Mac keeps trying."
        case .unauthorized: "Pair again with a new token from \(place)."
        }
    }

    /// "Mini connected · Claude Code 2.1.332", or on the mini itself "This Mac · Claude Code 2.1.332", or where the
    /// connection stands, with the host's address and the rest in its tooltip.
    public func footLine(at date: Date, name saved: String? = nil) -> FootLine {
        let local = Self.isLocal(hostURL)
        let name = local ? "Relay Host" : saved ?? "Mini"
        let trouble = [hostURL.absoluteString, connectionDetail, connectionAdvice].compactMap { $0 }
            .joined(separator: "\n")
        switch connection {
        case .live:
            let version = claude?.version ?? host?.claudeVersion
            let help = [hostURL.absoluteString, claude?.lastCheck(at: date)].compactMap { $0 }.joined(separator: "\n")
            // On the mini the accounts and the Claude Code are this Mac's own, so the line names it, as the MacBook's
            // names the mini; a host on the same Mac is there unless it has stopped, which the line says in amber.
            let text = local ? version.map { "This Mac · Claude Code \($0)" } ?? "Relay Host connected"
                : (saved ?? "Mini connected") + (version.map { " · Claude Code \($0)" } ?? "")
            return FootLine(text: text, short: "Connected", tone: .quiet, help: help)
        case .connecting:
            return FootLine(text: "Connecting to \(place)…", short: "Connecting…", tone: .working, help: trouble)
        case .reconnecting:
            return FootLine(text: "Reconnecting to \(place)…", short: "Reconnecting…", tone: .working, help: trouble)
        case .offline:
            // On this Mac, Relay Host has stopped or doesn't answer: "not connected" would read as if it had lost
            // a connection of its own.
            return local
                ? FootLine(text: "Relay Host not answering", short: "Not answering", tone: .warning, help: trouble)
                : FootLine(text: "\(name) not connected", short: "Not connected", tone: .warning, help: trouble)
        case .unauthorized:
            // The refusal is the whole story: why an earlier attempt failed no longer matters.
            let help = [hostURL.absoluteString, connectionAdvice].compactMap { $0 }.joined(separator: "\n")
            return FootLine(text: "\(name) refused this Mac's token", short: "Token refused", tone: .warning,
                            help: help)
        }
    }
}

/// The panel's last line: whether the host is there, and the Claude Code it runs.
public struct FootLine: Hashable, Sendable {
    public enum Tone: Hashable, Sendable {
        case quiet
        /// Connecting: the spinner.
        case working
        /// The host can't be reached, or refused this Mac: amber.
        case warning
    }

    /// "Mini connected · Claude Code 2.1.332".
    public var text: String
    /// The same in a word or two, where there's no room for it.
    public var short: String
    public var tone: Tone
    /// The host's address, then when Relay last looked for a newer Claude Code, or what went wrong and what to do.
    public var help: String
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
}
