import Foundation
import Network
import os
import Testing
@testable import RelayHostKit

// Tailscale's own resolver, asked for the host's address on the tailnet: the query as it goes out, the answers it
// reads, and TailscaleTransport reaching a host by name through it, over the interface it's bound to. With another
// VPN's DNS answering for the system, the name resolved to that VPN's own address in 198.18.0.0/15, and a connection
// bound to Tailscale's interface went nowhere (the MacBook, 2026-12-06, with Shadowrocket on and Use Tailscale DNS
// off).

private let name = "studio-mac-mini.tail1234.ts.net"

/// `name` as a resolver writes it: each label after its length, then the root's zero.
private func wireName(_ name: String) -> [UInt8] {
    name.split(separator: ".").flatMap { [UInt8($0.utf8.count)] + Array($0.utf8) } + [0]
}

/// An answer to the A query with `id` for `name`: its `addresses`, each record naming `name` in full as Tailscale's
/// resolver does, or through a pointer to the question as most resolvers do; `rcode` 2 is the failure Tailscale's
/// resolver gives for a name it doesn't know.
private func answer(id: UInt16, addresses: [[UInt8]], type: UInt8 = 1, pointers: Bool = false, rcode: UInt8 = 0,
                    response: Bool = true) -> Data {
    var bytes: [UInt8] = [UInt8(id >> 8), UInt8(id & 0xFF), response ? 0x85 : 0x05, 0x80 | rcode, 0, 1,
                          0, UInt8(addresses.count), 0, 0, 0, 0]
    bytes += wireName(name) + [0, type, 0, 1]
    for address in addresses {
        bytes += (pointers ? [0xC0, 0x0C] : wireName(name)) + [0, type, 0, 1, 0, 0, 0, 5, 0, UInt8(address.count)]
        bytes += address
    }
    return Data(bytes)
}

// MARK: The query and its answer

@Test func aQueryAsksForOneNamesAddressAsAResolverExpects() {
    let expected: [UInt8] = [0xBE, 0xEF, 0x01, 0x00, 0, 1, 0, 0, 0, 0, 0, 0] + wireName(name) + [0, 1, 0, 1]
    #expect(MagicDNS.query(name, type: .a, id: 0xBEEF) == Data(expected))
    #expect(MagicDNS.query(name, type: .aaaa, id: 7)?.suffix(4) == Data([0, 28, 0, 1]))
    // A name written with its final dot is the same name.
    #expect(MagicDNS.query(name + ".", type: .a, id: 0xBEEF) == Data(expected))
    // A label longer than a resolver reads, and no name at all, are never asked.
    #expect(MagicDNS.query(String(repeating: "a", count: 64) + ".ts.net", type: .a, id: 1) == nil)
    #expect(MagicDNS.query("", type: .a, id: 1) == nil)
}

@Test func anAnswersAddressesAreReadWhetherItNamesTheHostInFullOrByPointer() {
    let tailnet: [UInt8] = [100, 86, 142, 17]
    #expect(MagicDNS.addresses(in: answer(id: 9, addresses: [tailnet]), id: 9, type: .a) ==
            [.ipv4(IPv4Address("100.86.142.17")!)])
    #expect(MagicDNS.addresses(in: answer(id: 9, addresses: [tailnet, [100, 64, 0, 1]], pointers: true), id: 9,
                               type: .a) == [.ipv4(IPv4Address("100.86.142.17")!), .ipv4(IPv4Address("100.64.0.1")!)])
    let six = Array(IPv6Address("fd7a:115c:a1e0::ab12:cd34")!.rawValue)
    #expect(MagicDNS.addresses(in: answer(id: 3, addresses: [six], type: 28, pointers: true), id: 3, type: .aaaa) ==
            [.ipv6(IPv6Address("fd7a:115c:a1e0::ab12:cd34")!)])
}

