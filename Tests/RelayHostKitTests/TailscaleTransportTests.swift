import Foundation
import Network
import os
import Testing
@testable import RelayHostKit

// TailscaleTransport for real, on Network.framework: a request and an event stream through a server on 127.0.0.1,
// each connection bound to lo0, the interface that holds that address, as the app binds its connections to the one
// that holds this Mac's Tailscale address. Plain TCP, which only these tests turn on; the app's connections are TLS.

/// Connections bound to loopback, over plain TCP.
private let loopback = TailscaleTransport(interface: "lo0", allowsPlainHTTP: true)
private let stateJSON = #"{"plans": [], "folders": [], "claude": null, "lastSeq": 12, "host": null}"#
private let transferJSON = #"{"transfer": {"id": "t1", "target": "b", "phase": "started"}}"#
/// Reconnects after a moment, so a transport that fails at once can't flood the stream with retries.
private let quick = EventStream.Configuration(silenceTimeout: .seconds(30), initialBackoff: .milliseconds(50),
                                              maximumBackoff: .milliseconds(50))

/// `text` as one chunk of a chunked body.
private func chunk(_ text: String) -> String {
    "\(String(text.utf8.count, radix: 16))\r\n\(text)\r\n"
}

@Test func aRequestGoesOverTheBoundConnectionAndBack() async throws {
    let server = try await LoopbackServer.start { request in
        if request.hasPrefix("GET /v1/state ") {
            return .init(pieces: ["HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n",
                                  "Content-Length: \(stateJSON.utf8.count)\r\n\r\n", stateJSON])
        }
        return .init(pieces: ["HTTP/1.1 202 Accepted\r\nContent-Type: application/json\r\n" +
                              "Content-Length: \(transferJSON.utf8.count)\r\n\r\n\(transferJSON)"])
    }
    defer { server.stop() }
    let client = APIClient(baseURL: server.url, token: "device-token", transport: loopback)

    let state = try await client.state()
    let transfer = try await client.transfer(to: "b")

    #expect(state.lastSeq == 12)
    #expect(transfer.target == "b")
    let requests = server.requests
    #expect(requests.count == 2)
    #expect(requests.first?.hasPrefix("GET /v1/state HTTP/1.1\r\nHost: 127.0.0.1:\(server.port)\r\n" +
                                      "Accept: application/json\r\nAuthorization: Bearer device-token\r\n") == true)
    #expect(requests.last?.hasPrefix("POST /v1/transfer HTTP/1.1\r\n") == true)
    #expect(requests.last?.hasSuffix("\r\nContent-Length: 12\r\n\r\n{\"plan\":\"b\"}") == true)
}

@Test func aStreamComesOverTheBoundConnectionALineAtATime() async throws {
    // Chunked, as tailscale serve passes Relay Host's stream on, its lines split across chunks and writes.
    let server = try await LoopbackServer.start { _ in
        .init(pieces: ["HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nTransfer-Encoding: chunked\r\n\r\n",
                       chunk(": ready\n\n"), chunk("id: 6\nev"), chunk("ent: notice\r\ndata"), chunk(": {}\n"),
                       "0\r\n\r\n"])
    }
    defer { server.stop() }
    let client = APIClient(baseURL: server.url, token: "secret", transport: loopback)

    let stream = try await loopback.stream(client.eventsRequest(lastEventID: "5"))
    var chunks: [String] = []
    for try await chunk in stream { chunks.append(String(decoding: chunk, as: UTF8.self)) }

    #expect(chunks == [": ready\n", "\n", "id: 6\n", "event: notice\r", "\n", "data: {}\n"])
    #expect(server.requests.first?.contains("\r\nLast-Event-ID: 5\r\n") == true)
}

