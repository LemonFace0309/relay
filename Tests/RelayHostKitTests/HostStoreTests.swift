import Foundation
import Testing
@testable import RelayHostKit

private let base = URL(string: "http://127.0.0.1:7788")!
private let quick = EventStream.Configuration(silenceTimeout: .seconds(30), initialBackoff: .zero, maximumBackoff: .zero)

private func plans() -> [Plan] {
    [Plan(id: "a", label: "Plan A", priority: 0, current: true, signedIn: true),
     Plan(id: "b", label: "Plan B", priority: 1, current: false, signedIn: true)]
}

private func state(lastSeq: Int = 42) -> HostState {
    HostState(plans: plans(), lastSeq: lastSeq)
}

private func event(_ seq: Int, _ type: String, _ data: String, session: String? = nil) -> Event {
    let sessionField = session.map { "\"\($0)\"" } ?? "null"
    let json = "{\"seq\": \(seq), \"t\": \(1764020000 + seq), \"session\": \(sessionField), \"type\": \"\(type)\", \"data\": \(data)}"
    do {
        return try JSONDecoder().decode(Event.self, from: Data(json.utf8))
    } catch {
        Issue.record("Bad test event: \(error)")
        return Event(seq: seq, t: 0, session: session, data: .unknown(.null))
    }
}

@MainActor
private func offlineStore() -> (HostStore, MockTransport) {
    let transport = MockTransport()
    let store = HostStore(client: APIClient(baseURL: base, token: "t", transport: transport), configuration: quick)
    return (store, transport)
}

/// A plan.usage event's data for plan b, its 5-hour window at `percent`.
private func usage(_ percent: Double) -> String {
    "{\"plan\": \"b\", \"usage\": {\"fiveHour\": {\"usedPercentage\": \(percent), \"resetsAt\": 1764030000}, \"sevenDay\": null, \"observedAt\": 1764020043}}"
}

// MARK: Signing in

@Test @MainActor func signingAPlanInAgainKeepsThatPlan() async throws {
    let (store, transport) = offlineStore()
    store.load(state())
    let out = #"{"id": "b", "label": "Plan B", "priority": 1, "current": false, "signedIn": false, "emailMasked": null, "subscription": null, "status": "signed_out", "loginExpiresAt": null, "usage": null}"#
    await transport.on("POST /v1/plans") { _, _ in (201, "{\"plan\": \(out), \"signin\": {\"url\": \"https://claude.ai/oauth\"}}") }

    let started = try await store.signInAgain(try #require(store.plan("b")))

    #expect(started.signin.url == "https://claude.ai/oauth")
    #expect(store.plans.map(\.id) == ["a", "b"])  // no new plan
    #expect(store.plan("b")?.status == .signedOut)
    #expect(await transport.requests(to: "POST /v1/plans").map(body(of:)) == [["id": .string("b"), "label": .string("Plan B")]])
}

/// Plan c, as the mini makes it for a sheet that adds a plan named "work".
private let madeC = #"{"id": "c", "label": "work", "priority": 2, "current": false, "signedIn": false, "emailMasked": null, "subscription": null, "status": "signed_out", "loginExpiresAt": null, "usage": null}"#

@Test @MainActor func everyTryAfterTheFirstSignsInThePlanTheFirstOneMade() async throws {
    let (store, transport) = offlineStore()
    store.load(state())
    await transport.on("POST /v1/plans") { _, attempt in
        (201, "{\"plan\": \(madeC), \"signin\": {\"url\": \"https://claude.ai/oauth?try=\(attempt)\"}}")
    }
    let flow = PlanSignInFlow(store: store)

    try await flow.start(label: "work")  // the mini makes plan c and starts its sign-in
    #expect(flow.plan?.id == "c")
    try await flow.start(label: "work")  // a code typed wrong: a new link, for plan c

    #expect(flow.plan?.id == "c")
    #expect(flow.started?.signin.url == "https://claude.ai/oauth?try=1")
    #expect(store.plans.map(\.id) == ["a", "b", "c"])
    #expect(await transport.requests(to: "POST /v1/plans").map(body(of:)) ==
            [["label": .string("work")], ["id": .string("c"), "label": .string("work")]])
}

