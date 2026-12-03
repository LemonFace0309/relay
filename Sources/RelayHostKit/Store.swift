import Foundation
import Observation

/// Everything a screen shows about one Relay Host, kept current from its event stream.
///
/// It loads `/v1/state`, then applies events in `seq` order, skipping any it has already applied.
@MainActor
@Observable
public final class HostStore {
    public enum Connection: Hashable, Sendable {
        case connecting, live, reconnecting, offline, unauthorized
    }

    public private(set) var connection: Connection = .connecting
    /// Why the last connection attempt failed, for the connection indicator's help.
    public private(set) var connectionDetail: String?
    public private(set) var isLoaded = false
    /// By priority.
    public private(set) var plans: [Plan] = []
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
    /// The host-wide notices to show, newest first: each warning until it's dismissed, on this screen or another,
    /// however many come after it, the chats that wait for Charles among them, and the latest other notice until it's
    /// dismissed or a newer one takes its place.
    public private(set) var notices: [HostNotice] = []
    /// The last thing this Mac asked for that failed, in a sentence.
    public private(set) var problem: String?
    /// How the host runs, as a screen can change it. Nil from a host from before it had any.
    public private(set) var settings: HostSettings?
    /// What this Mac calls the host's Mac, from its list of Macs, for the words that name it: "Check that Mac mini
    /// is awake". Nil names it "the mini".
    public var hostLabel: String?
    /// The words of the release news Charles dismissed, which stays dismissed until one of Relay's looks finds
    /// something else, across relaunches when there's somewhere to keep it.
    private var dismissedNews: String?
    /// The states in which a session's program runs, as the host's own LIVE_STATES.
    private static let running: Set<SessionState> = [.starting, .idle, .running, .needsYou, .error]

    @ObservationIgnored private var finishedTransfers: Set<String> = []
    /// Called with each notification for a chat that finishes a turn, as ChatFinish decides.
    @ObservationIgnored public var onChatNotification: (@MainActor (ChatNotification) -> Void)?
    /// Whether Charles wants them: read at each change.
    @ObservationIgnored public var wantsChatNotifications: @MainActor () -> Bool = { true }
    /// The time, which a test sets.
    @ObservationIgnored var clock: @MainActor () -> Date = { Date() }
    /// What this Mac knows of each chat from its events: its title, folder and last state. Chats are told apart by
    /// ID, and the state a chat had before an event is what decides whether the event is the end of a turn.
    @ObservationIgnored private var chats: [String: Chat] = [:]
    /// When the stream last opened, as the clock then had it. An event stamped before that, less a little for the
    /// two Macs' clocks, happened before this Mac was connected: the stream replays it, and it never notifies.
    @ObservationIgnored private var connectedAt: Date?
    /// How far a Mac's clock may differ from the host's before a live event passes for a replayed one.
    static let clockSkew: TimeInterval = 3

    private struct Chat {
        var title: String?
        var project: String?
        var state: SessionState?
    }
    @ObservationIgnored private var runTask: Task<Void, Never>?

    private let client: APIClient
    private let configuration: EventStream.Configuration
    private let defaults: UserDefaults?
    private static let dismissedNewsKey = "dismissedReleaseNews"

    /// `configuration` sets the stream's silence timeout and the backoff for reconnects. `defaults` keeps what this
    /// Mac dismissed of the release news across relaunches; without it, a dismissal lasts as long as the store.
    public init(client: APIClient, configuration: EventStream.Configuration = EventStream.Configuration(),
                defaults: UserDefaults? = nil) {
        self.client = client
        self.configuration = configuration
        self.defaults = defaults
        dismissedNews = defaults?.string(forKey: Self.dismissedNewsKey)
    }

    public var hostURL: URL { client.baseURL }

    // MARK: Running

    /// Loads the state and follows the live stream until `stop()`.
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
            connectedAt = clock()
            connection = .live
            connectionDetail = nil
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

    public func plan(_ id: String?) -> Plan? {
        plans.first { $0.id == id }
    }

    // MARK: Applying

