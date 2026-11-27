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
    /// A window at 100% that hasn't reset.
    public static let limited = PlanStatus(rawValue: "limited")
    public static let signedOut = PlanStatus(rawValue: "signed_out")
    /// For 2 minutes after a failed transfer.
    public static let cooling = PlanStatus(rawValue: "cooling")
}

public struct SessionState: RawRepresentable, Codable, Hashable, Sendable {
    public let rawValue: String
    public init(rawValue: String) { self.rawValue = rawValue }
    public static let starting = SessionState(rawValue: "starting")
    public static let idle = SessionState(rawValue: "idle")
    public static let running = SessionState(rawValue: "running")
    public static let needsYou = SessionState(rawValue: "needs_you")
    public static let stopped = SessionState(rawValue: "stopped")
    public static let error = SessionState(rawValue: "error")
    /// Saved with no program running; the next prompt starts it.
    public static let parked = SessionState(rawValue: "parked")
}

public struct RequestKind: RawRepresentable, Codable, Hashable, Sendable {
    public let rawValue: String
    public init(rawValue: String) { self.rawValue = rawValue }
    public static let permission = RequestKind(rawValue: "permission")
    /// AskUserQuestion.
    public static let question = RequestKind(rawValue: "question")
    /// ExitPlanMode.
    public static let plan = RequestKind(rawValue: "plan")
}

public struct RequestStatus: RawRepresentable, Codable, Hashable, Sendable {
    public let rawValue: String
    public init(rawValue: String) { self.rawValue = rawValue }
    public static let open = RequestStatus(rawValue: "open")
    public static let answered = RequestStatus(rawValue: "answered")
    /// The hold ran out and Claude's own dialog is showing in the terminal.
    public static let expired = RequestStatus(rawValue: "expired")
}

public struct PromptStatus: RawRepresentable, Codable, Hashable, Sendable {
    public let rawValue: String
    public init(rawValue: String) { self.rawValue = rawValue }
    public static let queued = PromptStatus(rawValue: "queued")
    public static let sent = PromptStatus(rawValue: "sent")
    public static let delivered = PromptStatus(rawValue: "delivered")
    public static let failed = PromptStatus(rawValue: "failed")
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
    public var observedAt: Double?

