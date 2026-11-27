import Foundation

public enum APIError: Error, Hashable, Sendable, LocalizedError {
    /// A missing or wrong token: pair this Mac again.
    case unauthorized
    /// 409: the host refused, as things stand: a plan that can't take a move, a folder served already, or a server
    /// that wouldn't stop.
    case conflict(String?)
    case http(status: Int, message: String?)
    case invalidResponse
    case decoding(String)

    public var errorDescription: String? {
        switch self {
        case .unauthorized: "The host didn't accept this Mac's token."
        case .conflict(let message): message ?? "The host refused that."
        case .http(let status, let message): message ?? "The host answered with HTTP \(status)."
        case .invalidResponse: "The host's answer wasn't HTTP."
        case .decoding(let detail): "The host's answer didn't match the API: \(detail)"
        }
    }
}

/// One call per route of the Relay Host API v1.
public struct APIClient: Sendable {
    public let baseURL: URL
    private let token: String
    private let transport: any HTTPTransport

    public init(baseURL: URL, token: String, transport: any HTTPTransport = URLSessionTransport()) {
        self.baseURL = baseURL
        self.token = token
        self.transport = transport
    }

    /// The host URL typed into the pairing sheet, or nil when it isn't an http(s) address.
    /// A bare host name means HTTPS, as `tailscale serve` publishes it.
    public static func hostURL(from text: String) -> URL? {
        var text = text.trimmingCharacters(in: .whitespacesAndNewlines)
        while text.hasSuffix("/") { text.removeLast() }
        guard !text.isEmpty else { return nil }
        if !text.contains("://") { text = "https://" + text }
        guard let components = URLComponents(string: text),
              let scheme = components.scheme?.lowercased(), scheme == "http" || scheme == "https",
              let host = components.host, !host.isEmpty else { return nil }
        return components.url
    }

    // MARK: Routes

    public func state() async throws -> HostState {
        try await send("GET", ["v1", "state"])
    }

    /// Moves every session to `plan`.
    public func transfer(to plan: String) async throws -> TransferProgress {
        let response: TransferResponse = try await send("POST", ["v1", "transfer"], body: .object(["plan": .string(plan)]))
        return response.transfer
    }

    /// Adds a plan, under an ID the mini picks, and starts its sign-in. Open the returned URL, then send the code it
    /// shows.
    public func addPlan(label: String) async throws -> PlanSignIn {
        try await send("POST", ["v1", "plans"], body: .object(["label": .string(label)]), timeout: 90)
    }

    /// Starts a plan's sign-in again, with a new link: the plan the mini has, by its ID, which keeps its name and
    /// place. Open the returned URL, then send the code it shows.
    public func signIn(plan: String, label: String) async throws -> PlanSignIn {
        try await send("POST", ["v1", "plans"], body: .object(["id": .string(plan), "label": .string(label)]),
                       timeout: 90)
    }

    public func submitSignInCode(_ code: String, plan: String) async throws -> Plan {
        let response: PlanResponse = try await send("POST", ["v1", "plans", plan, "code"],
                                                    body: .object(["code": .string(code)]), timeout: 90)
        return response.plan
    }

    /// Starts serving a folder. `spawn` is `same-dir` or `worktree`; leave it out for the host's default.
    public func addFolder(path: String, spawn: String? = nil) async throws -> ServedFolder {
        var body: [String: JSONValue] = ["path": .string(path)]
        if let spawn { body["spawn"] = .string(spawn) }
        let response: FolderResponse = try await send("POST", ["v1", "folders"], body: .object(body))
        return response.folder
    }

    /// Stops serving a folder, by its name, which goes in the path percent-encoded ("My%20App"). The host stops its
    /// server first, which waits for a busy chat: up to about 55 seconds.
    public func removeFolder(name: String) async throws {
        let _: JSONValue = try await send("DELETE", ["v1", "folders", name], timeout: 75)
    }

    /// Forgets a chat's notice that it waits for Charles, so no screen is shown it again.
    public func dismissNotice(_ seq: Int) async throws {
        let _: JSONValue = try await send("DELETE", ["v1", "notices", String(seq)])
    }

    public func projects() async throws -> ProjectList {
        try await send("GET", ["v1", "projects"])
    }

    public func doctor() async throws -> DoctorReport {
        try await send("GET", ["v1", "doctor"], timeout: 60)
    }

    /// The live stream's request. It resumes after `lastEventID`, the last event this client handled.
    public func eventsRequest(lastEventID: String?) -> URLRequest {
        // The host pings every 15 s, so a minute without bytes means the connection is gone.
        var request = makeRequest("GET", ["v1", "events"], timeout: 60)
        request.setValue("text/event-stream", forHTTPHeaderField: "Accept")
        request.setValue("no-cache", forHTTPHeaderField: "Cache-Control")
        if let lastEventID, !lastEventID.isEmpty {
            request.setValue(lastEventID, forHTTPHeaderField: "Last-Event-ID")
        }
        return request
    }

    func openEvents(lastEventID: String?) async throws -> AsyncThrowingStream<Data, any Error> {
        try await transport.stream(eventsRequest(lastEventID: lastEventID))
    }

    // MARK: Plumbing

    private func makeRequest(_ method: String, _ path: [String], body: JSONValue? = nil,
                             timeout: TimeInterval = 20) -> URLRequest {
        var url = baseURL
        for component in path { url.append(component: component) }
        var request = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: timeout)
        request.httpMethod = method
        request.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        request.setValue("application/json", forHTTPHeaderField: "Accept")
        if let body {
            request.httpBody = try? JSONEncoder().encode(body)
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        }
        return request
    }

    private func send<Response: Decodable>(_ method: String, _ path: [String], body: JSONValue? = nil,
                                           timeout: TimeInterval = 20) async throws -> Response {
        let (data, response) = try await transport.send(makeRequest(method, path, body: body, timeout: timeout))
        switch response.statusCode {
        case 200..<300:
            do {
                return try JSONDecoder().decode(Response.self, from: data)
            } catch {
                throw APIError.decoding(String(describing: error))
            }
        case 401:
            throw APIError.unauthorized
        case 409:
            throw APIError.conflict(Self.errorMessage(in: data))
        default:
            throw APIError.http(status: response.statusCode, message: Self.errorMessage(in: data))
        }
    }

    /// The plain sentence in an error body, `{"error": "…"}`.
    private static func errorMessage(in data: Data) -> String? {
        (try? JSONDecoder().decode(JSONValue.self, from: data))?["error"]?.stringValue
    }
}
