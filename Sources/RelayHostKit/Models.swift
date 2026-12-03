import Foundation

// The objects of the Relay Host API v1 (docs/superpowers/specs/2026-11-25-relay-host-api.md).
// Times are Unix seconds. Fields the contract allows to be null are optionals.
// `/v1` only grows, so unknown fields are ignored, and the enum-like strings below keep
// values this client doesn't know instead of failing to decode.

// MARK: Open string enums

public struct PlanStatus: RawRepresentable, Codable, Hashable, Sendable {
    public let rawValue: String
    public init(rawValue: String) { self.rawValue = rawValue }
    public static let ok = PlanStatus(rawValue: "ok")
    /// The host says the plan is full: a turn failed at a usage limit that still counts, or its /usage screen read a
    /// window at 100% that hasn't reset. A chat's status line at 100% doesn't make it limited by itself, so the panel
    /// takes "limited" from this status alone, never from the usage it shows.
    public static let limited = PlanStatus(rawValue: "limited")
    public static let signedOut = PlanStatus(rawValue: "signed_out")
    /// For 2 minutes after a failed transfer.
    public static let cooling = PlanStatus(rawValue: "cooling")
}

/// A chat's state, as `session.state` reports it.
public struct SessionState: RawRepresentable, Codable, Hashable, Sendable {
    public let rawValue: String
    public init(rawValue: String) { self.rawValue = rawValue }
    public static let starting = SessionState(rawValue: "starting")
    public static let idle = SessionState(rawValue: "idle")
    public static let running = SessionState(rawValue: "running")
    /// Legacy host rows only: a turn an earlier Relay held an approval for, which the host still counts as running.
    public static let needsYou = SessionState(rawValue: "needs_you")
    public static let error = SessionState(rawValue: "error")
}

public struct TransferPhase: RawRepresentable, Codable, Hashable, Sendable {
    public let rawValue: String
    public init(rawValue: String) { self.rawValue = rawValue }
    public static let started = TransferPhase(rawValue: "started")
    public static let done = TransferPhase(rawValue: "done")
    public static let failed = TransferPhase(rawValue: "failed")
}

public struct NoticeLevel: RawRepresentable, Codable, Hashable, Sendable {
    public let rawValue: String
    public init(rawValue: String) { self.rawValue = rawValue }
    public static let info = NoticeLevel(rawValue: "info")
    public static let warn = NoticeLevel(rawValue: "warn")
}

/// How Relay's last look for a newer Claude Code went.
public struct ReleaseResult: RawRepresentable, Codable, Hashable, Sendable {
    public let rawValue: String
    public init(rawValue: String) { self.rawValue = rawValue }
    /// No release is newer than the one in use.
    public static let current = ReleaseResult(rawValue: "current")
    /// The candidate passed every step, and is the one in use now.
    public static let passed = ReleaseResult(rawValue: "passed")
    /// The candidate didn't pass a step, so Relay stays on the one in use.
    public static let failed = ReleaseResult(rawValue: "failed")
    /// Charles went back from the candidate by hand.
    public static let held = ReleaseResult(rawValue: "held")
    /// Relay couldn't check, which says nothing of the release.
    public static let error = ReleaseResult(rawValue: "error")
}

// MARK: Objects

public struct UsageWindow: Codable, Hashable, Sendable {
    public var usedPercentage: Double
    public var resetsAt: Double?

    public init(usedPercentage: Double, resetsAt: Double?) {
        self.usedPercentage = usedPercentage
        self.resetsAt = resetsAt
    }
}

/// A null window means unknown, not 0.
public struct PlanUsage: Codable, Hashable, Sendable {
    public var fiveHour: UsageWindow?
    public var sevenDay: UsageWindow?
    /// Each model's own weekly limit, as the plan's /usage screen last showed it, keyed by the name it shows: "Fable",
    /// "Sonnet only". Nil from a host that doesn't read them, or before its first /usage reading: none to show.
    public var models: [String: UsageWindow]?
    public var observedAt: Double?

    public init(fiveHour: UsageWindow?, sevenDay: UsageWindow?, models: [String: UsageWindow]? = nil,
                observedAt: Double?) {
        self.fiveHour = fiveHour
        self.sevenDay = sevenDay
        self.models = models
        self.observedAt = observedAt
    }
}

