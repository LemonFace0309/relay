import Foundation

/// One line of a session's timeline, as a screen draws it.
public enum TimelineItem: Identifiable, Hashable, Sendable {
    case prompt(PromptItem)
    case reply(ReplyItem)
    case tool(ToolItem)
    case request(RequestItem)
    case marker(MarkerItem)

    public var id: String {
        switch self {
        case .prompt(let item): item.id
        case .reply(let item): item.id
        case .tool(let item): "tool-\(item.toolUseId)"
        case .request(let item): "request-\(item.request.id)"
        case .marker(let item): item.id
        }
    }
}

/// Your prompt: one Claude received, or one of this Mac's still on its way.
public struct PromptItem: Hashable, Sendable {
    public var id: String
    public var text: String
    /// Progress of a prompt sent from this Mac; nil for one typed elsewhere.
    public var status: OutboxPrompt.Status?
    public var promptID: UUID?
    public var lastError: String?
}

/// Claude's final reply for a turn, in Markdown.
public struct ReplyItem: Hashable, Sendable {
    public var id: String
    public var text: String
}

/// One tool step, folded from its `tool.started` and `tool.finished`.
public struct ToolItem: Hashable, Sendable {
    public var toolUseId: String
    public var tool: String
    public var summary: String
    public var started: Double?
    public var finished: Double?
    public var ok: Bool?
    public var error: String?
    /// Started, not finished, and its session is still working.
    public var isRunning: Bool

    /// Seconds from start to finish.
    public var duration: Double? {
        guard let started, let finished else { return nil }
        return finished - started
    }
}

/// A permission, question or plan, with its answer once there is one.
public struct RequestItem: Hashable, Sendable {
    public var request: Request
    public var isOpen: Bool
    public var answer: RequestAnswered?
    /// When the answer reached the host, so a step that waited for it counts its time from there.
    public var answeredAt: Double?
}

/// A thin line across the timeline: a transfer, a notice or a failed turn.
public struct MarkerItem: Hashable, Sendable {
    public enum Kind: Hashable, Sendable { case moved, notice, problem }
    public var id: String
    public var text: String
    public var kind: Kind
    public var level: NoticeLevel
}

/// The state a sessions list shows beside each session.
public enum SessionActivity: Hashable, Sendable {
    case needsYou, running, starting, queued, idle, parked, stopped, error
    case other(String)

    public var label: String {
        switch self {
        case .needsYou: "Needs you"
        case .running: "Running"
        case .starting: "Starting"
        case .queued: "Queued"
        case .idle: "Idle"
        case .parked: "Parked"
        case .stopped: "Stopped"
        case .error: "Error"
        case .other(let raw): raw.replacingOccurrences(of: "_", with: " ").capitalized
        }
    }
}

extension Plan {
    /// The plan's label, or "Plan B" for a plan without one.
    public var displayName: String {
        label.trimmingCharacters(in: .whitespaces).isEmpty ? "Plan \(id.uppercased())" : label
    }
}

enum TimelineBuilder {
    static func items(events: [Event], requests: [Request], answers: [String: RequestAnswered],
                      outbox: [OutboxPrompt], plans: [Plan], sessionActive: Bool) -> [TimelineItem] {
        var items: [TimelineItem] = []
        var tools: [String: Int] = [:]
        var cards: [String: Int] = [:]
        var delivered = Set<UUID>()
        let open = Set(requests.map(\.id))
        // The last transfer line, while nothing has followed it, so the notice after it can fill it in.
        var moveLine: Int?

        for event in events {
            let id = "event-\(event.seq)"
            let count = items.count
            switch event.data {
            case .userMessage(let message):
                let promptID = message.promptId.flatMap(UUID.init(uuidString:))
                if let promptID { delivered.insert(promptID) }
                let own = promptID.flatMap { promptID in outbox.first { $0.id == promptID } }
                items.append(.prompt(PromptItem(id: id, text: message.text, status: own?.status, promptID: promptID)))
            case .assistantMessage(let message):
                items.append(.reply(ReplyItem(id: id, text: message.text)))
            case .toolStarted(let tool):
                if let index = tools[tool.toolUseId], case .tool(var item) = items[index] {
                    item.tool = tool.tool
                    item.summary = tool.summary
                    item.started = event.t
                    items[index] = .tool(item)
                } else {
                    tools[tool.toolUseId] = items.count
                    items.append(.tool(ToolItem(toolUseId: tool.toolUseId, tool: tool.tool, summary: tool.summary,
                                                started: event.t, isRunning: sessionActive)))
                }
            case .toolFinished(let tool):
                if let index = tools[tool.toolUseId], case .tool(var item) = items[index] {
                    item.finished = event.t
                    item.ok = tool.ok
                    item.error = tool.error
                    item.isRunning = false
                    items[index] = .tool(item)
                } else {
                    tools[tool.toolUseId] = items.count
                    items.append(.tool(ToolItem(toolUseId: tool.toolUseId, tool: tool.tool, summary: "", finished: event.t,
                                                ok: tool.ok, error: tool.error, isRunning: false)))
                }
            case .requestOpened(let opened):
                if let index = cards[opened.request.id], case .request(var card) = items[index] {
                    card.request = opened.request
                    items[index] = .request(card)
                } else {
                    cards[opened.request.id] = items.count
                    items.append(.request(RequestItem(request: opened.request, isOpen: open.contains(opened.request.id),
                                                      answer: answers[opened.request.id])))
                }
            case .requestAnswered(let answer):
                if let index = cards[answer.id], case .request(var card) = items[index] {
                    card.answer = answer
                    card.answeredAt = event.t
                    card.isOpen = false
                    items[index] = .request(card)
                }
            case .sessionMoved(let move):
                items.append(.marker(MarkerItem(id: id, text: movedText(move, plans: plans), kind: .moved, level: .info)))
            case .notice(let notice):
                if let index = moveLine, case .marker(var line) = items[index] {
                    line.text = notice.text
                    line.level = notice.level
                    items[index] = .marker(line)
                    moveLine = nil
                } else {
                    items.append(.marker(MarkerItem(id: id, text: notice.text, kind: .notice, level: notice.level)))
                }
            case .sessionState(let change):
                if let error = change.error {
                    items.append(.marker(MarkerItem(id: id, text: "Stopped: " + error.replacingOccurrences(of: "_", with: " "),
                                                    kind: .problem, level: .warn)))
                }
            case .sessionCreated, .sessionUpdated, .promptStatus, .planUsage, .planStatus, .transfer, .unknown:
                break
            }
            if case .sessionMoved = event.data {
                moveLine = items.count - 1
            } else if items.count != count {
                moveLine = nil
            }
        }

        // Requests still open whose opening is older than the history loaded so far.
        for request in requests where cards[request.id] == nil {
            items.append(.request(RequestItem(request: request, isOpen: true, answer: nil)))
        }
        // This Mac's prompts that Claude doesn't have yet.
        for prompt in outbox where prompt.status != .delivered && !delivered.contains(prompt.id) {
            items.append(.prompt(PromptItem(id: "outbox-\(APIClient.wireID(prompt.id))", text: prompt.text,
                                            status: prompt.status, promptID: prompt.id, lastError: prompt.lastError)))
        }
        return items
    }

    private static func movedText(_ move: SessionMoved, plans: [Plan]) -> String {
        let target = plans.first { $0.id == move.to }?.displayName ?? "Plan \(move.to.uppercased())"
        return "Moved to \(target)" + (move.reason == "limit" ? " at the usage limit" : "")
    }
}
