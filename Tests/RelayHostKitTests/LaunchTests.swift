import Foundation
import Testing
@testable import RelayHostKit

// What Relay for Mac needs to set up and follow several Macs: pairing links, the list of Macs it knows, and the host's
// settings and removals as they arrive.

private let mini = URL(string: "https://mini.tailnet.ts.net")!
private let studio = URL(string: "https://studio.tailnet.ts.net")!

// MARK: Pairing links

@Test func aPairingLinkFromTheHostReadsBackWhole() throws {
    // As Host/pairing.py writes one: every part percent-encoded, spaces as %20, a curly apostrophe in UTF-8.
    let text = "relay://pair?host=https%3A%2F%2Fmini.tailnet.ts.net&code=Ab_-9xZ&name=Charles%E2%80%99s%20Mac%20mini"
    let link = try #require(PairingLink(text))
    #expect(link.host == mini)
    #expect(link.code == "Ab_-9xZ")
    #expect(link.name == "Charles’s Mac mini")
    #expect(link.displayName == "Charles’s Mac mini")
}

@Test func aPairingLinkIsFoundHoweverItWasPasted() throws {
    let link = "relay://pair?host=https%3A%2F%2Fmini.tailnet.ts.net&code=abc123"
    for pasted in ["  \(link)\n", "\"\(link)\"", "<\(link)>", "Here's the link: \(link) — it works once.",
                   "`\(link)`", "RELAY://pair?host=https%3A%2F%2Fmini.tailnet.ts.net&code=abc123"] {
        let found = try #require(PairingLink(pasted), "pasted as \(pasted.debugDescription)")
        #expect(found.host == mini)
        #expect(found.code == "abc123")
        #expect(found.name == nil)
        #expect(found.displayName == "mini")
    }
}

@Test func whatIsntAPairingLinkIsRefused() {
    for text in ["", "https://mini.tailnet.ts.net", "relay://pair?code=abc", "relay://pair?host=ftp%3A%2F%2Fx&code=a",
                 "relay://pair?host=https%3A%2F%2Fmini.tailnet.ts.net", "relay://pair?host=https%3A%2F%2Fmini&code=",
                 "relay://other?host=https%3A%2F%2Fmini&code=abc", "token-only-abcdef"] {
        #expect(PairingLink(text) == nil, "\(text)")
    }
}

@Test func aPairingLinkWritesWhatItReads() throws {
    let link = PairingLink(host: mini, code: "a+b&c=d/e", name: "Café & Co’s mini")
    let read = try #require(PairingLink(link.url.absoluteString))
    #expect(read == link)
    #expect(!link.url.absoluteString.contains(" "))
}

// MARK: The Macs this Mac knows

@MainActor
private func list(_ defaults: UserDefaults, tokens: MemoryTokenStore = MemoryTokenStore(),
                  local: String? = nil) -> HostList {
    HostList(defaults: defaults, tokens: tokens, localToken: { local })
}

private func freshDefaults() -> UserDefaults {
    let name = "relay-tests-\(UUID().uuidString)"
    let defaults = UserDefaults(suiteName: name)!
    defaults.removePersistentDomain(forName: name)
    return defaults
}

@Test @MainActor func aNewMacKnowsNoHostUntilOneIsSetUp() {
    let hosts = list(freshDefaults())
    #expect(hosts.hosts.isEmpty)
    #expect(hosts.active == nil)
}

/// The local-token file's contents, as a test changes them.
@MainActor private final class TokenFile {
    var token: String?
}

@Test @MainActor func relayHostOnThisMacJoinsTheListOnceItsTokenIsThere() throws {
    let file = TokenFile()
    let hosts = HostList(defaults: freshDefaults(), tokens: MemoryTokenStore(), localToken: { file.token })
    #expect(hosts.hosts.isEmpty)
    file.token = "local-token"
    #expect(hosts.noticeLocalHost())
    let local = try #require(hosts.active)
    #expect(local.isLocal)
    #expect(local.name == "This Mac")
    #expect(local.url == PairingPolicy.localHost)
    #expect(hosts.link(for: local) == HostLink(url: PairingPolicy.localHost, token: "local-token", source: .local))
    // The file is the token's source: read afresh each time.
    file.token = "replaced"
    #expect(hosts.link(for: local)?.token == "replaced")
    file.token = nil
    #expect(hosts.link(for: local) == nil)
    #expect(!hosts.noticeLocalHost())
}

