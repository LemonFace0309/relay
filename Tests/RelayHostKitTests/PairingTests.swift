import Foundation
import Testing
@testable import RelayHostKit

private let mini = URL(string: "https://charless-mac-mini-m6.tailnet.ts.net")!
private let paired = HostLink(url: mini, token: "macbook-token", source: .paired)
private let local = URL(string: "http://127.0.0.1:7788")!
private let mock = ["RELAY_FOR_MAC_HOST": "http://127.0.0.1:7799", "RELAY_FOR_MAC_TOKEN": "mock-token"]
private let fromMock = HostLink(url: URL(string: "http://127.0.0.1:7799")!, token: "mock-token", source: .environment)

// MARK: Which host, at launch

@Test func aMacPairedWithTheMiniConnectsToItAsBefore() {
    #expect(PairingPolicy.link(environment: [:], paired: paired, localToken: nil) == paired)
    // Its pairing comes before a token file, should it have one.
    #expect(PairingPolicy.link(environment: [:], paired: paired, localToken: "local-token") == paired)
}

@Test func theMiniConnectsToItsOwnRelayHostWithTheTokenItKeeps() {
    #expect(PairingPolicy.link(environment: [:], paired: nil, localToken: "local-token")
            == HostLink(url: local, token: "local-token", source: .local))
    #expect(PairingPolicy.localHost == local)
}

@Test func aMacWithNeitherOffersPairing() {
    #expect(PairingPolicy.link(environment: [:], paired: nil, localToken: nil) == nil)
}

@Test func theEnvironmentComesFirst() {
    #expect(PairingPolicy.link(environment: mock, paired: paired, localToken: "local-token") == fromMock)
    #expect(PairingPolicy.link(environment: mock, paired: nil, localToken: nil) == fromMock)
    // It needs both, the host an http(s) address and the token not blank; without them it's as if neither were set.
    #expect(PairingPolicy.link(environment: ["RELAY_FOR_MAC_HOST": "http://127.0.0.1:7799"], paired: paired,
                               localToken: nil) == paired)
    #expect(PairingPolicy.link(environment: ["RELAY_FOR_MAC_HOST": "ftp://127.0.0.1", "RELAY_FOR_MAC_TOKEN": "t"],
                               paired: nil, localToken: "local-token")?.source == .local)
    #expect(PairingPolicy.link(environment: ["RELAY_FOR_MAC_HOST": "http://127.0.0.1:7799", "RELAY_FOR_MAC_TOKEN": " "],
                               paired: nil, localToken: nil) == nil)
}

// MARK: A token the host refuses

@Test func aLocalTokenTheHostRefusesIsReadAgainAndTriedOnce() {
    let refused = HostLink(url: local, token: "old", source: .local)
    let renewed = HostLink(url: local, token: "new", source: .local)
    // Relay Host makes a new token when it loses the file or its device: the file has it.
    #expect(PairingPolicy.afterRefusal(of: refused, retried: false, localToken: "new") == .retry(renewed))
    // Refused again: the pairing screen.
    #expect(PairingPolicy.afterRefusal(of: renewed, retried: true, localToken: "new") == .unpair)
    // Nothing to read it from any more: the pairing screen.
    #expect(PairingPolicy.afterRefusal(of: refused, retried: false, localToken: nil) == .unpair)
}

@Test func aTokenTypedInOrFromTheEnvironmentStaysRefused() {
    #expect(PairingPolicy.afterRefusal(of: paired, retried: false, localToken: "local-token") == .stay)
    #expect(PairingPolicy.afterRefusal(of: fromMock, retried: false, localToken: "local-token") == .stay)
}

// MARK: The token file

@Test func relayHostKeepsTheTokenOfAScreenOnItsMacInItsOwnFolder() {
    #expect(PairingPolicy.localTokenFile(home: URL(fileURLWithPath: "/Users/charlesliu")).path
            == "/Users/charlesliu/Library/Application Support/Claude Relay/host/local-token")
}

@Test func theTokenFileIsReadWholeOrNotAtAll() throws {
    let folder = FileManager.default.temporaryDirectory.appending(path: "RelayHostKitTests-\(UUID().uuidString)")
    try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
    defer { try? FileManager.default.removeItem(at: folder) }
    let file = folder.appending(path: "local-token")

    #expect(PairingPolicy.localToken(in: file) == nil)  // not there
    try "e0d6Fq-4xJ1oQm2bW7cTz9yRkLhVn3aGs5uPiE8DtOw".write(to: file, atomically: true, encoding: .utf8)
    #expect(PairingPolicy.localToken(in: file) == "e0d6Fq-4xJ1oQm2bW7cTz9yRkLhVn3aGs5uPiE8DtOw")
    try "e0d6Fq\n".write(to: file, atomically: true, encoding: .utf8)  // as an editor would leave it
    #expect(PairingPolicy.localToken(in: file) == "e0d6Fq")
    try "".write(to: file, atomically: true, encoding: .utf8)
    #expect(PairingPolicy.localToken(in: file) == nil)
    try "e0d6Fq".write(to: file, atomically: true, encoding: .utf8)
    try FileManager.default.setAttributes([.posixPermissions: 0o000], ofItemAtPath: file.path)
    #expect(PairingPolicy.localToken(in: file) == nil)  // one this user can't read
}