public struct Plan: Codable, Hashable, Sendable, Identifiable {
    public var id: String
    public var label: String
    public var priority: Int
    public var current: Bool
    public var signedIn: Bool
    public var emailMasked: String?
    public var subscription: String?
    public var status: PlanStatus
    public var loginExpiresAt: Double?
    public var usage: PlanUsage?

    public init(id: String, label: String, priority: Int, current: Bool, signedIn: Bool,
                emailMasked: String? = nil, subscription: String? = nil, status: PlanStatus = .ok,
                loginExpiresAt: Double? = nil, usage: PlanUsage? = nil) {
        self.id = id
        self.label = label
        self.priority = priority
        self.current = current
        self.signedIn = signedIn
        self.emailMasked = emailMasked
        self.subscription = subscription
        self.status = status
        self.loginExpiresAt = loginExpiresAt
        self.usage = usage
    }
}

extension Plan {
    /// The plan's label, or "Plan B" for a plan without one.
    public var displayName: String {
        label.trimmingCharacters(in: .whitespaces).isEmpty ? "Plan \(id.uppercased())" : label
    }
}

public struct HostInfo: Codable, Hashable, Sendable {
    public var version: String
    /// `claude.version`.
    public var claudeVersion: String?
    /// The Mac's own name, as its Sharing settings have it ("Charles's Mac mini"). Nil from a host that doesn't say.
    public var name: String?
    /// What kind of Mac it is ("Mac mini", "MacBook Pro"), for its picture. Nil when the host doesn't say.
    public var model: String?

    public init(version: String, claudeVersion: String? = nil, name: String? = nil, model: String? = nil) {
        self.version = version
        self.claudeVersion = claudeVersion
        self.name = name
        self.model = model
    }
}

/// What a screen can change of how Relay Host runs (`POST /v1/settings`), as the state and the `settings` event carry
/// it. Each is as Relay always ran on a host from before it.
public struct HostSettings: Codable, Hashable, Sendable {
    /// Whether a chat's tools run without asking, or ask in Claude's apps first.
    public struct Approvals: RawRepresentable, Codable, Hashable, Sendable {
        public let rawValue: String
        public init(rawValue: String) { self.rawValue = rawValue }
        /// Every chat's tools run without asking, whatever mode Claude's apps started it in. Claude's questions and
        /// plans to approve still wait for an answer.
        public static let bypass = Approvals(rawValue: "bypass")
        /// Each chat keeps the mode Claude's apps started it in, and asks there before a tool runs.
        public static let ask = Approvals(rawValue: "ask")
    }

    /// The host holds its Mac awake while it's on power, for as long as Relay Host runs.
    public var keepAwake: Bool
    public var approvals: Approvals

    public init(keepAwake: Bool = false, approvals: Approvals = .bypass) {
        self.keepAwake = keepAwake
        self.approvals = approvals
    }

    public init(from decoder: any Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        keepAwake = try container.decodeIfPresent(Bool.self, forKey: .keepAwake) ?? false
        approvals = try container.decodeIfPresent(Approvals.self, forKey: .approvals) ?? .bypass
    }
}

/// The Claude Code every launch on the mini uses, and how Relay's last look for a newer release went: `claude` in
/// the state, and in each `claude.status` event.
public struct ClaudeStatus: Codable, Hashable, Sendable {
    /// Nil before Relay has pinned one.
    public var version: String?
    /// The release the last look tried. Nil when none was newer, or the look itself failed.
    public var candidate: String?
    /// When Relay last looked, or nil before its first look.
    public var checkedAt: Double?
    /// Nil before the first look.
    public var result: ReleaseResult?
    /// The step a failed release didn't pass: `server`, `chat`, `move` or `usage`.
    public var step: String?
    /// Plain English, to show as it is.
    public var detail: String?

    public init(version: String?, candidate: String? = nil, checkedAt: Double? = nil, result: ReleaseResult? = nil,
                step: String? = nil, detail: String? = nil) {
        self.version = version
        self.candidate = candidate
        self.checkedAt = checkedAt
        self.result = result
        self.step = step
        self.detail = detail
    }
}

// MARK: Events