@Test @MainActor func theOnePairingFromBeforeTheListMovesIntoItAndStaysFollowed() throws {
    let defaults = freshDefaults()
    defaults.set(mini.absoluteString, forKey: "hostURL")
    let tokens = MemoryTokenStore([mini: "paired-token"])
    let hosts = list(defaults, tokens: tokens, local: "local-token")
    #expect(hosts.hosts.map(\.kind) == [.local, .remote])
    let active = try #require(hosts.active)
    #expect(active.url == mini)
    #expect(active.name == "mini")
    #expect(hosts.link(for: active) == HostLink(url: mini, token: "paired-token", source: .paired))
    #expect(defaults.string(forKey: "hostURL") == nil)
    // And it's kept: the next launch reads the list.
    let again = list(defaults, tokens: tokens, local: "local-token")
    #expect(again.hosts == hosts.hosts)
    #expect(again.active?.id == active.id)
}

@Test @MainActor func aPairingFromBeforeWhoseTokenIsGoneIsntMoved() {
    let defaults = freshDefaults()
    defaults.set(mini.absoluteString, forKey: "hostURL")
    #expect(list(defaults).hosts.isEmpty)
}

@Test @MainActor func pairingWithAMacAgainReplacesItsTokenAndKeepsItsPlaceAndName() throws {
    let tokens = MemoryTokenStore()
    let hosts = list(freshDefaults(), tokens: tokens)
    let first = try hosts.addRemote(url: mini, token: "one", name: "Mac mini", model: "Mac mini")
    try hosts.addRemote(url: studio, token: "two", name: "Studio", model: "Mac Studio")
    #expect(hosts.active?.url == studio)
    hosts.rename(first.id, to: "Upstairs")
    let again = try hosts.addRemote(url: mini, token: "three", name: "Charles’s Mac mini", model: nil)
    #expect(again.id == first.id)
    #expect(again.name == "Upstairs")
    #expect(again.model == "Mac mini")
    #expect(tokens.token(for: mini) == "three")
    #expect(hosts.hosts.map(\.url) == [mini, studio])
    #expect(hosts.active?.id == first.id)
}

@Test @MainActor func forgettingAMacForgetsItsTokenAndThePanelFollowsTheNext() throws {
    let tokens = MemoryTokenStore()
    let hosts = list(freshDefaults(), tokens: tokens, local: "local-token")
    let paired = try hosts.addRemote(url: mini, token: "one", name: nil, model: nil)
    #expect(hosts.active?.id == paired.id)
    hosts.remove(paired.id)
    #expect(tokens.token(for: mini) == nil)
    #expect(hosts.active?.isLocal == true)
    hosts.remove(SavedHost.localID)
    #expect(hosts.active == nil)
}

@Test @MainActor func aMacsOwnNameFollowsItsHostUntilOneIsChosenHere() throws {
    let hosts = list(freshDefaults(), local: "t")
    let paired = try hosts.addRemote(url: mini, token: "one", name: nil, model: nil)
    #expect(paired.name == "mini")
    hosts.learn(paired.id, name: "Charles’s Mac mini", model: "Mac mini")
    #expect(hosts.host(paired.id)?.name == "Charles’s Mac mini")
    #expect(hosts.host(paired.id)?.model == "Mac mini")
    hosts.rename(paired.id, to: "  Upstairs ")
    hosts.learn(paired.id, name: "Renamed in Sharing", model: nil)
    #expect(hosts.host(paired.id)?.name == "Upstairs")
    hosts.rename(paired.id, to: "", own: "Charles’s Mac mini")
    #expect(hosts.host(paired.id)?.name == "Charles’s Mac mini")
    #expect(hosts.host(paired.id)?.customName == false)
    // This Mac keeps its name: the list calls it This Mac.
    hosts.learn(SavedHost.localID, name: "Charles’s MacBook Pro", model: "MacBook Pro")
    #expect(hosts.local?.name == "This Mac")
    #expect(hosts.local?.model == "MacBook Pro")
}

