import Foundation
import Network
import os

/// An HTTP/1.1 server on 127.0.0.1 for the loopback tests, on Network.framework. It reads each request whole, then
/// answers with what `answer` says for it, written in the pieces given a moment apart, and closes the connection or
/// holds it open.
final class LoopbackServer: Sendable {
    struct Answer: Sendable {
        var pieces: [String]
        var holdsOpen = false
    }

    private struct State: Sendable {
        var requests: [String] = []
        var connections: [NWConnection] = []
    }

    let port: UInt16
    private let listener: NWListener
    private let state: OSAllocatedUnfairLock<State>
    private static let queue = DispatchQueue(label: "LoopbackServer")

    private init(listener: NWListener, port: UInt16, state: OSAllocatedUnfairLock<State>) {
        self.listener = listener
        self.port = port
        self.state = state
    }

    var url: URL { URL(string: "http://127.0.0.1:\(port)")! }

    /// Every request read so far, its head and body as text.
    var requests: [String] { state.withLock { $0.requests } }

    static func start(_ answer: @escaping @Sendable (_ request: String) -> Answer) async throws -> LoopbackServer {
        let parameters = NWParameters(tls: nil, tcp: NWProtocolTCP.Options())
        parameters.requiredLocalEndpoint = .hostPort(host: "127.0.0.1", port: .any)
        let listener = try NWListener(using: parameters)
        let state = OSAllocatedUnfairLock(initialState: State())
        listener.newConnectionHandler = { connection in
            state.withLock { $0.connections.append(connection) }
            connection.start(queue: queue)
            Task { await serve(connection, state: state, answer: answer) }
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
        return LoopbackServer(listener: listener, port: port, state: state)
    }

    func stop() {
        listener.cancel()
        for connection in state.withLock({ $0.connections }) { connection.cancel() }
    }

    private static func serve(_ connection: NWConnection, state: OSAllocatedUnfairLock<State>,
                              answer: @Sendable (String) -> Answer) async {
        var received = Data()
        // The head, then a body as long as its Content-Length says.
        while true {
            if let end = received.range(of: Data("\r\n\r\n".utf8)) {
                let head = String(decoding: received[..<end.lowerBound], as: UTF8.self).lowercased()
                let length = head.components(separatedBy: "\r\n")
                    .first { $0.hasPrefix("content-length:") }
                    .flatMap { Int($0.dropFirst("content-length:".count).trimmingCharacters(in: .whitespaces)) } ?? 0
                if received.count - end.upperBound >= length { break }
            }
            guard let more = await receive(connection) else { return }
            received.append(more)
        }
        let request = String(decoding: received, as: UTF8.self)
        state.withLock { $0.requests.append(request) }
        let reply = answer(request)
        for piece in reply.pieces {
            await send(Data(piece.utf8), on: connection)
            try? await Task.sleep(for: .milliseconds(20))
        }
        guard !reply.holdsOpen else { return }
        await send(nil, final: true, on: connection)
        connection.cancel()
    }

    private static func receive(_ connection: NWConnection) async -> Data? {
        await withCheckedContinuation { continuation in
            connection.receive(minimumIncompleteLength: 1, maximumLength: 65_536) { data, _, _, _ in
                continuation.resume(returning: data?.isEmpty == false ? data : nil)
            }
        }
    }

    private static func send(_ data: Data?, final: Bool = false, on connection: NWConnection) async {
        await withCheckedContinuation { continuation in
            connection.send(content: data, contentContext: final ? .finalMessage : .defaultMessage, isComplete: true,
                            completion: .contentProcessed { _ in continuation.resume() })
        }
    }
}
