import Foundation
@testable import RelayHostKit

/// A transport with scripted answers, so the client, the stream and the store run without a network.
actor MockTransport: HTTPTransport {
    /// Answers one request. `attempt` counts earlier requests to the same method and path.
    typealias Responder = @Sendable (_ request: URLRequest, _ attempt: Int) throws -> (status: Int, body: String)

    enum StreamScript: Sendable {
        /// Sends these chunks, then ends the stream (`finish`) or holds it open.
        case chunks([String], finish: Bool)
        case failure(any Error)
    }

    private var responders: [String: Responder] = [:]
    private var attempts: [String: Int] = [:]
    private var scripts: [StreamScript] = []
    private var heldOpen: [AsyncThrowingStream<Data, any Error>.Continuation] = []
    private(set) var requests: [URLRequest] = []
    private(set) var streamRequests: [URLRequest] = []

    /// `route` is "METHOD /path", such as "POST /v1/sessions/s1/prompts".
    func on(_ route: String, _ responder: @escaping Responder) {
        responders[route] = responder
    }

    func queueStream(_ script: StreamScript) {
        scripts.append(script)
    }

    func requests(to route: String) -> [URLRequest] {
        requests.filter { Self.route(of: $0) == route }
    }

    func send(_ request: URLRequest) async throws -> (Data, HTTPURLResponse) {
        requests.append(request)
        let route = Self.route(of: request)
        let attempt = attempts[route, default: 0]
        attempts[route] = attempt + 1
        guard let responder = responders[route] else {
            return (Data(#"{"error": "No such route."}"#.utf8), try Self.response(404, for: request))
        }
        let (status, body) = try responder(request, attempt)
        return (Data(body.utf8), try Self.response(status, for: request))
    }

    func stream(_ request: URLRequest) async throws -> AsyncThrowingStream<Data, any Error> {
        streamRequests.append(request)
        let (stream, continuation) = AsyncThrowingStream<Data, any Error>.makeStream()
        guard !scripts.isEmpty else {
            // Nothing scripted: an open connection that stays silent.
            heldOpen.append(continuation)
            return stream
        }
        switch scripts.removeFirst() {
        case .failure(let error):
            throw error
        case .chunks(let chunks, let finish):
            for chunk in chunks { continuation.yield(Data(chunk.utf8)) }
            if finish { continuation.finish() } else { heldOpen.append(continuation) }
            return stream
        }
    }

    private static func route(of request: URLRequest) -> String {
        "\(request.httpMethod ?? "GET") \(request.url?.path ?? "")"
    }

    private static func response(_ status: Int, for request: URLRequest) throws -> HTTPURLResponse {
        guard let url = request.url,
              let response = HTTPURLResponse(url: url, statusCode: status, httpVersion: "HTTP/1.1",
                                             headerFields: ["Content-Type": "application/json"]) else {
            throw URLError(.badURL)
        }
        return response
    }
}

/// The JSON object in a request's body.
func body(of request: URLRequest) -> [String: JSONValue] {
    guard let data = request.httpBody,
          case .object(let object) = try? JSONDecoder().decode(JSONValue.self, from: data) else { return [:] }
    return object
}

/// One SSE message carrying an event, as the host sends it.
func sseEvent(_ seq: Int, session: String? = "s1", type: String, data: String) -> String {
    let sessionField = session.map { "\"\($0)\"" } ?? "null"
    return "id: \(seq)\nevent: \(type)\ndata: {\"seq\":\(seq),\"t\":\(1764020000 + seq),\"session\":\(sessionField),\"type\":\"\(type)\",\"data\":\(data)}\n\n"
}
