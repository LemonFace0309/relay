import Foundation
import Observation

/// Everything a screen shows about one Relay Host, kept current from its event stream.
///
/// It loads `/v1/state`, then applies events in `seq` order, skipping any it has already applied.
/// Prompts go through an outbox saved on disk: each has its own ID and is sent until the host
/// answers for it, so a retry, a reconnect or a relaunch never delivers a prompt twice.
@MainActor
@Observable
public final class HostStore {
    public enum Connection: Hashable, Sendable {
        case connecting, live, reconnecting, offline, unauthorized
    }

    /// How much of a session's older history has been loaded.
    public struct History: Hashable, Sendable {
        public var loaded = false
        public var loading = false
        public var more = false
        public var error: String?
    }

    public private(set) var connection: Connection = .connecting
    /// Why the last connection attempt failed, for the connection indicator's help.
    public private(set) var connectionDetail: String?
    public private(set) var isLoaded = false
    /// By priority.
    public private(set) var plans: [Plan] = []
    public private(set) var sessions: [Session] = []
    /// Open requests, oldest first.
    public private(set) var requests: [Request] = []
    /// Its `claudeVersion` follows `claude`, as the contract says.
    public private(set) var host: HostInfo?
    /// The Claude Code the mini runs, and how Relay's last look for a newer release went. Nil from a host from before
    /// Relay pinned its own.
    public private(set) var claude: ClaudeStatus?
    /// The folders the host serves, in the order it listed them.
    public private(set) var folders: [ServedFolder] = []
    /// The last event applied.
    public private(set) var lastSeq = 0
    /// A transfer that has started and not yet finished.
    public private(set) var transfer: TransferProgress?
    /// The host-wide notices to show, newest first: each warning until it's dismissed, however many come after it, the
    /// chats that wait for Charles among them, and the latest other notice until it's dismissed or a newer one takes
    /// its place.
    public private(set) var notices: [HostNotice] = []
    public private(set) var outbox: [OutboxPrompt] = []
    /// The last thing this Mac asked for that failed, in a sentence.
    public private(set) var problem: String?
    /// The states in which a session's program runs, as the host's own LIVE_STATES.
    private static let running: Set<SessionState> = [.starting, .idle, .running, .needsYou, .error]
    private var events: [String: [Event]] = [:]
    private var answers: [String: RequestAnswered] = [:]
    private var histories: [String: History] = [:]

    /// Called for each request that opens while the store is running.
    @ObservationIgnored public var onRequestOpened: ((Request) -> Void)?
    @ObservationIgnored private var finishedTransfers: Set<String> = []
    @ObservationIgnored private var runTask: Task<Void, Never>?
    @ObservationIgnored private var flushTask: Task<Void, Never>?
    @ObservationIgnored private var retryWait: Task<Void, Never>?
    @ObservationIgnored private var flushAgain = false

    private let client: APIClient
    private let configuration: EventStream.Configuration
    private let outboxFile: OutboxFile?

    /// This Mac's outbox file in Application Support.
    public static var standardOutboxURL: URL { OutboxFile.standardURL }

    /// `outboxURL` is where unsent prompts are kept; nil keeps them in memory only.
    /// `configuration` sets the stream's silence timeout and the backoff for both reconnects and prompt retries.
    public init(client: APIClient, outboxURL: URL?, configuration: EventStream.Configuration = EventStream.Configuration()) {
        self.client = client
        self.configuration = configuration
        outboxFile = outboxURL.map(OutboxFile.init)
        let dayAgo = Date.now.addingTimeInterval(-86_400)
        outbox = (outboxFile?.load() ?? []).filter { $0.status != .delivered || $0.created > dayAgo }
    }

    public var hostURL: URL { client.baseURL }

    // MARK: Running

    /// Loads the state, sends what's waiting in the outbox and follows the live stream until `stop()`.
    public func start() {
        guard runTask == nil else { return }
        runTask = Task { [weak self] in
            guard let self else { return }
            await run()
        }
    }

    public func stop() {
        runTask?.cancel()
        runTask = nil
        flushTask?.cancel()
        flushTask = nil
        retryWait?.cancel()
        retryWait = nil
    }

    private func run() async {
        var failures = 0
        while !isLoaded {
            do {
                load(try await client.state())
                connectionDetail = nil
            } catch {
                if Task.isCancelled { return }
                if case APIError.unauthorized = error {
                    connection = .unauthorized
                    return
                }
                failures += 1
                connection = failures >= 3 ? .offline : .reconnecting
                connectionDetail = error.localizedDescription
                try? await Task.sleep(for: configuration.delay(afterFailures: failures))
                if Task.isCancelled { return }
            }
        }
        flushOutbox()
        await follow()
    }

