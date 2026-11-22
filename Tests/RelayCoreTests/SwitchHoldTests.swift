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