public struct Event: Codable, Hashable, Sendable, Identifiable {
    public var seq: Int
    public var t: Double
    /// Null for host-wide events. An event of Relay Host's record of a chat carries the chat's ID.
    public var session: String?
    public var type: String
    public var data: EventData

    public var id: Int { seq }

    public init(seq: Int, t: Double, session: String?, data: EventData) {
        self.seq = seq
        self.t = t
        self.session = session
        self.type = data.type ?? "unknown"
        self.data = data
    }

    private enum CodingKeys: String, CodingKey { case seq, t, session, type, data }

    public init(from decoder: any Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        seq = try container.decode(Int.self, forKey: .seq)
        t = try container.decode(Double.self, forKey: .t)
        session = try container.decodeIfPresent(String.self, forKey: .session)
        type = try container.decode(String.self, forKey: .type)
        data = EventData.decode(type: type, from: try container.decodeIfPresent(JSONValue.self, forKey: .data) ?? .null)
    }

    public func encode(to encoder: any Encoder) throws {
        var container = encoder.container(keyedBy: CodingKeys.self)
        try container.encode(seq, forKey: .seq)
        try container.encode(t, forKey: .t)
        try container.encode(session, forKey: .session)
        try container.encode(type, forKey: .type)
        try container.encode(data.json, forKey: .data)
    }
}

/// An event's `data`, typed by the event's `type`. Of the host's record of each chat, the panel reads only whether a
/// chat runs or is archived, which ends its wait for Charles. Types this client doesn't know, the rest of that record
/// among them, and data that doesn't match its type's shape, stay `.unknown` so they are skipped rather than ending
/// the stream.
public enum EventData: Hashable, Sendable {
    case sessionCreated(SessionCreated)
    case sessionUpdated(SessionCreated)
    case sessionState(SessionStateChange)
    case planUsage(PlanUsageChange)
    case planStatus(PlanStatusChange)
    case transfer(TransferProgress)
    case notice(Notice)
    case noticeDismissed(NoticeDismissed)
    case folderState(FolderStateChange)
    case claudeStatus(ClaudeStatusChange)
    case planRemoved(PlanRemoved)
    case settings(SettingsChange)
    case unknown(JSONValue)

    /// The contract's name for this data's event type.
    public var type: String? {
        switch self {
        case .sessionCreated: "session.created"
        case .sessionUpdated: "session.updated"
        case .sessionState: "session.state"
        case .planUsage: "plan.usage"
        case .planStatus: "plan.status"
        case .transfer: "transfer"
        case .notice: "notice"
        case .noticeDismissed: "notice.dismissed"
        case .folderState: "folder.state"
        case .claudeStatus: "claude.status"
        case .planRemoved: "plan.removed"
        case .settings: "settings"
        case .unknown: nil
        }
    }

    static func decode(type: String, from json: JSONValue) -> EventData {
        func typed<T: Decodable>(_ kind: T.Type) -> T? {
            guard let data = try? JSONEncoder().encode(json) else { return nil }
            return try? JSONDecoder().decode(kind, from: data)
        }
        let decoded: EventData? = switch type {
        case "session.created": typed(SessionCreated.self).map(EventData.sessionCreated)
        case "session.updated": typed(SessionCreated.self).map(EventData.sessionUpdated)
        case "session.state": typed(SessionStateChange.self).map(EventData.sessionState)
        case "plan.usage": typed(PlanUsageChange.self).map(EventData.planUsage)
        case "plan.status": typed(PlanStatusChange.self).map(EventData.planStatus)
        case "transfer": typed(TransferProgress.self).map(EventData.transfer)
        case "notice": typed(Notice.self).map(EventData.notice)
        case "notice.dismissed": typed(NoticeDismissed.self).map(EventData.noticeDismissed)
        case "folder.state": typed(FolderStateChange.self).map(EventData.folderState)
        case "claude.status": typed(ClaudeStatusChange.self).map(EventData.claudeStatus)
        case "plan.removed": typed(PlanRemoved.self).map(EventData.planRemoved)
        case "settings": typed(SettingsChange.self).map(EventData.settings)
        default: nil
        }
        return decoded ?? .unknown(json)
    }