    /// Follows the live stream from the last event applied. Each time the stream comes back after a drop, the host's
    /// state is read: a host whose event log started over, as with a new store, is behind this one, and would send
    /// nothing new, so its state is loaded afresh and followed from its own last event.
    private func follow() async {
        following: while !Task.isCancelled {
            var opened = false
            for await update in EventStream(client: client, configuration: configuration).updates(after: String(lastSeq)) {
                if case .open = update {
                    if opened, let state = try? await client.state(), state.lastSeq < lastSeq {
                        load(state)
                        continue following
                    }
                    opened = true
                }
                handle(update)
            }
            return
        }
    }

    func handle(_ update: EventStream.Update) {
        switch update {
        case .connecting:
            break
        case .open:
            connection = .live
            connectionDetail = nil
            flushOutbox()
        case .event(let event):
            apply(event)
        case .dropped(let reason, _, let failures):
            connection = failures >= 3 ? .offline : .reconnecting
            connectionDetail = switch reason {
            case .silent: "The host went quiet for \(configuration.silenceTimeout.formatted(.units(allowed: [.seconds])))."
            case .closed: "The host closed the stream."
            case .failed(let message): message
            }
        case .unauthorized:
            connection = .unauthorized
        }
    }

    // MARK: Reading

    public var currentPlan: Plan? { plans.first(where: \.current) }

    public func session(_ id: String) -> Session? {
        sessions.first { $0.id == id }
    }

    public func plan(_ id: String?) -> Plan? {
        plans.first { $0.id == id }
    }

    public func history(for session: String) -> History {
        histories[session] ?? History()
    }

    public func timeline(for sessionID: String) -> [TimelineItem] {
        let active = session(sessionID).map { [.running, .starting, .needsYou].contains($0.state) } ?? false
        return TimelineBuilder.items(events: events[sessionID] ?? [], requests: requests.filter { $0.session == sessionID },
                                     answers: answers, outbox: outbox.filter { $0.session == sessionID }, plans: plans,
                                     sessionActive: active)
    }

    /// What the sessions list shows: a request first, then work in progress, then an unsent prompt.
    public func activity(of session: Session) -> SessionActivity {
        if session.state == .needsYou || requests.contains(where: { $0.session == session.id }) { return .needsYou }
        if session.state == .running { return .running }
        if session.state == .starting { return .starting }
        if outbox.contains(where: { $0.session == session.id && $0.status < .sent }) { return .queued }
        return switch session.state {
        case .idle: .idle
        case .parked: .parked
        case .stopped: .stopped
        case .error: .error
        default: .other(session.state.rawValue)
        }
    }

    // MARK: Applying

    /// Replaces everything with a snapshot of the host, as of its event `lastSeq`.
    public func load(_ state: HostState) {
        plans = state.plans.sorted { $0.priority < $1.priority }
        sessions = state.sessions
        requests = state.requests.filter { $0.status == .open }.sorted { $0.opened < $1.opened }
        host = state.host
        claude = state.claude
        folders = state.folders
        if state.lastSeq < lastSeq {
            // The host's event log started over, so the history held here belongs to the old one.
            events = [:]
            answers = [:]
            histories = [:]
            notices = []
        }
        lastSeq = state.lastSeq
        // The chats that wait for Charles since before this snapshot, as if this Mac had been connected then.
        for event in state.notices where !notices.contains(where: { $0.id == event.seq }) {
            if case .notice(let notice) = event.data { notices.append(HostNotice(event.seq, notice)) }
        }
        notices.sort { $0.id > $1.id }
        isLoaded = true
    }

    /// Applies events in `seq` order, whatever order they arrive in.
    public func apply(_ batch: some Sequence<Event>) {
        for event in batch.sorted(by: { $0.seq < $1.seq }) {
            apply(event)
        }
    }

