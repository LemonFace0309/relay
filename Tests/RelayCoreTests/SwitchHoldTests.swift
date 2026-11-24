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

@Test func holdIgnoresBackgroundWork() throws {
    // A switch stops background work along with everything else; only typing on screen holds an automatic one.
    #expect(SwitchHold.reason(source: try account(background: true)) == nil)
}

@Test func holdWithoutTitleStillNamesTheAccount() throws {
    #expect(SwitchHold.reason(source: try account(draft: true, title: nil)) == "Waiting to switch: unsent text in this conversation (c597liu)")
}

@Test func noHoldWhenNothingIsPending() throws {
    #expect(SwitchHold.reason(source: try account()) == nil)
}

@Test func handoffDecodesWhichSettingsDiffer() throws {
    let handoff = try JSONDecoder().decode(DesktopHandoff.self, from: Data(#"""
    {"id":"t","phase":"complete","sessionId":"s","nativeSessionId":"local_s","source":"a","target":"b",
     "permissionMode":"bypassPermissions","settingsReady":false,"settingsMismatch":["permissionMode"]}
    """#.utf8))
    #expect(handoff.settingsMismatch == ["permissionMode"])
    #expect(!SettingsRepair.needsEffort(handoff.settingsMismatch))
    #expect(SettingsRepair.needsEffort(["effort", "permissionMode"]))
}

@Test func permissionMessageNamesTheModeAccountAndConversation() {
    #expect(SettingsRepair.permissionMessage(mode: "bypassPermissions", target: "charles.liu0309", title: "Share workout")
            == "Pick “Bypass permissions” in charles.liu0309’s copy of “Share workout”. Claude didn’t keep it when it opened the conversation there.")
    #expect(SettingsRepair.permissionMessage(mode: "acceptEdits", target: "B", title: nil)
            == "Pick “Accept edits” in B’s copy of this conversation. Claude didn’t keep it when it opened the conversation there.")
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

private func switched(_ json: String) throws -> SwitchResult {
    try JSONDecoder().decode(SwitchResult.self, from: Data(json.utf8))
}

@Test func switchToastCountsWhatMoved() throws {
    #expect(try switched(#"{"moved":["A","B","C"],"paused":[],"kept":[],"owners":3}"#).toast(target: "charles.liu0309")
            == "Now in charles.liu0309 · 3 conversations")
    #expect(try switched(#"{"moved":["A"],"paused":[],"kept":[]}"#).toast(target: "charles.liu0309")
            == "Now in charles.liu0309 · 1 conversation")
    #expect(try switched(#"{"moved":[],"paused":[],"kept":[]}"#).toast(target: "charles.liu0309") == "Now in charles.liu0309")
}

@Test func pausedConversationsAreNamedWithHowToResume() throws {
    #expect(try switched(#"{"moved":["A","B"],"paused":["A","B"],"kept":[]}"#).pausedNotice
            == "Paused mid-reply: “A”, “B”. Say “continue” in each to pick it back up.")
    #expect(try switched(#"{"moved":["A"],"paused":["A"],"kept":[]}"#).pausedNotice
            == "Paused mid-reply: “A”. Say “continue” to pick it back up.")
    #expect(try switched(#"{"moved":["A","B","C","D","E"],"paused":["A","B","C","D","E"],"kept":[]}"#).pausedNotice
            == "Paused mid-reply: “A”, “B”, “C” and 2 more. Say “continue” in each to pick it back up.")
    #expect(try switched(#"{"moved":["A"],"paused":[],"kept":[]}"#).pausedNotice == nil)
}

@Test func keptConversationsAreNamedWithTheirReason() throws {
    let result = try switched(#"{"moved":[],"paused":[],"kept":[{"title":"Share workout","reason":"it’s open in a terminal"}]}"#)
    #expect(result.keptNotice(source: "c597liu") == "Kept in c597liu: “Share workout” (it’s open in a terminal).")
    #expect(try switched(#"{"moved":["A"],"paused":[],"kept":[]}"#).keptNotice(source: "c597liu") == nil)
}

@Test func snapshotDecodesTheSwitchResult() throws {
    let snapshot = try JSONDecoder().decode(Snapshot.self, from: Data(#"""
    {"accounts":[],"automaticSwitching":true,"usage":{},"runs":[],"claudeInstalled":true,"root":"/tmp",
     "switched":{"moved":["A"],"paused":["A"],"kept":[{"title":"B","reason":"it runs on another machine"}],"owners":1}}
    """#.utf8))
    #expect(snapshot.switched?.paused == ["A"])
    #expect(snapshot.switched?.kept.first?.reason == "it runs on another machine")
}

@Test func switchNamesTheConversationItOpensThisTime() throws {
    #expect(try switched(#"{"moved":["A"],"paused":[],"kept":[],"opened":"j1"}"#).opened == "j1")
    #expect(try switched(#"{"moved":[],"paused":[],"kept":[],"opened":null}"#).opened == nil)
}

@Test func aProblemAfterTheMoveSaysEverythingMoved() {
    #expect(SwitchResult.reopenFailed(target: "c597liu", title: "Share workout")
            == "Everything moved to c597liu. Open “Share workout” there from its sidebar.")
    #expect(SwitchResult.reopenFailed(target: "c597liu", title: nil)
            == "Everything moved to c597liu. Open the conversation there from its sidebar.")
}

@Test func sourceStillOpenNamesBothAccounts() {
    #expect(SwitchResult.sourceStillOpen(source: "charles.liu0309", target: "c597liu")
            == "Claude in charles.liu0309 is still open. Quit it before you continue in c597liu, so it can’t save over a conversation that moved.")
}

@Test func aTargetAskingBeforeItQuitsSaysWhatToAnswer() {
    #expect(SwitchResult.targetAskingToQuit(target: "c597liu", title: "Share workout")
            == "Everything moved to c597liu, but Claude there is asking before it quits. Answer it, then open “Share workout” from its sidebar.")
    #expect(SwitchResult.targetAskingToQuit(target: "c597liu", title: nil)
            == "Everything moved to c597liu, but Claude there is asking before it quits. Answer it, then open the conversation from its sidebar.")
}
