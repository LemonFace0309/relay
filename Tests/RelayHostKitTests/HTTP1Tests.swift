import Foundation
import os
import Testing
@testable import RelayHostKit

// The minimal HTTP/1.1 client under TailscaleTransport: the requests it writes, the responses it reads however their
// bytes arrive, and send and stream over one connection, as URLSessionTransport behaves.

// MARK: Writing a request

@Test func aRequestIsWrittenWithItsHostHeadersAndBody() throws {
    var request = URLRequest(url: URL(string: "https://mini.tailnet.ts.net/v1/transfer")!)
    request.httpMethod = "POST"
    request.setValue("Bearer device-token", forHTTPHeaderField: "Authorization")
    request.setValue("application/json", forHTTPHeaderField: "Accept")
    request.setValue("application/json", forHTTPHeaderField: "Content-Type")
    request.httpBody = Data(#"{"plan":"b"}"#.utf8)

    #expect(String(decoding: try HTTP1.requestBytes(request), as: UTF8.self) ==
            "POST /v1/transfer HTTP/1.1\r\n" +
            "Host: mini.tailnet.ts.net\r\n" +
            "Accept: application/json\r\n" +
            "Authorization: Bearer device-token\r\n" +
            "Content-Type: application/json\r\n" +
            "Connection: close\r\n" +
            "Content-Length: 12\r\n" +
            "\r\n" +
            #"{"plan":"b"}"#)
}

@Test func aRequestKeepsItsPathQueryAndPortAsTheyAre() throws {
    let client = APIClient(baseURL: URL(string: "http://127.0.0.1:7788")!, token: "secret")
    #expect(String(decoding: try HTTP1.requestBytes(client.eventsRequest(lastEventID: "42")), as: UTF8.self) ==
            "GET /v1/events HTTP/1.1\r\n" +
            "Host: 127.0.0.1:7788\r\n" +
            "Accept: text/event-stream\r\n" +
            "Authorization: Bearer secret\r\n" +
            "Cache-Control: no-cache\r\n" +
            "Last-Event-ID: 42\r\n" +
            "Connection: close\r\n" +
            "\r\n")

    // A name percent-encoded in the path, as APIClient removes a folder. 443 is https's own port: Host leaves it
    // out.
    var folder = URL(string: "https://mini.tailnet.ts.net:443")!
    for component in ["v1", "folders", "My App"] { folder.append(component: component) }
    var delete = URLRequest(url: folder)
    delete.httpMethod = "DELETE"
    #expect(String(decoding: try HTTP1.requestBytes(delete), as: UTF8.self) ==
            "DELETE /v1/folders/My%20App HTTP/1.1\r\nHost: mini.tailnet.ts.net\r\n" +
            "Connection: close\r\n\r\n")

    // A query, and an IPv6 address, in brackets in Host.
    let projects = URLRequest(url: URL(string:
        "http://[fd7a:115c:a1e0::3]:7788/v1/projects?path=/Users/someone/My%20App")!)
    #expect(String(decoding: try HTTP1.requestBytes(projects), as: UTF8.self) ==
            "GET /v1/projects?path=/Users/someone/My%20App HTTP/1.1\r\nHost: [fd7a:115c:a1e0::3]:7788\r\n" +
            "Connection: close\r\n\r\n")
}

@Test func aHeaderWithALineBreakIsNeverWritten() {
    // URLRequest drops a value with a line break by itself, but keeps a name with one.
    var request = URLRequest(url: URL(string: "https://mini.tailnet.ts.net/v1/state")!)
    request.setValue("1", forHTTPHeaderField: "X-Relay\r\nX-Injected")
    #expect(throws: URLError.self) { try HTTP1.requestBytes(request) }
}

// MARK: Reading a response

/// What a response's bytes come to.
private struct Response: Equatable {
    var head: HTTP1.ResponseHead?
    var body = Data()
    var ended = false
}

