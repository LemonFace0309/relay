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
    #expect(decide(to: .error, error: "server_error")?.body == "Stopped with an error")
    #expect(decide(to: .error, error: nil)?.body == "Stopped with an error")
}

@Test func onlyAChatThatWasRunningOrNotKnownToBeAnythingElseNotifies() {
    for previous: SessionState? in [.idle, .starting, .needsYou, .error, SessionState(rawValue: "stopped"), SessionState(rawValue: "parked")] {
        #expect(decide(from: previous, to: .idle) == nil)
    }
    // A chat that was already running when this Mac connected has no earlier state here.
    #expect(decide(from: nil, to: .idle)?.body == "Finished")
    #expect(decide(from: nil, to: .needsYou)?.body == "Needs you")
    #expect(decide(from: nil, to: .error, error: "rate_limit")?.body == "Stopped: hit a usage limit")
    #expect(decide(from: nil, to: .running) == nil)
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

@Test func aChatWithoutATitleReadsWithItsFolderOrWithout() {
    #expect(decide(to: .idle, title: nil, project: "pathlete") == ChatNotification(chat: "c1", title: "A chat in pathlete finished", subtitle: nil, body: ""))
    #expect(decide(to: .needsYou, title: nil, project: "pathlete")?.title == "A chat in pathlete needs you")
    #expect(decide(to: .error, error: "rate_limit", title: nil, project: "pathlete")?.title == "A chat in pathlete hit a usage limit")
    #expect(decide(to: .error, title: nil, project: "pathlete")?.title == "A chat in pathlete stopped with an error")
    #expect(decide(to: .idle, title: nil, project: nil)?.title == "A chat finished")
    #expect(decide(to: .idle, title: "  ", project: "")?.title == "A chat finished")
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

// MARK: What macOS allows

@Test func aNotificationIsPostedOnlyOnceMacOSAllowsIt() {
    #expect(NotificationPost(permission: .allowed) == .post)
    for permission: NotificationPermission in [.undecided, .denied, .unavailable] {
        #expect(NotificationPost(permission: permission) != .post)
    }
}

@Test func whileMacOSHasNotAskedANotificationIsSkippedRatherThanAskedFor() {
    // Asked from a chat's event, macOS's question would come up with no one there to answer it, and the post would
    // wait on it. The panel's Allow… asks instead.
    guard case .skip(let why) = NotificationPost(permission: .undecided) else {
        Issue.record("Posted while macOS hasn't decided")
        return
    }
    #expect(why.contains("Allow…"))
    #expect(NotificationPost(permission: .denied) == .skip("off in System Settings"))
}

@Test func thePanelOffersAllowWhileMacOSHasNotAskedAndSystemSettingsOnceTheyAreOff() {
    #expect(NotificationAsk(wanted: true, permission: .undecided) == .allow)
    #expect(NotificationAsk.allow.text == "Get a notification when a chat finishes")
    #expect(NotificationAsk.allow.action == "Allow…")
    #expect(NotificationAsk(wanted: true, permission: .denied) == .turnedOff)
    #expect(NotificationAsk.turnedOff.text == "Notifications for Relay are off in System Settings")
    #expect(NotificationAsk.turnedOff.action == "Open Settings…")
}

@Test func thePanelSaysNothingOfNotificationsShownUnwantedOrImpossible() {
    #expect(NotificationAsk(wanted: true, permission: .allowed) == nil)
    #expect(NotificationAsk(wanted: true, permission: .unavailable) == nil)
    for permission: NotificationPermission in [.undecided, .denied, .allowed, .unavailable] {
        #expect(NotificationAsk(wanted: false, permission: permission) == nil)
    }
}

@Test func whileMacOSIsAskingThePanelSaysWhereItAsksAndOffersSystemSettings() {
    #expect(NotificationAsk(wanted: true, permission: .undecided, asking: true) == .asking)
    #expect(NotificationAsk.asking.text == "macOS asks at the top right. Focus can hide its banner.")
    #expect(NotificationAsk.asking.action == "Open Settings…")
    // Once macOS has answered, the answer decides.
    #expect(NotificationAsk(wanted: true, permission: .allowed, asking: true) == nil)
    #expect(NotificationAsk(wanted: true, permission: .denied, asking: true) == .turnedOff)
    #expect(NotificationAsk(wanted: false, permission: .undecided, asking: true) == nil)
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

@MainActor private final class Wanted { var on = false }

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
    store.apply([known(11), state(12, "running"), state(13, "idle"), state(14, "running"), state(15, "needs_you"),
                 state(16, "running"), state(17, "error", error: "rate_limit")])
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

@Test @MainActor func aChatThisMacNeverSawStartStillNotifiesOnceWhenItFinishesLive() {
    let (store, collected) = connectedStore()
    store.apply([state(11, "idle", chat: "late"), state(12, "idle", chat: "late")])
    #expect(collected.items == [ChatNotification(chat: "late", title: "A chat finished", subtitle: nil, body: "")])
    store.apply([state(13, "running", chat: "late"), state(14, "idle", chat: "late")])
    #expect(collected.items.count == 2)
}

@Test @MainActor func aChatNeverSeenStartDoesNotNotifyDuringAMoveOrFromReplay() {
    let (store, collected) = connectedStore()
    store.apply(state(11, "idle", chat: "x", at: t0 - 60))
    store.apply([transferEvent(12, "started"), state(13, "idle", chat: "y")])
    #expect(collected.items.isEmpty)
}

@Test @MainActor func theHostsSessionsGiveEveryChatItsTitleFolderAndState() {
    let (store, collected) = connectedStore()
    let sessions = [SessionCreated.Session(id: "c1", title: "Fix the lesson list", project: "gleam", state: .running),
                    SessionCreated.Session(id: "c2", title: "Idle one", project: "relay", state: .idle)]
    store.load(HostState(plans: [], lastSeq: 10, sessions: sessions))
    store.handle(.open)
    store.apply([state(11, "idle", chat: "c1"), state(12, "idle", chat: "c2"), state(13, "running", chat: "c2"),
                 state(14, "needs_you", chat: "c2")])
    #expect(collected.items == [ChatNotification(chat: "c1", title: "Fix the lesson list", subtitle: "gleam", body: "Finished"),
                                ChatNotification(chat: "c2", title: "Idle one", subtitle: "relay", body: "Needs you")])
}

@Test @MainActor func aChatTheHostsSessionsLeaveOutIsNotKnownToHaveAState() {
    let (store, collected) = connectedStore()
    store.apply(state(11, "running", chat: "gone"))
    store.load(HostState(plans: [], lastSeq: 11, sessions: []))  // the chat's program no longer runs
    store.handle(.open)
    store.apply([state(12, "stopped", chat: "gone")])
    #expect(collected.items.isEmpty)
}

@Test func theStateSaysNothingOfSessionsFromAHostThatDoesNot() throws {
    let bare = try JSONDecoder().decode(HostState.self, from: Data(#"{"plans": [], "lastSeq": 3}"#.utf8))
    #expect(bare.sessions == nil)
    let sent = try JSONDecoder().decode(HostState.self, from: Data(#"{"plans": [], "lastSeq": 3, "sessions": [{"id": "c1", "title": "T", "project": "p", "state": "idle"}]}"#.utf8))
    #expect(sent.sessions == [SessionCreated.Session(id: "c1", title: "T", project: "p", state: .idle)])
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
    let wanted = Wanted()
    store.wantsChatNotifications = { wanted.on }
    store.apply([state(11, "running"), state(12, "idle")])
    #expect(collected.items.isEmpty)
    wanted.on = true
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
