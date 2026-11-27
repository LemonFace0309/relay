import Foundation
import Testing
@testable import RelayHostKit

private let base = URL(string: "http://127.0.0.1:7788")!
private let quick = EventStream.Configuration(silenceTimeout: .seconds(30), initialBackoff: .zero, maximumBackoff: .zero)

private func session(_ id: String, state: SessionState = .idle, title: String? = "Checkout flow fix", plan: String = "a") -> Session {
    Session(id: id, plan: plan, cwd: "/Users/charles/Developer/gleam", project: "gleam", title: title, state: state,
            created: 1764020000, updated: 1764020000)
}

private func plans() -> [Plan] {
    [Plan(id: "a", label: "Plan A", priority: 0, current: true, signedIn: true),
     Plan(id: "b", label: "Plan B", priority: 1, current: false, signedIn: true)]
}

private func state(lastSeq: Int = 42, sessions: [Session] = [session("s1")], requests: [Request] = []) -> HostState {
    HostState(plans: plans(), sessions: sessions, requests: requests, lastSeq: lastSeq)
}

private func event(_ seq: Int, _ type: String, _ data: String, session: String? = "s1") -> Event {
    let sessionField = session.map { "\"\($0)\"" } ?? "null"
    let json = "{\"seq\": \(seq), \"t\": \(1764020000 + seq), \"session\": \(sessionField), \"type\": \"\(type)\", \"data\": \(data)}"
    do {
        return try JSONDecoder().decode(Event.self, from: Data(json.utf8))
    } catch {
        Issue.record("Bad test event: \(error)")
        return Event(seq: seq, t: 0, session: session, data: .unknown(.null))
    }
}

private func permission(_ id: String = "s1-toolu_01", session: String = "s1") -> String {
    "{\"id\": \"\(id)\", \"session\": \"\(session)\", \"kind\": \"permission\", \"tool\": \"Bash\", \"input\": {\"command\": \"git push\"}, \"status\": \"open\", \"opened\": 1764020050.0}"
}

private func temporaryOutbox() -> URL {
    FileManager.default.temporaryDirectory.appending(path: "relay-outbox-\(UUID().uuidString).json")
}

@MainActor
private func waitUntil(_ what: String, timeout: Duration = .seconds(3), _ condition: () -> Bool) async throws {
    let deadline = ContinuousClock.now + timeout
    while !condition() {
        guard ContinuousClock.now < deadline else {
            Issue.record("Timed out waiting until \(what)")
            return
        }
        try await Task.sleep(for: .milliseconds(5))
    }
}

/// Answers prompt POSTs the way the host does: 202 with the prompt's own ID.
private func acceptPrompts(_ request: URLRequest) -> (status: Int, body: String) {
    (202, "{\"id\": \"\(body(of: request)["id"]?.stringValue ?? "")\", \"status\": \"queued\"}")
}

@MainActor
private func offlineStore(outbox: URL? = nil) -> (HostStore, MockTransport) {
    let transport = MockTransport()
    let store = HostStore(client: APIClient(baseURL: base, token: "t", transport: transport), outboxURL: outbox,
                          configuration: quick)
    return (store, transport)
}

// MARK: Events