@Test func anythingButAnAnswerToTheQueryGivesNoAddress() {
    let tailnet: [UInt8] = [100, 86, 142, 17]
    let good = answer(id: 9, addresses: [tailnet])
    // Another query's answer, a query rather than an answer, and a name the resolver doesn't know.
    #expect(MagicDNS.addresses(in: good, id: 10, type: .a).isEmpty)
    #expect(MagicDNS.addresses(in: answer(id: 9, addresses: [tailnet], response: false), id: 9, type: .a).isEmpty)
    #expect(MagicDNS.addresses(in: answer(id: 9, addresses: [], rcode: 2), id: 9, type: .a).isEmpty)
    // An answer cut short anywhere, and one with nothing in it.
    for length in 0..<good.count {
        #expect(MagicDNS.addresses(in: good.prefix(length), id: 9, type: .a).isEmpty, "the first \(length) bytes")
    }
    // A record of another type, or of the right type but the wrong length, isn't an address of the type asked for.
    #expect(MagicDNS.addresses(in: answer(id: 9, addresses: [Array(repeating: 0, count: 16)], type: 28), id: 9,
                               type: .a).isEmpty)
    #expect(MagicDNS.addresses(in: answer(id: 9, addresses: [[100, 86, 142]]), id: 9, type: .a).isEmpty)
    // A pointer that points nowhere it could.
    var looped = Array(answer(id: 9, addresses: [tailnet], pointers: true))
    looped[12 + wireName(name).count + 4 + 1] = 0xFF
    #expect(MagicDNS.addresses(in: Data(looped), id: 9, type: .a).isEmpty)
}

// MARK: Asking over the interface

@Test func theResolverIsAskedOverTheInterfaceAndItsAddressComesBack() async throws {
    let resolver = try await LoopbackResolver.start(answering: IPv4Address("100.86.142.17")!)
    defer { resolver.stop() }
    let loopback = try #require(await NWChannel.interface(named: "lo0"))

    let address = await MagicDNS.address(of: name, through: loopback, resolver: resolver.endpoint, wait: 2)

    #expect(address == .ipv4(IPv4Address("100.86.142.17")!))
    #expect(resolver.queries.count == 1)
    #expect(resolver.queries.first?.dropFirst(12) == Data(wireName(name) + [0, 1, 0, 1]))
}

@Test func aNameTheResolverDoesntKnowIsAskedAgainForIPv6ThenLeftToTheSystem() async throws {
    let resolver = try await LoopbackResolver.start(answering: nil)
    defer { resolver.stop() }
    let loopback = try #require(await NWChannel.interface(named: "lo0"))

    #expect(await MagicDNS.address(of: name, through: loopback, resolver: resolver.endpoint, wait: 2) == nil)
    #expect(resolver.queries.map { $0.suffix(4) } == [Data([0, 1, 0, 1]), Data([0, 28, 0, 1])])
}

@Test func aResolverThatIsntThereOrNeverAnswersIsWaitedForOnlyBriefly() async throws {
    let silent = try await LoopbackResolver.start(answering: nil, answers: false)
    defer { silent.stop() }
    let gone = try await LoopbackResolver.start(answering: nil)
    let goneEndpoint = gone.endpoint
    gone.stop()
    let loopback = try #require(await NWChannel.interface(named: "lo0"))
    let started = ContinuousClock.now

    #expect(await MagicDNS.address(of: name, through: loopback, resolver: silent.endpoint, wait: 0.3) == nil)
    #expect(await MagicDNS.address(of: name, through: loopback, resolver: goneEndpoint, wait: 0.3) == nil)

    #expect(ContinuousClock.now - started < .seconds(2))
    // One query each: a resolver that doesn't answer isn't asked for IPv6 as well.
    #expect(silent.queries.count == 1)
}

@Test func anAddressIsNeverLookedUp() async throws {
    let resolver = try await LoopbackResolver.start(answering: IPv4Address("100.86.142.17")!)
    defer { resolver.stop() }
    let loopback = try #require(await NWChannel.interface(named: "lo0"))

    for address in ["127.0.0.1", "100.79.12.34", "fd7a:115c:a1e0::ab12:cd34", "[fd7a:115c:a1e0::ab12:cd34]"] {
        #expect(await MagicDNS.address(of: address, through: loopback, resolver: resolver.endpoint, wait: 2) == nil,
                "\(address)")
    }
    #expect(resolver.queries.isEmpty)
}

// MARK: TailscaleTransport, by name

@Test func aHostIsReachedByNameAtTheAddressTailscalesResolverGives() async throws {
    let resolver = try await LoopbackResolver.start(answering: IPv4Address("127.0.0.1")!)
    defer { resolver.stop() }
    let server = try await LoopbackServer.start { _ in .init(pieces: ["HTTP/1.1 204 No Content\r\n\r\n"]) }
    defer { server.stop() }
    let transport = TailscaleTransport(interface: "lo0", allowsPlainHTTP: true, resolver: resolver.endpoint)
    let url = try #require(URL(string: "http://\(name):\(server.port)/v1/state"))

    let (_, response) = try await transport.send(URLRequest(url: url, timeoutInterval: 5))

    #expect(response.statusCode == 204)
    #expect(resolver.queries.count == 1)
    // The request still names the host, as its certificate does.
    #expect(server.requests.first?.hasPrefix("GET /v1/state HTTP/1.1\r\nHost: \(name):\(server.port)\r\n") == true)
}

