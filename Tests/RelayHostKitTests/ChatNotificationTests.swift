import Foundation
import Testing
@testable import RelayHostKit

// MARK: The decision

private func decide(from previous: SessionState? = .running, to state: SessionState, error: String? = nil,
                    title: String? = "Fix the lesson list", project: String? = "gleam",
                    live: Bool = true, transferring: Bool = false) -> ChatNotification? {
    ChatFinish.notification(chat: "c1", title: title, project: project, from: previous,
                            to: SessionStateChange(state: state, error: error), live: live, transferring: transferring)
}

@Test func aChatThatGoesIdleFinished() {
    #expect(decide(to: .idle) == ChatNotification(chat: "c1", title: "Fix the lesson list", subtitle: "gleam", body: "Finished"))
}

@Test func aChatThatNeedsYouSaysSo() {
    #expect(decide(to: .needsYou)?.body == "Needs you")
}

@Test func aChatThatHitsAUsageLimitSaysSo() {
    #expect(decide(to: .error, error: "rate_limit")?.body == "Stopped: hit a usage limit")
}

@Test func aChatThatStopsWithAnyOtherErrorSaysSo() {
    #expect(decide(to: .error, error: "server_error")?.body == "Stopped: stopped with an error")
    #expect(decide(to: .error, error: nil)?.body == "Stopped: stopped with an error")
}

@Test func onlyAChatThatWasRunningNotifies() {
    for previous: SessionState? in [nil, .idle, .starting, .needsYou, .error, SessionState(rawValue: "stopped"), SessionState(rawValue: "parked")] {
        #expect(decide(from: previous, to: .idle) == nil)
    }
}

@Test func aChatRelayStoppedOrParkedNeverNotifies() {
    #expect(decide(to: SessionState(rawValue: "stopped")) == nil)
    #expect(decide(to: SessionState(rawValue: "parked")) == nil)
    #expect(decide(to: .running) == nil)
    #expect(decide(to: .starting) == nil)
}

@Test func nothingNotifiesForStateLearnedOnConnectingOrDuringAMove() {
    #expect(decide(to: .idle, live: false) == nil)
    #expect(decide(to: .idle, transferring: true) == nil)
}

@Test func aChatWithoutATitleOrFolderStillNotifies() {
    #expect(decide(to: .idle, title: nil, project: nil) == ChatNotification(chat: "c1", title: "A chat", subtitle: nil, body: "Finished"))
    #expect(decide(to: .idle, title: "  ", project: "")?.subtitle == nil)
}

@Test @MainActor func theSettingIsOnUntilTurnedOffAndKeptOnThisMac() {
    let suite = "chat-notify-\(UUID().uuidString)"
    let defaults = UserDefaults(suiteName: suite)!
    defer { defaults.removePersistentDomain(forName: suite) }
    let setting = ChatNotifySetting(defaults: defaults)
    #expect(setting.isOn)
    setting.set(false)
    #expect(!setting.isOn)
    #expect(!ChatNotifySetting(defaults: defaults).isOn)
    setting.set(true)
    #expect(ChatNotifySetting(defaults: defaults).isOn)
}

@Test func sessionEventsCarryTheTitleFolderAndState() throws {
    let json = #"{"session": {"id": "c1", "title": "Fix it", "project": "gleam", "state": "running", "archived": false, "plan": "a"}}"#
    let change = try JSONDecoder().decode(SessionCreated.self, from: Data(json.utf8))
    #expect(change.session == SessionCreated.Session(id: "c1", title: "Fix it", project: "gleam", state: .running))
}

// MARK: Wired into the store

private let base = URL(string: "http://127.0.0.1:7788")!
private let t0 = 1_764_020_000.0

private func event(_ seq: Int, _ type: String, _ data: String, session: String? = nil, at t: Double? = nil) -> Event {
    let sessionField = session.map { "\"\($0)\"" } ?? "null"
    let json = "{\"seq\": \(seq), \"t\": \(t ?? t0 + Double(seq)), \"session\": \(sessionField), \"type\": \"\(type)\", \"data\": \(data)}"
    return try! JSONDecoder().decode(Event.self, from: Data(json.utf8))
}

private func state(_ seq: Int, _ state: String, error: String? = nil, chat: String = "c1", at t: Double? = nil) -> Event {
    let error = error.map { "\"\($0)\"" } ?? "null"
    return event(seq, "session.state", "{\"state\": \"\(state)\", \"error\": \(error)}", session: chat, at: t)
}

private func known(_ seq: Int, chat: String = "c1", title: String = "Fix the lesson list", project: String = "gleam") -> Event {
    event(seq, "session.updated", "{\"session\": {\"id\": \"\(chat)\", \"title\": \"\(title)\", \"project\": \"\(project)\"}}", session: chat)
}

private func transferEvent(_ seq: Int, _ phase: String) -> Event {
    event(seq, "transfer", "{\"id\": \"t1\", \"target\": \"b\", \"phase\": \"\(phase)\", \"reason\": \"button\"}")
}