    var json: JSONValue {
        func value(_ payload: some Encodable) -> JSONValue {
            guard let data = try? JSONEncoder().encode(payload),
                  let json = try? JSONDecoder().decode(JSONValue.self, from: data) else { return .null }
            return json
        }
        return switch self {
        case .sessionCreated(let payload): value(payload)
        case .sessionUpdated(let payload): value(payload)
        case .sessionState(let payload): value(payload)
        case .planUsage(let payload): value(payload)
        case .planStatus(let payload): value(payload)
        case .transfer(let payload): value(payload)
        case .notice(let payload): value(payload)
        case .noticeDismissed(let payload): value(payload)
        case .folderState(let payload): value(payload)
        case .claudeStatus(let payload): value(payload)
        case .planRemoved(let payload): value(payload)
        case .settings(let payload): value(payload)
        case .unknown(let json): json
        }
    }
}

/// A chat as `session.created` and `session.updated` carry it, as far as the panel reads it: which chat it is, and
/// whether it's archived, which takes it off the chats that wait for Charles.
public struct SessionCreated: Codable, Hashable, Sendable {
    public struct Session: Codable, Hashable, Sendable, Identifiable {
        public var id: String
        public var archived: Bool
        /// What a finished-chat notification calls the chat, and the folder it's in. Nil from a host that doesn't say.
        public var title: String?
        public var project: String?
        /// The chat's state as the record has it, which only seeds what a chat is known to be doing.
        public var state: SessionState?

        public init(id: String, archived: Bool = false, title: String? = nil, project: String? = nil,
                    state: SessionState? = nil) {
            self.id = id
            self.archived = archived
            self.title = title
            self.project = project
            self.state = state
        }

        private enum CodingKeys: String, CodingKey { case id, archived, title, project, state }

        public init(from decoder: any Decoder) throws {
            let container = try decoder.container(keyedBy: CodingKeys.self)
            id = try container.decode(String.self, forKey: .id)
            archived = try container.decodeIfPresent(Bool.self, forKey: .archived) ?? false
            title = try? container.decodeIfPresent(String.self, forKey: .title)
            project = try? container.decodeIfPresent(String.self, forKey: .project)
            state = try? container.decodeIfPresent(SessionState.self, forKey: .state)
        }
    }

    public var session: Session
    public init(session: Session) { self.session = session }
}

public struct SessionStateChange: Codable, Hashable, Sendable {
    public var state: SessionState
    /// StopFailure's type, such as `rate_limit`.
    public var error: String?
    public init(state: SessionState, error: String? = nil) {
        self.state = state
        self.error = error
    }
}

public struct PlanUsageChange: Codable, Hashable, Sendable {
    public var plan: String
    public var usage: PlanUsage?
    public init(plan: String, usage: PlanUsage?) {
        self.plan = plan
        self.usage = usage
    }
}

public struct PlanStatusChange: Codable, Hashable, Sendable {
    public var plan: Plan
    public init(plan: Plan) { self.plan = plan }
}

/// A `transfer` event's data, and the body of `POST /v1/transfer`'s answer (which has no reason).
public struct TransferProgress: Codable, Hashable, Sendable {
    public var id: String
    public var target: String
    public var phase: TransferPhase
    /// `button` for a move, or why everything starts again on the current plan: `update` for a Claude Code update,
    /// `settings` for a change to Relay's settings for Remote Control.
    public var reason: String?
    /// Everything starting again on the current plan, where nothing moves. Nil from a host that doesn't say.
    public var relaunch: Bool?
    public init(id: String, target: String, phase: TransferPhase, reason: String?, relaunch: Bool? = nil) {
        self.id = id
        self.target = target
        self.phase = phase
        self.reason = reason
        self.relaunch = relaunch
    }
}

public struct Notice: Codable, Hashable, Sendable {
    public var text: String
    public var level: NoticeLevel
    /// The chat that waits for Charles to bring it back by hand, which the notice tells him how to do. It stops
    /// waiting once it runs again, or he dismisses the notice.
    public var chat: String?
    /// The button the notice comes with: "restart", Restart now, for the warning that asks whether to restart over the
    /// work a restart waits for (`POST /v1/restart`). Nil for most, and from a host before it.
    public var action: String?
    public init(text: String, level: NoticeLevel, chat: String? = nil, action: String? = nil) {
        self.text = text
        self.level = level
        self.chat = chat
        self.action = action
    }
}

