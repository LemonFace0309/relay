import Foundation
import Testing
@testable import RelayHostKit

// A stream with a byte order mark, CRLF, LF and CR line endings, comments, an unknown field,
// multi-line data, a data line without a colon and a multi-byte character.
private let wire = "\u{FEFF}id: 41\n" +
    ": welcome\r\n" +
    "retry: 1000\n" +
    "event: notice\n" +
    "data: {\"a\":\n" +
    "data: 1}\n" +
    "\n" +
    ": ping\n" +
    "\n" +
    "id: 42\r\n" +
    "event: tool.started\r\n" +
    "data:no-space\r\n" +
    "\r\n" +
    "data: café ☕️\r" +
    "\r" +
    "id: 43\n" +
    "event: x\n" +
    "data\n" +
    "\n" +
    "data: never dispatched, the stream ends first"

private let expected = [
    SSEMessage(event: "notice", data: "{\"a\":\n1}", lastEventID: "41"),
    SSEMessage(event: "tool.started", data: "no-space", lastEventID: "42"),
    SSEMessage(event: "message", data: "café ☕️", lastEventID: "42"),
    SSEMessage(event: "x", data: "", lastEventID: "43")
]

private func parse(_ chunks: [ArraySlice<UInt8>]) -> [SSEMessage] {
    var parser = SSEParser()
    return chunks.flatMap { parser.feed($0) }
}

@Test func sseParserHandlesSplitChunksAndComments() {
    let bytes = Array(wire.utf8)
    #expect(parse([bytes[...]]) == expected)
    // One byte at a time splits every CRLF pair and every multi-byte character.
    #expect(parse(bytes.indices.map { bytes[$0...$0] }) == expected)
    // Every single split point.
    for split in bytes.indices.dropFirst() {
        let messages = parse([bytes[..<split], bytes[split...]])
        #expect(messages == expected, "split at byte \(split)")
    }
}

@Test func sseParserKeepsTheLastEventIDAcrossMessages() {
    var parser = SSEParser(lastEventID: "7")
    #expect(parser.feed(Array("data: a\n\n".utf8)) == [SSEMessage(event: "message", data: "a", lastEventID: "7")])
    _ = parser.feed(Array("id: 8\n: only an id, no data\n\n".utf8))
    #expect(parser.lastEventID == "8")
}

// MARK: The stream

private let base = URL(string: "http://127.0.0.1:7788")!
private let quick = EventStream.Configuration(silenceTimeout: .seconds(30), initialBackoff: .zero, maximumBackoff: .zero)

/// Reads updates until `stop` says so, or until a generous deadline passes.
private func collect(_ stream: EventStream, after lastEventID: String?,
                     until stop: @escaping @Sendable ([EventStream.Update]) -> Bool) async -> [EventStream.Update] {
    await withTaskGroup(of: [EventStream.Update]?.self) { group in
        group.addTask {
            var updates: [EventStream.Update] = []
            for await update in stream.updates(after: lastEventID) {
                updates.append(update)
                if stop(updates) { break }
            }
            return updates
        }
        group.addTask {
            try? await Task.sleep(for: .seconds(5))
            return nil
        }
        let first = await group.next() ?? nil
        group.cancelAll()
        return first ?? []
    }
}

private func opens(_ updates: [EventStream.Update]) -> Int {
    updates.filter { if case .open = $0 { true } else { false } }.count
}

@Test func reconnectSendsLastEventID() async throws {
    let transport = MockTransport()
    await transport.queueStream(.chunks([
        sseEvent(6, type: "notice", data: #"{"text": "One", "level": "info"}"#),
        // The event is split across two network chunks.
        String(sseEvent(7, type: "notice", data: #"{"text": "Two", "level": "info"}"#).prefix(20)),
        String(sseEvent(7, type: "notice", data: #"{"text": "Two", "level": "info"}"#).dropFirst(20)),
        ": ping\n\n"
    ], finish: true))
    let stream = EventStream(client: APIClient(baseURL: base, token: "secret", transport: transport), configuration: quick)

    let updates = await collect(stream, after: "5") { opens($0) == 2 }

    let events = updates.compactMap { if case .event(let event) = $0 { event.seq } else { nil } }
    #expect(events == [6, 7])
    let requests = await transport.streamRequests
    #expect(requests.count == 2)
    #expect(requests.map { $0.value(forHTTPHeaderField: "Last-Event-ID") } == ["5", "7"])
    #expect(requests.allSatisfy { $0.value(forHTTPHeaderField: "Authorization") == "Bearer secret" })
    #expect(requests.first?.url?.path == "/v1/events")
}

@Test func aFailedConnectionBacksOffAndRetriesFromTheSameID() async throws {
    let transport = MockTransport()
    await transport.queueStream(.failure(URLError(.notConnectedToInternet)))
    await transport.queueStream(.failure(APIError.http(status: 502, message: nil)))
    let stream = EventStream(client: APIClient(baseURL: base, token: "secret", transport: transport), configuration: quick)

    let updates = await collect(stream, after: "9") { opens($0) == 1 }

    let failures = updates.compactMap { if case .dropped(_, _, let failures) = $0 { failures } else { nil } }
    #expect(failures == [1, 2])
    let requests = await transport.streamRequests
    #expect(requests.map { $0.value(forHTTPHeaderField: "Last-Event-ID") } == ["9", "9", "9"])
}

@Test func aSilentConnectionIsTreatedAsDead() async throws {
    let transport = MockTransport()
    // The first connection opens and then says nothing, not even a ping.
    await transport.queueStream(.chunks([sseEvent(3, type: "notice", data: #"{"text": "Hi", "level": "info"}"#)], finish: false))
    let configuration = EventStream.Configuration(silenceTimeout: .milliseconds(150), initialBackoff: .zero, maximumBackoff: .zero)
    let stream = EventStream(client: APIClient(baseURL: base, token: "secret", transport: transport), configuration: configuration)

    let started = ContinuousClock.now
    let updates = await collect(stream, after: nil) { opens($0) == 2 }

    #expect(ContinuousClock.now - started >= .milliseconds(150))
    let reasons = updates.compactMap { if case .dropped(let reason, _, _) = $0 { reason } else { nil } }
    #expect(reasons == [.silent])
    let requests = await transport.streamRequests
    #expect(requests.map { $0.value(forHTTPHeaderField: "Last-Event-ID") } == [nil, "3"])
}

@Test func anUnauthorizedStreamStops() async throws {
    let transport = MockTransport()
    await transport.queueStream(.failure(APIError.unauthorized))
    let stream = EventStream(client: APIClient(baseURL: base, token: "wrong", transport: transport), configuration: quick)

    let updates = await collect(stream, after: nil) { _ in false }

    #expect(updates.last == .unauthorized)
    #expect(await transport.streamRequests.count == 1)
}

@Test func backoffDoublesUpToItsCap() {
    let configuration = EventStream.Configuration(initialBackoff: .seconds(1), maximumBackoff: .seconds(30))
    #expect((1...7).map { configuration.delay(afterFailures: $0) } ==
            [.seconds(1), .seconds(2), .seconds(4), .seconds(8), .seconds(16), .seconds(30), .seconds(30)])
    #expect(configuration.delay(afterFailures: 400) == .seconds(30))
}