    /// Applies one event, unless the store has already applied it or a later one.
    public func apply(_ event: Event) {
        guard event.seq > lastSeq else { return }
        lastSeq = event.seq
        if let session = event.session { merge([event], into: session) }

        switch event.data {
        case .sessionCreated(let change), .sessionUpdated(let change):
            upsert(change.session)
            if change.session.archived { notices.removeAll { $0.chat == change.session.id } }
        case .sessionState(let change):
            guard let id = event.session else { break }
            // A chat that runs again, whatever started it, no longer waits for Charles.
            if Self.running.contains(change.state) { notices.removeAll { $0.chat == id } }
            updateSession(id) {
                $0.state = change.state
                $0.updated = max($0.updated, event.t)
            }
            if [.idle, .stopped, .parked, .error].contains(change.state) {
                // The turn is over, so nothing it asked can still be waiting: it was answered in the terminal or ran out.
                requests.removeAll { $0.session == id }
            }
        case .sessionMoved(let move):
            guard let id = event.session else { break }
            updateSession(id) { $0.plan = move.to }
        case .userMessage(let message):
            // The host titles an untitled session from its first prompt and says so in session.updated.
            if let promptID = message.promptId.flatMap(UUID.init(uuidString:)) { advancePrompt(promptID, to: .delivered) }
        case .requestOpened(let opened):
            guard opened.request.status == .open else { break }
            requests.removeAll { $0.id == opened.request.id }
            requests.append(opened.request)
            onRequestOpened?(opened.request)
        case .requestAnswered(let answer):
            requests.removeAll { $0.id == answer.id }
            answers[answer.id] = answer
        case .promptStatus(let change):
            if let promptID = UUID(uuidString: change.id) { advancePrompt(promptID, to: OutboxPrompt.Status(change.status)) }
        case .planUsage(let change):
            if let index = plans.firstIndex(where: { $0.id == change.plan }) { plans[index].usage = change.usage }
        case .planStatus(let change):
            upsert(change.plan)
        case .transfer(let progress):
            switch progress.phase {
            case .done:
                finishedTransfers.insert(progress.id)
                transfer = nil
                makeCurrent(progress.target)
            case .failed:
                // The host's notice just before this says which sessions didn't make it, and why.
                finishedTransfers.insert(progress.id)
                transfer = nil
            default:
                transfer = progress
            }
        case .notice(let notice):
            // A session's own notice belongs to its timeline.
            guard event.session == nil else { break }
            if notice.level != .warn { notices.removeAll { $0.level != .warn } }
            notices.insert(HostNotice(event.seq, notice), at: 0)
        case .folderState(let change):
            upsert(change.folder)
        case .claudeStatus(let change):
            claude = change.claude
            host?.claudeVersion = change.claude.version
        case .assistantMessage, .toolStarted, .toolFinished, .unknown:
            break
        }
    }

    // MARK: History

    /// Loads the latest page of a session's history, once.
    public func loadHistory(for session: String) async {
        guard !history(for: session).loaded else { return }
        await fetchHistory(for: session, before: lastSeq + 1)
    }

    /// Loads the page before the oldest event held.
    public func loadEarlier(for session: String) async {
        guard history(for: session).more else { return }
        await fetchHistory(for: session, before: events[session]?.first?.seq ?? lastSeq + 1)
    }

    private func fetchHistory(for session: String, before: Int) async {
        guard !history(for: session).loading else { return }
        histories[session, default: History()].loading = true
        do {
            let page = try await client.timeline(session: session, before: before)
            let own = page.events.filter { $0.session == session }
            merge(own, into: session)
            for event in own {
                if case .userMessage(let message) = event.data, let promptID = message.promptId.flatMap(UUID.init(uuidString:)) {
                    advancePrompt(promptID, to: .delivered)
                }
            }
            histories[session] = History(loaded: true, loading: false, more: page.more, error: nil)
        } catch {
            if case APIError.unauthorized = error { connection = .unauthorized }
            histories[session, default: History()].loading = false
            histories[session, default: History()].error = error.localizedDescription
        }
    }

    // MARK: Actions

    /// Answers a request. One that is no longer open (answered elsewhere, or out of time) is dropped.
    public func answer(_ request: Request, with answer: RequestAnswer) async throws {
        do {
            _ = try await client.answer(request: request.id, with: answer)
            answers[request.id] = RequestAnswered(answer, id: request.id)
        } catch APIError.conflict {
            // Claude's own dialog is in the terminal now, or another screen answered first.
        } catch {
            if case APIError.unauthorized = error { connection = .unauthorized }
            throw error
        }
        requests.removeAll { $0.id == request.id }
    }

    /// Moves every session to `plan`. Progress arrives as `transfer` events; a refusal lands in `problem`.
    public func transferAll(to plan: String) async {
        do {
            let progress = try await client.transfer(to: plan)
            // The stream can report the end before this answer arrives.
            if !finishedTransfers.contains(progress.id) { transfer = progress }
        } catch {
            if case APIError.unauthorized = error { connection = .unauthorized }
            problem = "Couldn't move everything to \(self.plan(plan)?.displayName ?? plan). \(error.localizedDescription)"
        }
    }

    public func createSession(cwd: String) async throws -> Session {
        let session = try await client.createSession(cwd: cwd)
        upsert(session)
        return session
    }