@Test @MainActor func storeAppliesEventsInOrder() {
    let (store, _) = offlineStore()
    store.load(state(lastSeq: 42))

    // A batch arrives out of order; the store applies it by seq.
    store.apply([
        event(45, "session.state", #"{"state": "idle", "error": null}"#),
        event(43, "message.user", #"{"text": "Run the tests", "promptId": null}"#),
        event(44, "session.state", #"{"state": "running", "error": null}"#),
        event(46, "message.assistant", #"{"text": "All 48 pass."}"#)
    ])

    #expect(store.lastSeq == 46)
    #expect(store.session("s1")?.state == .idle)
    #expect(store.timeline(for: "s1").map(\.id) == ["event-43", "event-46"])
}

@Test @MainActor func storeIgnoresAnEventItHasSeen() {
    let (store, _) = offlineStore()
    store.load(state(lastSeq: 42))

    let prompt = event(43, "message.user", #"{"text": "Run the tests", "promptId": null}"#)
    store.apply(prompt)
    store.apply(prompt)
    // An event from before the snapshot is already part of it.
    store.apply(event(40, "session.state", #"{"state": "stopped", "error": null}"#))
    store.apply(event(44, "session.state", #"{"state": "running", "error": null}"#))
    store.apply(event(44, "session.state", #"{"state": "stopped", "error": null}"#))

    #expect(store.timeline(for: "s1").count == 1)
    #expect(store.session("s1")?.state == .running)
    #expect(store.lastSeq == 44)
}

@Test @MainActor func toolStepsFoldIntoOneLine() {
    let (store, _) = offlineStore()
    store.load(state(sessions: [session("s1", state: .running)]))
    store.apply([
        event(43, "tool.started", #"{"toolUseId": "toolu_01", "tool": "Bash", "summary": "bun test"}"#),
        event(44, "tool.started", #"{"toolUseId": "toolu_02", "tool": "Edit", "summary": "/repo/cart.ts"}"#),
        event(45, "tool.finished", #"{"toolUseId": "toolu_01", "tool": "Bash", "ok": false, "error": "Exit code 1"}"#)
    ])

    let tools = store.timeline(for: "s1").compactMap { if case .tool(let tool) = $0 { tool } else { nil } }
    #expect(tools.map(\.toolUseId) == ["toolu_01", "toolu_02"])
    #expect(tools.first?.ok == false)
    #expect(tools.first?.error == "Exit code 1")
    #expect(tools.first?.duration == 2)
    #expect(tools.last?.isRunning == true)

    // A step that never finished stops counting as running once the turn is over.
    store.apply(event(46, "session.state", #"{"state": "idle", "error": null}"#))
    let after = store.timeline(for: "s1").compactMap { if case .tool(let tool) = $0 { tool } else { nil } }
    #expect(after.last?.isRunning == false)
}

@Test @MainActor func anAnswerRecordsWhenItCame() {
    let (store, _) = offlineStore()
    store.load(state(sessions: [session("s1", state: .needsYou)]))
    store.apply([
        event(43, "request.opened", "{\"request\": \(permission())}"),
        event(50, "request.answered", #"{"id": "s1-toolu_01", "behavior": "allow", "answers": null}"#)
    ])
    let cards = store.timeline(for: "s1").compactMap { if case .request(let card) = $0 { card } else { nil } }
    #expect(cards.first?.answeredAt == 1764020050)
}

@Test @MainActor func aTransferLineTakesTheNoticeThatFollowsIt() {
    let (store, _) = offlineStore()
    store.load(state())
    store.apply([
        event(43, "session.moved", #"{"from": "a", "to": "b", "reason": "transfer"}"#),
        event(44, "notice", #"{"text": "Moved to Plan B · A resets 3:40 PM", "level": "info"}"#),
        event(45, "session.state", #"{"state": "error", "error": "rate_limit"}"#)
    ])

    let markers = store.timeline(for: "s1").compactMap { if case .marker(let marker) = $0 { marker.text } else { nil } }
    #expect(markers == ["Moved to Plan B · A resets 3:40 PM", "Stopped: rate limit"])
    #expect(store.session("s1")?.plan == "b")
}

@Test @MainActor func aTransferMakesItsTargetCurrent() {
    let (store, _) = offlineStore()
    store.load(state())
    store.apply(event(43, "transfer", #"{"id": "t1", "target": "b", "phase": "started", "reason": "button"}"#, session: nil))
    #expect(store.transfer?.phase == .started)

    store.apply(event(44, "transfer", #"{"id": "t1", "target": "b", "phase": "done", "reason": "button"}"#, session: nil))
    store.apply(event(45, "notice", #"{"text": "Moved to Plan B · A resets 3:40 PM", "level": "info"}"#, session: nil))

    #expect(store.transfer == nil)
    #expect(store.currentPlan?.id == "b")
    #expect(store.plans.filter(\.current).count == 1)
    #expect(store.notices.map(\.text) == ["Moved to Plan B · A resets 3:40 PM"])
}

@Test @MainActor func everyWarningWaitsToBeDismissedWhateverComesAfterIt() {
    let (store, _) = offlineStore()
    store.load(state())
    // A relaunch tells of each chat it cut, then sums up: none of it may hide the rest.
    store.apply([
        event(43, "notice", #"{"text": "Relay restarted gleam: Fix it before Claude answered its last prompt, so it didn't send it on. Send it again if you still want it.", "level": "warn"}"#, session: nil),
        event(44, "notice", #"{"text": "Claude's reply in relay: Panel was cut off by the restart and didn't carry on: Relay restarted it before it could continue. Ask Claude to continue if you still want it.", "level": "warn"}"#, session: nil),
        event(45, "notice", #"{"text": "Restarted Claude Code on Plan A", "level": "info"}"#, session: nil)
    ])
    // Newest first, so what just happened leads.
    #expect(store.notices.map(\.id) == [45, 44, 43])
    #expect(store.notices.map(\.level) == [.info, .warn, .warn])

    // A newer notice that isn't a warning takes the older one's place; the warnings stay.
    store.apply(event(46, "notice", #"{"text": "Moved to Plan B · A resets 3:40 PM", "level": "info"}"#, session: nil))
    #expect(store.notices.map(\.id) == [46, 44, 43])

    store.dismissNotice(43)
    store.dismissNotice(46)
    #expect(store.notices.map(\.text) == ["Claude's reply in relay: Panel was cut off by the restart and didn't carry on: Relay restarted it before it could continue. Ask Claude to continue if you still want it."])
    // One chat's own notice belongs to its timeline.
    store.apply(event(47, "notice", #"{"text": "Claude needs your attention", "level": "warn"}"#, session: "s1"))
    #expect(store.notices.map(\.id) == [44])
}

/// The notice a chat that waits for Charles to bring it back gets, as the host sends it.
private func waitingNotice(_ seq: Int, chat: String) -> Event {
    let text = "Claude Code stopped mid-turn in gleam. Bring it back on the mini with: python3 -m Host resume \(chat.prefix(8))"
    return event(seq, "notice", "{\"text\": \"\(text)\", \"level\": \"warn\", \"chat\": \"\(chat)\"}", session: nil)
}

@Test @MainActor func aChatThatWaitsForCharlesShowsWhenThisMacConnectsUntilItRunsAgain() {
    // Two chats stopped while this Mac was asleep: the state brings their notices.
    let (store, _) = offlineStore()
    var loaded = state(lastSeq: 42, sessions: [session("s1", state: .stopped), session("s2", state: .stopped)])
    loaded.notices = [waitingNotice(40, chat: "s1"), waitingNotice(41, chat: "s2")]
    store.load(loaded)
    #expect(store.notices.map(\.id) == [41, 40])
    #expect(store.notices.map(\.chat) == ["s2", "s1"])
    #expect(store.notices.map(\.level) == [.warn, .warn])

    // One is brought back, whatever starts it; the other is archived in the Claude app. Neither waits any more.
    store.apply(event(43, "session.state", #"{"state": "starting", "error": null}"#, session: "s1"))
    #expect(store.notices.map(\.id) == [41])
    store.apply(event(44, "session.updated", sessionObject("s2", title: "Old idea", archived: true), session: "s2"))
    #expect(store.notices.isEmpty)

    // One that stops while this Mac is connected goes the same way.
    store.apply(waitingNotice(45, chat: "s3"))
    store.apply(event(46, "session.state", #"{"state": "stopped", "error": "start_failed"}"#, session: "s3"))
    #expect(store.notices.map(\.id) == [45])
    store.apply(event(47, "session.state", #"{"state": "idle", "error": null}"#, session: "s3"))
    #expect(store.notices.isEmpty)
}

@Test @MainActor func aHostWhoseEventLogStartedOverLeavesNoNoticeOfTheOldOne() {
    let (store, _) = offlineStore()
    store.load(state(lastSeq: 50))
    store.apply(event(51, "notice", #"{"text": "Relay restarted gleam before Claude answered its last prompt, so it didn't send it on.", "level": "warn"}"#, session: nil))
    // The host's store was replaced: its log starts over, and its numbers mean other events now.
    var restarted = state(lastSeq: 3)
    restarted.notices = [waitingNotice(2, chat: "s1")]
    store.load(restarted)
    #expect(store.notices.map(\.id) == [2])
    store.apply(event(4, "notice", #"{"text": "Restarted Claude Code on Plan A", "level": "info"}"#, session: nil))
    #expect(store.notices.map(\.id) == [4, 2])
}

@Test @MainActor func dismissingAChatsNoticeTellsTheHostSoNoScreenShowsItAgain() async throws {
    let (store, transport) = offlineStore()
    await transport.on("DELETE /v1/notices/40") { _, _ in (200, "{}") }
    var loaded = state(lastSeq: 42)
    loaded.notices = [waitingNotice(40, chat: "s1")]
    store.load(loaded)
    store.apply(event(43, "notice", #"{"text": "Restarted Claude Code on Plan A", "level": "info"}"#, session: nil))

    store.dismissNotice(43)  // said once, as it happened: nothing for the host to forget
    store.dismissNotice(40)
    #expect(store.notices.isEmpty)
    let deadline = ContinuousClock.now + .seconds(3)
    while await transport.requests(to: "DELETE /v1/notices/40").isEmpty, ContinuousClock.now < deadline {
        try await Task.sleep(for: .milliseconds(5))
    }
    #expect(await transport.requests(to: "DELETE /v1/notices/40").count == 1)
    #expect(await transport.requests.count == 1)
}

@Test @MainActor func theClaudeCodeTheMiniRunsFollowsItsEvent() throws {
    let (store, _) = offlineStore()
    var loaded = state()
    loaded.host = HostInfo(version: "1", claudeVersion: "2.1.332")
    loaded.claude = ClaudeStatus(version: "2.1.332", checkedAt: 1764020000, result: .current)
    store.load(loaded)
    #expect(store.claude?.result == .current)

    // A release passed and is pinned.
    store.apply(event(43, "claude.status", #"{"claude": {"version": "2.1.340", "candidate": "2.1.340", "checkedAt": 1764041600.0, "result": "passed", "step": null, "detail": "The server, chat, move and usage steps passed."}}"#, session: nil))
    #expect(store.claude == ClaudeStatus(version: "2.1.340", candidate: "2.1.340", checkedAt: 1764041600, result: .passed,
                                         detail: "The server, chat, move and usage steps passed."))
    // The host's version is the pinned one, as the contract says, for every screen that shows it.
    #expect(store.host?.claudeVersion == "2.1.340")
}

@Test @MainActor func anUpdateStartingEverythingAgainIsNotAMove() {
    let (store, _) = offlineStore()
    store.load(state())
    store.apply(event(43, "transfer", #"{"id": "t1", "target": "a", "phase": "started", "reason": "update"}"#, session: nil))
    #expect(store.transfer?.isUpdate == true)
    #expect(store.move == nil)

    store.apply(event(44, "transfer", #"{"id": "t1", "target": "a", "phase": "done", "reason": "update"}"#, session: nil))
    store.apply(event(45, "transfer", #"{"id": "t2", "target": "b", "phase": "started", "reason": "button"}"#, session: nil))
    #expect(store.move?.target == "b")
}

@Test @MainActor func aSettingsChangeStartingTheFoldersAgainIsNotAMove() {
    let (store, _) = offlineStore()
    store.load(state())
    store.apply(event(43, "transfer", #"{"id": "t1", "target": "a", "phase": "started", "reason": "settings", "relaunch": true}"#, session: nil))
    #expect(store.transfer?.isRelaunch == true)
    #expect(store.transfer?.isUpdate == false)
    #expect(store.move == nil)

    store.apply(event(44, "transfer", #"{"id": "t1", "target": "a", "phase": "done", "reason": "settings", "relaunch": true}"#, session: nil))
    store.apply(event(45, "transfer", #"{"id": "t2", "target": "b", "phase": "started", "reason": "button", "relaunch": false}"#, session: nil))
    #expect(store.move?.target == "b")
}

@Test @MainActor func aTransferThatFailsLeavesTheHostsNoticeToSayWhatHappened() {
    let notices = [("t1", "b", "button", "Moved to Plan B · 1 session couldn't move: no transcript"),
                   ("t2", "a", "update", "Restarted Claude Code on Plan A · 1 session couldn't restart: no transcript")]
    for (id, target, reason, text) in notices {
        let (store, _) = offlineStore()
        store.load(state())
        store.apply([
            event(43, "transfer", "{\"id\": \"\(id)\", \"target\": \"\(target)\", \"phase\": \"started\", \"reason\": \"\(reason)\"}", session: nil),
            event(44, "notice", "{\"text\": \"\(text)\", \"level\": \"warn\"}", session: nil),
            event(45, "transfer", "{\"id\": \"\(id)\", \"target\": \"\(target)\", \"phase\": \"failed\", \"reason\": \"\(reason)\"}", session: nil)
        ])
        #expect(store.transfer == nil)
        #expect(store.problem == nil)
        #expect(store.notices == [HostNotice(id: 44, text: text, level: .warn)])
    }
}

@Test @MainActor func aRefusedMoveSaysWhy() async {
    let (store, transport) = offlineStore()
    store.load(state())
    await transport.on("POST /v1/transfer") { _, _ in (409, #"{"error": "Plan B has no room until 3:40 PM."}"#) }

    await store.transferAll(to: "b")

    #expect(store.transfer == nil)
    #expect(store.problem == "Couldn't move everything to Plan B. Plan B has no room until 3:40 PM.")
}

@Test @MainActor func planEventsUpdateUsageAndStatus() {
    let (store, _) = offlineStore()
    store.load(state())
    store.apply(event(43, "plan.usage", #"{"plan": "b", "usage": {"fiveHour": {"usedPercentage": 22.0, "resetsAt": 1764030000}, "sevenDay": null, "observedAt": 1764020043}}"#, session: nil))
    store.apply(event(44, "plan.status", #"{"plan": {"id": "a", "label": "Plan A", "priority": 0, "current": true, "signedIn": true, "emailMasked": null, "subscription": "max", "status": "limited", "loginExpiresAt": null, "usage": null}}"#, session: nil))

    #expect(store.plans.first { $0.id == "b" }?.usage?.fiveHour?.usedPercentage == 22)
    #expect(store.plans.first { $0.id == "b" }?.usage?.sevenDay == nil)
    #expect(store.plans.first { $0.id == "a" }?.status == .limited)
}

private func sessionObject(_ id: String, title: String?, archived: Bool = false) -> String {
    let titleField = title.map { "\"\($0)\"" } ?? "null"
    return "{\"session\": {\"id\": \"\(id)\", \"plan\": \"a\", \"cwd\": \"/Users/charles/Developer/gleam\", \"project\": \"gleam\", \"title\": \(titleField), \"state\": \"idle\", \"created\": 1764020000.0, \"updated\": 1764020000.0, \"model\": null, \"permissionMode\": null, \"scheduledTask\": null, \"archived\": \(archived)}}"
}

@Test @MainActor func aSessionTakesTheTitleTheHostGivesIt() {
    let (store, _) = offlineStore()
    store.load(state(sessions: [session("s1", title: nil)]))
    store.apply(event(43, "message.user", "{\"text\": \"\(String(repeating: "a", count: 70))\", \"promptId\": null}"))
    // The host names it, from the prompt or the Claude app, and says so.
    store.apply(event(44, "session.updated", sessionObject("s1", title: "Fix the lesson list")))
    #expect(store.session("s1")?.title == "Fix the lesson list")
}

@Test @MainActor func aSessionArchivedInTheClaudeAppLeavesTheList() {
    let (store, _) = offlineStore()
    store.load(state(sessions: [session("s1"), session("s2")]))
    store.apply(event(43, "session.updated", sessionObject("s2", title: "Old idea", archived: true), session: "s2"))
    #expect(store.sessions.map(\.id) == ["s1"])
    store.apply(event(44, "session.updated", sessionObject("s2", title: "Old idea"), session: "s2"))
    #expect(store.sessions.map(\.id) == ["s1", "s2"])
    // One that's archived from the start never shows.
    store.apply(event(45, "session.created", sessionObject("s3", title: nil, archived: true), session: "s3"))
    #expect(store.sessions.map(\.id) == ["s1", "s2"])
}

@Test @MainActor func aCreatedSessionJoinsTheList() {
    let (store, _) = offlineStore()
    store.load(state(sessions: []))
    store.apply(event(43, "session.created", #"{"session": {"id": "s2", "plan": "a", "cwd": "/Users/charles/Developer/relay", "project": "relay", "title": null, "state": "starting", "created": 1764020043.0, "updated": 1764020043.0, "model": null, "permissionMode": null}}"#, session: "s2"))
    #expect(store.sessions.map(\.id) == ["s2"])
    #expect(store.activity(of: store.sessions[0]) == .starting)
}

// MARK: Requests

@Test @MainActor func requestsOpenAndCloseWithTheirEvents() {
    let (store, _) = offlineStore()
    store.load(state())
    var notified: [String] = []
    store.onRequestOpened = { notified.append($0.id) }

    store.apply(event(43, "request.opened", "{\"request\": \(permission())}"))
    store.apply(event(44, "session.state", #"{"state": "needs_you", "error": null}"#))
    #expect(store.requests.map(\.id) == ["s1-toolu_01"])
    #expect(store.activity(of: store.sessions[0]) == .needsYou)
    #expect(notified == ["s1-toolu_01"])

    store.apply(event(45, "request.answered", #"{"id": "s1-toolu_01", "behavior": "allow", "answers": null}"#))
    store.apply(event(46, "session.state", #"{"state": "running", "error": null}"#))
    #expect(store.requests.isEmpty)
    let card = store.timeline(for: "s1").compactMap { if case .request(let card) = $0 { card } else { nil } }.first
    #expect(card?.isOpen == false)
    #expect(card?.answer?.behavior == "allow")
}

@Test @MainActor func aRequestOpenAtLoadShowsInItsTimeline() throws {
    let (store, _) = offlineStore()
    let request = try JSONDecoder().decode(Request.self, from: Data(permission().utf8))
    store.load(state(sessions: [session("s1", state: .needsYou)], requests: [request]))
    let cards = store.timeline(for: "s1").compactMap { if case .request(let card) = $0 { card } else { nil } }
    #expect(cards.map(\.request.id) == ["s1-toolu_01"])
    #expect(cards.first?.isOpen == true)
}

@Test @MainActor func aFinishedTurnClosesItsRequests() {
    let (store, _) = offlineStore()
    store.load(state())
    store.apply(event(43, "request.opened", "{\"request\": \(permission())}"))
    // Answered in the terminal after the hold ran out: no request.answered, but the turn ended.
    store.apply(event(44, "session.state", #"{"state": "idle", "error": null}"#))
    #expect(store.requests.isEmpty)
}

@Test @MainActor func answeringARequestThatIsNoLongerOpenDropsIt() async throws {
    let (store, transport) = offlineStore()
    await transport.on("POST /v1/requests/s1-toolu_01") { _, _ in (409, #"{"error": "This request isn't open."}"#) }
    store.load(state())
    store.apply(event(43, "request.opened", "{\"request\": \(permission())}"))

    try await store.answer(store.requests[0], with: .allow)

    #expect(store.requests.isEmpty)
    let card = store.timeline(for: "s1").compactMap { if case .request(let card) = $0 { card } else { nil } }.first
    #expect(card?.isOpen == false)
    #expect(card?.answer == nil)
}

@Test @MainActor func answeringARequestRecordsTheAnswer() async throws {
    let (store, transport) = offlineStore()
    await transport.on("POST /v1/requests/s1-toolu_01") { _, _ in (200, #"{"id": "s1-toolu_01", "status": "answered"}"#) }
    store.load(state())
    store.apply(event(43, "request.opened", "{\"request\": \(permission())}"))

    try await store.answer(store.requests[0], with: .deny(message: nil))

    #expect(store.requests.isEmpty)
    let card = store.timeline(for: "s1").compactMap { if case .request(let card) = $0 { card } else { nil } }.first
    #expect(card?.answer?.behavior == "deny")
}

// MARK: Prompts

@Test @MainActor func promptRetryKeepsItsID() async throws {
    let outbox = temporaryOutbox()
    defer { try? FileManager.default.removeItem(at: outbox) }
    let (store, transport) = offlineStore(outbox: outbox)
    await transport.on("POST /v1/sessions/s1/prompts") { request, attempt in
        // The first try never reaches the host.
        if attempt == 0 { throw URLError(.networkConnectionLost) }
        return acceptPrompts(request)
    }
    store.load(state())

    let id = try #require(store.send("Fix the coupon bug", to: "s1"))
    try await waitUntil("the host has the prompt") { store.outbox.first?.status == .queued }

    let posts = await transport.requests(to: "POST /v1/sessions/s1/prompts")
    #expect(posts.count == 2)
    #expect(posts.map { body(of: $0)["id"] } == Array(repeating: .string(APIClient.wireID(id)), count: 2))
    // The outbox is on disk, so a relaunch sends the same prompt under the same ID.
    let relaunched = HostStore(client: APIClient(baseURL: base, token: "t", transport: transport), outboxURL: outbox)
    #expect(relaunched.outbox.map(\.id) == [id])
    #expect(relaunched.outbox.map(\.text) == ["Fix the coupon bug"])
}

@Test @MainActor func anOfflinePromptSendsExactlyOnceOnReconnect() async throws {
    let transport = MockTransport()
    await transport.on("POST /v1/sessions/s1/prompts") { request, attempt in
        if attempt == 0 { throw URLError(.notConnectedToInternet) }
        return acceptPrompts(request)
    }
    // A long backoff, so only the reconnect can send it again.
    let store = HostStore(client: APIClient(baseURL: base, token: "t", transport: transport), outboxURL: nil,
                          configuration: EventStream.Configuration(initialBackoff: .seconds(60), maximumBackoff: .seconds(60)))
    store.load(state())

    store.send("Fix the coupon bug", to: "s1")
    try await waitUntil("the first try fails") { store.outbox.first?.lastError != nil }
    #expect(store.activity(of: store.sessions[0]) == .queued)

    store.handle(.open)
    try await waitUntil("the host has the prompt") { store.outbox.first?.status == .queued }
    store.handle(.open)
    try await Task.sleep(for: .milliseconds(50))

    #expect(await transport.requests(to: "POST /v1/sessions/s1/prompts").count == 2)
}

@Test @MainActor func aPromptGoesFromQueuedToSentToDelivered() async throws {
    let (store, transport) = offlineStore()
    await transport.on("POST /v1/sessions/s1/prompts") { request, _ in acceptPrompts(request) }
    store.load(state())

    let id = try #require(store.send("Fix the coupon bug", to: "s1"))
    let wire = APIClient.wireID(id)
    try await waitUntil("the host has the prompt") { store.outbox.first?.status == .queued }
    #expect(store.timeline(for: "s1").map(\.id) == ["outbox-\(wire)"])

    store.apply(event(43, "prompt.status", "{\"id\": \"\(wire)\", \"status\": \"sent\"}"))
    #expect(store.outbox.first?.status == .sent)
    store.apply(event(44, "message.user", "{\"text\": \"Fix the coupon bug\", \"promptId\": \"\(wire)\"}"))
    store.apply(event(45, "prompt.status", "{\"id\": \"\(wire)\", \"status\": \"delivered\"}"))

    let prompts = store.timeline(for: "s1").compactMap { if case .prompt(let prompt) = $0 { prompt } else { nil } }
    #expect(prompts.map(\.id) == ["event-44"])
    #expect(prompts.first?.status == .delivered)
    #expect(store.activity(of: store.sessions[0]) == .idle)
}

@Test @MainActor func aPromptTheHostRefusesFails() async throws {
    let (store, transport) = offlineStore()
    await transport.on("POST /v1/sessions/s1/prompts") { _, _ in (404, #"{"error": "No such session."}"#) }
    store.load(state())

    store.send("Hello?", to: "s1")
    try await waitUntil("the prompt fails") { store.outbox.first?.status == .failed }

    #expect(store.outbox.first?.lastError == "No such session.")
    #expect(await transport.requests(to: "POST /v1/sessions/s1/prompts").count == 1)
}

// MARK: The live stream

@Test @MainActor func theStoreCatchesUpFromItsLastEvent() async throws {
    let transport = MockTransport()
    await transport.on("GET /v1/state") { _, attempt in
        // The host's state is never behind an event it has sent: by the reconnect it holds 43 and 44.
        (200, #"{"plans": [], "sessions": [{"id": "s1", "plan": "a", "cwd": "/r/gleam", "project": "gleam", "title": "T", "state": "idle", "created": 1, "updated": 1, "model": null, "permissionMode": null}], "requests": [], "settings": {"autoTransfer": true}, "lastSeq": \#(attempt == 0 ? 42 : 44), "host": {"version": "1", "claudeVersion": null}}"#)
    }
    await transport.queueStream(.chunks([
        sseEvent(43, type: "message.user", data: #"{"text": "Hi", "promptId": null}"#),
        sseEvent(44, type: "session.state", data: #"{"state": "running", "error": null}"#)
    ], finish: true))
    await transport.queueStream(.chunks([
        sseEvent(45, type: "message.assistant", data: #"{"text": "Hello."}"#)
    ], finish: false))
    let store = HostStore(client: APIClient(baseURL: base, token: "t", transport: transport), outboxURL: nil, configuration: quick)

    store.start()
    defer { store.stop() }
    try await waitUntil("the reply arrives") { store.lastSeq == 45 }

    let resumes = await transport.streamRequests.map { $0.value(forHTTPHeaderField: "Last-Event-ID") }
    #expect(resumes == ["42", "44"])
    #expect(store.timeline(for: "s1").map(\.id) == ["event-43", "event-45"])
    #expect(store.connection == .live)
}

@Test @MainActor func aHostWhoseEventLogStartedOverIsLoadedAfreshWhenTheStreamComesBack() async throws {
    let transport = MockTransport()
    await transport.on("GET /v1/state") { _, attempt in
        // Between the first load and the reconnect the host gets a new store: its log starts over, behind this one.
        attempt == 0
            ? (200, #"{"plans": [], "sessions": [], "requests": [], "folders": [], "lastSeq": 42}"#)
            : (200, #"{"plans": [], "sessions": [], "requests": [], "lastSeq": 3, "folders": [{"name": "site", "path": "/Users/charles/Developer/site", "spawn": "same-dir", "state": "serving", "url": null, "detail": null}]}"#)
    }
    await transport.queueStream(.chunks([
        sseEvent(43, session: nil, type: "notice", data: #"{"text": "Relay moved gleam before Claude answered its last prompt, so it didn't send it on.", "level": "warn"}"#)
    ], finish: true))
    await transport.queueStream(.chunks([], finish: false))  // back, but the host has nothing after 43
    await transport.queueStream(.chunks([
        sseEvent(4, session: nil, type: "notice", data: #"{"text": "Restarted Claude Code on Plan A", "level": "info"}"#)
    ], finish: false))
    let store = HostStore(client: APIClient(baseURL: base, token: "t", transport: transport), outboxURL: nil, configuration: quick)

    store.start()
    defer { store.stop() }
    try await waitUntil("the new log's event arrives") { store.lastSeq == 4 }

    let resumes = await transport.streamRequests.map { $0.value(forHTTPHeaderField: "Last-Event-ID") }
    #expect(resumes == ["42", "43", "3"])
    #expect(store.folders.map(\.name) == ["site"])
    #expect(store.notices.map(\.id) == [4])  // the old log's notice went with it
    #expect(await transport.requests(to: "GET /v1/state").count == 2)  // the first opening needn't ask again
}

@Test @MainActor func aRefusedTokenStopsTheStore() async throws {
    let transport = MockTransport()
    await transport.on("GET /v1/state") { _, _ in (401, #"{"error": "unauthorized"}"#) }
    let store = HostStore(client: APIClient(baseURL: base, token: "old", transport: transport), outboxURL: nil, configuration: quick)

    store.start()
    defer { store.stop() }
    try await waitUntil("the store gives up") { store.connection == .unauthorized }
    #expect(await transport.streamRequests.isEmpty)
}

@Test @MainActor func olderHistoryMergesWithoutRepeats() async throws {
    let (store, transport) = offlineStore()
    await transport.on("GET /v1/sessions/s1/timeline") { request, _ in
        let query = request.url.flatMap { URLComponents(url: $0, resolvingAgainstBaseURL: false) }?.queryItems ?? []
        let before = query.first { $0.name == "before" }?.value
        return before == "45"
            ? (200, #"{"events": [{"seq": 41, "t": 1, "session": "s1", "type": "message.user", "data": {"text": "Old", "promptId": null}}, {"seq": 44, "t": 2, "session": "s1", "type": "message.assistant", "data": {"text": "Live"}}], "more": true}"#)
            : (200, #"{"events": [{"seq": 30, "t": 0, "session": "s1", "type": "message.assistant", "data": {"text": "Oldest"}}], "more": false}"#)
    }
    store.load(state(lastSeq: 42))
    store.apply(event(44, "message.assistant", #"{"text": "Live"}"#))

    await store.loadHistory(for: "s1")
    #expect(store.timeline(for: "s1").map(\.id) == ["event-41", "event-44"])
    #expect(store.history(for: "s1").more)

    await store.loadEarlier(for: "s1")
    #expect(store.timeline(for: "s1").map(\.id) == ["event-30", "event-41", "event-44"])
    #expect(!store.history(for: "s1").more)
}

// MARK: Conversations Relay didn't start

private func eventBody(_ seq: Int, _ type: String, _ data: String) -> String {
    "{\"seq\": \(seq), \"t\": \(1764020000 + seq % 1000), \"session\": \"s1\", \"type\": \"\(type)\", \"data\": \(data)}"
}

@Test @MainActor func anImportedConversationsRecordPagesBelowZero() async {
    // Its turns from Claude Code's record come numbered below every live event, oldest first.
    let (store, transport) = offlineStore()
    store.load(state(lastSeq: 50, sessions: [session("s1", state: .parked)]))
    await transport.on("GET /v1/sessions/s1/timeline") { _, attempt in
        if attempt == 0 {
            return (200, "{\"events\": [\(eventBody(-999999999936, "message.user", #"{"text": "Fix the coupon bug", "promptId": null}"#)), \(eventBody(-999999999872, "message.assistant", #"{"text": "Fixed."}"#)), \(eventBody(46, "message.user", #"{"text": "Now add a test", "promptId": null}"#))], \"more\": true}")
        }
        return (200, "{\"events\": [\(eventBody(-999999999999, "message.user", #"{"text": "Look at checkout", "promptId": null}"#))], \"more\": false}")
    }

    await store.loadHistory(for: "s1")
    #expect(store.timeline(for: "s1").map(\.id) == ["event--999999999936", "event--999999999872", "event-46"])
    #expect(store.history(for: "s1").more)

    await store.loadEarlier(for: "s1")
    #expect(store.timeline(for: "s1").first?.id == "event--999999999999")
    #expect(!store.history(for: "s1").more)
    let befores = await transport.requests(to: "GET /v1/sessions/s1/timeline").map { request in
        request.url.flatMap { URLComponents(url: $0, resolvingAgainstBaseURL: false) }?
            .queryItems?.first { $0.name == "before" }?.value
    }
    #expect(befores == ["51", "-999999999936"])
}

// MARK: Folders

private func folderJSON(_ name: String, state: String = "serving", url: String? = "https://claude.ai/code?environment=env_01") -> String {
    let urlField = url.map { "\"\($0)\"" } ?? "null"
    return "{\"name\": \"\(name)\", \"path\": \"/Users/charles/Developer/\(name)\", \"spawn\": \"same-dir\", \"state\": \"\(state)\", \"url\": \(urlField), \"detail\": null}"
}

@Test @MainActor func foldersLoadWithTheStateAndFollowEvents() {
    let (store, _) = offlineStore()
    var loaded = state(lastSeq: 10)
    loaded.folders = [ServedFolder(name: "relay", path: "/Users/charles/Developer/relay", spawn: "same-dir", state: "serving",
                                   url: "https://claude.ai/code?environment=env_01", detail: nil)]
    store.load(loaded)
    #expect(store.folders.map(\.name) == ["relay"])

    // A restart gives the environment a new URL; the latest event wins.
    store.apply(event(11, "folder.state", "{\"folder\": \(folderJSON("relay", state: "starting", url: "https://claude.ai/code?environment=env_02"))}", session: nil))
    #expect(store.folders.count == 1)
    #expect(store.folders.first?.url == "https://claude.ai/code?environment=env_02")
    #expect(store.folders.first?.state == "starting")

    store.apply(event(12, "folder.state", "{\"folder\": \(folderJSON("site"))}", session: nil))
    #expect(store.folders.map(\.name) == ["relay", "site"])
}

@Test @MainActor func addFolderPostsThePathAndShowsItAtOnce() async {
    let (store, transport) = offlineStore()
    store.load(state())
    await transport.on("POST /v1/folders") { _, _ in (201, "{\"folder\": \(folderJSON("relay", state: "starting", url: nil))}") }

    await store.addFolder(path: "/Users/charles/Developer/relay")

    #expect(store.folders.map(\.name) == ["relay"])
    #expect(store.problem == nil)
    let sent = await transport.requests(to: "POST /v1/folders")
    #expect(sent.count == 1)
    #expect(body(of: sent[0])["path"]?.stringValue == "/Users/charles/Developer/relay")
    #expect(body(of: sent[0])["spawn"] == nil)
}

@Test @MainActor func aRefusedFolderIsReportedAndNotShown() async {
    let (store, transport) = offlineStore()
    store.load(state())
    await transport.on("POST /v1/folders") { _, _ in (409, #"{"error": "A folder named app is already served."}"#) }

    await store.addFolder(path: "/Users/charles/Work/app")

    #expect(store.folders.isEmpty)
    #expect(store.problem?.contains("A folder named app is already served.") == true)
}

@Test @MainActor func removeFolderTakesItOffAtOnceAndBringsItBackWhenRefused() async {
    let (store, transport) = offlineStore()
    var loaded = state()
    loaded.folders = [ServedFolder(name: "relay", path: "/Users/charles/Developer/relay", spawn: "same-dir", state: "serving",
                                   url: nil, detail: nil)]
    store.load(loaded)
    await transport.on("DELETE /v1/folders/relay") { _, _ in (200, "{}") }

    await store.removeFolder(name: "relay")
    #expect(store.folders.isEmpty)
    #expect(store.problem == nil)
    let sent = await transport.requests(to: "DELETE /v1/folders/relay")
    #expect(sent.count == 1)
    #expect(sent[0].timeoutInterval >= 30)

    store.load(loaded)
    await transport.on("DELETE /v1/folders/relay") { _, _ in (409, #"{"error": "The server won't stop."}"#) }
    await store.removeFolder(name: "relay")
    #expect(store.folders.map(\.name) == ["relay"])
    #expect(store.problem?.contains("The server won't stop.") == true)
}

@Test @MainActor func aStoppedEventWhileARemovalIsPendingDoesNotBringTheFolderBack() async throws {
    for refused in [false, true] {
        let (store, transport) = offlineStore()
        var loaded = state(lastSeq: 10)
        loaded.folders = [ServedFolder(name: "relay", path: "/Users/charles/Developer/relay", spawn: "same-dir", state: "serving",
                                       url: nil, detail: nil)]
        store.load(loaded)
        let release = DispatchSemaphore(value: 0)
        await transport.on("DELETE /v1/folders/relay") { _, _ in
            release.wait()
            return refused ? (409, #"{"error": "The server won't stop."}"#) : (200, "{}")
        }

        let removal = Task { await store.removeFolder(name: "relay") }
        try await waitUntil("the DELETE is sent") { store.folders.isEmpty }
        // The host reports the server stopping while the DELETE is still open.
        store.apply(event(11, "folder.state", "{\"folder\": \(folderJSON("relay", state: "stopped", url: nil))}", session: nil))
        release.signal()
        await removal.value

        if refused {
            // Refused, as when the server won't stop: the folder comes back as it was. A "stopped" for a folder the
            // panel doesn't list isn't taken up, as only a removal makes one.
            #expect(store.folders.map(\.name) == ["relay"])
            #expect(store.folders.first?.state == "serving")
        } else {
            #expect(store.folders.isEmpty)
        }
    }
}

@Test @MainActor func aRemovedFolderStaysGoneWhenItsServerSaysItStoppedAfterTheHostAnswered() async {
    let (store, transport) = offlineStore()
    var loaded = state(lastSeq: 10)
    loaded.folders = [ServedFolder(name: "relay", path: "/Users/charles/Developer/relay", spawn: "same-dir", state: "serving",
                                   url: nil, detail: nil)]
    store.load(loaded)
    await transport.on("DELETE /v1/folders/relay") { _, _ in (200, "{}") }

    await store.removeFolder(name: "relay")
    // The stream brings the server's stopping a moment after the host's answer, as the mini's quarter-second poll
    // does every time.
    store.apply(event(11, "folder.state", "{\"folder\": \(folderJSON("relay", state: "stopped", url: nil))}", session: nil))
    #expect(store.folders.isEmpty)
    #expect(store.problem == nil)
    // A folder added on another screen arrives starting, and shows.
    store.apply(event(12, "folder.state", "{\"folder\": \(folderJSON("site", state: "starting", url: nil))}", session: nil))
    #expect(store.folders.map(\.name) == ["site"])
}