@Test @MainActor func thisMacComesFirstAndTheChoiceOfMacIsKept() throws {
    let defaults = freshDefaults()
    let tokens = MemoryTokenStore()
    var hosts = list(defaults, tokens: tokens)
    let paired = try hosts.addRemote(url: mini, token: "one", name: "Mini", model: nil)
    hosts.addLocal(model: "MacBook Pro")
    #expect(hosts.hosts.map(\.isLocal) == [true, false])
    #expect(hosts.active?.isLocal == true)
    hosts.activate(paired.id)
    hosts = list(defaults, tokens: tokens)
    #expect(hosts.active?.id == paired.id)
    #expect(hosts.hosts.map(\.isLocal) == [true, false])
}

// MARK: What the host says

private func event(_ seq: Int, _ type: String, _ data: String) throws -> Event {
    let json = "{\"seq\": \(seq), \"t\": 1764020000, \"session\": null, \"type\": \"\(type)\", \"data\": \(data)}"
    return try JSONDecoder().decode(Event.self, from: Data(json.utf8))
}

@Test @MainActor func anAccountRemovedOnAnyScreenLeavesEveryOne() throws {
    let store = HostStore(client: APIClient(baseURL: mini, token: "t", transport: MockTransport()))
    store.load(HostState(plans: [Plan(id: "a", label: "A", priority: 0, current: true, signedIn: true),
                                 Plan(id: "b", label: "B", priority: 1, current: false, signedIn: true)], lastSeq: 1))
    store.apply(try event(2, "plan.removed", "{\"plan\": \"b\"}"))
    #expect(store.plans.map(\.id) == ["a"])
}

