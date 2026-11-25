import Foundation
import os

/// One dispatched Server-Sent Events message.
public struct SSEMessage: Hashable, Sendable {
    /// The `event:` field, or "message" when there was none.
    public var event: String
    /// The `data:` lines joined by newlines.
    public var data: String
    /// The last `id:` seen on the stream so far, which carries over to later messages.
    public var lastEventID: String?

    public init(event: String, data: String, lastEventID: String?) {
        self.event = event
        self.data = data
        self.lastEventID = lastEventID
    }
}

/// A Server-Sent Events parser, as the HTML standard describes it. Bytes may arrive split anywhere:
/// inside a line, between CR and LF, or inside a multi-byte character.
public struct SSEParser: Sendable {
    public private(set) var lastEventID: String?
    private var line: [UInt8] = []
    private var afterCR = false
    private var atStart = true
    private var eventType = ""
    private var dataLines: [String] = []

    public init(lastEventID: String? = nil) {
        self.lastEventID = lastEventID
    }

    /// Takes the next bytes and returns the messages they complete.
    public mutating func feed(_ bytes: some Sequence<UInt8>) -> [SSEMessage] {
        var messages: [SSEMessage] = []
        for byte in bytes {
            if afterCR {
                afterCR = false
                if byte == 0x0A { continue } // The LF of a CRLF pair.
            }
            switch byte {
            case 0x0D:
                afterCR = true
                if let message = endLine() { messages.append(message) }
            case 0x0A:
                if let message = endLine() { messages.append(message) }
            default:
                line.append(byte)
            }
        }
        return messages
    }

    private mutating func endLine() -> SSEMessage? {
        defer { line.removeAll(keepingCapacity: true) }
        var bytes = line[...]
        if atStart {
            atStart = false
            if bytes.starts(with: [0xEF, 0xBB, 0xBF]) { bytes = bytes.dropFirst(3) }
        }
        guard let first = bytes.first else { return dispatch() }
        if first == 0x3A { return nil } // A comment, such as ": ping".
        let field: ArraySlice<UInt8>
        var value: ArraySlice<UInt8> = []
        if let colon = bytes.firstIndex(of: 0x3A) {
            field = bytes[..<colon]
            value = bytes[bytes.index(after: colon)...]
            if value.first == 0x20 { value = value.dropFirst() }
        } else {
            field = bytes
        }
        switch String(decoding: field, as: UTF8.self) {
        case "event": eventType = String(decoding: value, as: UTF8.self)
        case "data": dataLines.append(String(decoding: value, as: UTF8.self))
        case "id" where !value.contains(0): lastEventID = String(decoding: value, as: UTF8.self)
        default: break // `retry` and fields the standard doesn't define.
        }
        return nil
    }

    private mutating func dispatch() -> SSEMessage? {
        defer {
            eventType = ""
            dataLines.removeAll()
        }
        guard !dataLines.isEmpty else { return nil }
        return SSEMessage(event: eventType.isEmpty ? "message" : eventType,
                          data: dataLines.joined(separator: "\n"), lastEventID: lastEventID)
    }
}

/// The host's live event stream, kept open: it reconnects with `Last-Event-ID` after every drop,
/// backing off, and treats a connection that stays silent too long as dead.
public struct EventStream: Sendable {
    public struct Configuration: Hashable, Sendable {
        /// The host pings every 15 s, so this much silence means the connection is gone.
        public var silenceTimeout: Duration
        public var initialBackoff: Duration
        public var maximumBackoff: Duration

        public init(silenceTimeout: Duration = .seconds(45), initialBackoff: Duration = .seconds(1),
                    maximumBackoff: Duration = .seconds(30)) {
            self.silenceTimeout = silenceTimeout
            self.initialBackoff = initialBackoff
            self.maximumBackoff = maximumBackoff
        }

        /// The wait before the next attempt: doubling from `initialBackoff`, at most `maximumBackoff`.
        public func delay(afterFailures failures: Int) -> Duration {
            guard failures > 0 else { return .zero }
            return min(initialBackoff * (1 << min(failures - 1, 16)), maximumBackoff)
        }
    }

    public enum DropReason: Hashable, Sendable {
        /// Nothing arrived, not even a ping, for the silence timeout.
        case silent
        /// The host ended the stream.
        case closed
        /// The connection failed or broke.
        case failed(String)
    }

