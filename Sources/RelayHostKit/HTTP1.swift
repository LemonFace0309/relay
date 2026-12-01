import Foundation

/// One connection's bytes, both ways, for an HTTP/1.1 exchange over it.
protocol ByteChannel: Sendable {
    /// Writes all of `data`.
    func write(_ data: Data) async throws
    /// The next bytes to arrive, or nil once the host has closed its side.
    func read() async throws -> Data?
    /// Ends the connection: a read or write under way fails. Closing again does nothing.
    func close()
}

/// A minimal HTTP/1.1 client, for TailscaleTransport: it writes a request on a connection of its own and reads the
/// response, its body framed by Content-Length, in chunks, or running until the host closes.
///
/// Each wait for the host is bounded by the request's timeout, as URLSession bounds a wait for the next bytes, except
/// a stream's body: EventStream decides when a silent stream is dead.
enum HTTP1 {
    // MARK: Writing

    /// The request as it goes on the wire: its method, path and query, Host, its own headers, Content-Length and its
    /// body. It asks the host to close the connection after answering, since every request has one of its own.
    static func requestBytes(_ request: URLRequest) throws -> Data {
        guard let url = request.url, let host = url.host(), !host.isEmpty else { throw URLError.relay(.badURL) }
        let method = request.httpMethod ?? "GET"
        var target = url.path(percentEncoded: true)
        if target.isEmpty { target = "/" }
        if let query = url.query(percentEncoded: true) { target += "?" + query }

        var fields = [("Host", hostField(url, host: host))]
        let ours: Set<String> = ["host", "connection", "content-length", "transfer-encoding"]
        for (name, value) in (request.allHTTPHeaderFields ?? [:]).sorted(by: { $0.key < $1.key })
        where !ours.contains(name.lowercased()) {
            fields.append((name, value))
        }
        fields.append(("Connection", "close"))
        let body = request.httpBody
        if body != nil || ["POST", "PUT", "PATCH"].contains(method) {
            fields.append(("Content-Length", String(body?.count ?? 0)))
        }
        // A line break in a header would end it early, and start one nobody set.
        let broken = fields.contains { name, value in (name + value).contains { $0.isNewline || $0 == "\0" } }
        guard !broken else { throw URLError.relay(.badURL) }

        let head = (["\(method) \(target) HTTP/1.1"] + fields.map { "\($0): \($1)" }).joined(separator: "\r\n")
        return Data((head + "\r\n\r\n").utf8) + (body ?? Data())
    }

    /// The host, in brackets when it's an IPv6 address, and the port when it isn't the scheme's own.
    private static func hostField(_ url: URL, host: String) -> String {
        let name = host.contains(":") ? "[\(host)]" : host
        let schemePort = url.scheme?.lowercased() == "https" ? 443 : 80
        guard let port = url.port, port != schemePort else { return name }
        return "\(name):\(port)"
    }

    // MARK: Reading

    /// A response's status and headers.
    struct ResponseHead: Hashable, Sendable {
        var status: Int
        /// Each name as the host wrote it; a header written twice has its values joined with commas.
        var headers: [String: String]

        /// A header's value, whatever the case of its name.
        func value(_ name: String) -> String? {
            headers.first { $0.key.caseInsensitiveCompare(name) == .orderedSame }?.value
        }
    }

    /// Reads a response from its bytes, split however they arrive.
    struct ResponseParser: Sendable {
        enum Part: Hashable, Sendable {
            case head(ResponseHead)
            /// Some of the body, taken out of its chunks when it came chunked.
            case body(Data)
            /// The whole response has arrived.
            case end
        }

        private enum State: Sendable {
            case head
            case body(remaining: Int)
            case chunkSize
            case chunk(remaining: Int)
            case chunkEnd
            case trailer
            case untilClose
            case done
        }

        /// A head this long is no answer of Relay Host's.
        private static let headLimit = 65_536

        private let isHEAD: Bool
        private var state = State.head
        /// The line being read, in the head, a chunk's size, the line ending a chunk, or the trailer.
        private var line: [UInt8] = []
        private var headLines: [String] = []
        private var headSize = 0
        private let bodyLimit: Int?
        private var bodySize = 0

