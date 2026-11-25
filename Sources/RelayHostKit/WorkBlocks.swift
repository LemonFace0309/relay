import Foundation

/// A session's timeline as Relay for Mac draws it. Tool steps in a row, with the permissions you answered for
/// them, fold into one block of work that reads as a sentence; everything else stands on its own.
public enum TimelineBlock: Identifiable, Hashable, Sendable {
    case prompt(PromptItem)
    case reply(ReplyItem)
    case work(WorkBlock)
    /// An open request: the one thing that needs you.
    case request(RequestItem)
    /// A question you answered, or a plan you approved or sent back.
    case decision(RequestItem)
    case marker(MarkerItem)

    public var id: String {
        switch self {
        case .prompt(let item): item.id
        case .reply(let item): item.id
        case .work(let work): work.id
        case .request(let item), .decision(let item): "request-\(item.request.id)"
        case .marker(let item): item.id
        }
    }

    public static func fold(_ items: [TimelineItem]) -> [TimelineBlock] {
        var blocks: [TimelineBlock] = []
        var work: WorkBlock?

        func add(_ step: WorkStep) {
            if work == nil { work = WorkBlock(id: step.id, steps: []) }
            work?.steps.append(step)
        }
        func close(with block: TimelineBlock) {
            if let work { blocks.append(.work(work)) }
            work = nil
            blocks.append(block)
        }

        for item in items {
            switch item {
            case .tool(let tool):
                // The step you allowed takes the tool that ran for it.
                if let index = work?.steps.lastIndex(where: { $0.awaits(tool) }) {
                    work?.steps[index].tool = tool
                } else {
                    add(WorkStep(id: item.id, tool: tool))
                }
            case .request(let card) where card.isOpen:
                // Claude Code starts the tool before it asks. While the question is open, the request stands for
                // that step, so the step leaves the work rather than reading as running.
                if let last = work?.steps.last, last.permission == nil, let tool = last.tool, tool.finished == nil,
                   WorkStep.same(tool, card.request) {
                    work?.steps.removeLast()
                    if work?.steps.isEmpty == true { work = nil }
                }
                close(with: .request(card))
            case .request(let card) where card.request.kind == .question || card.request.kind == .plan:
                close(with: .decision(card))
            case .request(let card):
                // Answered after its tool started: the answer joins that step.
                if let index = work?.steps.lastIndex(where: { step in
                    step.permission == nil && step.tool.map { WorkStep.same($0, card.request) } == true
                }) {
                    work?.steps[index].permission = card
                    if card.answer?.behavior != "allow" { work?.steps[index].tool?.isRunning = false }
                } else {
                    add(WorkStep(id: item.id, permission: card))
                }
            case .prompt(let prompt):
                close(with: .prompt(prompt))
            case .reply(let reply):
                close(with: .reply(reply))
            case .marker(let marker):
                close(with: .marker(marker))
            }
        }
        if let work { blocks.append(.work(work)) }
        return blocks
    }
}

/// Claude's work between two things you read: the steps, and the sentence they fold into.
public struct WorkBlock: Hashable, Sendable {
    /// The first step's ID, so the block keeps its identity as steps join it.
    public var id: String
    public var steps: [WorkStep]

    public var isRunning: Bool { steps.contains { $0.tool?.isRunning == true } }
    public var failed: Int { steps.count { $0.tool?.ok == false } }
    public var declined: Int { steps.count(where: \.declined) }

    /// The time Claude's steps spent running, once every step has finished. Steps that ran side by side count
    /// once, and a wait for your answer doesn't count at all: Claude Code starts a tool before it asks, so a step
    /// that asked counts from the answer.
    public var duration: Double? {
        let spans = steps.compactMap { step -> (start: Double, end: Double)? in
            guard var start = step.tool?.started, let end = step.tool?.finished, end >= start else { return nil }
            if let answered = step.permission?.answeredAt, answered > start, answered <= end { start = answered }
            return (start, end)
        }
        guard !isRunning, !spans.isEmpty else { return nil }
        var total = 0.0
        var current: (start: Double, end: Double)?
        for span in spans.sorted(by: { $0.start < $1.start }) {
            if let open = current, span.start <= open.end {
                current = (open.start, max(open.end, span.end))
            } else {
                if let open = current { total += open.end - open.start }
                current = span
            }
        }
        if let open = current { total += open.end - open.start }
        return total
    }

    /// "Read 2 files and ran bun test". A single kind of step names its file or command; three kinds or more
    /// only count.
    public func summary(in cwd: String) -> String {
        let tools = steps.filter { !$0.declined }.compactMap(\.tool)
        guard !tools.isEmpty else {
            let request = steps.first?.permission?.request
            let kind = StepKind(request?.tool ?? "")
            return "Asked to \(kind.verb) " + WorkText.clip(PathText.shorten(request?.subject ?? "", in: cwd))
        }
        var order: [StepKind] = []
        var groups: [StepKind: [ToolItem]] = [:]
        for tool in tools {
            let kind = StepKind(tool.tool)
            if groups[kind] == nil { order.append(kind) }
            groups[kind, default: []].append(tool)
        }
        let phrases = order.map { $0.phrase(for: groups[$0] ?? [], specific: order.count <= 2, in: cwd) }
        return WorkText.sentence(phrases)
    }