@Test @MainActor func aFirstTryWhoseAnswerNeverCameSignsInThePlanTheMiniMadeForIt() async throws {
    let (store, transport) = offlineStore()
    // Plan b has the name too: only a plan the mini made after the first try is the sheet's.
    store.load(HostState(plans: [Plan(id: "a", label: "Plan A", priority: 0, current: true, signedIn: true),
                                 Plan(id: "b", label: "work", priority: 1, current: false, signedIn: true)],
                         lastSeq: 42))
    await transport.on("POST /v1/plans") { _, attempt in
        if attempt == 0 { throw URLError(.timedOut) }  // the mini made plan c, but its answer never came
        return (201, "{\"plan\": \(madeC), \"signin\": {\"url\": \"https://claude.ai/oauth\"}}")
    }
    let flow = PlanSignInFlow(store: store)

    await #expect(throws: URLError.self) { try await flow.start(label: "work") }
    store.apply(event(43, "plan.status", "{\"plan\": \(madeC)}"))  // the mini's event for the plan it made
    try await flow.start(label: "work")

    #expect(flow.plan?.id == "c")
    #expect(flow.started?.signin.url == "https://claude.ai/oauth")
    #expect(store.plans.map(\.id) == ["a", "b", "c"])
    #expect(await transport.requests(to: "POST /v1/plans").map(body(of:)) ==
            [["label": .string("work")], ["id": .string("c"), "label": .string("work")]])
}

@Test @MainActor func aPlanSignedInAgainIsSignedInAgainOnEveryTry() async throws {
    let (store, transport) = offlineStore()
    store.load(state())
    let out = #"{"id": "b", "label": "Plan B", "priority": 1, "current": false, "signedIn": false, "emailMasked": null, "subscription": null, "status": "signed_out", "loginExpiresAt": null, "usage": null}"#
    await transport.on("POST /v1/plans") { _, _ in (201, "{\"plan\": \(out), \"signin\": {\"url\": \"https://claude.ai/oauth\"}}") }
    let flow = PlanSignInFlow(store: store, again: "b")
    #expect(flow.plan?.id == "b")

    try await flow.start(label: "Plan B")
    try await flow.start(label: "Plan B")

    #expect(store.plans.map(\.id) == ["a", "b"])  // never a new plan
    #expect(await transport.requests(to: "POST /v1/plans").map(body(of:)) ==
            Array(repeating: ["id": .string("b"), "label": .string("Plan B")], count: 2))
}

// MARK: Renaming

@Test @MainActor func aRenamedAccountSendsItsNameTrimmedAndShowsWhatTheHostAnswers() async throws {
    let (store, transport) = offlineStore()
    store.load(state())
    await transport.on("PATCH /v1/plans/b") { _, _ in
        (200, "{\"plan\": \(planObject("b", "Studio", priority: 1, current: false))}")
    }

    try await store.renamePlan("b", to: "  Studio \n")

    #expect(await transport.requests(to: "PATCH /v1/plans/b").map(body(of:)) == [["label": .string("Studio")]])
    #expect(store.plan("b")?.displayName == "Studio")
    #expect(store.plans.map(\.id) == ["a", "b"])
    #expect(store.currentPlan?.id == "a")
}

@Test @MainActor func aNameLeftAsItWasOrWithOnlySpacesAroundItSendsNothing() async throws {
    let (store, transport) = offlineStore()
    store.load(HostState(plans: plans() + [Plan(id: "c", label: " ", priority: 2, current: false, signedIn: false)],
                         lastSeq: 42))

    try await store.renamePlan("b", to: "Plan B")
    try await store.renamePlan("b", to: " Plan B  ")
    try await store.renamePlan("c", to: "Plan C")  // a plan without a name shows as Plan C

    #expect(await transport.requests.isEmpty)
}

@Test @MainActor func aRefusedNameLeavesTheAccountAsItWasAndSaysWhy() async throws {
    let (store, transport) = offlineStore()
    store.load(state())
    await transport.on("PATCH /v1/plans/b") { request, _ in
        body(of: request)["label"]?.stringValue == "" ? (400, #"{"error": "Give the account a name."}"#)
            : (409, #"{"error": "Another account is already called plan a."}"#)
    }

    await #expect(throws: APIError.conflict("Another account is already called plan a.")) {
        try await store.renamePlan("b", to: "plan a")
    }
    // An empty name is the host's to refuse, in its words.
    await #expect(throws: APIError.http(status: 400, message: "Give the account a name.")) {
        try await store.renamePlan("b", to: "   ")
    }
    #expect(store.plan("b")?.label == "Plan B")
}

