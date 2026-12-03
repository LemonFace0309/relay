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
           "models": {"Fable": {"usedPercentage": 51.0, "resetsAt": 1764290000}},
           "observedAt": 1764020000.5}}
"""

private let claudeJSON = """
{"version": "2.1.332", "candidate": "2.1.340", "checkedAt": 1764020000.0, "result": "failed", "step": "chat",
 "detail": "The chat didn't reply within 60 seconds."}
"""

private func event(_ type: String, _ data: String, session: String? = nil) throws -> Event {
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
    #expect(plan.usage?.models == ["Fable": UsageWindow(usedPercentage: 51, resetsAt: 1764290000)])
    #expect(plan.usage?.observedAt == 1764020000.5)
}

@Test func eachModelsOwnWeekDecodesByItsName() throws {
    let usage = try decode(PlanUsage.self, """
    {"fiveHour": null, "sevenDay": {"usedPercentage": 86.0, "resetsAt": 1764788400},
     "models": {"Fable": {"usedPercentage": 51.0, "resetsAt": 1764788400},
                "Sonnet only": {"usedPercentage": 7.5, "resetsAt": null}},
     "observedAt": 1764020000.5, "screen": {"fiveHour": null, "sevenDay": null, "observedAt": 1764020000.5}}
    """)
    #expect(usage.models?["Fable"] == UsageWindow(usedPercentage: 51, resetsAt: 1764788400))
    #expect(usage.models?["Sonnet only"] == UsageWindow(usedPercentage: 7.5, resetsAt: nil))
    // A screen that showed none, and a reading from a host before them or from before its first /usage, which says
    // nothing of them.
    let none = try decode(PlanUsage.self, #"{"fiveHour": null, "sevenDay": null, "models": {}, "observedAt": 1.0}"#)
    #expect(none.models == [:])
    let older = try decode(PlanUsage.self, #"{"fiveHour": null, "sevenDay": null, "observedAt": 1.0}"#)
    #expect(older.models == nil)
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

@Test func eventDecodesTheContractExample() throws {
    let event = try event("notice", #"{"text": "Moved to Plan B · A resets 3:40 PM", "level": "info"}"#)
    #expect(event.seq == 43)
    #expect(event.t == 1764020050.2)
    #expect(event.session == nil)
    #expect(event.type == "notice")
}

@Test func whatAChatDidIsLeftToClaudesApps() throws {
    // The host still records each chat's turns as events with the chat's ID, which no screen reads now.
    let record = try event("tool.started", #"{"toolUseId": "toolu_01AB", "tool": "Bash", "summary": "npm test"}"#,
                           session: "7f3c9a1e-…")
    #expect(record.session == "7f3c9a1e-…")
    #expect(record.data == .unknown(.object(["toolUseId": .string("toolu_01AB"), "tool": .string("Bash"),
                                             "summary": .string("npm test")])))
}

// MARK: Event data, one test per type in the contract's table

@Test func sessionStateCarriesTheStateAndError() throws {
    guard case .sessionState(let running) = try event("session.state", #"{"state": "running", "error": null}"#,
                                                      session: "7f3c9a1e-…").data,
          case .sessionState(let failed) = try event("session.state", #"{"state": "error", "error": "rate_limit"}"#,
                                                     session: "7f3c9a1e-…").data else {
        Issue.record("session.state didn't decode"); return
    }
    #expect(running.state == .running)
    #expect(running.error == nil)
    #expect(failed.state == .error)
    #expect(failed.error == "rate_limit")
    #expect(try event("session.state", #"{"state": "hibernating", "error": null}"#).data
            == .sessionState(SessionStateChange(state: SessionState(rawValue: "hibernating"))))
}

@Test func sessionUpdatedSaysWhetherTheChatIsArchived() throws {
    let session = #"{"id": "7f3c9a1e-…", "plan": "a", "cwd": "/Users/charles/Developer/gleam", "project": "gleam", "title": "Fix the lesson list", "state": "idle", "created": 1764020000.0, "updated": 1764020100.0, "model": "opus", "permissionMode": "default", "archived": true}"#
    guard case .sessionUpdated(let archived) = try event("session.updated", "{\"session\": \(session)}").data,
          case .sessionCreated(let older) = try event("session.created", #"{"session": {"id": "s2", "state": "starting"}}"#).data else {
        Issue.record("session.updated didn't decode"); return
    }
    #expect(archived.session == SessionCreated.Session(id: "7f3c9a1e-…", archived: true, title: "Fix the lesson list",
                                                        project: "gleam", state: .idle))
    #expect(!older.session.archived)  // a host from before archiving says nothing of it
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
    guard case .planUsage(let fable) = try event("plan.usage", """
    {"plan": "b", "usage": {"fiveHour": null, "sevenDay": {"usedPercentage": 96.0, "resetsAt": 1764449940},
                            "models": {"Fable": {"usedPercentage": 12.0, "resetsAt": 1764449940}},
                            "observedAt": 1764415200.0}}
    """, session: nil).data else {
        Issue.record("plan.usage with a model's week didn't decode"); return
    }
    #expect(fable.usage?.models?["Fable"]?.usedPercentage == 12)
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

@Test func aNoticeThatAsksWhetherToRestartCarriesItsButton() throws {
    let text = "Claude Code 2.1.340 is ready, and goes in once the folders' servers restart."
    guard case .notice(let data) = try event("notice", "{\"text\": \"\(text)\", \"level\": \"warn\", \"action\": \"restart\"}").data else {
        Issue.record("notice didn't decode"); return
    }
    #expect(data.action == "restart")
    guard case .notice(let plain) = try event("notice", #"{"text": "Moved to Plan B", "level": "info"}"#).data else {
        Issue.record("notice didn't decode"); return
    }
    #expect(plain.action == nil)  // most notices, and every one from a host before it
}

@Test func noticeDismissedSaysWhichNotice() throws {
    let dismissed = try event("notice.dismissed", #"{"seq": 40}"#)
    #expect(dismissed.data == .noticeDismissed(NoticeDismissed(seq: 40)))
    #expect(dismissed.type == "notice.dismissed")
    let copy = try JSONDecoder().decode(Event.self, from: JSONEncoder().encode(dismissed))
    #expect(copy == dismissed)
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
    let malformed = try event("notice", #"{"text": 3}"#)
    #expect(malformed.data == .unknown(.object(["text": .number(3)])))
}

@Test func anEventSurvivesAnEncodingRoundTrip() throws {
    let original = try event("transfer", #"{"id": "t1", "target": "b", "phase": "done", "reason": "update", "relaunch": true}"#)
    let copy = try JSONDecoder().decode(Event.self, from: JSONEncoder().encode(original))
    #expect(copy == original)
}

// MARK: Route responses

@Test func stateDecodesTheContractExample() throws {
    let state = try decode(HostState.self, """
    {"plans": [\(planJSON)], "folders": [], "claude": \(claudeJSON), "lastSeq": 42,
     "host": {"version": "1", "claudeVersion": "2.1.332"}, "someFieldFromV1Point1": {"ignored": true},
     "transfer": {"id": "tr_1", "target": "b", "phase": "started", "reason": "button", "relaunch": false}}
    """)
    #expect(state.plans.map(\.id) == ["a"])
    #expect(state.transfer == TransferProgress(id: "tr_1", target: "b", phase: .started, reason: "button", relaunch: false))
    #expect(state.folders == [])
    #expect(state.claude?.version == "2.1.332")
    #expect(state.lastSeq == 42)
    #expect(state.host?.version == "1")
    #expect(state.host?.claudeVersion == "2.1.332")
    // A host from before the panel still lists its chats and their requests, which the panel doesn't read.
    let older = try decode(HostState.self, """
    {"plans": [\(planJSON)], "sessions": [{"id": "7f3c9a1e-…", "state": "idle"}], "requests": [], "lastSeq": 42}
    """)
    #expect(older.plans.map(\.id) == ["a"])
    #expect(older.transfer == nil)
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
    {"plans": [], "folders": [], "claude": \(claudeJSON), "lastSeq": 42,
     "host": {"version": "1", "claudeVersion": "2.1.332"}}
    """)
    #expect(state.claude?.version == "2.1.332")
    #expect(state.claude?.result == .failed)
    // A host from before Relay pinned its own Claude Code reports only the version.
    let older = try decode(HostState.self, #"{"plans": [], "lastSeq": 1}"#)
    #expect(older.claude == nil)
    #expect(older.notices == [])
}