    /// Replaces everything with a snapshot of the host, as of its event `lastSeq`.
    public func load(_ state: HostState) {
        plans = state.plans.sorted { $0.priority < $1.priority }
        host = state.host
        claude = state.claude
        folders = state.folders
        settings = state.settings
        // A move under way as this Mac connects, from the command line say, which its events end.
        transfer = state.transfer.flatMap { finishedTransfers.contains($0.id) ? nil : $0 }
        if state.lastSeq < lastSeq {
            // The host's event log started over, so the notices held here belong to the old one.
            notices = []
        }
        lastSeq = state.lastSeq
        // Until the stream opens again, what arrives was already so when this Mac read the state.
        connectedAt = nil
        // The chats whose program runs, as of that state: each one's title, folder and state. Any other chat is
        // known to be doing nothing this Mac can tell.
        if let sessions = state.sessions {
            for id in chats.keys { chats[id]?.state = nil }
            for session in sessions {
                var chat = chats[session.id] ?? Chat()
                chat.title = session.title ?? chat.title
                chat.project = session.project ?? chat.project
                chat.state = session.state
                chats[session.id] = chat
            }
        }
        // The warnings of the last day this Mac missed, the chats that wait for Charles among them, as if it had been
        // connected then.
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

        switch event.data {
        case .sessionCreated(let change), .sessionUpdated(let change):
            if change.session.archived { notices.removeAll { $0.chat == change.session.id } }
            remember(change.session)
        case .sessionState(let change):
            // A chat that runs again, whatever started it, no longer waits for Charles.
            if let id = event.session, Self.running.contains(change.state) { notices.removeAll { $0.chat == id } }
            if let id = event.session { notify(of: change, chat: id, at: event.t) }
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
            // Every notice Charles acts on is host-wide. One about a single chat, from a host before the panel, isn't
            // the panel's.
            guard event.session == nil else { break }
            if notice.level != .warn { notices.removeAll { $0.level != .warn } }
            notices.insert(HostNotice(event.seq, notice), at: 0)
        case .noticeDismissed(let dismissal):
            // Dismissed on a screen, so off every screen. One dismissed here left at once, and this changes nothing.
            notices.removeAll { $0.id == dismissal.seq }
            restarting.remove(dismissal.seq)
        case .folderState(let change):
            upsert(change.folder)
        case .claudeStatus(let change):
            claude = change.claude
            host?.claudeVersion = change.claude.version
        case .planRemoved(let removal):
            plans.removeAll { $0.id == removal.plan }
        case .settings(let change):
            settings = change.settings
        case .unknown:
            break
        }
    }

    // MARK: Chats that finish

    private func remember(_ session: SessionCreated.Session) {
        var chat = chats[session.id] ?? Chat()
        chat.title = session.title ?? chat.title
        chat.project = session.project ?? chat.project
        // A record's state seeds a chat this Mac has seen no state of. A running chat that finishes live then
        // notifies. It never replaces a state an event gave, which is newer.
        if chat.state == nil { chat.state = session.state }
        chats[session.id] = chat
    }

    /// Notifies when `change` ends a turn of a chat, as ChatFinish decides, and keeps the chat's state for the next.
    private func notify(of change: SessionStateChange, chat id: String, at time: Double) {
        var chat = chats[id] ?? Chat()
        let previous = chat.state
        chat.state = change.state
        chats[id] = chat
        let live = connectedAt.map { time >= $0.timeIntervalSince1970 - Self.clockSkew } ?? false
        guard let notification = ChatFinish.notification(chat: id, title: chat.title, project: chat.project,
                                                         from: previous, to: change, live: live,
                                                         transferring: transfer != nil),
              wantsChatNotifications() else { return }
        onChatNotification?(notification)
    }

    // MARK: Actions

    /// Moves every session to `plan`. Progress arrives as `transfer` events; a refusal lands in `problem`.
    public func transferAll(to plan: String) async {
        do {
            let progress = try await client.transfer(to: plan)
            // The stream can report the end before this answer arrives.
            if !finishedTransfers.contains(progress.id) { transfer = progress }
        } catch {
            fail(error, "Couldn't move everything to \(self.plan(plan)?.displayName ?? plan).")
        }
    }

    public func projects(path: String? = nil) async throws -> ProjectList {
        try await client.projects(path: path)
    }

    /// Gives an account the name typed, trimmed, and shows it as soon as the host takes it: every other screen gets it
    /// from its plan.status. A name that's the one it has, as it was or with only spaces around it, sends nothing. A
    /// refusal leaves the name as it was and throws the host's words.
    public func renamePlan(_ id: String, to typed: String) async throws {
        let name = typed.trimmingCharacters(in: .whitespacesAndNewlines)
        if let plan = plan(id), name == plan.displayName.trimmingCharacters(in: .whitespacesAndNewlines) { return }
        upsert(try await client.renamePlan(id, to: name))
    }

    /// Takes an account off the host, and off the list at once; it comes back if the host refuses.
    public func removePlan(_ id: String) async throws {
        guard let index = plans.firstIndex(where: { $0.id == id }) else { return }
        let removed = plans.remove(at: index)
        do {
            try await client.removePlan(id)
        } catch {
            if !plans.contains(where: { $0.id == id }) { plans.insert(removed, at: min(index, plans.count)) }
            throw error
        }
    }

    /// Holds the host's Mac awake while it's on power, or lets it sleep, shown at once.
    public func setKeepAwake(_ on: Bool) async throws {
        var changed = settings ?? HostSettings()
        changed.keepAwake = on
        try await change(to: changed) { try await $0.setKeepAwake(on) }
    }