@Test @MainActor func theHostsSettingsArriveWithItsStateAndFollowTheirEvent() throws {
    let json = """
    {"plans": [], "folders": [], "lastSeq": 5, "claude": null, "notices": [], "transfer": null,
     "host": {"version": "1", "claudeVersion": "2.1.332", "name": "Charles’s Mac mini", "model": "Mac mini"},
     "settings": {"keepAwake": false}}
    """
    let state = try JSONDecoder().decode(HostState.self, from: Data(json.utf8))
    #expect(state.host == HostInfo(version: "1", claudeVersion: "2.1.332", name: "Charles’s Mac mini", model: "Mac mini"))
    let store = HostStore(client: APIClient(baseURL: mini, token: "t", transport: MockTransport()))
    store.load(state)
    #expect(store.settings == HostSettings(keepAwake: false))
    store.apply(try event(6, "settings", "{\"settings\": {\"keepAwake\": true}}"))
    #expect(store.settings?.keepAwake == true)
    // A host from before settings: none.
    let old = try JSONDecoder().decode(HostState.self, from: Data(#"{"plans": [], "lastSeq": 1}"#.utf8))
    #expect(old.settings == nil)
}

@Test @MainActor func keepAwakeShowsAtOnceAndGoesBackIfTheHostRefuses() async throws {
    let transport = MockTransport()
    await transport.on("POST /v1/settings") { _, attempt in
        attempt == 0 ? (200, #"{"settings": {"keepAwake": true}}"#) : (500, #"{"error": "Disk full."}"#)
    }
    let store = HostStore(client: APIClient(baseURL: mini, token: "t", transport: transport))
    store.load(HostState(plans: [], lastSeq: 1, settings: HostSettings(keepAwake: false)))
    try await store.setKeepAwake(true)
    #expect(store.settings?.keepAwake == true)
    await #expect(throws: APIError.self) { try await store.setKeepAwake(false) }
    #expect(store.settings?.keepAwake == true)
}

// MARK: Redeeming a link

@Test func aLinksCodeIsExchangedForATokenWithNoTokenSent() async throws {
    let transport = MockTransport()
    await transport.on("POST /v1/pair") { _, _ in
        (201, #"{"token": "new-token", "device": {"id": "d1", "name": "MacBook"}, "host": {"name": "Mini", "model": "Mac mini"}}"#)
    }
    let link = PairingLink(host: mini, code: "abc", name: "Mini")
    let paired = try await APIClient.redeem(link, device: "MacBook", transport: transport)
    #expect(paired.token == "new-token")
    #expect(paired.host == HostInfo.Machine(name: "Mini", model: "Mac mini"))
    let sent = try #require(await transport.requests(to: "POST /v1/pair").first)
    #expect(sent.value(forHTTPHeaderField: "Authorization") == nil)
    #expect(body(of: sent) == ["code": .string("abc"), "device": .string("MacBook")])
}

@Test func aLinkTheHostWontTakeSaysWhyInItsWords() async throws {
    let transport = MockTransport()
    await transport.on("POST /v1/pair") { _, attempt in
        attempt == 0 ? (410, #"{"error": "This pairing link has run out."}"#) : (401, #"{"error": "This pairing link has been used."}"#)
    }
    let link = PairingLink(host: mini, code: "abc")
    await #expect(throws: APIError.pairingRefused("This pairing link has run out.")) {
        try await APIClient.redeem(link, device: "MacBook", transport: transport)
    }
    await #expect(throws: APIError.pairingRefused("This pairing link has been used.")) {
        try await APIClient.redeem(link, device: "MacBook", transport: transport)
    }
    let older = MockTransport()  // no such route: a host from before links
    await #expect(throws: APIError.pairingRefused("The Mac at mini doesn't take pairing links. Update Relay there, then make a new link.")) {
        try await APIClient.redeem(link, device: "MacBook", transport: older)
    }
}

@Test func browsingAFolderOnTheHostAsksForItByPath() async throws {
    let transport = MockTransport()
    await transport.on("GET /v1/projects") { _, _ in
        (200, #"{"root": "/Users/x/Code", "parent": "/Users/x", "projects": [{"name": "app", "path": "/Users/x/Code/app"}]}"#)
    }
    let client = APIClient(baseURL: mini, token: "t", transport: transport)
    let list = try await client.projects(path: "/Users/x/Code")
    #expect(list.parent == "/Users/x")
    let sent = try #require(await transport.requests(to: "GET /v1/projects").first)
    #expect(sent.url?.query == "path=/Users/x/Code")
}

// MARK: Naming the Mac

@Test @MainActor func theFootAndTheAdviceNameTheMacFromTheList() {
    let store = HostStore(client: APIClient(baseURL: mini, token: "t", transport: MockTransport()))
    store.load(HostState(plans: [], lastSeq: 1, host: HostInfo(version: "1", claudeVersion: "2.1.332"),
                         claude: ClaudeStatus(version: "2.1.332")))
    store.handle(.open)
    #expect(store.footLine(at: .now).text == "Mini connected · Claude Code 2.1.332")
    #expect(store.footLine(at: .now, name: "Studio").text == "Studio · Claude Code 2.1.332")
    store.handle(.dropped(.silent, retryIn: .zero, failures: 3))
    store.hostLabel = "Studio"
    #expect(store.footLine(at: .now, name: "Studio").text == "Studio not connected")
    #expect(store.connectionAdvice == "Check that Studio is awake and on your tailnet. Relay for Mac keeps trying.")
    #expect(store.waitReason == "Not connected to Studio.")
}

// MARK: Asking first

@Test func approvalsAreBypassUnlessTheHostSaysAsk() throws {
    let ask = try JSONDecoder().decode(HostSettings.self, from: Data(#"{"keepAwake": true, "approvals": "ask"}"#.utf8))
    #expect(ask == HostSettings(keepAwake: true, approvals: .ask))
    // A host from before approvals ran every chat in bypass.
    let older = try JSONDecoder().decode(HostSettings.self, from: Data(#"{"keepAwake": false}"#.utf8))
    #expect(older.approvals == .bypass)
}

@Test @MainActor func changingApprovalsShowsAtOnceAndSendsTheMode() async throws {
    let transport = MockTransport()
    await transport.on("POST /v1/settings") { request, _ in
        body(of: request)["approvals"] == .string("ask") ? (200, #"{"settings": {"keepAwake": true, "approvals": "ask"}}"#)
            : (400, #"{"error": "approvals is one of: bypass, ask."}"#)
    }
    let store = HostStore(client: APIClient(baseURL: mini, token: "t", transport: transport))
    store.load(HostState(plans: [], lastSeq: 1, settings: HostSettings(keepAwake: true)))
    try await store.setApprovals(.ask)
    #expect(store.settings == HostSettings(keepAwake: true, approvals: .ask))
    await #expect(throws: APIError.self) { try await store.setApprovals(HostSettings.Approvals(rawValue: "auto")) }
    #expect(store.settings?.approvals == .ask)
}