/// `notice.dismissed`'s data: Charles dismissed a warning on one screen, so every screen that shows it takes it off.
public struct NoticeDismissed: Codable, Hashable, Sendable {
    /// The `seq` of the event that brought the notice.
    public var seq: Int
    public init(seq: Int) { self.seq = seq }
}

/// A folder the host serves through Remote Control. `url` changes every time its server starts, so take it from
/// the latest state or event.
public struct ServedFolder: Codable, Hashable, Sendable, Identifiable {
    public var name: String
    public var path: String
    /// `same-dir` or `worktree`.
    public var spawn: String
    /// `starting`, `serving`, `blocked`, `stopped` or `error`.
    public var state: String
    public var url: String?
    public var detail: String?
    public var id: String { name }

    public init(name: String, path: String, spawn: String, state: String, url: String?, detail: String?) {
        self.name = name
        self.path = path
        self.spawn = spawn
        self.state = state
        self.url = url
        self.detail = detail
    }
}

public struct FolderStateChange: Codable, Hashable, Sendable {
    public var folder: ServedFolder
    public init(folder: ServedFolder) { self.folder = folder }
}

/// The Claude Code status as it is now, after a pin or a look for a newer release.
public struct ClaudeStatusChange: Codable, Hashable, Sendable {
    public var claude: ClaudeStatus
    public init(claude: ClaudeStatus) { self.claude = claude }
}

/// `plan.removed`'s data: an account taken off the host, from this screen or another.
public struct PlanRemoved: Codable, Hashable, Sendable {
    public var plan: String
    public init(plan: String) { self.plan = plan }
}

/// `settings`'s data: every setting, as it is after a change from any screen.
public struct SettingsChange: Codable, Hashable, Sendable {
    public var settings: HostSettings
    public init(settings: HostSettings) { self.settings = settings }
}

public struct FolderResponse: Codable, Hashable, Sendable {
    public var folder: ServedFolder
}

// MARK: Route bodies

/// `GET /v1/state`: everything a screen needs to draw, as of event `lastSeq`.
public struct HostState: Codable, Hashable, Sendable {
    public var plans: [Plan]
    public var lastSeq: Int
    public var host: HostInfo?
    /// Empty from a host that doesn't serve folders.
    public var folders: [ServedFolder]
    /// Nil from a host from before Relay pinned its own Claude Code.
    public var claude: ClaudeStatus?
    /// The warnings of the last day that no screen was told to forget, the chats that wait for Charles among them, as
    /// the events that brought them: what a screen that wasn't connected then still needs to hear.
    public var notices: [Event]
    /// The move or restart under way, as its `transfer` event carried it. Nil while none is, and from a host from
    /// before the state said.
    public var transfer: TransferProgress?
    /// Nil from a host from before it had settings a screen can change.
    public var settings: HostSettings?
    /// The chats whose program runs, as `session.created` carries them. Nil from a host from before it sent them.
    public var sessions: [SessionCreated.Session]?

    public init(plans: [Plan], lastSeq: Int, host: HostInfo? = nil, folders: [ServedFolder] = [],
                claude: ClaudeStatus? = nil, notices: [Event] = [], transfer: TransferProgress? = nil,
                settings: HostSettings? = nil, sessions: [SessionCreated.Session]? = nil) {
        self.sessions = sessions
        self.plans = plans
        self.lastSeq = lastSeq
        self.host = host
        self.folders = folders
        self.claude = claude
        self.notices = notices
        self.transfer = transfer
        self.settings = settings
    }

    public init(from decoder: any Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        plans = try container.decode([Plan].self, forKey: .plans)
        lastSeq = try container.decode(Int.self, forKey: .lastSeq)
        host = try container.decodeIfPresent(HostInfo.self, forKey: .host)
        folders = try container.decodeIfPresent([ServedFolder].self, forKey: .folders) ?? []
        claude = try container.decodeIfPresent(ClaudeStatus.self, forKey: .claude)
        notices = try container.decodeIfPresent([Event].self, forKey: .notices) ?? []
        transfer = try container.decodeIfPresent(TransferProgress.self, forKey: .transfer)
        settings = try container.decodeIfPresent(HostSettings.self, forKey: .settings)
        sessions = try container.decodeIfPresent([SessionCreated.Session].self, forKey: .sessions)
    }
}