/// Reads `pieces` in turn, then the connection closing after them when `thenClose`.
private func read(_ pieces: [Data], method: String = "GET", thenClose: Bool = false) throws -> Response {
    var parser = HTTP1.ResponseParser(method: method)
    var parts: [HTTP1.ResponseParser.Part] = []
    for piece in pieces { parts += try parser.feed(piece) }
    if thenClose { parts += try parser.finish() }
    var response = Response()
    for part in parts {
        switch part {
        case .head(let head): response.head = head
        case .body(let bytes): response.body.append(bytes)
        case .end: response.ended = true
        }
    }
    return response
}

private func read(_ text: String, method: String = "GET", thenClose: Bool = false) throws -> Response {
    try read([Data(text.utf8)], method: method, thenClose: thenClose)
}

/// `wire` whole, a byte at a time, and split in two at every point: the second half a slice, as Data hands one out.
private func everySplit(of wire: String) -> [[Data]] {
    let bytes = Data(wire.utf8)
    return [[bytes], bytes.map { Data([$0]) }] + (1..<bytes.count).map { [bytes.prefix($0), bytes.dropFirst($0)] }
}

@Test func aBodyIsReadByItsContentLengthHoweverItArrives() throws {
    let wire = "HTTP/1.1 200 OK\r\n" +
        "Content-Type: application/json; charset=utf-8\r\n" +
        "Content-Length: 11\r\n" +
        "Cache-Control: no-store\r\n" +
        "\r\n" +
        #"{"ok":true}"#
    let expected = Response(head: HTTP1.ResponseHead(status: 200, headers: [
        "Content-Type": "application/json; charset=utf-8", "Content-Length": "11", "Cache-Control": "no-store"
    ]), body: Data(#"{"ok":true}"#.utf8), ended: true)
    for pieces in everySplit(of: wire) {
        #expect(try read(pieces) == expected, "in pieces of \(pieces.map(\.count))")
    }
    // The response ends with its length: anything after it isn't the body.
    #expect(try read("HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok, and more").body == Data("ok".utf8))
}

@Test func aChunkedBodyIsReadWithItsExtensionsAndTrailerHoweverItArrives() throws {
    let wire = "HTTP/1.1 200 OK\r\n" +
        "Content-Type: text/event-stream\r\n" +
        "Transfer-Encoding: chunked\r\n" +
        "\r\n" +
        "9;name=value\r\n" +
        ": ready\n\n\r\n" +
        "1A\r\n" +
        "abcdefghijklmnopqrstuvwxyz\r\n" +
        "b ; quoted=\"a;b\"\r\n" +
        "hello world\r\n" +
        "0;last\r\n" +
        "Expires: never\r\n" +
        "\r\n"
    let expected = Response(head: HTTP1.ResponseHead(status: 200, headers: [
        "Content-Type": "text/event-stream", "Transfer-Encoding": "chunked"
    ]), body: Data(": ready\n\nabcdefghijklmnopqrstuvwxyzhello world".utf8), ended: true)
    for pieces in everySplit(of: wire) {
        #expect(try read(pieces) == expected, "in pieces of \(pieces.map(\.count))")
    }
}

@Test func aBodyWithNeitherLengthNorChunksRunsUntilTheHostCloses() throws {
    // As Relay Host sends its event stream itself.
    let wire = "HTTP/1.1 200 OK\r\n" +
        "Content-Type: text/event-stream; charset=utf-8\r\n" +
        "Connection: close\r\n" +
        "\r\n" +
        ": ready\n\nid: 6\ndata: {}\n\n"
    for pieces in everySplit(of: wire) {
        let open = try read(pieces)
        #expect(open.head?.status == 200)
        #expect(open.body == Data(": ready\n\nid: 6\ndata: {}\n\n".utf8))
        #expect(!open.ended)
        #expect(try read(pieces, thenClose: true).ended)
    }
}

@Test func someResponsesHaveNoBody() throws {
    #expect(try read("HTTP/1.1 204 No Content\r\n\r\n").ended)
    #expect(try read("HTTP/1.1 304 Not Modified\r\nContent-Length: 10\r\n\r\n").ended)
    #expect(try read("HTTP/1.1 200 OK\r\nContent-Length: 10\r\n\r\n", method: "HEAD").ended)
    #expect(try read("HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n") ==
            Response(head: HTTP1.ResponseHead(status: 200, headers: ["Content-Length": "0"]), ended: true))
    // An interim answer, such as 100 Continue, comes before the real one.
    let continued = try read("HTTP/1.1 100 Continue\r\n\r\nHTTP/1.1 201 Created\r\nContent-Length: 2\r\n\r\nok")
    #expect(continued == Response(head: HTTP1.ResponseHead(status: 201, headers: ["Content-Length": "2"]),
                                  body: Data("ok".utf8), ended: true))
}