// A name changed in place, in Settings' field.

private let work = Plan(id: "b", label: "work", priority: 1, current: false, signedIn: true)

@Test func aNameLeftAsTheFieldStartedSendsNothingWhateverTheAccountIsCalledNow() {
    var rename = AccountRename(work)
    #expect(rename.start == "work")
    #expect(rename.text == "work")
    #expect(rename.save == .close)
    rename.type("  work ")
    #expect(rename.save == .close)
    // Renamed Studio on another Mac meanwhile, as a plan.status brings it: the field still started from work, so
    // leaving it as it was sends nothing, and Studio stands.
    rename.type("Work")
    #expect(rename.save == .send("Work"))
    rename.type(" Studio ")
    #expect(rename.save == .send("Studio"))
}

@Test func aRefusedNameIsNotSentAgainUntilSomethingIsTyped() {
    var rename = AccountRename(work)
    rename.type("Studio")
    rename.send()
    rename.refuse("Another account is already called Studio.")
    #expect(rename.problem == "Another account is already called Studio.")
    #expect(rename.save == .stay)  // Return, or a click anywhere, sends nothing
    rename.type("Studio 2")
    #expect(rename.problem == nil)
    #expect(rename.save == .send("Studio 2"))
    rename.type("Studio")  // typed back: it has changed since the refusal
    #expect(rename.save == .send("Studio"))
}

@Test func whileTheHostAnswersTheFieldTakesNoTypingAndNoEsc() {
    var rename = AccountRename(work)
    rename.type("Studio")
    #expect(rename.cancels)
    rename.send()
    #expect(rename.saving)
    #expect(!rename.cancels)
    rename.type("Studio and more")
    #expect(rename.text == "Studio")
    #expect(rename.save == .stay)
    rename.refuse("Another account is already called Studio.")
    #expect(!rename.saving)
    #expect(rename.cancels)
}

// MARK: The account Claude opens as

private func transfer(_ seq: Int, to target: String, _ phase: String, reason: String = "button",
                      relaunch: Bool = false) -> Event {
    event(seq, "transfer", "{\"id\": \"t\(seq)\", \"target\": \"\(target)\", \"phase\": \"\(phase)\", \"reason\": \"\(reason)\", \"relaunch\": \(relaunch)}")
}

@Test @MainActor func claudeOpensAsTheAccountInUseOrTheOneAMoveGoesTo() {
    let (store, _) = offlineStore()
    store.load(state())
    #expect(store.accountInUse?.id == "a")
    store.apply(transfer(43, to: "b", "started"))
    #expect(store.accountInUse?.id == "b")  // from when the host takes the move on
    store.apply(transfer(44, to: "b", "failed"))
    #expect(store.accountInUse?.id == "a")
    // Everything starting again in place isn't a move, whatever it names, and nor is one to a plan this Mac lacks.
    store.apply(transfer(45, to: "b", "started", reason: "update", relaunch: true))
    #expect(store.accountInUse?.id == "a")
    store.apply(transfer(46, to: "z", "started"))
    #expect(store.accountInUse?.id == "a")
}

// MARK: Events