    /// Stops the session's current turn. A failure lands in `problem`.
    public func interrupt(_ session: String) async {
        do {
            try await client.interrupt(session: session)
        } catch {
            if case APIError.unauthorized = error { connection = .unauthorized }
            problem = "Couldn't stop the turn. \(error.localizedDescription)"
        }
    }

    public func terminal(_ session: String) async throws -> String {
        try await client.terminal(session: session)
    }

    public func projects() async throws -> ProjectList {
        try await client.projects()
    }

    public func doctor() async throws -> DoctorReport {
        try await client.doctor()
    }

    /// Adds a plan and starts its sign-in; returns the plan, with the ID the mini gave it, and the URL to open.
    public func addPlan(label: String) async throws -> PlanSignIn {
        let added = try await client.addPlan(label: label)
        upsert(added.plan)
        return added
    }

    public func submitSignInCode(_ code: String, plan: String) async throws {
        upsert(try await client.submitSignInCode(code, plan: plan))
    }

    /// Starts serving a folder and shows it at once. A refusal lands in `problem`.
    public func addFolder(path: String) async {
        do {
            upsert(try await client.addFolder(path: path))
        } catch {
            if case APIError.unauthorized = error { connection = .unauthorized }
            problem = "Couldn't add the folder. \(error.localizedDescription)"
        }
    }

    /// Takes a folder off the list at once and puts it back if the host won't stop serving it.
    public func removeFolder(name: String) async {
        guard let index = folders.firstIndex(where: { $0.name == name }) else { return }
        let removed = folders.remove(at: index)
        do {
            try await client.removeFolder(name: name)
            // Anything the stream brought for it while the host answered goes with it.
            folders.removeAll { $0.name == name }
        } catch {
            if case APIError.unauthorized = error { connection = .unauthorized }
            if !folders.contains(where: { $0.name == name }) { folders.insert(removed, at: min(index, folders.count)) }
            problem = "Couldn't remove \(name). \(error.localizedDescription)"
        }
    }

    public func dismissProblem() {
        problem = nil
    }

    /// Takes a notice off. One that a chat waits for Charles is the host's to forget too, so no screen shows it again:
    /// if the host can't be told now, it comes back when this Mac next connects, as the chat still waits.
    public func dismissNotice(_ id: Int) {
        let waiting = notices.contains { $0.id == id && $0.chat != nil }
        notices.removeAll { $0.id == id }
        if waiting { Task { [client] in try? await client.dismissNotice(id) } }
    }

    // MARK: The outbox

