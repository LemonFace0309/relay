import Foundation
import Testing
@testable import RelayHostKit

// Every JSON body here is the example from docs/superpowers/specs/2026-11-25-relay-host-api.md.
// Where the contract writes `{…}` for event data, the data is the shape from its event table.

private func decode<T: Decodable>(_ type: T.Type, _ json: String) throws -> T {
    try JSONDecoder().decode(type, from: Data(json.utf8))
}

private let planJSON = """
{"id": "a", "label": "charles.liu0309", "priority": 0, "current": true,
 "signedIn": true, "emailMasked": "ch•••@gmail.com", "subscription": "max",
 "status": "ok", "loginExpiresAt": 1766000000,
 "usage": {"fiveHour": {"usedPercentage": 12.0, "resetsAt": 1764030000},
           "sevenDay": {"usedPercentage": 78.0, "resetsAt": 1764290000},
           "observedAt": 1764020000.5}}
"""

private let sessionJSON = """
{"id": "7f3c9a1e-…", "plan": "a", "cwd": "/Users/charles/Developer/gleam", "project": "gleam",
 "title": "Fix the lesson list", "state": "idle", "created": 1764020000.0, "updated": 1764020100.0,
 "model": "opus", "permissionMode": "default"}
"""

private let requestJSON = """
{"id": "7f3c9a1e-toolu_01AB", "session": "7f3c9a1e-…", "kind": "permission", "tool": "Bash",
 "input": {"command": "npm test"}, "status": "open", "opened": 1764020050.0}
"""

private let claudeJSON = """
{"version": "2.1.332", "candidate": "2.1.340", "checkedAt": 1764020000.0, "result": "failed", "step": "chat",
 "detail": "The chat didn't reply within 60 seconds."}
"""

private func event(_ type: String, _ data: String, session: String? = "7f3c9a1e-…") throws -> Event {
    let sessionField = session.map { "\"\($0)\"" } ?? "null"
    return try decode(Event.self, """
    {"seq": 43, "t": 1764020050.2, "session": \(sessionField), "type": "\(type)", "data": \(data)}
    """)
}

// MARK: Objects

@Test func planDecodesTheContractExample() throws {
    let plan = try decode(Plan.self, planJSON)
    #expect(plan.id == "a")
    #expect(plan.label == "charles.liu0309")
    #expect(plan.priority == 0)
    #expect(plan.current)
    #expect(plan.signedIn)
    #expect(plan.emailMasked == "ch•••@gmail.com")
    #expect(plan.subscription == "max")
    #expect(plan.status == .ok)
    #expect(plan.loginExpiresAt == 1766000000)
    #expect(plan.usage?.fiveHour?.usedPercentage == 12.0)
    #expect(plan.usage?.fiveHour?.resetsAt == 1764030000)
    #expect(plan.usage?.sevenDay?.usedPercentage == 78.0)
    #expect(plan.usage?.sevenDay?.resetsAt == 1764290000)
    #expect(plan.usage?.observedAt == 1764020000.5)
}