@Test @MainActor func storeAppliesEventsInOrder() {
    let (store, _) = offlineStore()
    store.load(state(lastSeq: 42))

    // A batch arrives out of order; the store applies it by seq.
    store.apply([
        event(45, "plan.usage", usage(40)),
        event(43, "plan.usage", usage(20)),
        event(44, "notice", #"{"text": "Moved to Plan B · A resets 3:40 PM", "level": "info"}"#),
        event(46, "plan.usage", usage(60))
    ])

    #expect(store.lastSeq == 46)
    #expect(store.plan("b")?.usage?.fiveHour?.usedPercentage == 60)
    #expect(store.notices.map(\.id) == [44])
}

@Test @MainActor func storeIgnoresAnEventItHasSeen() {
    let (store, _) = offlineStore()
    store.load(state(lastSeq: 42))

    let notice = event(43, "notice", #"{"text": "Moved to Plan B · A resets 3:40 PM", "level": "warn"}"#)
    store.apply(notice)
    store.apply(notice)
    // An event from before the snapshot is already part of it.
    store.apply(event(40, "plan.usage", usage(90)))
    store.apply(event(44, "plan.usage", usage(30)))
    store.apply(event(44, "plan.usage", usage(70)))

    #expect(store.notices.count == 1)
    #expect(store.plan("b")?.usage?.fiveHour?.usedPercentage == 30)
    #expect(store.lastSeq == 44)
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

@Test @MainActor func aMoveUnderWayWhenThisMacConnectsHoldsTheMoveButtonsUntilItEnds() {
    // A move from the command line, already stopping the servers when this Mac connects.
    let (store, _) = offlineStore()
    var loaded = state()
    loaded.transfer = TransferProgress(id: "t1", target: "b", phase: .started, reason: "button", relaunch: false)
    store.load(loaded)
    store.handle(.open)
    #expect(store.move?.target == "b")
    #expect(store.waitReason == "A move is under way.")

    store.apply(event(43, "transfer", #"{"id": "t1", "target": "b", "phase": "done", "reason": "button", "relaunch": false}"#))
    #expect(store.transfer == nil)
    #expect(store.waitReason == nil)
    #expect(store.currentPlan?.id == "b")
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
    // A notice about one chat alone, from a host before the panel, isn't the panel's.
    store.apply(event(47, "notice", #"{"text": "Claude needs your attention", "level": "warn"}"#, session: "s1"))
    #expect(store.notices.map(\.id) == [44])
}

/// The notice a chat that waits for Charles to bring it back gets, as the host sends it.
private func waitingNotice(_ seq: Int, chat: String) -> Event {
    let text = "Claude Code stopped mid-turn in gleam. Bring it back on the mini with: python3 -m Host resume \(chat.prefix(8))"
    return event(seq, "notice", "{\"text\": \"\(text)\", \"level\": \"warn\", \"chat\": \"\(chat)\"}", session: nil)
}

/// A chat as session.updated carries it: the whole session, of which the panel reads only whether it's archived.
private func sessionObject(_ id: String, title: String?, archived: Bool = false) -> String {
    let titleField = title.map { "\"\($0)\"" } ?? "null"
    return "{\"session\": {\"id\": \"\(id)\", \"plan\": \"a\", \"cwd\": \"/Users/someone/Developer/gleam\", \"project\": \"gleam\", \"title\": \(titleField), \"state\": \"idle\", \"created\": 1764020000.0, \"updated\": 1764020000.0, \"model\": null, \"permissionMode\": null, \"archived\": \(archived)}}"
}

@Test @MainActor func aChatThatWaitsForCharlesShowsWhenThisMacConnectsUntilItRunsAgain() {
    // Two chats stopped while this Mac was asleep: the state brings their notices.
    let (store, _) = offlineStore()
    var loaded = state(lastSeq: 42)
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

@Test @MainActor func dismissingAWarningTellsTheHostSoNoScreenShowsItAgain() async throws {
    let (store, transport) = offlineStore()
    await transport.on("DELETE /v1/notices/40") { _, _ in (200, "{}") }
    var loaded = state(lastSeq: 42)
    loaded.notices = [waitingNotice(40, chat: "s1")]
    store.load(loaded)
    store.apply(event(43, "notice", #"{"text": "Restarted Claude Code on Plan A", "level": "info"}"#, session: nil))

    // A warning about no chat in particular is kept for a screen that connects later too.
    await transport.on("DELETE /v1/notices/44") { _, _ in (200, "{}") }
    store.apply(event(44, "notice", #"{"text": "Relay restarted gleam before Claude answered its last prompt, so it didn't send it on.", "level": "warn"}"#, session: nil))
    store.dismissNotice(43)  // said once, as it happened: nothing for the host to forget
    store.dismissNotice(40)
    store.dismissNotice(44)
    #expect(store.notices.isEmpty)
    let deadline = ContinuousClock.now + .seconds(3)
    while await transport.requests.count < 2, ContinuousClock.now < deadline {
        try await Task.sleep(for: .milliseconds(5))
    }
    #expect(await transport.requests(to: "DELETE /v1/notices/40").count == 1)
    #expect(await transport.requests(to: "DELETE /v1/notices/44").count == 1)
    #expect(await transport.requests.count == 2)
}

@Test @MainActor func aWarningDismissedOnAnotherScreenLeavesThisOne() {
    let (store, _) = offlineStore()
    var loaded = state(lastSeq: 42)
    loaded.notices = [waitingNotice(40, chat: "s1"), waitingNotice(41, chat: "s2")]
    store.load(loaded)
    store.apply(event(43, "notice", #"{"text": "Relay restarted gleam before Claude answered its last prompt, so it didn't send it on.", "level": "warn"}"#))

    // Charles dismissed two of them on the other Mac: the host says so to every screen.
    store.apply(event(44, "notice.dismissed", #"{"seq": 40}"#))
    store.apply(event(45, "notice.dismissed", #"{"seq": 43}"#))

    #expect(store.notices.map(\.id) == [41])
    #expect(store.lastSeq == 45)
}

@Test @MainActor func aWarningDismissedHereLeavesAtOnceAndItsEchoChangesNothing() async throws {
    let (store, transport) = offlineStore()
    await transport.on("DELETE /v1/notices/40") { _, _ in (200, "{}") }
    var loaded = state(lastSeq: 42)
    loaded.notices = [waitingNotice(40, chat: "s1"), waitingNotice(41, chat: "s2")]
    store.load(loaded)

    store.dismissNotice(40)
    #expect(store.notices.map(\.id) == [41])  // at once, before the host has answered
    // A notice that came meanwhile, then the host's word that 40 was dismissed, which this Mac did itself.
    store.apply(event(43, "notice", #"{"text": "Moved to Plan B", "level": "info"}"#))
    let shown = store.notices
    store.apply(event(44, "notice.dismissed", #"{"seq": 40}"#))

    #expect(store.notices == shown)
    #expect(store.lastSeq == 44)
}

@Test @MainActor func aWarningDismissedOnAnotherScreenLeavesAsTheStreamSaysSo() async throws {
    let transport = MockTransport()
    await transport.on("GET /v1/state") { _, _ in
        (200, #"{"plans": [], "folders": [], "lastSeq": 42, "notices": [{"seq": 40, "t": 1764020040, "session": null, "type": "notice", "data": {"text": "Claude Code stopped mid-turn in gleam. Bring it back on the mini with: python3 -m Host resume 7f3c9a1e", "level": "warn", "chat": "7f3c9a1e-5b2d"}}]}"#)
    }
    await transport.queueStream(.chunks([
        sseEvent(43, type: "notice", data: #"{"text": "Relay restarted gleam before Claude answered its last prompt, so it didn't send it on.", "level": "warn"}"#),
        sseEvent(44, type: "notice.dismissed", data: #"{"seq": 40}"#)
    ], finish: false))
    let store = HostStore(client: APIClient(baseURL: base, token: "t", transport: transport), configuration: quick)

    store.start()
    defer { store.stop() }
    try await waitUntil("the dismissal arrives") { store.lastSeq == 44 }

    #expect(store.notices.map(\.id) == [43])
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

// MARK: A switch made on another screen

/// A plan as `plan.status` carries it.
private func planObject(_ id: String, _ label: String, priority: Int, current: Bool, status: String = "ok") -> String {
    "{\"id\": \"\(id)\", \"label\": \"\(label)\", \"priority\": \(priority), \"current\": \(current), \"signedIn\": true, \"emailMasked\": null, \"subscription\": \"max\", \"status\": \"\(status)\", \"loginExpiresAt\": null, \"usage\": null}"
}

/// The events Relay Host stores for a move from plan a to plan b that another screen asked for, in its order
/// (Host/transfer.py), from seq 43: the transfer starts; the servers stop; `set_current` stores the plan it leaves and
/// the plan it goes to in one write; the servers start under b; and one last write stores the notice, a failed move's
/// cooling, and the end.
private func switchEvents(failing: Bool = false) -> [(type: String, session: String?, data: String)] {
    let transfer = { (phase: String) in
        "{\"id\": \"tr_1\", \"target\": \"b\", \"phase\": \"\(phase)\", \"reason\": \"button\", \"relaunch\": false}"
    }
    var events: [(type: String, session: String?, data: String)] = [
        ("transfer", nil, transfer("started")),
        ("folder.state", nil, "{\"folder\": \(folderJSON("relay", state: "stopped", url: nil))}"),
        ("session.state", "s1", #"{"state": "parked", "error": null}"#),
        ("plan.status", nil, "{\"plan\": \(planObject("a", "personal", priority: 0, current: false))}"),
        ("plan.status", nil, "{\"plan\": \(planObject("b", "client", priority: 1, current: true))}"),
        ("folder.state", nil, "{\"folder\": \(folderJSON("relay", state: "starting", url: nil))}"),
        ("session.moved", "s1", #"{"from": "a", "to": "b", "reason": "transfer"}"#)
    ]
    if failing {
        events += [
            ("notice", nil, #"{"text": "Moved to client · gleam: Fix the login screen couldn't move: Its program wouldn't stop.", "level": "warn"}"#),
            ("plan.status", nil, "{\"plan\": \(planObject("b", "client", priority: 1, current: true, status: "cooling"))}"),
            ("transfer", nil, transfer("failed"))
        ]
    } else {
        events += [("notice", nil, #"{"text": "Moved to client", "level": "info"}"#), ("transfer", nil, transfer("done"))]
    }
    return events
}

/// The second screen's store, connected, with the personal plan current as before the switch.
@MainActor
private func secondScreen(lastSeq: Int = 42, transfer: TransferProgress? = nil) -> HostStore {
    let (store, _) = offlineStore()
    store.load(HostState(plans: [Plan(id: "a", label: "personal", priority: 0, current: true, signedIn: true),
                                 Plan(id: "b", label: "client", priority: 1, current: false, signedIn: true)],
                         lastSeq: lastSeq, transfer: transfer))
    store.handle(.open)
    return store
}

/// What each account's row offers, in order.
@MainActor
private func offers(_ store: HostStore) -> [SwitchOffer] {
    store.plans.map { store.switchOffer(for: $0, at: .now) }
}

@Test @MainActor func aSwitchMadeOnAnotherScreenEndsOnItsAccountWithNothingLeftSwitching() {
    let store = secondScreen()
    for (offset, change) in switchEvents().enumerated() {
        store.apply(event(43 + offset, change.type, change.data, session: change.session))
        // Every step of the way one account is current, so the dot goes from one row to the next and never off both.
        #expect(store.plans.filter(\.current).count == 1, "after \(change.type) at \(43 + offset)")
        // Until the host says the client plan is current, its row says Switching…, as on the screen that asked.
        if store.transfer != nil, store.currentPlan?.id == "a" {
            #expect(offers(store) == [.current, .switching], "after \(change.type) at \(43 + offset)")
        }
    }
    #expect(store.currentPlan?.id == "b")
    #expect(store.move == nil)
    #expect(offers(store) == [.available, .current])
    #expect(store.waitReason == nil)
    #expect(store.notices.map(\.text) == ["Moved to client"])
}

@Test @MainActor func aSwitchThatFailsOnAnotherScreenEndsWhereTheHostSaysWithNothingLeftSwitching() {
    let store = secondScreen()
    for (offset, change) in switchEvents(failing: true).enumerated() {
        store.apply(event(43 + offset, change.type, change.data, session: change.session))
        #expect(store.plans.filter(\.current).count == 1, "after \(change.type) at \(43 + offset)")
    }
    // The host moved to the client plan before a chat failed to: it's current, cooling, and the warning says what didn't move.
    #expect(store.currentPlan?.id == "b")
    #expect(store.currentPlan?.status == .cooling)
    #expect(store.move == nil)
    #expect(!offers(store).contains(.switching))
    #expect(store.waitReason == nil)
    #expect(store.notices.map(\.level) == [.warn])
}

@Test @MainActor func aScreenThatConnectsMidSwitchEndsOnItsAccountWithNothingLeftSwitching() {
    // It loads the state between the servers stopping and the plan changing: the transfer is under way.
    let store = secondScreen(lastSeq: 45, transfer: TransferProgress(id: "tr_1", target: "b", phase: .started,
                                                                     reason: "button", relaunch: false))
    #expect(offers(store) == [.current, .switching])

    for (offset, change) in switchEvents().enumerated().dropFirst(3) {
        store.apply(event(43 + offset, change.type, change.data, session: change.session))
        #expect(store.plans.filter(\.current).count == 1, "after \(change.type) at \(43 + offset)")
    }
    #expect(store.currentPlan?.id == "b")
    #expect(store.move == nil)
    #expect(offers(store) == [.available, .current])
}

@Test @MainActor func aScreenWhoseStreamDropsMidSwitchCatchesUpAndEndsOnItsAccount() async throws {
    let transport = MockTransport()
    func plans(current: String) -> String {
        "[\(planObject("a", "personal", priority: 0, current: current == "a")), \(planObject("b", "client", priority: 1, current: current == "b"))]"
    }
    let before = "{\"plans\": \(plans(current: "a")), \"folders\": [], \"lastSeq\": 42}"
    // At the reconnect the host is further on: the plan changed, and the transfer is still under way.
    let later = "{\"plans\": \(plans(current: "b")), \"folders\": [], \"lastSeq\": 49, \"transfer\": {\"id\": \"tr_1\", \"target\": \"b\", \"phase\": \"started\", \"reason\": \"button\", \"relaunch\": false}}"
    await transport.on("GET /v1/state") { _, attempt in (200, attempt == 0 ? before : later) }
    let events = switchEvents().enumerated().map { offset, change in
        sseEvent(43 + offset, session: change.session, type: change.type, data: change.data)
    }
    // The stream breaks between the plan the host leaves and the plan it goes to, which it stored in one write.
    await transport.queueStream(.chunks(Array(events.prefix(4)), finish: true))
    let store = HostStore(client: APIClient(baseURL: base, token: "t", transport: transport), configuration: quick)

    store.start()
    defer { store.stop() }
    try await waitUntil("the stream breaks after the plan the host leaves") { store.lastSeq == 46 }
    let deadline = ContinuousClock.now + .seconds(3)
    while await transport.streamRequests.count < 2, ContinuousClock.now < deadline {
        try await Task.sleep(for: .milliseconds(5))
    }
    // Back, with nothing new yet: the dot stays where it was, and the client plan still says Switching….
    #expect(store.currentPlan?.id == "a")
    #expect(offers(store) == [.current, .switching])

    await transport.push(Array(events.dropFirst(4)))
    try await waitUntil("the switch ends") { store.lastSeq == 51 }

    let resumes = await transport.streamRequests.map { $0.value(forHTTPHeaderField: "Last-Event-ID") }
    #expect(resumes == ["42", "46"])
    #expect(store.currentPlan?.id == "b")
    #expect(store.plans.filter(\.current).count == 1)
    #expect(store.move == nil)
    #expect(offers(store) == [.available, .current])
    #expect(store.connection == .live)
}

// MARK: The live stream

@Test @MainActor func theStoreCatchesUpFromItsLastEvent() async throws {
    let transport = MockTransport()
    await transport.on("GET /v1/state") { _, attempt in
        // The host's state is never behind an event it has sent: by the reconnect it holds 43 and 44.
        (200, #"{"plans": [], "folders": [], "claude": null, "lastSeq": \#(attempt == 0 ? 42 : 44), "host": {"version": "1", "claudeVersion": null}}"#)
    }
    await transport.queueStream(.chunks([
        sseEvent(43, type: "notice", data: #"{"text": "Moved to Plan B", "level": "info"}"#),
        // A chat's own event, from the host's record of it: no notice here waits for it.
        sseEvent(44, session: "s1", type: "session.state", data: #"{"state": "running", "error": null}"#)
    ], finish: true))
    await transport.queueStream(.chunks([
        sseEvent(45, type: "notice", data: #"{"text": "gleam is open in another program on the mini.", "level": "warn"}"#)
    ], finish: false))
    let store = HostStore(client: APIClient(baseURL: base, token: "t", transport: transport), configuration: quick)

    store.start()
    defer { store.stop() }
    try await waitUntil("the warning arrives") { store.lastSeq == 45 }

    let resumes = await transport.streamRequests.map { $0.value(forHTTPHeaderField: "Last-Event-ID") }
    #expect(resumes == ["42", "44"])
    #expect(store.notices.map(\.id) == [45, 43])
    #expect(store.connection == .live)
}

@Test @MainActor func aHostWhoseEventLogStartedOverIsLoadedAfreshWhenTheStreamComesBack() async throws {
    let transport = MockTransport()
    await transport.on("GET /v1/state") { _, attempt in
        // Between the first load and the reconnect the host gets a new store: its log starts over, behind this one.
        attempt == 0
            ? (200, #"{"plans": [], "folders": [], "lastSeq": 42}"#)
            : (200, #"{"plans": [], "lastSeq": 3, "folders": [{"name": "site", "path": "/Users/someone/Developer/site", "spawn": "same-dir", "state": "serving", "url": null, "detail": null}]}"#)
    }
    await transport.queueStream(.chunks([
        sseEvent(43, session: nil, type: "notice", data: #"{"text": "Relay moved gleam before Claude answered its last prompt, so it didn't send it on.", "level": "warn"}"#)
    ], finish: true))
    await transport.queueStream(.chunks([], finish: false))  // back, but the host has nothing after 43
    await transport.queueStream(.chunks([
        sseEvent(4, session: nil, type: "notice", data: #"{"text": "Restarted Claude Code on Plan A", "level": "info"}"#)
    ], finish: false))
    let store = HostStore(client: APIClient(baseURL: base, token: "t", transport: transport), configuration: quick)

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
    let store = HostStore(client: APIClient(baseURL: base, token: "old", transport: transport), configuration: quick)

    store.start()
    defer { store.stop() }
    try await waitUntil("the store gives up") { store.connection == .unauthorized }
    #expect(await transport.streamRequests.isEmpty)
}

// MARK: Folders

private func folderJSON(_ name: String, state: String = "serving", url: String? = "https://claude.ai/code?environment=env_01") -> String {
    let urlField = url.map { "\"\($0)\"" } ?? "null"
    return "{\"name\": \"\(name)\", \"path\": \"/Users/someone/Developer/\(name)\", \"spawn\": \"same-dir\", \"state\": \"\(state)\", \"url\": \(urlField), \"detail\": null}"
}

@Test @MainActor func foldersLoadWithTheStateAndFollowEvents() {
    let (store, _) = offlineStore()
    var loaded = state(lastSeq: 10)
    loaded.folders = [ServedFolder(name: "relay", path: "/Users/someone/Developer/relay", spawn: "same-dir", state: "serving",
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

    await store.addFolder(path: "/Users/someone/Developer/relay")

    #expect(store.folders.map(\.name) == ["relay"])
    #expect(store.problem == nil)
    let sent = await transport.requests(to: "POST /v1/folders")
    #expect(sent.count == 1)
    #expect(body(of: sent[0])["path"]?.stringValue == "/Users/someone/Developer/relay")
    #expect(body(of: sent[0])["spawn"] == nil)
}

@Test @MainActor func aRefusedFolderIsReportedAndNotShown() async {
    let (store, transport) = offlineStore()
    store.load(state())
    await transport.on("POST /v1/folders") { _, _ in (409, #"{"error": "A folder named app is already served."}"#) }

    await store.addFolder(path: "/Users/someone/Work/app")

    #expect(store.folders.isEmpty)
    #expect(store.problem?.contains("A folder named app is already served.") == true)
}

@Test @MainActor func anActionWhoseTokenIsRefusedSaysSoAndDisconnects() async {
    let (store, transport) = offlineStore()
    var loaded = state()
    loaded.folders = [ServedFolder(name: "relay", path: "/Users/someone/Developer/relay", spawn: "same-dir", state: "serving",
                                   url: nil, detail: nil)]
    store.load(loaded)
    await transport.on("DELETE /v1/folders/relay") { _, _ in (401, #"{"error": "unauthorized"}"#) }

    await store.removeFolder(name: "relay")

    #expect(store.connection == .unauthorized)
    #expect(store.folders.map(\.name) == ["relay"])
    #expect(store.problem?.hasPrefix("Couldn't remove relay. ") == true)
}

@Test @MainActor func removeFolderTakesItOffAtOnceAndBringsItBackWhenRefused() async {
    let (store, transport) = offlineStore()
    var loaded = state()
    loaded.folders = [ServedFolder(name: "relay", path: "/Users/someone/Developer/relay", spawn: "same-dir", state: "serving",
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
        loaded.folders = [ServedFolder(name: "relay", path: "/Users/someone/Developer/relay", spawn: "same-dir", state: "serving",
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
    loaded.folders = [ServedFolder(name: "relay", path: "/Users/someone/Developer/relay", spawn: "same-dir", state: "serving",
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