    /// "Running bun test…" while a step is in progress; nil once the block has finished.
    public func liveLine(in cwd: String) -> String? {
        guard let tool = steps.last(where: { $0.tool?.isRunning == true })?.tool else { return nil }
        return StepKind(tool.tool).progress(tool, in: cwd)
    }
}

public struct WorkStep: Identifiable, Hashable, Sendable {
    public var id: String
    public var tool: ToolItem?
    /// The permission you answered for this step, when Claude asked first.
    public var permission: RequestItem?

    public init(id: String, tool: ToolItem? = nil, permission: RequestItem? = nil) {
        self.id = id
        self.tool = tool
        self.permission = permission
    }

    /// You said no, so the step never ran, whether or not its tool had started.
    public var declined: Bool { permission?.answer?.behavior == "deny" }

    /// "Ran" and "bun test": what the step did, and to what.
    public func line(in cwd: String) -> (action: String, subject: String) {
        if declined {
            return ("Declined", PathText.shorten(permission?.request.subject ?? tool?.summary ?? "", in: cwd))
        }
        if let tool {
            let kind = StepKind(tool.tool)
            return (kind.done(tool), kind.subject(tool, in: cwd))
        }
        let subject = PathText.shorten(permission?.request.subject ?? "", in: cwd)
        return switch permission?.answer?.behavior {
        case "deny": ("Declined", subject)
        case "allow": ("Allowed", subject)
        default: ("Asked in the terminal", subject)
        }
    }

    /// An allowed permission still waiting for the tool it allowed.
    func awaits(_ tool: ToolItem) -> Bool {
        guard self.tool == nil, let permission, permission.answer?.behavior == "allow" else { return false }
        return Self.same(tool, permission.request)
    }

    /// Whether a tool step and a permission are one action: the same tool, and the step's summary is how the host
    /// shortens what the request will touch (a command's first line, cut at 120 characters).
    static func same(_ tool: ToolItem, _ request: Request) -> Bool {
        guard request.tool == tool.tool else { return false }
        let subject = request.subject.trimmingCharacters(in: .whitespacesAndNewlines)
        return tool.summary.isEmpty || subject.hasPrefix(tool.summary)
    }
}

extension Request {
    /// The part of a tool's input that says what it will touch: the command, the file or the address.
    public var subject: String {
        for key in ["command", "file_path", "notebook_path", "url", "pattern", "path"] {
            if let value = input?[key]?.stringValue { return value }
        }
        return input?.prettyPrinted ?? ""
    }
}

/// Short, readable durations: "0.4 s", "13 s", "1m 5s".
public enum Durations {
    public static func short(_ seconds: Double) -> String {
        if seconds < 10 { return String(format: "%.1f s", seconds) }
        if seconds < 60 { return "\(Int(seconds.rounded())) s" }
        let whole = Int(seconds.rounded())
        return "\(whole / 60)m \(whole % 60)s"
    }
}

/// Paths as the session sees them: relative to its folder, or to your home folder.
public enum PathText {
    public static func display(_ path: String, in cwd: String) -> String {
        let folder = cwd.hasSuffix("/") ? cwd : cwd + "/"
        if path.hasPrefix(folder) { return String(path.dropFirst(folder.count)) }
        return path.replacing(/^\/Users\/[^\/]+/, with: "~")
    }

    /// Every absolute path inside a command or summary, in its display form.
    public static func shorten(_ text: String, in cwd: String) -> String {
        let folder = cwd.hasSuffix("/") ? cwd : cwd + "/"
        return text.replacingOccurrences(of: folder, with: "").replacing(/\/Users\/[^\/ ]+/, with: "~")
    }
}

// MARK: Kinds of step

private enum StepKind: Hashable {
    case read, edit, write, run, search, webFetch, webSearch, agent, todo
    case other(String)

    init(_ tool: String) {
        self = switch tool {
        case "Read", "NotebookRead": .read
        case "Edit", "MultiEdit", "NotebookEdit": .edit
        case "Write": .write
        case "Bash", "BashOutput": .run
        case "Grep", "Glob", "LS": .search
        case "WebFetch": .webFetch
        case "WebSearch": .webSearch
        case "Task", "Agent": .agent
        case "TodoWrite": .todo
        default: .other(tool)
        }
    }

