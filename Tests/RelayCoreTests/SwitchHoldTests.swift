import Foundation
import Testing
@testable import RelayCore

private func account(draft: Bool = false, background: Bool = false, title: String? = "Share workout") throws -> Account {
    var object: [String: Any] = ["id": "876df93cb94f", "label": "c597liu", "configDir": "/tmp/b", "loggedIn": true,
                                 "unsentDraft": draft, "backgroundWork": background]
    if let title { object["selectedTitle"] = title }
    return try JSONDecoder().decode(Account.self, from: JSONSerialization.data(withJSONObject: object))
}

@Test func holdNamesTheDraftAndAccount() throws {
    #expect(SwitchHold.reason(source: try account(draft: true)) == "Waiting to switch: unsent text in “Share workout” (c597liu)")
}

@Test func holdNamesBackgroundWork() throws {
    #expect(SwitchHold.reason(source: try account(background: true)) == "Waiting to switch: background work in “Share workout” (c597liu)")
}

@Test func holdWithoutTitleStillNamesTheAccount() throws {
    #expect(SwitchHold.reason(source: try account(draft: true, title: nil)) == "Waiting to switch: unsent text in this conversation (c597liu)")
}

@Test func noHoldWhenNothingIsPending() throws {
    #expect(SwitchHold.reason(source: try account()) == nil)
}

@Test func moveAllSummaryCountsConversations() throws {
    let result = try JSONDecoder().decode(MoveAllResult.self, from: Data(#"{"moved":["A","B","C"],"kept":[],"owners":3}"#.utf8))
    #expect(result.summary(target: "charles.liu0309") == "Moved 3 conversations to charles.liu0309.")
    let one = try JSONDecoder().decode(MoveAllResult.self, from: Data(#"{"moved":["A"],"kept":[],"owners":1}"#.utf8))
    #expect(one.summary(target: "charles.liu0309") == "Moved 1 conversation to charles.liu0309.")
    let none = try JSONDecoder().decode(MoveAllResult.self, from: Data(#"{"moved":[],"kept":[],"owners":0}"#.utf8))
    #expect(none.summary(target: "charles.liu0309") == "No other conversations needed moving to charles.liu0309.")
}

@Test func keptConversationsAreNamedWithTheirReason() throws {
    let result = try JSONDecoder().decode(MoveAllResult.self, from: Data(#"""
    {"moved":[],"kept":[{"title":"Share workout","reason":"2 commands running in the background"}],"owners":0}
    """#.utf8))
    #expect(result.keptNotice(source: "c597liu") == "Kept in c597liu: “Share workout” (2 commands running in the background).")
    let empty = try JSONDecoder().decode(MoveAllResult.self, from: Data(#"{"moved":["A"],"kept":[],"owners":1}"#.utf8))
    #expect(empty.keptNotice(source: "c597liu") == nil)
}

@Test func toastAfterSwitchMentionsTheOthers() throws {
    let some = try JSONDecoder().decode(MoveAllResult.self, from: Data(#"{"moved":["A","B"],"kept":[],"owners":2}"#.utf8))
    #expect(some.afterSwitch(target: "charles.liu0309") == "Now in charles.liu0309, with 2 other conversations.")
    let one = try JSONDecoder().decode(MoveAllResult.self, from: Data(#"{"moved":["A"],"kept":[],"owners":1}"#.utf8))
    #expect(one.afterSwitch(target: "charles.liu0309") == "Now in charles.liu0309, with 1 other conversation.")
    let none = try JSONDecoder().decode(MoveAllResult.self, from: Data(#"{"moved":[],"kept":[],"owners":0}"#.utf8))
    #expect(none.afterSwitch(target: "charles.liu0309") == "Now in charles.liu0309")
}

@Test func snapshotDecodesMoveAllResult() throws {
    let snapshot = try JSONDecoder().decode(Snapshot.self, from: Data(#"""
    {"accounts":[],"automaticSwitching":true,"usage":{},"runs":[],"claudeInstalled":true,"root":"/tmp",
     "moveAll":{"moved":["A"],"kept":[{"title":"B","reason":"Claude is still replying"}],"owners":1}}
    """#.utf8))
    #expect(snapshot.moveAll?.moved == ["A"])
    #expect(snapshot.moveAll?.kept.first?.reason == "Claude is still replying")
}

@Test func handoffDecodesWhichSettingsDiffer() throws {
    let handoff = try JSONDecoder().decode(DesktopHandoff.self, from: Data(#"""
    {"id":"t","phase":"preparing","sessionId":"s","nativeSessionId":"local_s","source":"a","target":"b",
     "permissionMode":"bypassPermissions","settingsReady":false,"settingsMismatch":["permissionMode"]}
    """#.utf8))
    #expect(handoff.settingsMismatch == ["permissionMode"])
    #expect(!SettingsRepair.needsEffort(handoff.settingsMismatch))
    #expect(SettingsRepair.needsEffort(["effort", "permissionMode"]))
}

@Test func permissionMessageNamesTheModeAccountAndConversation() {
    #expect(SettingsRepair.permissionMessage(mode: "bypassPermissions", target: "charles.liu0309", title: "Share workout")
            == "Pick “Bypass permissions” in charles.liu0309’s copy of “Share workout”, then switch again. Claude didn’t keep it when it opened the conversation there.")
    #expect(SettingsRepair.permissionMessage(mode: "acceptEdits", target: "B", title: nil)
            == "Pick “Accept edits” in B’s copy of this conversation, then switch again. Claude didn’t keep it when it opened the conversation there.")
}

@Test func aRecheckOnlyUpdatesTheWaitItStartedFor() {
    let wait = WaitingSwitch(source: "a", target: "b", message: "“X” has unsent text in a.")
    #expect(wait.stillShown(current: wait, error: wait.message, busy: false))
    #expect(!wait.stillShown(current: nil, error: wait.message, busy: false))       // a switch started and cleared it
    #expect(!wait.stillShown(current: wait, error: "Refresh failed.", busy: false))  // another message replaced it
    #expect(!wait.stillShown(current: wait, error: wait.message, busy: true))       // something is running
}

@Test func automaticWaitsBecomeAWaitingLine() {
    #expect(SwitchHold.waiting("“X” has 2 commands running in the background in c597liu.")
            == "Waiting to switch: “X” has 2 commands running in the background in c597liu.")
}

@Test func theSwitchLineNamesEverythingTheSwitchTakesAlong() throws {
    #expect(SwitchSummary.moves(title: "New session", others: 17) == "Moves “New session” and 17 other conversations")
    #expect(SwitchSummary.moves(title: "New session", others: 1) == "Moves “New session” and 1 other conversation")
    #expect(SwitchSummary.moves(title: "New session", others: 0) == "Moves “New session”")
    #expect(SwitchSummary.moves(title: "New session", others: nil) == "Moves “New session”")
    let account = try JSONDecoder().decode(Account.self, from: Data(#"""
    {"id":"default","label":"charles.liu0309","configDir":"/tmp/a","loggedIn":true,"carryCount":17}
    """#.utf8))
    #expect(account.carryCount == 17)
}