// MARK: Pairing by hand

@Test func pairingAgainForgetsTheTokenOfTheHostPairedBefore() {
    let other = URL(string: "https://charless-mac-studio.tailnet.ts.net")!
    #expect(PairingPolicy.tokenToForget(previous: mini, new: other) == mini)
    // The same host: its token is replaced where it is.
    #expect(PairingPolicy.tokenToForget(previous: mini, new: mini) == nil)
    #expect(PairingPolicy.tokenToForget(previous: nil, new: mini) == nil)
}

// MARK: Following the host

private let quick = EventStream.Configuration(silenceTimeout: .seconds(30), initialBackoff: .zero, maximumBackoff: .zero)

/// What the local-token file holds each time it's read: the next of `tokens`, then the last for good.
@MainActor
private final class TokenFile {
    private var tokens: [String?]
    init(_ tokens: String?...) { self.tokens = tokens }
    func read() -> String? { tokens.count > 1 ? tokens.removeFirst() : tokens.first ?? nil }
}

/// A host whose state answers only these tokens.
private func host(taking tokens: Set<String>) async -> MockTransport {
    let transport = MockTransport()
    await transport.on("GET /v1/state") { request, _ in
        let token = request.value(forHTTPHeaderField: "Authorization")?.replacingOccurrences(of: "Bearer ", with: "")
        return tokens.contains(token ?? "") ? (200, #"{"plans": [], "lastSeq": 1}"#) : (401, #"{"error": "unauthorized"}"#)
    }
    return transport
}

@MainActor
private func connector(_ transport: MockTransport, _ file: TokenFile) -> HostConnector {
    HostConnector(localToken: file.read) { link in
        HostStore(client: APIClient(baseURL: link.url, token: link.token, transport: transport), configuration: quick)
    }
}

private func tokensSent(_ transport: MockTransport) async -> [String?] {
    await transport.requests(to: "GET /v1/state").map { $0.value(forHTTPHeaderField: "Authorization") }
}

@Test @MainActor func aLocalTokenTheHostReplacedIsReadAgainAndConnects() async throws {
    // Relay Host made a new token after the app read the file, as when it lost the file or its device.
    let transport = await host(taking: ["new"])
    let connector = connector(transport, TokenFile("new"))

    connector.connect(HostLink(url: local, token: "old", source: .local))
    try await waitUntil("the new token connects") { connector.store?.isLoaded == true }

    #expect(connector.link == HostLink(url: local, token: "new", source: .local))
    #expect(await tokensSent(transport) == ["Bearer old", "Bearer new"])
}

@Test @MainActor func aLocalTokenRefusedAgainLeavesThePairingScreen() async throws {
    let transport = await host(taking: ["the host's own"])
    let connector = connector(transport, TokenFile("old"))

    connector.connect(HostLink(url: local, token: "old", source: .local))
    try await waitUntil("it gives up") { connector.store == nil }

    #expect(connector.link == nil)
    // The first try and one more, no further.
    #expect(await tokensSent(transport) == ["Bearer old", "Bearer old"])
}

@Test @MainActor func aTokenTypedInThatTheHostRefusesStaysRefused() async throws {
    let transport = await host(taking: ["the host's own"])
    let connector = connector(transport, TokenFile("local-token"))

    connector.connect(paired)
    try await waitUntil("the host refuses it") { connector.store?.connection == .unauthorized }
    try await Task.sleep(for: .milliseconds(50))  // and nothing comes after

    #expect(connector.link == paired)
    #expect(connector.store?.connection == .unauthorized)  // with Pair again… beside it
    #expect(await tokensSent(transport) == ["Bearer macbook-token"])
}

@Test @MainActor func aRetryTheHostTookIsReadAgainTooWhenItsTokenIsReplacedLater() async throws {
    let transport = await host(taking: ["new", "newer"])
    // Taken, its stream opens, then breaks; the host refuses the token when it comes back.
    await transport.queueStream(.chunks([], finish: true))
    await transport.queueStream(.failure(APIError.unauthorized))
    let connector = connector(transport, TokenFile("new", "newer"))

    connector.connect(HostLink(url: local, token: "old", source: .local))
    try await waitUntil("the newer token connects") { connector.link?.token == "newer" && connector.store?.isLoaded == true }

    #expect(await tokensSent(transport) == ["Bearer old", "Bearer new", "Bearer newer"])
}

@Test @MainActor func disconnectingLeavesNoHost() async throws {
    let transport = await host(taking: ["macbook-token"])
    let connector = connector(transport, TokenFile(nil))
    connector.connect(paired)
    try await waitUntil("it connects") { connector.store?.isLoaded == true }

    connector.disconnect()

    #expect(connector.store == nil)
    #expect(connector.link == nil)
}