    /// Bypass, or ask in Claude's apps, shown at once: the host starts every folder and chat again on it.
    public func setApprovals(_ approvals: HostSettings.Approvals) async throws {
        var changed = settings ?? HostSettings()
        changed.approvals = approvals
        try await change(to: changed) { try await $0.setApprovals(approvals) }
    }

    /// Shows the settings at once, then as the host has them, or as they were if it refuses.
    private func change(to shown: HostSettings, _ send: (APIClient) async throws -> HostSettings) async throws {
        let before = settings
        settings = shown
        do {
            settings = try await send(client)
        } catch {
            settings = before
            throw error
        }
    }

    public func createPairing() async throws -> PairingCreated {
        try await client.createPairing()
    }

    public func devices() async throws -> DeviceList {
        try await client.devices()
    }

    public func forgetDevice(_ id: String) async throws {
        try await client.forgetDevice(id)
    }

    public func access() async throws -> Access {
        try await client.access()
    }

    public func enableAccess() async throws -> Access {
        try await client.enableAccess()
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

    /// Starts a plan's sign-in again, with a new link: the same plan, never a new one.
    public func signInAgain(_ plan: Plan) async throws -> PlanSignIn {
        let started = try await client.signIn(plan: plan.id, label: plan.label)
        upsert(started.plan)
        return started
    }

    public func submitSignInCode(_ code: String, plan: String) async throws {
        upsert(try await client.submitSignInCode(code, plan: plan))
    }

    /// Starts serving a folder and shows it at once. A refusal lands in `problem`.
    public func addFolder(path: String) async {
        do {
            upsert(try await client.addFolder(path: path))
        } catch {
            fail(error, "Couldn't add the folder.")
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
            if !folders.contains(where: { $0.name == name }) { folders.insert(removed, at: min(index, folders.count)) }
            fail(error, "Couldn't remove \(name).")
        }
    }

    public func dismissProblem() {
        problem = nil
    }

    /// What Relay's looks for a newer Claude Code found that's news, among the notices until Charles dismisses it. It
    /// comes back only when a look finds something else.
    public var releaseNews: ReleaseNews? {
        guard let news = claude?.news, news.words != dismissedNews else { return nil }
        return news
    }

    /// Dismisses the news on this Mac, keeping its words, so a relaunch doesn't bring it back.
    public func dismissReleaseNews() {
        dismissedNews = claude?.news?.words
        defaults?.set(dismissedNews, forKey: Self.dismissedNewsKey)
    }

    /// Takes a notice off. A warning is the host's to forget too, as it keeps each for a screen that connects later,
    /// so no screen shows it again: if the host can't be told now, it comes back when this Mac next connects.
    public func dismissNotice(_ id: Int) {
        let kept = notices.contains { $0.id == id && $0.level == .warn }
        notices.removeAll { $0.id == id }
        if kept { Task { [client] in try? await client.dismissNotice(id) } }
    }

    /// The notices whose Restart now was chosen here, while the host takes them off once the restart goes.
    public private(set) var restarting: Set<Int> = []

    /// Restart now, from the warning `id` that asks it: the host restarts at its next check, over the work it waited
    /// for, and takes the warning off every screen.
    public func restartNow(_ id: Int) async {
        restarting.insert(id)
        do {
            try await client.restartNow()
        } catch {
            restarting.remove(id)
            fail(error, "Couldn't restart.")
        }
    }

    // MARK: Plumbing

    /// A request that failed: `message` and the error's own words land in `problem`, and a refused token disconnects.
    private func fail(_ error: Error, _ message: String) {
        if case APIError.unauthorized = error { connection = .unauthorized }
        problem = "\(message) \(error.localizedDescription)"
    }

    private func upsert(_ plan: Plan) {
        var plan = plan
        // The host stores the plan a switch leaves and the plan it goes to in one write, as two plan.status events in
        // that order: the one it leaves stays current here until the next says which is, so one account is current at
        // every step and its dot goes from one row to the next rather than off both.
        if !plan.current, self.plan(plan.id)?.current == true { plan.current = true }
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
}

/// A host-wide notice, known by the event that brought it.
public struct HostNotice: Hashable, Sendable, Identifiable {
    /// The event's `seq`.
    public let id: Int
    public let text: String
    public let level: NoticeLevel
    /// The chat that waits for Charles, for a notice that says how to bring it back.
    public let chat: String?
    /// The button it comes with: "restart" for Restart now (HostStore.restartNow).
    public let action: String?

    public init(id: Int, text: String, level: NoticeLevel, chat: String? = nil, action: String? = nil) {
        self.id = id
        self.text = text
        self.level = level
        self.chat = chat
        self.action = action
    }

    init(_ seq: Int, _ notice: Notice) {
        self.init(id: seq, text: notice.text, level: notice.level, chat: notice.chat, action: notice.action)
    }
}