        /// `method` is the request's: the answer to HEAD has no body. A body longer than `bodyLimit` is refused.
        init(method: String = "GET", bodyLimit: Int? = nil) {
            isHEAD = method.uppercased() == "HEAD"
            self.bodyLimit = bodyLimit
        }

        /// The parts these bytes complete.
        mutating func feed(_ bytes: Data) throws -> [Part] {
            var parts: [Part] = []
            var index = bytes.startIndex
            while index < bytes.endIndex {
                switch state {
                case .body(let remaining):
                    let taken = min(remaining, bytes.endIndex - index)
                    try countBody(taken)
                    parts.append(.body(Data(bytes[index..<index + taken])))
                    index += taken
                    if taken == remaining {
                        state = .done
                        parts.append(.end)
                    } else {
                        state = .body(remaining: remaining - taken)
                    }
                case .chunk(let remaining):
                    let taken = min(remaining, bytes.endIndex - index)
                    try countBody(taken)
                    parts.append(.body(Data(bytes[index..<index + taken])))
                    index += taken
                    state = taken == remaining ? .chunkEnd : .chunk(remaining: remaining - taken)
                case .untilClose:
                    try countBody(bytes.endIndex - index)
                    parts.append(.body(Data(bytes[index...])))
                    index = bytes.endIndex
                case .done:
                    // Anything after the response is no part of it.
                    index = bytes.endIndex
                case .head, .chunkSize, .chunkEnd, .trailer:
                    let byte = bytes[index]
                    index += 1
                    if byte == 0x0A {
                        try endLine(&parts)
                    } else {
                        line.append(byte)
                        if case .head = state { headSize += 1 }
                        guard headSize <= Self.headLimit, line.count <= Self.headLimit else {
                            throw APIError.invalidResponse
                        }
                    }
                }
            }
            return parts
        }

        /// The connection has closed: that ends a body that runs until it does. Anything else unfinished was cut short.
        mutating func finish() throws -> [Part] {
            switch state {
            case .untilClose:
                state = .done
                return [.end]
            case .done:
                return []
            default:
                throw URLError.relay(.networkConnectionLost)
            }
        }

        private mutating func countBody(_ size: Int) throws {
            bodySize += size
            if let bodyLimit, bodySize > bodyLimit { throw URLError.relay(.dataLengthExceedsMaximum) }
        }

        private mutating func endLine(_ parts: inout [Part]) throws {
            if line.last == 0x0D { line.removeLast() }
            let text = String(decoding: line, as: UTF8.self)
            line.removeAll(keepingCapacity: true)
            switch state {
            case .head where text.isEmpty:
                if !headLines.isEmpty { try endHead(&parts) }
            case .head:
                headLines.append(text)
            case .chunkSize:
                // Extensions after a semicolon are allowed, and mean nothing here.
                let size = text.prefix { $0 != ";" }.trimmingCharacters(in: .whitespaces)
                guard let count = Int(size, radix: 16), count >= 0 else { throw APIError.invalidResponse }
                state = count == 0 ? .trailer : .chunk(remaining: count)
            case .chunkEnd:
                guard text.isEmpty else { throw APIError.invalidResponse }
                state = .chunkSize
            case .trailer where text.isEmpty:
                state = .done
                parts.append(.end)
            default:
                break  // a trailer's field, which nothing here needs
            }
        }