public struct TransferResponse: Codable, Hashable, Sendable {
    public var transfer: TransferProgress
}

public struct PlanSignIn: Codable, Hashable, Sendable {
    public struct SignIn: Codable, Hashable, Sendable {
        public var url: String
    }
    public var plan: Plan
    public var signin: SignIn
}

public struct PlanResponse: Codable, Hashable, Sendable {
    public var plan: Plan
}

public struct Project: Codable, Hashable, Sendable, Identifiable {
    public var name: String
    public var path: String
    public var id: String { path }
}

public struct ProjectList: Codable, Hashable, Sendable {
    public var root: String
    public var projects: [Project]
    /// The folder above `root`, to browse up to. Nil at the top, and from a host that doesn't say.
    public var parent: String?

    public init(root: String, projects: [Project], parent: String? = nil) {
        self.root = root
        self.projects = projects
        self.parent = parent
    }
}

// MARK: Pairing, devices and reaching a Mac

/// A one-time pairing link the host made (`POST /v1/pairings`), for another Mac to pair with it.
public struct Pairing: Codable, Hashable, Sendable {
    public var code: String
    public var expiresAt: Double
    /// `relay://pair?…`, or nil while Tailscale doesn't publish the host: there's no address to put in one.
    public var link: String?
    public var address: String?
}

public struct PairingCreated: Codable, Hashable, Sendable {
    public var pairing: Pairing
    public var access: Access
}

/// What `POST /v1/pair` gives a Mac for a pairing link's code: a device token of its own, and who it paired with.
public struct PairingRedeemed: Codable, Hashable, Sendable {
    public struct Device: Codable, Hashable, Sendable {
        public var id: String
        public var name: String
    }
    public var token: String
    public var device: Device
    public var host: HostInfo.Machine?
}

extension HostInfo {
    /// A Mac's name and kind, as `POST /v1/pair` says them.
    public struct Machine: Codable, Hashable, Sendable {
        public var name: String?
        public var model: String?
        public init(name: String?, model: String?) {
            self.name = name
            self.model = model
        }
    }
}

/// How another Mac can reach the host: over Tailscale, which publishes it on the tailnet with HTTPS.
public struct Access: Codable, Hashable, Sendable {
    public struct State: RawRepresentable, Codable, Hashable, Sendable {
        public let rawValue: String
        public init(rawValue: String) { self.rawValue = rawValue }
        /// Published, at `address`.
        public static let on = State(rawValue: "on")
        /// Everything it needs is there: turning it on publishes it.
        public static let ready = State(rawValue: "ready")
        /// Something's missing, which `detail` says.
        public static let unavailable = State(rawValue: "unavailable")
    }
    public var state: State
    /// `missing`, `stopped`, `signed_out`, `no_https`, `taken` or `error` while unavailable.
    public var reason: String?
    public var address: String?
    /// What to do, in a sentence, or what turning it on does.
    public var detail: String?

    public init(state: State, reason: String? = nil, address: String? = nil, detail: String? = nil) {
        self.state = state
        self.reason = reason
        self.address = address
        self.detail = detail
    }
}

public struct AccessResponse: Codable, Hashable, Sendable {
    public var access: Access
}

/// A screen paired with the host.
public struct Device: Codable, Hashable, Sendable, Identifiable {
    public var id: String
    public var name: String
    public var created: Double?
    public var lastSeen: Double?
    /// The screen on the host's own Mac, whose token the host keeps.
    public var local: Bool
}

public struct DeviceList: Codable, Hashable, Sendable {
    public var devices: [Device]
    /// The device asking.
    public var you: String?
}

public struct SettingsResponse: Codable, Hashable, Sendable {
    public var settings: HostSettings
}

public struct DoctorReport: Codable, Hashable, Sendable {
    public struct Check: Codable, Hashable, Sendable {
        public var name: String
        public var ok: Bool
        public var detail: String?
    }
    public var checks: [Check]
}