@Test func theEventStreamFollowsAHostOverTheBoundConnection() async throws {
    // The first connection carries two events, the second split across writes, then ends. The stream comes back
    // from the last one to a host that answers as Relay Host does itself, its body running until it closes.
    let six = sseEvent(6, type: "notice", data: #"{"text": "One", "level": "info"}"#)
    let seven = sseEvent(7, type: "notice", data: #"{"text": "Two", "level": "info"}"#)
    let server = try await LoopbackServer.start { request in
        if request.contains("\r\nLast-Event-ID: 7\r\n") {
            return .init(pieces: ["HTTP/1.1 200 OK\r\nContent-Type: text/event-stream; charset=utf-8\r\n" +
                                  "Connection: close\r\n\r\n", ": ready\n\n"], holdsOpen: true)
        }
        return .init(pieces: ["HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n" +
                              "Transfer-Encoding: chunked\r\n\r\n",
                              chunk(": ready\n\n" + six), chunk(String(seven.prefix(20))),
                              chunk(String(seven.dropFirst(20))), "0\r\n\r\n"])
    }
    defer { server.stop() }
    let stream = EventStream(client: APIClient(baseURL: server.url, token: "secret", transport: loopback),
                             configuration: quick)

    let updates = await collect(stream, after: "5") { opens($0) == 2 }

    #expect(opens(updates) == 2)
    #expect(updates.compactMap { if case .event(let event) = $0 { event.seq } else { nil } } == [6, 7])
    #expect(updates.contains { if case .dropped(.closed, _, _) = $0 { true } else { false } })
    #expect(server.requests.map { $0.contains("\r\nLast-Event-ID: 5\r\n") } == [true, false])
    #expect(server.requests.map { $0.contains("\r\nLast-Event-ID: 7\r\n") } == [false, true])
}

@Test func aStreamTheHostRefusesThrowsOverTheBoundConnectionToo() async throws {
    let server = try await LoopbackServer.start { _ in
        .init(pieces: ["HTTP/1.1 401 Unauthorized\r\nContent-Type: application/json\r\nContent-Length: 25\r\n" +
                       "Connection: close\r\n\r\n{\"error\": \"unauthorized\"}"])
    }
    defer { server.stop() }
    let client = APIClient(baseURL: server.url, token: "wrong", transport: loopback)

    await #expect(throws: APIError.unauthorized) { try await loopback.stream(client.eventsRequest(lastEventID: nil)) }
    await #expect(throws: APIError.unauthorized) { try await client.state() }
}

@Test func aHostThatNeverAnswersTimesOut() async throws {
    let server = try await LoopbackServer.start { _ in .init(pieces: [], holdsOpen: true) }
    defer { server.stop() }
    let started = ContinuousClock.now

    let error = await #expect(throws: URLError.self) {
        try await loopback.send(URLRequest(url: server.url.appending(path: "v1/state"), timeoutInterval: 0.3))
    }

    #expect(error?.code == .timedOut)
    #expect(error?.localizedDescription == "The request timed out.")
    #expect(ContinuousClock.now - started < .seconds(3))
}

@Test func aConnectionGoesOnlyThroughTheInterfaceItsBoundTo() async throws {
    let server = try await LoopbackServer.start { _ in .init(pieces: ["HTTP/1.1 204 No Content\r\n\r\n"]) }
    defer { server.stop() }
    let request = URLRequest(url: server.url.appending(path: "v1/state"), timeoutInterval: 5)
    #expect(try await loopback.send(request).1.statusCode == 204)

    // An interface that isn't there, as when Tailscale has just gone.
    let gone = await #expect(throws: URLError.self) {
        try await TailscaleTransport(interface: "utun999", allowsPlainHTTP: true).send(request)
    }
    #expect(gone?.code == .cannotConnectToHost)
    // Wi-Fi or Ethernet, which can't reach 127.0.0.1, though loopback is right there.
    if let network = await physicalInterface() {
        let elsewhere = await #expect(throws: URLError.self, "bound to \(network)") {
            try await TailscaleTransport(interface: network, allowsPlainHTTP: true).send(request)
        }
        #expect(elsewhere?.code == .cannotConnectToHost, "bound to \(network)")
    }
    #expect(server.requests.count == 1)
}

@MainActor
@Test func aCancelBeforeOrDuringAConnectionsStartEndsItsWaitAtOnce() async throws {
    // A connection that never says what became of it, as one cancelled before it started need not.
    for cancelledFirst in [true, false] {
        let when = cancelledFirst ? "before" : "during"
        let outcome = OSAllocatedUnfairLock<URLError.Code?>(initialState: nil)
        let attempt = Task.detached {
            if cancelledFirst { withUnsafeCurrentTask { $0?.cancel() } }
            do {
                try await NWChannel.ready(start: { _ in }, cancel: {})
                outcome.withLock { $0 = .unknown }
            } catch {
                outcome.withLock { $0 = (error as? URLError)?.code ?? .unknown }
            }
        }
        if !cancelledFirst {
            try await Task.sleep(for: .milliseconds(50))
            attempt.cancel()
        }

        try await waitUntil("a cancel \(when) the start ends the wait") { outcome.withLock { $0 } != nil }
        #expect(outcome.withLock { $0 } == .cancelled, "cancelled \(when) the start")
    }
}

@Test func plainHTTPIsRefusedUnlessATestAsksForIt() async throws {
    let server = try await LoopbackServer.start { _ in .init(pieces: ["HTTP/1.1 204 No Content\r\n\r\n"]) }
    defer { server.stop() }

    // As App Transport Security refuses it: not to loopback, not to the tailnet, not a request nor a stream.
    let refusing = TailscaleTransport(interface: "lo0")
    for url in [server.url.appending(path: "v1/state"), URL(string: "http://100.71.90.24:7788/v1/state")!,
                URL(string: "http://mini.tailnet.ts.net/v1/state")!] {
        let sent = await #expect(throws: URLError.self, "\(url)") { try await refusing.send(URLRequest(url: url)) }
        #expect(sent?.code == .appTransportSecurityRequiresSecureConnection, "\(url)")
        let streamed = await #expect(throws: URLError.self, "\(url)") { try await refusing.stream(URLRequest(url: url)) }
        #expect(streamed?.code == .appTransportSecurityRequiresSecureConnection, "\(url)")
    }
    #expect(server.requests.isEmpty)

    #expect(try await loopback.send(URLRequest(url: server.url.appending(path: "v1/state"))).1.statusCode == 204)
}

/// This Mac's Wi-Fi or Ethernet interface, such as en0, and not a VPN's tunnel, which could carry anything anywhere;
/// nil with neither up.
private func physicalInterface() async -> String? {
    let monitor = NWPathMonitor()
    let interfaces = await withCheckedContinuation { (continuation: CheckedContinuation<[NWInterface], Never>) in
        let pending = OSAllocatedUnfairLock<CheckedContinuation<[NWInterface], Never>?>(initialState: continuation)
        monitor.pathUpdateHandler = { path in
            pending.withLock { $0.take() }?.resume(returning: path.availableInterfaces)
        }
        monitor.start(queue: DispatchQueue(label: "physicalInterface"))
    }
    monitor.cancel()
    return interfaces.first { $0.type == .wifi || $0.type == .wiredEthernet }?.name
}