@Test func headersAreFoundWhateverTheirCaseAndRepeatsAreJoined() throws {
    let head = try #require(try read("HTTP/1.1 401 Unauthorized\r\nWWW-Authenticate: Bearer\r\nVary: Accept\r\n" +
                                     "vary: Origin\r\nContent-Length:0\r\n\r\n").head)
    #expect(head.status == 401)
    #expect(head.value("www-authenticate") == "Bearer")
    #expect(head.value("VARY") == "Accept, Origin")
    #expect(head.value("content-length") == "0")
    #expect(head.value("Location") == nil)
}

@Test func aResponseCutShortIsALostConnection() {
    for wire in ["", "HTTP/1.1 200 OK\r\nContent-Len", "HTTP/1.1 200 OK\r\nContent-Length: 10\r\n\r\nshort",
                 "HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n9\r\n: rea",
                 "HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n9\r\n: ready\n\n\r\n0\r\n"] {
        let error = #expect(throws: URLError.self, "\(wire.debugDescription)") {
            try read(wire, thenClose: true)
        }
        #expect(error?.code == .networkConnectionLost, "\(wire.debugDescription)")
    }
}

@Test func anAnswerThatIsntHTTPIsRefused() {
    for wire in ["SSH-2.0-OpenSSH_9.9\r\n\r\n", "HTTP/1.1 2000 OK\r\n\r\n", "HTTP/1.1 200 OK\r\nNo colon here\r\n\r\n",
                 "HTTP/1.1 200 OK\r\nContent-Length: ten\r\n\r\n",
                 "HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\nzz\r\n"] {
        #expect(throws: APIError.invalidResponse, "\(wire.debugDescription)") { try read(wire) }
    }
}

@Test func aStreamIsCutAtEachLineEndAndEvery16KB() {
    var chunker = HTTP1.LineChunker()
    #expect(chunker.add(Data(": ready\n\nid: 6\nda".utf8)) == [": ready\n", "\n", "id: 6\n"].map { Data($0.utf8) })
    #expect(chunker.add(Data("ta: x\r\n".utf8)) == ["data: x\r", "\n"].map { Data($0.utf8) })
    #expect(chunker.add(Data(repeating: 0x61, count: 40_000)).map(\.count) == [16_384, 16_384])
    #expect(chunker.rest()?.count == 40_000 - 2 * 16_384)
    #expect(chunker.rest() == nil)
}

// MARK: Send and stream over a connection

/// A connection whose host answers with scripted pieces and then closes its side, or holds it open and says nothing.
private final class ScriptedChannel: ByteChannel {
    private struct State {
        var pieces: [Data]
        var written = Data()
        var closed = false
    }

    private let state: OSAllocatedUnfairLock<State>
    private let holdsOpen: Bool

    init(_ pieces: [String], holdsOpen: Bool = false) {
        state = OSAllocatedUnfairLock(initialState: State(pieces: pieces.map { Data($0.utf8) }))
        self.holdsOpen = holdsOpen
    }

    var written: String { state.withLock { String(decoding: $0.written, as: UTF8.self) } }
    var isClosed: Bool { state.withLock { $0.closed } }

    func write(_ data: Data) async throws {
        try state.withLock { state in
            guard !state.closed else { throw URLError(.networkConnectionLost) }
            state.written.append(data)
        }
    }