        private mutating func endHead(_ parts: inout [Part]) throws {
            let status = try Self.status(in: headLines[0])
            var headers: [String: String] = [:]
            for line in headLines.dropFirst() {
                guard let colon = line.firstIndex(of: ":"), colon != line.startIndex,
                      !line[..<colon].contains(where: \.isWhitespace) else { throw APIError.invalidResponse }
                let name = String(line[..<colon])
                let value = line[line.index(after: colon)...].trimmingCharacters(in: .whitespaces)
                if let known = headers.keys.first(where: { $0.caseInsensitiveCompare(name) == .orderedSame }) {
                    headers[known]! += ", " + value
                } else {
                    headers[name] = value
                }
            }
            headLines.removeAll()
            headSize = 0
            // An interim answer, such as 100 Continue: the real one follows.
            if (100..<200).contains(status) { return }

            let head = ResponseHead(status: status, headers: headers)
            parts.append(.head(head))
            if isHEAD || status == 204 || status == 304 {
                state = .done
            } else if let codings = head.value("Transfer-Encoding") {
                let last = codings.split(separator: ",").last?.trimmingCharacters(in: .whitespaces).lowercased()
                state = last == "chunked" ? .chunkSize : .untilClose
            } else if let length = head.value("Content-Length") {
                // A length sent twice is fine as long as it's the same.
                let lengths = Set(length.split(separator: ",").map { $0.trimmingCharacters(in: .whitespaces) })
                guard lengths.count == 1, let count = lengths.first.flatMap({ Int($0) }), count >= 0 else {
                    throw APIError.invalidResponse
                }
                if let bodyLimit, count > bodyLimit { throw URLError.relay(.dataLengthExceedsMaximum) }
                state = count == 0 ? .done : .body(remaining: count)
            } else {
                state = .untilClose
            }
            if case .done = state { parts.append(.end) }
        }

        /// The status in a status line, such as `HTTP/1.1 200 OK`.
        private static func status(in line: String) throws -> Int {
            let fields = line.split(separator: " ", maxSplits: 2, omittingEmptySubsequences: false)
            guard fields.count >= 2, fields[0].hasPrefix("HTTP/1."), fields[1].count == 3,
                  fields[1].allSatisfy(\.isASCII), let status = Int(fields[1]), (100...999).contains(status) else {
                throw APIError.invalidResponse
            }
            return status
        }
    }

    /// Cuts a stream's bytes into the chunks it hands over: each line as soon as it ends, at CR or LF, and at most
    /// 16 KB at a time, as URLSessionTransport does.
    struct LineChunker: Sendable {
        static let limit = 16_384
        private var chunk = Data()

        /// The chunks these bytes complete.
        mutating func add(_ bytes: Data) -> [Data] {
            var chunks: [Data] = []
            for byte in bytes {
                chunk.append(byte)
                if byte == 0x0A || byte == 0x0D || chunk.count >= Self.limit {
                    chunks.append(chunk)
                    chunk = Data()
                }
            }
            return chunks
        }

        /// What's left once the stream ends, if anything.
        mutating func rest() -> Data? {
            defer { chunk = Data() }
            return chunk.isEmpty ? nil : chunk
        }
    }

    // MARK: Exchanging

    /// The longest body `send` takes: Relay Host's answers are a few kilobytes.
    static let bodyLimit = 4 * 1024 * 1024

    /// Writes `request` and reads its whole response, whatever its status, as URLSession does. A body longer than
    /// `bodyLimit` is refused.
    static func send(_ request: URLRequest, over channel: some ByteChannel,
                     bodyLimit: Int = HTTP1.bodyLimit) async throws -> (Data, HTTPURLResponse) {
        let timeout = request.timeoutInterval
        let bytes = try requestBytes(request)
        try await withTimeout(timeout) { try await channel.write(bytes) }
        var parser = ResponseParser(method: request.httpMethod ?? "GET", bodyLimit: bodyLimit)
        var head: ResponseHead?
        var body = Data()
        while true {
            let parts = if let bytes = try await withTimeout(timeout, { try await channel.read() }) {
                try parser.feed(bytes)
            } else {
                try parser.finish()
            }
            for part in parts {
                switch part {
                case .head(let found):
                    head = found
                case .body(let bytes):
                    body.append(bytes)
                case .end:
                    guard let head, let url = request.url,
                          let response = HTTPURLResponse(url: url, statusCode: head.status, httpVersion: "HTTP/1.1",
                                                         headerFields: head.headers) else {
                        throw APIError.invalidResponse
                    }
                    return (body, response)
                }
            }
        }
    }