/// A store that has connected at `t0` and collects what it would notify.
@MainActor
private func connectedStore(lastSeq: Int = 10) -> (HostStore, Collected) {
    let store = HostStore(client: APIClient(baseURL: base, token: "t", transport: MockTransport()))
    let collected = Collected()
    store.clock = { Date(timeIntervalSince1970: t0) }
    store.onChatNotification = { collected.items.append($0) }
    store.load(HostState(plans: [], lastSeq: lastSeq))
    store.handle(.open)
    return (store, collected)
}

@MainActor private final class Collected { var items: [ChatNotification] = [] }

@Test @MainActor func aLiveTurnThatFinishesNotifiesOnceWithTheChatsTitleAndFolder() {
    let (store, collected) = connectedStore()
    store.apply([known(11), state(12, "running"), state(13, "idle")])
    #expect(collected.items == [ChatNotification(chat: "c1", title: "Fix the lesson list", subtitle: "gleam", body: "Finished")])
    store.apply(state(13, "idle"))  // the same event again
    store.apply(state(14, "idle"))  // idle again, with no turn between
    #expect(collected.items.count == 1)
}

@Test @MainActor func eachTurnNotifiesOnce() {
    let (store, collected) = connectedStore()
    store.apply([state(11, "running"), state(12, "idle"), state(13, "running"), state(14, "needs_you"),
                 state(15, "running"), state(16, "error", error: "rate_limit")])
    #expect(collected.items.map(\.body) == ["Finished", "Needs you", "Stopped: hit a usage limit"])
}

@Test @MainActor func stateLearnedByReplayingEventsFromBeforeConnectingNeverNotifies() {
    let (store, collected) = connectedStore()
    // Events from before this Mac connected, as a reconnect replays them: stamped well before it.
    store.apply([state(11, "running", at: t0 - 60), state(12, "idle", at: t0 - 50)])
    #expect(collected.items.isEmpty)
    // A turn that starts in the replay and finishes live still notifies.
    store.apply([state(13, "running", at: t0 - 5), state(14, "idle", at: t0 + 1)])
    #expect(collected.items.count == 1)
}

@Test @MainActor func nothingNotifiesBeforeTheStreamIsOpen() {
    let store = HostStore(client: APIClient(baseURL: base, token: "t", transport: MockTransport()))
    let collected = Collected()
    store.clock = { Date(timeIntervalSince1970: t0) }
    store.onChatNotification = { collected.items.append($0) }
    store.load(HostState(plans: [], lastSeq: 10))
    store.apply([state(11, "running"), state(12, "idle")])
    #expect(collected.items.isEmpty)
}

@Test @MainActor func nothingNotifiesWhileAMoveIsUnderWay() {
    let (store, collected) = connectedStore()
    store.apply([state(11, "running"), transferEvent(12, "started"), state(13, "idle"), state(14, "starting"),
                 state(15, "running"), state(16, "idle")])
    #expect(collected.items.isEmpty)
    store.apply([transferEvent(17, "done"), state(18, "running"), state(19, "idle")])
    #expect(collected.items.count == 1)
}

@Test @MainActor func nothingNotifiesWhileARestartUnderWayEndsFailedEither() {
    let (store, collected) = connectedStore()
    store.apply([state(11, "running"), transferEvent(12, "started"), state(13, "idle"), transferEvent(14, "failed"),
                 state(15, "running"), state(16, "idle")])
    #expect(collected.items.count == 1)
}

@Test @MainActor func aStoppedOrParkedChatNeverNotifiesInTheStore() {
    let (store, collected) = connectedStore()
    store.apply([state(11, "running"), state(12, "stopped"), state(13, "idle"),
                 state(14, "running", chat: "c2"), state(15, "parked", chat: "c2"), state(16, "idle", chat: "c2")])
    #expect(collected.items.isEmpty)
}

@Test @MainActor func chatsAreTrackedApart() {
    let (store, collected) = connectedStore()
    store.apply([known(11, chat: "c1", title: "One"), known(12, chat: "c2", title: "Two", project: "relay"),
                 state(13, "running", chat: "c1"), state(14, "running", chat: "c2"), state(15, "idle", chat: "c2")])
    #expect(collected.items == [ChatNotification(chat: "c2", title: "Two", subtitle: "relay", body: "Finished")])
}

@Test @MainActor func withTheSettingOffNothingNotifiesAndTurningItBackOnDoesNotReplayThem() {
    let (store, collected) = connectedStore()
    var wanted = false
    store.wantsChatNotifications = { wanted }
    store.apply([state(11, "running"), state(12, "idle")])
    #expect(collected.items.isEmpty)
    wanted = true
    store.apply([state(13, "idle"), state(14, "running"), state(15, "idle")])
    #expect(collected.items.count == 1)
}

@Test @MainActor func aSnapshotReloadDoesNotNotifyForWhatItLearns() {
    let (store, collected) = connectedStore()
    store.apply(state(11, "running"))
    store.load(HostState(plans: [], lastSeq: 11))  // the host's state read again, as after its log started over
    store.apply(state(12, "idle"))  // until the stream is open again, this is not live
    #expect(collected.items.isEmpty)
    store.handle(.open)
    store.apply([state(13, "running"), state(14, "idle")])
    #expect(collected.items.count == 1)
}