    func read() async throws -> Data? {
        while true {
            let next = try state.withLock { state -> Data? in
                guard !state.closed else { throw URLError(.cancelled) }
                return state.pieces.isEmpty ? nil : state.pieces.removeFirst()
            }
            if let next { return next }
            guard holdsOpen else { return nil }
            try await Task.sleep(for: .milliseconds(5))
        }
    }

    func close() {
        state.withLock { $0.closed = true }
    }
}

private let stateURL = URL(string: "https://mini.tailnet.ts.net/v1/state")!
private let eventsURL = URL(string: "https://mini.tailnet.ts.net/v1/events")!
private let chunkedHead = "HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nTransfer-Encoding: chunked\r\n\r\n"

/// Every chunk a stream hands over until it finishes.
private func chunks(of stream: AsyncThrowingStream<Data, any Error>) async throws -> [String] {
    var chunks: [String] = []
    for try await chunk in stream { chunks.append(String(decoding: chunk, as: UTF8.self)) }
    return chunks
}

@Test func sendWritesTheRequestAndReadsItsWholeResponse() async throws {
    let channel = ScriptedChannel(["HTTP/1.1 409 Conflict\r\nContent-Type: appli",
                                   "cation/json\r\nContent-Length: 34\r\n\r\n{\"error\": ",
                                   "\"Plan B is signed out.\"}"])
    var request = URLRequest(url: stateURL)
    request.setValue("Bearer device-token", forHTTPHeaderField: "Authorization")

    let (data, response) = try await HTTP1.send(request, over: channel)

    // Any status comes back, as from URLSession: APIClient reads it.
    #expect(response.statusCode == 409)
    #expect(response.url == stateURL)
    #expect(response.value(forHTTPHeaderField: "content-type") == "application/json")
    #expect(String(decoding: data, as: UTF8.self) == #"{"error": "Plan B is signed out."}"#)
    #expect(channel.written == String(decoding: try HTTP1.requestBytes(request), as: UTF8.self))
}

@Test func waitingForTheHostTimesOutAsURLSessionDoes() async throws {
    let request = URLRequest(url: stateURL, timeoutInterval: 0.2)
    let started = ContinuousClock.now

    // A host that takes the request and never answers, or stops partway through its answer.
    let silent = await #expect(throws: URLError.self) {
        try await HTTP1.send(request, over: ScriptedChannel([], holdsOpen: true))
    }
    #expect(silent?.code == .timedOut)
    let stalled = await #expect(throws: URLError.self) {
        try await HTTP1.send(request, over: ScriptedChannel(["HTTP/1.1 200 OK\r\nContent-Length: 10\r\n\r\nabc"],
                                                            holdsOpen: true))
    }
    #expect(stalled?.code == .timedOut)
    // A stream waits as long for its status and headers.
    let stream = await #expect(throws: URLError.self) {
        try await HTTP1.stream(URLRequest(url: eventsURL, timeoutInterval: 0.2),
                               over: ScriptedChannel([], holdsOpen: true))
    }
    #expect(stream?.code == .timedOut)

    #expect(ContinuousClock.now - started < .seconds(3))
}

@Test func anAnswerTooBigForTheAPIIsRefused() async throws {
    let request = URLRequest(url: stateURL, timeoutInterval: 0.5)
    let kilobyte = String(repeating: "a", count: 1_024)

    // A length over the limit is refused before its body is read.
    let announced = await #expect(throws: URLError.self) {
        try await HTTP1.send(request, over: ScriptedChannel(["HTTP/1.1 200 OK\r\nContent-Length: 5000000\r\n\r\n"],
                                                            holdsOpen: true))
    }
    #expect(announced?.code == .dataLengthExceedsMaximum)
    #expect(HTTP1.bodyLimit == 4 * 1024 * 1024)

    // A body that grows past it, in chunks or until the host closes.
    for wire in ["HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n400\r\n\(kilobyte)\r\n1\r\na\r\n0\r\n\r\n",
                 "HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n\(kilobyte)a"] {
        let grown = await #expect(throws: URLError.self) {
            try await HTTP1.send(request, over: ScriptedChannel([wire]), bodyLimit: 1_024)
        }
        #expect(grown?.code == .dataLengthExceedsMaximum)
    }

    // Up to the limit is fine.
    let (data, _) = try await HTTP1.send(request, over: ScriptedChannel(["HTTP/1.1 200 OK\r\n" +
                                                                         "Content-Length: 1024\r\n\r\n\(kilobyte)"]),
                                         bodyLimit: 1_024)
    #expect(data.count == 1_024)
}

