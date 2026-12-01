import Foundation

/// How the client reaches the host. Tests inject their own; the app uses `AutomaticTransport`, which sends each
/// request through `URLSessionTransport`, or `TailscaleTransport` to a Mac on the tailnet.
public protocol HTTPTransport: Sendable {
    /// Sends a request and returns its body and response, whatever the status.
    func send(_ request: URLRequest) async throws -> (Data, HTTPURLResponse)

    /// Opens a Server-Sent Events stream and returns its bytes in chunks as they arrive, split anywhere.
    /// Throws `APIError.unauthorized` for 401 and `APIError.http` for any other status but 2xx.
    func stream(_ request: URLRequest) async throws -> AsyncThrowingStream<Data, any Error>
}

public struct URLSessionTransport: HTTPTransport {
    private let session: URLSession

    public init(session: URLSession = URLSessionTransport.defaultSession) {
        self.session = session
    }

    /// No cache or cookies: every answer comes from the host.
    public static let defaultSession: URLSession = {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.requestCachePolicy = .reloadIgnoringLocalCacheData
        configuration.urlCache = nil
        configuration.httpCookieStorage = nil
        configuration.waitsForConnectivity = false
        return URLSession(configuration: configuration)
    }()

    public func send(_ request: URLRequest) async throws -> (Data, HTTPURLResponse) {
        let (data, response) = try await session.data(for: request)
        guard let http = response as? HTTPURLResponse else { throw APIError.invalidResponse }
        return (data, http)
    }

    public func stream(_ request: URLRequest) async throws -> AsyncThrowingStream<Data, any Error> {
        let (bytes, response) = try await session.bytes(for: request)
        guard let http = response as? HTTPURLResponse else {
            bytes.task.cancel()
            throw APIError.invalidResponse
        }
        guard (200..<300).contains(http.statusCode) else {
            bytes.task.cancel()
            throw http.statusCode == 401 ? APIError.unauthorized : APIError.http(status: http.statusCode, message: nil)
        }
        return AsyncThrowingStream { continuation in
            let reader = Task {
                do {
                    var chunk = Data()
                    for try await byte in bytes {
                        chunk.append(byte)
                        // Hand over each line as soon as it ends, so events and pings arrive promptly.
                        if byte == 0x0A || byte == 0x0D || chunk.count >= 16_384 {
                            continuation.yield(chunk)
                            chunk.removeAll(keepingCapacity: true)
                        }
                    }
                    if !chunk.isEmpty { continuation.yield(chunk) }
                    continuation.finish()
                } catch {
                    continuation.finish(throwing: error)
                }
            }
            continuation.onTermination = { _ in reader.cancel() }
        }
    }
}