    public init(fiveHour: UsageWindow?, sevenDay: UsageWindow?, observedAt: Double?) {
        self.fiveHour = fiveHour
        self.sevenDay = sevenDay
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

public struct Session: Codable, Hashable, Sendable, Identifiable {
    public var id: String
    public var plan: String?
    public var cwd: String
    /// The folder it belongs to: the last component of `cwd`, a worktree's own project, or nil for the Claude
    /// app's scratch folders.
    public var project: String?
    /// Null until Claude Code or the Claude app names the session, or the first prompt gives it a title.
    public var title: String?
    public var state: SessionState
    public var created: Double
    public var updated: Double
    public var model: String?
    public var permissionMode: String?
    /// The ID of the scheduled task this conversation ran for, when it was one of its runs.
    public var scheduledTask: String?
    /// Archived in the Claude app: such a session leaves the list.
    public var archived: Bool

    public init(id: String, plan: String?, cwd: String, project: String?, title: String?, state: SessionState,
                created: Double, updated: Double, model: String? = nil, permissionMode: String? = nil,
                scheduledTask: String? = nil, archived: Bool = false) {
        self.id = id
        self.plan = plan
        self.cwd = cwd
        self.project = project
        self.title = title
        self.state = state
        self.created = created
        self.updated = updated
        self.model = model
        self.permissionMode = permissionMode
        self.scheduledTask = scheduledTask
        self.archived = archived
    }

    private enum CodingKeys: String, CodingKey {
        case id, plan, cwd, project, title, state, created, updated, model, permissionMode, scheduledTask, archived
    }

    /// Fields a host added later may be missing.
    public init(from decoder: any Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        id = try container.decode(String.self, forKey: .id)
        plan = try container.decodeIfPresent(String.self, forKey: .plan)
        cwd = try container.decodeIfPresent(String.self, forKey: .cwd) ?? ""
        project = try container.decodeIfPresent(String.self, forKey: .project)
        title = try container.decodeIfPresent(String.self, forKey: .title)
        state = try container.decode(SessionState.self, forKey: .state)
        created = try container.decode(Double.self, forKey: .created)
        updated = try container.decode(Double.self, forKey: .updated)
        model = try container.decodeIfPresent(String.self, forKey: .model)
        permissionMode = try container.decodeIfPresent(String.self, forKey: .permissionMode)
        scheduledTask = try container.decodeIfPresent(String.self, forKey: .scheduledTask)
        archived = try container.decodeIfPresent(Bool.self, forKey: .archived) ?? false
    }
}

/// Something waiting on you: a permission, a question (AskUserQuestion) or a plan (ExitPlanMode).
public struct Request: Codable, Hashable, Sendable, Identifiable {
    public var id: String
    public var session: String
    public var kind: RequestKind
    public var tool: String?
    /// Claude Code's own tool input.
    public var input: JSONValue?
    public var status: RequestStatus
    public var opened: Double

    public init(id: String, session: String, kind: RequestKind, tool: String?, input: JSONValue?,
                status: RequestStatus, opened: Double) {
        self.id = id
        self.session = session
        self.kind = kind
        self.tool = tool
        self.input = input
        self.status = status
        self.opened = opened
    }

    /// A question request's questions, in the order the answers must follow.
    public var questions: [Question] {
        guard let questions = input?["questions"],
              let data = try? JSONEncoder().encode(questions) else { return [] }
        return (try? JSONDecoder().decode([Question].self, from: data)) ?? []
    }

    /// A plan request's markdown.
    public var planMarkdown: String? { input?["plan"]?.stringValue }
}

public struct Question: Codable, Hashable, Sendable {
    public struct Option: Codable, Hashable, Sendable {
        public var label: String
        public var description: String?
    }

    public var question: String
    public var header: String?
    public var options: [Option]
    public var multiSelect: Bool

    private enum CodingKeys: String, CodingKey { case question, header, options, multiSelect }

    public init(from decoder: any Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        question = try container.decode(String.self, forKey: .question)
        header = try container.decodeIfPresent(String.self, forKey: .header)
        options = try container.decodeIfPresent([Option].self, forKey: .options) ?? []
        multiSelect = try container.decodeIfPresent(Bool.self, forKey: .multiSelect) ?? false
    }
}

public struct HostInfo: Codable, Hashable, Sendable {
    public var version: String
    /// `claude.version`.
    public var claudeVersion: String?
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
    /// Null for host-wide events.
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

/// An event's `data`, typed by the event's `type`. Types this client doesn't know, and data that
/// doesn't match its type's shape, stay `.unknown` so they are skipped rather than ending the stream.
public enum EventData: Hashable, Sendable {
    case sessionCreated(SessionCreated)
    case sessionUpdated(SessionCreated)
    case sessionState(SessionStateChange)
    case sessionMoved(SessionMoved)
    case userMessage(UserMessage)
    case assistantMessage(AssistantMessage)
    case toolStarted(ToolStarted)
    case toolFinished(ToolFinished)
    case requestOpened(RequestOpened)
    case requestAnswered(RequestAnswered)
    case promptStatus(PromptStatusChange)
    case planUsage(PlanUsageChange)
    case planStatus(PlanStatusChange)
    case transfer(TransferProgress)
    case notice(Notice)
    case folderState(FolderStateChange)
    case claudeStatus(ClaudeStatusChange)
    case unknown(JSONValue)

    /// The contract's name for this data's event type.
    public var type: String? {
        switch self {
        case .sessionCreated: "session.created"
        case .sessionUpdated: "session.updated"
        case .sessionState: "session.state"
        case .sessionMoved: "session.moved"
        case .userMessage: "message.user"
        case .assistantMessage: "message.assistant"
        case .toolStarted: "tool.started"
        case .toolFinished: "tool.finished"
        case .requestOpened: "request.opened"
        case .requestAnswered: "request.answered"
        case .promptStatus: "prompt.status"
        case .planUsage: "plan.usage"
        case .planStatus: "plan.status"
        case .transfer: "transfer"
        case .notice: "notice"
        case .folderState: "folder.state"
        case .claudeStatus: "claude.status"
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
        case "session.moved": typed(SessionMoved.self).map(EventData.sessionMoved)
        case "message.user": typed(UserMessage.self).map(EventData.userMessage)
        case "message.assistant": typed(AssistantMessage.self).map(EventData.assistantMessage)
        case "tool.started": typed(ToolStarted.self).map(EventData.toolStarted)
        case "tool.finished": typed(ToolFinished.self).map(EventData.toolFinished)
        case "request.opened": typed(RequestOpened.self).map(EventData.requestOpened)
        case "request.answered": typed(RequestAnswered.self).map(EventData.requestAnswered)
        case "prompt.status": typed(PromptStatusChange.self).map(EventData.promptStatus)
        case "plan.usage": typed(PlanUsageChange.self).map(EventData.planUsage)
        case "plan.status": typed(PlanStatusChange.self).map(EventData.planStatus)
        case "transfer": typed(TransferProgress.self).map(EventData.transfer)
        case "notice": typed(Notice.self).map(EventData.notice)
        case "folder.state": typed(FolderStateChange.self).map(EventData.folderState)
        case "claude.status": typed(ClaudeStatusChange.self).map(EventData.claudeStatus)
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
        case .sessionMoved(let payload): value(payload)
        case .userMessage(let payload): value(payload)
        case .assistantMessage(let payload): value(payload)
        case .toolStarted(let payload): value(payload)
        case .toolFinished(let payload): value(payload)
        case .requestOpened(let payload): value(payload)
        case .requestAnswered(let payload): value(payload)
        case .promptStatus(let payload): value(payload)
        case .planUsage(let payload): value(payload)
        case .planStatus(let payload): value(payload)
        case .transfer(let payload): value(payload)
        case .notice(let payload): value(payload)
        case .folderState(let payload): value(payload)
        case .claudeStatus(let payload): value(payload)
        case .unknown(let json): json
        }
    }
}

/// A session as it is now: `session.created` and `session.updated` carry one.
public struct SessionCreated: Codable, Hashable, Sendable {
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

public struct SessionMoved: Codable, Hashable, Sendable {
    public var from: String?
    public var to: String
    /// `transfer` or `limit`.
    public var reason: String?
    public init(from: String?, to: String, reason: String?) {
        self.from = from
        self.to = to
        self.reason = reason
    }
}

public struct UserMessage: Codable, Hashable, Sendable {
    public var text: String
    /// The ID of the prompt this message delivered, or null for one typed in the terminal.
    public var promptId: String?
    public init(text: String, promptId: String?) {
        self.text = text
        self.promptId = promptId
    }
}

/// Claude's final reply for the turn.
public struct AssistantMessage: Codable, Hashable, Sendable {
    public var text: String
    public init(text: String) { self.text = text }
}

public struct ToolStarted: Codable, Hashable, Sendable {
    public var toolUseId: String
    public var tool: String
    public var summary: String
    public init(toolUseId: String, tool: String, summary: String) {
        self.toolUseId = toolUseId
        self.tool = tool
        self.summary = summary
    }
}

public struct ToolFinished: Codable, Hashable, Sendable {
    public var toolUseId: String
    public var tool: String
    public var ok: Bool
    public var error: String?
    public init(toolUseId: String, tool: String, ok: Bool, error: String?) {
        self.toolUseId = toolUseId
        self.tool = tool
        self.ok = ok
        self.error = error
    }
}

public struct RequestOpened: Codable, Hashable, Sendable {
    public var request: Request
    public init(request: Request) { self.request = request }
}

public struct RequestAnswered: Codable, Hashable, Sendable {
    public var id: String
    /// `allow` or `deny`; null when the answer is a question's answers.
    public var behavior: String?
    public var answers: [String]?
    public init(id: String, behavior: String?, answers: [String]?) {
        self.id = id
        self.behavior = behavior
        self.answers = answers
    }
}

public struct PromptStatusChange: Codable, Hashable, Sendable {
    public var id: String
    public var status: PromptStatus
    public init(id: String, status: PromptStatus) {
        self.id = id
        self.status = status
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
    public init(text: String, level: NoticeLevel, chat: String? = nil) {
        self.text = text
        self.level = level
        self.chat = chat
    }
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

public struct FolderResponse: Codable, Hashable, Sendable {
    public var folder: ServedFolder
}

// MARK: Route bodies

/// `GET /v1/state`: everything a screen needs to draw, as of event `lastSeq`.
public struct HostState: Codable, Hashable, Sendable {
    public var plans: [Plan]
    public var sessions: [Session]
    public var requests: [Request]
    public var lastSeq: Int
    public var host: HostInfo?
    /// Empty from a host that doesn't serve folders.
    public var folders: [ServedFolder]
    /// Nil from a host from before Relay pinned its own Claude Code.
    public var claude: ClaudeStatus?
    /// The notices of the chats that wait for Charles, from the last day, as the events that brought them: what a
    /// screen that wasn't connected then still needs to hear.
    public var notices: [Event]

    public init(plans: [Plan], sessions: [Session], requests: [Request], lastSeq: Int, host: HostInfo? = nil,
                folders: [ServedFolder] = [], claude: ClaudeStatus? = nil, notices: [Event] = []) {
        self.plans = plans
        self.sessions = sessions
        self.requests = requests
        self.lastSeq = lastSeq
        self.host = host
        self.folders = folders
        self.claude = claude
        self.notices = notices
    }

    public init(from decoder: any Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        plans = try container.decode([Plan].self, forKey: .plans)
        sessions = try container.decode([Session].self, forKey: .sessions)
        requests = try container.decode([Request].self, forKey: .requests)
        lastSeq = try container.decode(Int.self, forKey: .lastSeq)
        host = try container.decodeIfPresent(HostInfo.self, forKey: .host)
        folders = try container.decodeIfPresent([ServedFolder].self, forKey: .folders) ?? []
        claude = try container.decodeIfPresent(ClaudeStatus.self, forKey: .claude)
        notices = try container.decodeIfPresent([Event].self, forKey: .notices) ?? []
    }
}

/// `GET /v1/sessions/{id}/timeline`: a page of events, oldest first.
public struct TimelinePage: Codable, Hashable, Sendable {
    public var events: [Event]
    public var more: Bool
}

public struct SessionResponse: Codable, Hashable, Sendable {
    public var session: Session
}

public struct PromptReceipt: Codable, Hashable, Sendable {
    public var id: String
    public var status: PromptStatus
}

public struct TransferResponse: Codable, Hashable, Sendable {
    public var transfer: TransferProgress
}

public struct AnswerReceipt: Codable, Hashable, Sendable {
    public var id: String
    public var status: RequestStatus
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
}

public struct DoctorReport: Codable, Hashable, Sendable {
    public struct Check: Codable, Hashable, Sendable {
        public var name: String
        public var ok: Bool
        public var detail: String?
    }
    public var checks: [Check]
}

public struct TerminalText: Codable, Hashable, Sendable {
    public var text: String
}