@Test func planUsageThatIsNullStaysUnknown() throws {
    let plan = try decode(Plan.self, """
    {"id": "b", "label": "work", "priority": 1, "current": false, "signedIn": false, "emailMasked": null,
     "subscription": null, "status": "signed_out", "loginExpiresAt": null,
     "usage": {"fiveHour": null, "sevenDay": {"usedPercentage": 100.0, "resetsAt": 1764290000}, "observedAt": null}}
    """)
    #expect(plan.status == .signedOut)
    #expect(plan.usage?.fiveHour == nil)
    #expect(plan.usage?.sevenDay?.usedPercentage == 100)
    let unknown = try decode(Plan.self, #"{"id": "c", "label": "c", "priority": 2, "current": false, "signedIn": true, "emailMasked": null, "subscription": null, "status": "cooling", "loginExpiresAt": null, "usage": null}"#)
    #expect(unknown.usage == nil)
    #expect(unknown.status == .cooling)
}

@Test func sessionDecodesItsFolderTaskAndArchive() throws {
    let run = try decode(Session.self, """
    {"id": "s1", "plan": "a", "cwd": "/Users/charlesliu/Library/Application Support/Claude/scratch-workspaces/x/y/scratch-2026-10-23-66090f",
     "project": null, "title": "Nightly reposts", "state": "parked", "created": 1764020000.0, "updated": 1764020100.0,
     "model": null, "permissionMode": null, "scheduledTask": "nightly-reposts", "archived": true}
    """)
    #expect(run.project == nil)
    #expect(run.scheduledTask == "nightly-reposts")
    #expect(run.archived)
    // A host from before these fields still reads: no task, not archived.
    let older = try decode(Session.self, sessionJSON)
    #expect(older.project == "gleam")
    #expect(older.scheduledTask == nil)
    #expect(!older.archived)
}

@Test func sessionDecodesTheContractExample() throws {
    let session = try decode(Session.self, sessionJSON)
    #expect(session.id == "7f3c9a1e-…")
    #expect(session.plan == "a")
    #expect(session.cwd == "/Users/charles/Developer/gleam")
    #expect(session.project == "gleam")
    #expect(session.title == "Fix the lesson list")
    #expect(session.state == .idle)
    #expect(session.created == 1764020000.0)
    #expect(session.updated == 1764020100.0)
    #expect(session.model == "opus")
    #expect(session.permissionMode == "default")
}

@Test func sessionKeepsAStateItDoesNotKnow() throws {
    let session = try decode(Session.self, sessionJSON.replacingOccurrences(of: #""idle""#, with: #""hibernating""#))
    #expect(session.state.rawValue == "hibernating")
}

@Test func requestDecodesTheContractExample() throws {
    let request = try decode(Request.self, requestJSON)
    #expect(request.id == "7f3c9a1e-toolu_01AB")
    #expect(request.session == "7f3c9a1e-…")
    #expect(request.kind == .permission)
    #expect(request.tool == "Bash")
    #expect(request.input?["command"]?.stringValue == "npm test")
    #expect(request.status == .open)
    #expect(request.opened == 1764020050.0)
}

@Test func questionRequestExposesClaudesQuestions() throws {
    let request = try decode(Request.self, """
    {"id": "s-toolu_02", "session": "s", "kind": "question", "tool": "AskUserQuestion",
     "input": {"questions": [{"question": "Which colour?", "header": "Colour", "multiSelect": false,
       "options": [{"label": "Red", "description": "Warm"}, {"label": "Blue", "description": "Cool"}]}]},
     "status": "open", "opened": 1764020050.0}
    """)
    #expect(request.kind == .question)
    let question = try #require(request.questions.first)
    #expect(question.question == "Which colour?")
    #expect(question.header == "Colour")
    #expect(!question.multiSelect)
    #expect(question.options.map(\.label) == ["Red", "Blue"])
    #expect(question.options.first?.description == "Warm")
}

@Test func planRequestExposesThePlansMarkdown() throws {
    let request = try decode(Request.self, """
    {"id": "s-toolu_03", "session": "s", "kind": "plan", "tool": "ExitPlanMode",
     "input": {"plan": "# Plan\\n\\n1. Fix it"}, "status": "open", "opened": 1764020050.0}
    """)
    #expect(request.kind == .plan)
    #expect(request.planMarkdown == "# Plan\n\n1. Fix it")
}

@Test func eventDecodesTheContractExample() throws {
    let event = try event("tool.started", #"{"toolUseId": "toolu_01AB", "tool": "Bash", "summary": "npm test"}"#)
    #expect(event.seq == 43)
    #expect(event.t == 1764020050.2)
    #expect(event.session == "7f3c9a1e-…")
    #expect(event.type == "tool.started")
}

@Test func hostWideEventsHaveNoSession() throws {
    let event = try event("notice", #"{"text": "Moved to Plan B · A resets 3:40 PM", "level": "info"}"#, session: nil)
    #expect(event.session == nil)
}

// MARK: Event data, one test per type in the contract's table

@Test func sessionCreatedCarriesTheSession() throws {
    guard case .sessionCreated(let data) = try event("session.created", "{\"session\": \(sessionJSON)}").data else {
        Issue.record("session.created didn't decode"); return
    }
    #expect(data.session.title == "Fix the lesson list")
}

@Test func sessionStateCarriesTheStateAndError() throws {
    guard case .sessionState(let running) = try event("session.state", #"{"state": "running", "error": null}"#).data,
          case .sessionState(let failed) = try event("session.state", #"{"state": "error", "error": "rate_limit"}"#).data else {
        Issue.record("session.state didn't decode"); return
    }
    #expect(running.state == .running)
    #expect(running.error == nil)
    #expect(failed.state == .error)
    #expect(failed.error == "rate_limit")
}

@Test func sessionMovedCarriesBothPlans() throws {
    guard case .sessionMoved(let data) = try event("session.moved", #"{"from": "a", "to": "b", "reason": "transfer"}"#).data else {
        Issue.record("session.moved didn't decode"); return
    }
    #expect(data.from == "a")
    #expect(data.to == "b")
    #expect(data.reason == "transfer")
}

@Test func userMessageCarriesItsPromptID() throws {
    guard case .userMessage(let sent) = try event("message.user", #"{"text": "Fix it", "promptId": "0f8fad5b-d9cb-469f-a165-70867728950e"}"#).data,
          case .userMessage(let typed) = try event("message.user", #"{"text": "Typed in tmux", "promptId": null}"#).data else {
        Issue.record("message.user didn't decode"); return
    }
    #expect(sent.text == "Fix it")
    #expect(sent.promptId == "0f8fad5b-d9cb-469f-a165-70867728950e")
    #expect(typed.promptId == nil)
}

@Test func assistantMessageCarriesTheReply() throws {
    guard case .assistantMessage(let data) = try event("message.assistant", #"{"text": "Done. **48** tests pass."}"#).data else {
        Issue.record("message.assistant didn't decode"); return
    }
    #expect(data.text == "Done. **48** tests pass.")
}

@Test func toolStartedCarriesTheSummary() throws {
    guard case .toolStarted(let data) = try event("tool.started", #"{"toolUseId": "toolu_01AB", "tool": "Bash", "summary": "npm test"}"#).data else {
        Issue.record("tool.started didn't decode"); return
    }
    #expect(data.toolUseId == "toolu_01AB")
    #expect(data.tool == "Bash")
    #expect(data.summary == "npm test")
}

@Test func toolFinishedCarriesTheOutcome() throws {
    guard case .toolFinished(let data) = try event("tool.finished", #"{"toolUseId": "toolu_01AB", "tool": "Bash", "ok": false, "error": "Exit code 1"}"#).data else {
        Issue.record("tool.finished didn't decode"); return
    }
    #expect(data.toolUseId == "toolu_01AB")
    #expect(!data.ok)
    #expect(data.error == "Exit code 1")
}

@Test func requestOpenedCarriesTheRequest() throws {
    guard case .requestOpened(let data) = try event("request.opened", "{\"request\": \(requestJSON)}").data else {
        Issue.record("request.opened didn't decode"); return
    }
    #expect(data.request.id == "7f3c9a1e-toolu_01AB")
}

@Test func requestAnsweredCarriesTheAnswer() throws {
    guard case .requestAnswered(let allowed) = try event("request.answered", #"{"id": "7f3c9a1e-toolu_01AB", "behavior": "allow", "answers": null}"#).data,
          case .requestAnswered(let answered) = try event("request.answered", #"{"id": "s-toolu_02", "behavior": null, "answers": ["Red"]}"#).data else {
        Issue.record("request.answered didn't decode"); return
    }
    #expect(allowed.id == "7f3c9a1e-toolu_01AB")
    #expect(allowed.behavior == "allow")
    #expect(allowed.answers == nil)
    #expect(answered.answers == ["Red"])
}

@Test func promptStatusCarriesTheStatus() throws {
    guard case .promptStatus(let data) = try event("prompt.status", #"{"id": "0f8fad5b-d9cb-469f-a165-70867728950e", "status": "delivered"}"#).data else {
        Issue.record("prompt.status didn't decode"); return
    }
    #expect(data.id == "0f8fad5b-d9cb-469f-a165-70867728950e")
    #expect(data.status == .delivered)
}

@Test func planUsageCarriesBothWindows() throws {
    guard case .planUsage(let data) = try event("plan.usage", """
    {"plan": "a", "usage": {"fiveHour": {"usedPercentage": 12.0, "resetsAt": 1764030000},
                            "sevenDay": {"usedPercentage": 78.0, "resetsAt": 1764290000}, "observedAt": 1764020000.5}}
    """, session: nil).data else {
        Issue.record("plan.usage didn't decode"); return
    }
    #expect(data.plan == "a")
    #expect(data.usage?.sevenDay?.usedPercentage == 78)
}

@Test func planStatusCarriesThePlan() throws {
    guard case .planStatus(let data) = try event("plan.status", "{\"plan\": \(planJSON)}", session: nil).data else {
        Issue.record("plan.status didn't decode"); return
    }
    #expect(data.plan.id == "a")
}

@Test func transferCarriesItsPhase() throws {
    guard case .transfer(let data) = try event("transfer", #"{"id": "t1", "target": "b", "phase": "started", "reason": "button"}"#, session: nil).data else {
        Issue.record("transfer didn't decode"); return
    }
    #expect(data.id == "t1")
    #expect(data.target == "b")
    #expect(data.phase == .started)
    #expect(data.reason == "button")
}

@Test func noticeCarriesItsLevel() throws {
    guard case .notice(let data) = try event("notice", #"{"text": "Moved to Plan B · A resets 3:40 PM", "level": "warn"}"#).data else {
        Issue.record("notice didn't decode"); return
    }
    #expect(data.text == "Moved to Plan B · A resets 3:40 PM")
    #expect(data.level == .warn)
    #expect(data.chat == nil)
}

@Test func aNoticeThatAChatWaitsForCharlesSaysWhichChat() throws {
    let text = "Claude Code stopped mid-turn in gleam. Bring it back on the mini with: python3 -m Host resume 7f3c9a1e"
    guard case .notice(let data) = try event("notice", "{\"text\": \"\(text)\", \"level\": \"warn\", \"chat\": \"7f3c9a1e-5b2d\"}",
                                             session: nil).data else {
        Issue.record("notice didn't decode"); return
    }
    #expect(data.chat == "7f3c9a1e-5b2d")
}

@Test func claudeStatusCarriesTheClaudeCodeAsItIsNow() throws {
    guard case .claudeStatus(let data) = try event("claude.status", "{\"claude\": \(claudeJSON)}", session: nil).data else {
        Issue.record("claude.status didn't decode"); return
    }
    #expect(data.claude.version == "2.1.332")
    #expect(data.claude.result == .failed)
}

@Test func anEventTypeTheClientDoesNotKnowIsKeptAsUnknown() throws {
    let unknown = try event("host.health", #"{"ok": true}"#, session: nil)
    #expect(unknown.data == .unknown(.object(["ok": .bool(true)])))
    // A known type whose data has the wrong shape doesn't sink the whole stream either.
    let malformed = try event("tool.started", #"{"tool": 3}"#)
    #expect(malformed.data == .unknown(.object(["tool": .number(3)])))
}

@Test func anEventSurvivesAnEncodingRoundTrip() throws {
    let original = try event("tool.finished", #"{"toolUseId": "toolu_01AB", "tool": "Bash", "ok": true, "error": null}"#)
    let copy = try JSONDecoder().decode(Event.self, from: JSONEncoder().encode(original))
    #expect(copy == original)
}

// MARK: Route responses

@Test func stateDecodesTheContractExample() throws {
    let state = try decode(HostState.self, """
    {"plans": [\(planJSON)], "sessions": [\(sessionJSON)], "requests": [\(requestJSON)],
     "settings": {"autoTransfer": true}, "lastSeq": 42, "host": {"version": "1", "claudeVersion": "2.1.330"},
     "someFieldFromV1Point1": {"ignored": true}}
    """)
    #expect(state.plans.map(\.id) == ["a"])
    #expect(state.sessions.map(\.id) == ["7f3c9a1e-…"])
    #expect(state.requests.map(\.id) == ["7f3c9a1e-toolu_01AB"])
    #expect(state.lastSeq == 42)
    #expect(state.host?.version == "1")
    #expect(state.host?.claudeVersion == "2.1.330")
}

@Test func claudeCodeDecodesTheContractExample() throws {
    let claude = try decode(ClaudeStatus.self, claudeJSON)
    #expect(claude.version == "2.1.332")
    #expect(claude.candidate == "2.1.340")
    #expect(claude.checkedAt == 1764020000.0)
    #expect(claude.result == .failed)
    #expect(claude.step == "chat")
    #expect(claude.detail == "The chat didn't reply within 60 seconds.")

    // Before Relay's first look, and from a host that knows a result this client doesn't.
    let unlooked = try decode(ClaudeStatus.self, """
    {"version": "2.1.332", "candidate": null, "checkedAt": null, "result": null, "step": null, "detail": null}
    """)
    #expect(unlooked == ClaudeStatus(version: "2.1.332"))
    let newer = try decode(ClaudeStatus.self, #"{"version": null, "checkedAt": 1764020000.0, "result": "paused"}"#)
    #expect(newer.version == nil)
    #expect(newer.result?.rawValue == "paused")
}

@Test func theStateSaysWhichClaudeCodeTheMiniRuns() throws {
    let state = try decode(HostState.self, """
    {"plans": [], "sessions": [], "requests": [], "folders": [], "claude": \(claudeJSON), "lastSeq": 42,
     "host": {"version": "1", "claudeVersion": "2.1.332"}}
    """)
    #expect(state.claude?.version == "2.1.332")
    #expect(state.claude?.result == .failed)
    // A host from before Relay pinned its own Claude Code reports only the version.
    let older = try decode(HostState.self, #"{"plans": [], "sessions": [], "requests": [], "lastSeq": 1}"#)
    #expect(older.claude == nil)
    #expect(older.notices == [])
}

@Test func theStateCarriesTheNoticesOfChatsThatWaitForCharles() throws {
    let state = try decode(HostState.self, """
    {"plans": [], "sessions": [], "requests": [], "folders": [], "lastSeq": 42,
     "notices": [{"seq": 40, "t": 1764020000.0, "session": null, "type": "notice",
                  "data": {"text": "Relay couldn't start gleam again. Try again on the mini with: python3 -m Host resume 7f3c9a1e",
                           "level": "warn", "chat": "7f3c9a1e-5b2d"}}]}
    """)
    #expect(state.notices.map(\.seq) == [40])
    guard case .notice(let notice) = state.notices.first?.data else {
        Issue.record("the state's notice didn't decode"); return
    }
    #expect(notice.chat == "7f3c9a1e-5b2d")
}

@Test func timelinePageDecodes() throws {
    let page = try decode(TimelinePage.self, """
    {"events": [{"seq": 43, "t": 1764020050.2, "session": "s", "type": "message.assistant", "data": {"text": "Hi"}}], "more": false}
    """)
    #expect(page.events.map(\.seq) == [43])
    #expect(!page.more)
}

@Test func routeResponsesDecode() throws {
    let created = try decode(SessionResponse.self, "{\"session\": \(sessionJSON)}")
    #expect(created.session.project == "gleam")

    let prompt = try decode(PromptReceipt.self, #"{"id": "0f8fad5b-d9cb-469f-a165-70867728950e", "status": "queued"}"#)
    #expect(prompt.status == .queued)

    let transfer = try decode(TransferResponse.self, #"{"transfer": {"id": "t1", "target": "b", "phase": "started"}}"#)
    #expect(transfer.transfer.target == "b")
    #expect(transfer.transfer.reason == nil)

    let answer = try decode(AnswerReceipt.self, #"{"id": "7f3c9a1e-toolu_01AB", "status": "answered"}"#)
    #expect(answer.status == .answered)

    let added = try decode(PlanSignIn.self, "{\"plan\": \(planJSON), \"signin\": {\"url\": \"https://claude.ai/oauth/authorize?code=true\"}}")
    #expect(added.signin.url == "https://claude.ai/oauth/authorize?code=true")

    let coded = try decode(PlanResponse.self, "{\"plan\": \(planJSON)}")
    #expect(coded.plan.signedIn)

    let projects = try decode(ProjectList.self, #"{"root": "/Users/charles/Developer", "projects": [{"name": "relay", "path": "/Users/charles/Developer/relay"}]}"#)
    #expect(projects.projects.map(\.path) == ["/Users/charles/Developer/relay"])

    let doctor = try decode(DoctorReport.self, #"{"checks": [{"name": "Plan b signed in", "ok": false, "detail": "Run Add plan again"}]}"#)
    #expect(doctor.checks.first?.detail == "Run Add plan again")

    let terminal = try decode(TerminalText.self, #"{"text": "$ claude\n> "}"#)
    #expect(terminal.text == "$ claude\n> ")
}

// MARK: Served folders

@Test func foldersDecodeAndUpdateFromEvents() throws {
    let state = try decode(HostState.self, """
    {"plans": [], "sessions": [], "requests": [], "lastSeq": 1,
     "folders": [{"name": "relay", "path": "/Users/charles/Developer/relay", "spawn": "worktree", "state": "serving",
                  "url": "https://claude.ai/code?environment=env_01", "detail": null}]}
    """)
    #expect(state.folders.map(\.name) == ["relay"])
    #expect(state.folders.first?.state == "serving")
    #expect(state.folders.first?.url == "https://claude.ai/code?environment=env_01")
    #expect(state.folders.first?.detail == nil)

    // An older host's state has no folders.
    let older = try decode(HostState.self, #"{"plans": [], "sessions": [], "requests": [], "lastSeq": 1}"#)
    #expect(older.folders == [])

    guard case .folderState(let change) = try event("folder.state", """
    {"folder": {"name": "relay", "path": "/Users/charles/Developer/relay", "spawn": "same-dir", "state": "blocked",
                "url": null, "detail": "The Claude app is serving this folder"}}
    """, session: nil).data else {
        Issue.record("folder.state didn't decode"); return
    }
    #expect(change.folder.state == "blocked")
    #expect(change.folder.url == nil)
    #expect(change.folder.detail == "The Claude app is serving this folder")
}