@Test func aStreamHandsOverEachLineAsItEndsUntilTheHostCloses() async throws {
    // Chunked, as tailscale serve passes Relay Host's stream on: lines split across chunks and reads, CRLF among them.
    let channel = ScriptedChannel([chunkedHead + "9\r\n: ready\n\n\r\n", "8\r\nid: 6\nev\r\n",
                                   "11\r\nent: notice\r\ndata", "\r\n5\r\n: {}\n\r\n0\r\n\r\n"])

    let stream = try await HTTP1.stream(URLRequest(url: eventsURL), over: channel)

    #expect(try await chunks(of: stream) == [": ready\n", "\n", "id: 6\n", "event: notice\r", "\n", "data: {}\n"])
    #expect(channel.isClosed)
}

@Test func aStreamWithoutLineEndsIsCutEvery16KB() async throws {
    // Read until the host closes, as Relay Host sends its stream itself.
    let channel = ScriptedChannel(["HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n",
                                   String(repeating: "a", count: 40_000)])

    let stream = try await HTTP1.stream(URLRequest(url: eventsURL), over: channel)

    #expect(try await chunks(of: stream).map(\.count) == [16_384, 16_384, 7_232])
}

@Test func aStreamCutShortFails() async throws {
    let stream = try await HTTP1.stream(URLRequest(url: eventsURL),
                                        over: ScriptedChannel([chunkedHead + "9\r\n: ready\n\n\r\n9\r\n: rea"]))
    let error = await #expect(throws: URLError.self) { _ = try await chunks(of: stream) }
    #expect(error?.code == .networkConnectionLost)
}

@Test func aStreamTheHostRefusesThrowsAsURLSessionTransportDoes() async throws {
    let refused = ScriptedChannel(["HTTP/1.1 401 Unauthorized\r\nContent-Type: application/json\r\n" +
                                   "Content-Length: 25\r\nConnection: close\r\n\r\n{\"error\": \"unauthorized\"}"])
    await #expect(throws: APIError.unauthorized) { try await HTTP1.stream(URLRequest(url: eventsURL), over: refused) }
    #expect(refused.isClosed)

    let unavailable = ScriptedChannel(["HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n"])
    await #expect(throws: APIError.http(status: 502, message: nil)) {
        try await HTTP1.stream(URLRequest(url: eventsURL), over: unavailable)
    }
    #expect(unavailable.isClosed)
}

@MainActor
@Test func aStreamHasNoIdleTimeoutAndClosesOnceItsReaderStops() async throws {
    let channel = ScriptedChannel([chunkedHead + "9\r\n: ready\n\n\r\n"], holdsOpen: true)
    let stream = try await HTTP1.stream(URLRequest(url: eventsURL, timeoutInterval: 0.1), over: channel)
    let received = OSAllocatedUnfairLock(initialState: [String]())
    let reader = Task {
        for try await chunk in stream { received.withLock { $0.append(String(decoding: chunk, as: UTF8.self)) } }
    }

    try await waitUntil("the first lines arrive") { received.withLock { $0 } == [": ready\n", "\n"] }
    // Silent for four times the request's timeout: EventStream, not the transport, decides when a stream is dead.
    try await Task.sleep(for: .milliseconds(400))
    #expect(!channel.isClosed)

    reader.cancel()
    try await waitUntil("the connection closes") { channel.isClosed }
}