    /// Queues a prompt under a new ID and starts sending it. Returns nil for an empty prompt.
    @discardableResult
    public func send(_ text: String, to session: String) -> UUID? {
        guard !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return nil }
        let prompt = OutboxPrompt(session: session, text: text)
        outbox.append(prompt)
        saveOutbox()
        flushOutbox()
        return prompt.id
    }

    /// Sends a failed prompt's text again, as a new prompt.
    public func retry(_ id: UUID) {
        guard let prompt = outbox.first(where: { $0.id == id }), prompt.status == .failed else { return }
        outbox.removeAll { $0.id == id }
        send(prompt.text, to: prompt.session)
    }

    /// Removes a failed prompt.
    public func discard(_ id: UUID) {
        outbox.removeAll { $0.id == id && $0.status == .failed }
        saveOutbox()
    }

    /// Sends every prompt the host hasn't answered for, oldest first. Only one send runs at a time;
    /// a call while it waits to retry makes it retry now.
    public func flushOutbox() {
        if flushTask != nil {
            flushAgain = true
            retryWait?.cancel()
            return
        }
        flushTask = Task { [weak self] in
            guard let self else { return }
            await runFlush()
            flushTask = nil
        }
    }

    private func runFlush() async {
        var failures = 0
        repeat {
            flushAgain = false
            switch await sendUnanswered() {
            case .done:
                failures = 0
            case .unreachable:
                failures += 1
                let wait = Task { [delay = configuration.delay(afterFailures: failures)] in
                    _ = try? await Task.sleep(for: delay)
                }
                retryWait = wait
                await wait.value
                retryWait = nil
                flushAgain = true
            case .unauthorized:
                connection = .unauthorized
                return
            }
        } while flushAgain && !Task.isCancelled
    }

    private enum FlushOutcome { case done, unreachable, unauthorized }

    private func sendUnanswered() async -> FlushOutcome {
        while let prompt = outbox.first(where: { !$0.acknowledged && $0.status < .delivered }) {
            do {
                let receipt = try await client.sendPrompt(id: prompt.id, text: prompt.text, session: prompt.session)
                updatePrompt(prompt.id) {
                    $0.acknowledged = true
                    $0.lastError = nil
                    $0.status = max($0.status, OutboxPrompt.Status(receipt.status))
                }
            } catch APIError.unauthorized {
                return .unauthorized
            } catch APIError.decoding {
                // The host took it but answered in a shape this client doesn't read.
                updatePrompt(prompt.id) {
                    $0.acknowledged = true
                    $0.status = max($0.status, .queued)
                }
            } catch let error as APIError where error.isRefusal {
                updatePrompt(prompt.id) {
                    $0.acknowledged = true
                    $0.status = .failed
                    $0.lastError = error.localizedDescription
                }
            } catch {
                if Task.isCancelled { return .done }
                updatePrompt(prompt.id) { $0.lastError = error.localizedDescription }
                return .unreachable
            }
        }
        return .done
    }

    private func advancePrompt(_ id: UUID, to status: OutboxPrompt.Status) {
        updatePrompt(id) { $0.status = max($0.status, status) }
    }

    private func updatePrompt(_ id: UUID, _ change: (inout OutboxPrompt) -> Void) {
        guard let index = outbox.firstIndex(where: { $0.id == id }) else { return }
        let before = outbox[index]
        change(&outbox[index])
        if outbox[index] != before { saveOutbox() }
    }

    private func saveOutbox() {
        outboxFile?.save(outbox)
    }

    // MARK: Plumbing

    /// Adds events to a session's history in `seq` order, without repeats.
    private func merge(_ new: [Event], into session: String) {
        var list = events[session] ?? []
        if let event = new.first, new.count == 1, list.last.map({ $0.seq < event.seq }) ?? true {
            list.append(event)
        } else {
            let held = Set(list.map(\.seq))
            list += new.filter { !held.contains($0.seq) }
            list.sort { $0.seq < $1.seq }
        }
        events[session] = list
    }

    /// A session archived in the Claude app leaves the list, and comes back once it's unarchived.
    private func upsert(_ session: Session) {
        let index = sessions.firstIndex(where: { $0.id == session.id })
        switch (index, session.archived) {
        case (let index?, false): sessions[index] = session
        case (nil, false): sessions.append(session)
        case (let index?, true): sessions.remove(at: index)
        case (nil, true): break
        }
    }

    private func upsert(_ plan: Plan) {
        if let index = plans.firstIndex(where: { $0.id == plan.id }) {
            plans[index] = plan
        } else {
            plans.append(plan)
            plans.sort { $0.priority < $1.priority }
        }
        if plan.current { makeCurrent(plan.id) }
    }

    private func upsert(_ folder: ServedFolder) {
        if let index = folders.firstIndex(where: { $0.name == folder.name }) {
            folders[index] = folder
        } else if folder.state != "stopped" {
            // A new folder arrives starting. A "stopped" for one this store doesn't list is a removal's server
            // stopping, which the stream can bring after the host has answered the removal: it doesn't come back.
            folders.append(folder)
        }
    }

    private func makeCurrent(_ id: String) {
        for index in plans.indices { plans[index].current = plans[index].id == id }
    }

    private func updateSession(_ id: String, _ change: (inout Session) -> Void) {
        guard let index = sessions.firstIndex(where: { $0.id == id }) else { return }
        change(&sessions[index])
    }
}

/// A host-wide notice, known by the event that brought it.
public struct HostNotice: Hashable, Sendable, Identifiable {
    /// The event's `seq`.
    public let id: Int
    public let text: String
    public let level: NoticeLevel
    /// The chat that waits for Charles, for a notice that says how to bring it back.
    public let chat: String?

    public init(id: Int, text: String, level: NoticeLevel, chat: String? = nil) {
        self.id = id
        self.text = text
        self.level = level
        self.chat = chat
    }

    init(_ seq: Int, _ notice: Notice) {
        self.init(id: seq, text: notice.text, level: notice.level, chat: notice.chat)
    }
}

extension RequestAnswered {
    init(_ answer: RequestAnswer, id: String) {
        switch answer {
        case .allow: self.init(id: id, behavior: "allow", answers: nil)
        case .deny: self.init(id: id, behavior: "deny", answers: nil)
        case .answers(let labels): self.init(id: id, behavior: nil, answers: labels)
        }
    }
}

extension APIError {
    /// The host answered and won't take it, so sending it again can't help.
    var isRefusal: Bool {
        switch self {
        case .conflict: true
        case .http(let status, _): (400..<500).contains(status) && status != 408 && status != 429
        case .unauthorized, .invalidResponse, .decoding: false
        }
    }
}