@Test func aNameTailscalesResolverCantGiveIsLeftToTheSystemsResolver() async throws {
    let gone = try await LoopbackResolver.start(answering: nil)
    let goneEndpoint = gone.endpoint
    gone.stop()
    let server = try await LoopbackServer.start { _ in .init(pieces: ["HTTP/1.1 204 No Content\r\n\r\n"]) }
    defer { server.stop() }
    let transport = TailscaleTransport(interface: "lo0", allowsPlainHTTP: true, resolver: goneEndpoint)
    let url = try #require(URL(string: "http://localhost:\(server.port)/v1/state"))

    #expect(try await transport.send(URLRequest(url: url, timeoutInterval: 5)).1.statusCode == 204)
}

// MARK: A resolver on loopback

/// A resolver on 127.0.0.1 that answers each A query with `address`, and every other query, or every query when it
/// has no address, with the failure Tailscale's resolver gives a name it doesn't know; or, with `answers` false,
/// reads queries and never answers.
private final class LoopbackResolver: Sendable {
    private let listener: NWListener
    private let state: OSAllocatedUnfairLock<(queries: [Data], connections: [NWConnection])>
    let port: UInt16
    private static let queue = DispatchQueue(label: "LoopbackResolver")

    private init(listener: NWListener, port: UInt16,
                 state: OSAllocatedUnfairLock<(queries: [Data], connections: [NWConnection])>) {
        self.listener = listener
        self.port = port
        self.state = state
    }

    var endpoint: NWEndpoint { .hostPort(host: "127.0.0.1", port: NWEndpoint.Port(rawValue: port)!) }

    /// Every query read so far, as it came.
    var queries: [Data] { state.withLock { $0.queries } }

    static func start(answering address: IPv4Address?, answers: Bool = true) async throws -> LoopbackResolver {
        let parameters = NWParameters.udp
        parameters.requiredLocalEndpoint = .hostPort(host: "127.0.0.1", port: .any)
        let listener = try NWListener(using: parameters)
        let state = OSAllocatedUnfairLock(initialState: (queries: [Data](), connections: [NWConnection]()))
        listener.newConnectionHandler = { connection in
            state.withLock { $0.connections.append(connection) }
            connection.start(queue: queue)
            @Sendable func next() {
                connection.receiveMessage { data, _, _, error in
                    guard let data, error == nil else { return }
                    state.withLock { $0.queries.append(data) }
                    if answers {
                        connection.send(content: reply(to: data, with: address), completion: .idempotent)
                    }
                    next()
                }
            }
            next()
        }
        try await withCheckedThrowingContinuation { (continuation: CheckedContinuation<Void, any Error>) in
            let pending = OSAllocatedUnfairLock<CheckedContinuation<Void, any Error>?>(initialState: continuation)
            listener.stateUpdateHandler = { listenerState in
                switch listenerState {
                case .ready: pending.withLock { $0.take() }?.resume()
                case .failed(let error): pending.withLock { $0.take() }?.resume(throwing: error)
                default: break
                }
            }
            listener.start(queue: queue)
        }
        guard let port = listener.port?.rawValue else { throw URLError(.cannotConnectToHost) }
        return LoopbackResolver(listener: listener, port: port, state: state)
    }

    func stop() {
        listener.cancel()
        for connection in state.withLock({ $0.connections }) { connection.cancel() }
    }

    /// The answer to `query`: its ID and question, then `address` for an A query, or the failure.
    private static func reply(to query: Data, with address: IPv4Address?) -> Data {
        let bytes = Array(query)
        let isA = bytes.suffix(4) == [0, 1, 0, 1]
        let answering = isA ? address : nil
        var reply = Array(bytes.prefix(2)) + [0x85, answering == nil ? 0x82 : 0x80, 0, 1, 0, answering == nil ? 0 : 1,
                                              0, 0, 0, 0]
        reply += bytes.dropFirst(12)
        if let answering { reply += [0xC0, 0x0C, 0, 1, 0, 1, 0, 0, 0, 5, 0, 4] + Array(answering.rawValue) }
        return Data(reply)
    }
}