    /// Writes `request` and reads its response's status and headers. A 2xx hands its body over as it arrives, a line
    /// at a time, until the host closes; 401 throws `APIError.unauthorized` and any other status `APIError.http`, as
    /// URLSessionTransport does. The connection closes once the stream ends or its reader stops.
    static func stream(_ request: URLRequest,
                       over channel: some ByteChannel) async throws -> AsyncThrowingStream<Data, any Error> {
        let timeout = request.timeoutInterval
        var parser = ResponseParser(method: request.httpMethod ?? "GET")
        var head: ResponseHead?
        // Body bytes that came with the head.
        var early: [ResponseParser.Part] = []
        do {
            let bytes = try requestBytes(request)
            try await withTimeout(timeout) { try await channel.write(bytes) }
            while head == nil {
                let parts = if let bytes = try await withTimeout(timeout, { try await channel.read() }) {
                    try parser.feed(bytes)
                } else {
                    try parser.finish()
                }
                for part in parts {
                    if case .head(let found) = part { head = found } else { early.append(part) }
                }
            }
        } catch {
            channel.close()
            throw error
        }
        guard let head else {
            channel.close()
            throw APIError.invalidResponse
        }
        guard (200..<300).contains(head.status) else {
            channel.close()
            throw head.status == 401 ? APIError.unauthorized : APIError.http(status: head.status, message: nil)
        }

        return AsyncThrowingStream { continuation in
            let reader = Task { [parser, early] in
                var parser = parser
                var chunker = LineChunker()
                do {
                    var parts = early
                    reading: while true {
                        for part in parts {
                            switch part {
                            case .body(let bytes): for chunk in chunker.add(bytes) { continuation.yield(chunk) }
                            case .end: break reading
                            case .head: break
                            }
                        }
                        parts = if let bytes = try await channel.read() {
                            try parser.feed(bytes)
                        } else {
                            try parser.finish()
                        }
                    }
                    if let rest = chunker.rest() { continuation.yield(rest) }
                    channel.close()
                    continuation.finish()
                } catch {
                    channel.close()
                    continuation.finish(throwing: error)
                }
            }
            continuation.onTermination = { _ in
                reader.cancel()
                channel.close()
            }
        }
    }
}

/// `operation`'s result, unless `seconds` pass first: then it's cancelled and this throws `URLError(.timedOut)`, as
/// URLSession does for a request that waits that long for its next bytes.
func withTimeout<T: Sendable>(_ seconds: TimeInterval,
                              _ operation: @escaping @Sendable () async throws -> T) async throws -> T {
    try await withThrowingTaskGroup(of: T.self) { group in
        group.addTask { try await operation() }
        group.addTask {
            // URLSession's default for a request that names no timeout of its own.
            try await Task.sleep(for: .seconds(seconds > 0 ? seconds : 60))
            throw URLError.relay(.timedOut)
        }
        defer { group.cancelAll() }
        guard let result = try await group.next() else { throw CancellationError() }
        return result
    }
}

extension URLError {
    /// The error URLSession gives for `code`, in its words, for a transport of Relay's own.
    static func relay(_ code: Code, underlying: (any Error)? = nil) -> URLError {
        let words: String = switch code {
        case .timedOut: "The request timed out."
        case .cannotConnectToHost: "Could not connect to the server."
        case .cannotFindHost: "A server with the specified hostname could not be found."
        case .networkConnectionLost: "The network connection was lost."
        case .secureConnectionFailed:
            "An SSL error has occurred and a secure connection to the server cannot be made."
        case .appTransportSecurityRequiresSecureConnection:
            "The resource could not be loaded because the App Transport Security policy requires the use of a " +
            "secure connection."
        case .cancelled: "cancelled"
        case .badURL: "bad URL"
        case .unsupportedURL: "unsupported URL"
        case .dataLengthExceedsMaximum: "resource exceeds maximum size"
        default: "The operation couldn’t be completed. (NSURLErrorDomain error \(code.rawValue).)"
        }
        var userInfo: [String: Any] = [NSLocalizedDescriptionKey: words]
        if let underlying { userInfo[NSUnderlyingErrorKey] = underlying as NSError }
        return URLError(code, userInfo: userInfo)
    }
}