@Test func theStateCarriesTheNoticesOfChatsThatWaitForCharles() throws {
    let state = try decode(HostState.self, """
    {"plans": [], "folders": [], "lastSeq": 42,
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

@Test func routeResponsesDecode() throws {
    let transfer = try decode(TransferResponse.self, #"{"transfer": {"id": "t1", "target": "b", "phase": "started"}}"#)
    #expect(transfer.transfer.target == "b")
    #expect(transfer.transfer.reason == nil)

    let added = try decode(PlanSignIn.self, "{\"plan\": \(planJSON), \"signin\": {\"url\": \"https://claude.ai/oauth/authorize?code=true\"}}")
    #expect(added.signin.url == "https://claude.ai/oauth/authorize?code=true")

    let coded = try decode(PlanResponse.self, "{\"plan\": \(planJSON)}")
    #expect(coded.plan.signedIn)

    let projects = try decode(ProjectList.self, #"{"root": "/Users/charles/Developer", "projects": [{"name": "relay", "path": "/Users/charles/Developer/relay"}]}"#)
    #expect(projects.projects.map(\.path) == ["/Users/charles/Developer/relay"])

    let doctor = try decode(DoctorReport.self, #"{"checks": [{"name": "Plan b signed in", "ok": false, "detail": "Run Add plan again"}]}"#)
    #expect(doctor.checks.first?.detail == "Run Add plan again")
}

// MARK: Served folders

@Test func foldersDecodeAndUpdateFromEvents() throws {
    let state = try decode(HostState.self, """
    {"plans": [], "lastSeq": 1,
     "folders": [{"name": "relay", "path": "/Users/charles/Developer/relay", "spawn": "worktree", "state": "serving",
                  "url": "https://claude.ai/code?environment=env_01", "detail": null}]}
    """)
    #expect(state.folders.map(\.name) == ["relay"])
    #expect(state.folders.first?.state == "serving")
    #expect(state.folders.first?.url == "https://claude.ai/code?environment=env_01")
    #expect(state.folders.first?.detail == nil)

    // An older host's state has no folders.
    let older = try decode(HostState.self, #"{"plans": [], "lastSeq": 1}"#)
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