    public enum Update: Hashable, Sendable {
        case connecting(attempt: Int)
        case open
        case event(Event)
        /// The connection is down; the next attempt starts after `retryIn`.
        /// `failures` counts attempts since the stream was last open.
        case dropped(DropReason, retryIn: Duration, failures: Int)
        /// The host refused the token. The stream ends here.
        case unauthorized
    }

    public let configuration: Configuration
    private let client: APIClient
    private static let log = Logger(subsystem: "com.charles.relayformac", category: "events")

    public init(client: APIClient, configuration: Configuration = Configuration()) {
        self.client = client
        self.configuration = configuration
    }

    /// Updates until the consumer stops iterating, or the host refuses the token.
    /// The first connection resumes after `lastEventID`, and each reconnect after the last event it delivered.
    public func updates(after lastEventID: String?) -> AsyncStream<Update> {
        AsyncStream { continuation in
            let task = Task {
                await run(after: lastEventID, continuation)
                continuation.finish()
            }
            continuation.onTermination = { _ in task.cancel() }
        }
    }

    private func run(after lastEventID: String?, _ continuation: AsyncStream<Update>.Continuation) async {
        let progress = Progress(lastEventID: lastEventID)
        var failures = 0
        while !Task.isCancelled {
            continuation.yield(.connecting(attempt: failures + 1))
            let reason: DropReason
            do {
                let chunks = try await client.openEvents(lastEventID: progress.lastEventID)
                failures = 0
                continuation.yield(.open)
                reason = try await read(chunks, progress, continuation)
            } catch APIError.unauthorized {
                continuation.yield(.unauthorized)
                return
            } catch {
                reason = .failed(error.localizedDescription)
            }
            if Task.isCancelled { return }
            failures += 1
            let delay = configuration.delay(afterFailures: failures)
            Self.log.info("Event stream dropped (\(String(describing: reason), privacy: .public)); retrying in \(delay, privacy: .public)")
            continuation.yield(.dropped(reason, retryIn: delay, failures: failures))
            try? await Task.sleep(for: delay)
        }
    }

    /// Reads one connection until it ends, breaks or goes silent.
    private func read(_ chunks: AsyncThrowingStream<Data, any Error>, _ progress: Progress,
                      _ continuation: AsyncStream<Update>.Continuation) async throws -> DropReason {
        progress.touch()
        let silenceTimeout = configuration.silenceTimeout
        return try await withThrowingTaskGroup(of: DropReason.self) { group in
            group.addTask {
                var parser = SSEParser(lastEventID: progress.lastEventID)
                for try await chunk in chunks {
                    progress.touch()
                    for message in parser.feed(chunk) {
                        progress.lastEventID = message.lastEventID
                        do {
                            continuation.yield(.event(try JSONDecoder().decode(Event.self, from: Data(message.data.utf8))))
                        } catch {
                            Self.log.error("Skipped an event that didn't decode (id \(message.lastEventID ?? "none", privacy: .public)): \(String(describing: error), privacy: .public)")
                        }
                    }
                    // An `id:` without data still moves the resume point.
                    progress.lastEventID = parser.lastEventID
                }
                return .closed
            }
            group.addTask {
                let check = min(silenceTimeout / 4, .seconds(5))
                while true {
                    try await Task.sleep(for: check)
                    if progress.silence >= silenceTimeout { return .silent }
                }
            }
            let reason = try await group.next() ?? .closed
            group.cancelAll()
            return reason
        }
    }
}

/// What one run of the stream shares between its reader and its silence watchdog.
private final class Progress: Sendable {
    private struct State {
        var lastEventID: String?
        var lastActivity: ContinuousClock.Instant
    }

    private let state: OSAllocatedUnfairLock<State>

    init(lastEventID: String?) {
        state = OSAllocatedUnfairLock(initialState: State(lastEventID: lastEventID, lastActivity: .now))
    }

    var lastEventID: String? {
        get { state.withLock { $0.lastEventID } }
        set { state.withLock { $0.lastEventID = newValue } }
    }

    var silence: Duration { state.withLock { ContinuousClock.now - $0.lastActivity } }

    func touch() {
        state.withLock { $0.lastActivity = .now }
    }
}