    /// The verb for asking: "Asked to run".
    var verb: String {
        switch self {
        case .read: "read"
        case .edit: "edit"
        case .write: "write"
        case .run: "run"
        case .search: "search for"
        case .webFetch: "fetch"
        case .webSearch: "search the web for"
        case .agent: "start an agent for"
        case .todo: "update the to-do list"
        case .other(let tool): "use " + WorkText.toolName(tool)
        }
    }

    func done(_ tool: ToolItem) -> String {
        switch self {
        case .read: "Read"
        case .edit: "Edited"
        case .write: "Wrote"
        case .run: "Ran"
        case .search: "Searched for"
        case .webFetch: "Fetched"
        case .webSearch: "Searched the web for"
        case .agent: "Ran an agent for"
        case .todo: "Updated the to-do list"
        case .other(let name): "Used " + WorkText.toolName(name)
        }
    }

    func subject(_ tool: ToolItem, in cwd: String) -> String {
        switch self {
        case .read, .edit, .write: PathText.display(tool.summary, in: cwd)
        case .todo: ""
        default: PathText.shorten(tool.summary, in: cwd)
        }
    }

    /// One kind's part of the sentence, starting lowercase.
    func phrase(for tools: [ToolItem], specific: Bool, in cwd: String) -> String {
        let files = Set(tools.map(\.summary)).count
        let one = { (tool: ToolItem) in WorkText.clip(self.subject(tool, in: cwd)) }
        switch self {
        case .read: return Self.counted("read", files, "file", "files", specific ? one(tools[0]) : nil)
        case .edit: return Self.counted("edited", files, "file", "files", specific ? one(tools[0]) : nil)
        case .write: return Self.counted("wrote", files, "file", "files", specific ? one(tools[0]) : nil)
        case .run: return Self.counted("ran", tools.count, "command", "commands", specific ? one(tools[0]) : nil)
        case .search:
            if tools.count == 1 { return specific ? "searched for " + one(tools[0]) : "searched the code" }
            return "searched the code \(tools.count) times"
        case .webFetch:
            if tools.count == 1, specific { return "fetched " + WorkText.host(tools[0].summary) }
            return Self.counted("fetched", tools.count, "page", "pages", nil)
        case .webSearch:
            if tools.count == 1 { return specific ? "searched the web for " + one(tools[0]) : "searched the web" }
            return "searched the web \(tools.count) times"
        case .agent: return tools.count == 1 ? "ran an agent" : "ran \(tools.count) agents"
        case .todo: return "updated the to-do list"
        case .other(let tool):
            let name = WorkText.toolName(tool)
            return tools.count == 1 ? "used \(name)" : "used \(name) \(tools.count) times"
        }
    }

    func progress(_ tool: ToolItem, in cwd: String) -> String {
        let subject = WorkText.clip(subject(tool, in: cwd))
        let line = switch self {
        case .read: "Reading \(subject)"
        case .edit: "Editing \(subject)"
        case .write: "Writing \(subject)"
        case .run: "Running \(subject)"
        case .search: "Searching for \(subject)"
        case .webFetch: "Fetching \(WorkText.host(tool.summary))"
        case .webSearch: "Searching the web"
        case .agent: "Running an agent"
        case .todo: "Updating the to-do list"
        case .other(let name): "Using \(WorkText.toolName(name))"
        }
        // A subject cut short already ends in an ellipsis.
        return line.hasSuffix("…") ? line : line + "…"
    }

    /// "read src/cart.ts" for one named thing, "read a file" or "read 2 files" otherwise.
    private static func counted(_ verb: String, _ count: Int, _ singular: String, _ plural: String, _ named: String?) -> String {
        if count == 1, let named { return "\(verb) \(named)" }
        return count == 1 ? "\(verb) a \(singular)" : "\(verb) \(count) \(plural)"
    }
}

enum WorkText {
    /// Joins phrases the way a person would: "a, b and c", with the first word capitalized.
    static func sentence(_ phrases: [String]) -> String {
        let joined = switch phrases.count {
        case 0: ""
        case 1: phrases[0]
        default: phrases.dropLast().joined(separator: ", ") + " and " + phrases[phrases.count - 1]
        }
        return joined.prefix(1).uppercased() + joined.dropFirst()
    }

    /// The first line, at most `limit` characters, with an ellipsis when anything was cut.
    static func clip(_ text: String, to limit: Int = 40) -> String {
        let lines = text.split(separator: "\n", omittingEmptySubsequences: true)
        let first = String(lines.first ?? "")
        if first.count > limit {
            return String(first.prefix(limit - 1)).trimmingCharacters(in: .whitespaces) + "…"
        }
        return lines.count > 1 ? first + " …" : first
    }

    static func host(_ address: String) -> String {
        URL(string: address)?.host() ?? clip(address)
    }

    /// "linear/get_issue" for an MCP tool's "mcp__linear__get_issue".
    static func toolName(_ tool: String) -> String {
        guard tool.hasPrefix("mcp__") else { return tool }
        return tool.dropFirst(5).components(separatedBy: "__").joined(separator: "/")
    }
}
