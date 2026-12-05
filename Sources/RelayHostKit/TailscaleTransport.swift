import Foundation
import Network
import os

/// Reaches a host on the tailnet past another VPN's routes and DNS. Every connection is bound to this Mac's interface
/// on the tailnet, such as utun9, so the kernel takes Tailscale's own route, which is scoped to that interface, rather
/// than a route another VPN adds for Tailscale's range, or that VPN's proxy. The host's name is looked up with
/// Tailscale's own resolver over that interface first (MagicDNS), since the system's resolver may not know it or may
/// answer with another VPN's address. A minimal HTTP/1.1 client runs over it, a connection per request, over TLS with
/// the host's name for SNI, its certificate checked against that name as usual, and ALPN http/1.1 alone. An http
/// address is refused, as App Transport Security refuses plain HTTP beyond the local network: Network.framework
/// doesn't apply it, so this transport does.
///
/// The binding is `NWParameters.requiredInterface`. `requiredLocalEndpoint`, Tailscale's address, isn't enough:
/// Network.framework chooses a connection's path before it binds the address, and with Shadowrocket on it chose
/// Shadowrocket's tunnel or its proxy, and the connection never reached the mini (measured on the MacBook,
/// 2026-12-01).
public struct TailscaleTransport: HTTPTransport {
    /// The interface every connection is bound to.
    public let interface: String
    /// Whether an http address goes over plain TCP. Only the loopback tests set it.
    let allowsPlainHTTP: Bool
    /// The resolver a host's name is looked up with first: Tailscale's own, but in the loopback tests.
    let resolver: NWEndpoint

    public init(interface: String) {
        self.init(interface: interface, allowsPlainHTTP: false)
    }

    /// `allowsPlainHTTP` and `resolver` for the loopback tests alone.
    init(interface: String, allowsPlainHTTP: Bool, resolver: NWEndpoint = MagicDNS.resolver) {
        self.interface = interface
        self.allowsPlainHTTP = allowsPlainHTTP
        self.resolver = resolver
    }

    public func send(_ request: URLRequest) async throws -> (Data, HTTPURLResponse) {
        let channel = try await open(request)
        defer { channel.close() }
        return try await HTTP1.send(request, over: channel)
    }

    public func stream(_ request: URLRequest) async throws -> AsyncThrowingStream<Data, any Error> {
        try await HTTP1.stream(request, over: open(request))
    }

    /// A connection to the request's host through the interface, once it's ready, within the request's timeout.
    private func open(_ request: URLRequest) async throws -> NWChannel {
        guard let url = request.url, let scheme = url.scheme?.lowercased(), scheme == "https" || scheme == "http" else {
            throw URLError.relay(.unsupportedURL)
        }
        guard scheme == "https" || allowsPlainHTTP else {
            throw URLError.relay(.appTransportSecurityRequiresSecureConnection)
        }
        let name = interface
        let resolver = resolver
        return try await withTimeout(request.timeoutInterval) {
            // The interface as it is now: Tailscale may have gone since this transport was chosen.
            guard let interface = await NWChannel.interface(named: name) else {
                throw URLError.relay(.cannotConnectToHost)
            }
            // The host's address as Tailscale knows it, or nil to leave its name to the system's resolver.
            let address = await MagicDNS.address(of: url.host() ?? "", through: interface, resolver: resolver)
            return try await NWChannel.open(url, at: address, through: interface, tls: scheme == "https")
        }
    }
}

/// A Network.framework connection as a ByteChannel.
final class NWChannel: ByteChannel {
    private let connection: NWConnection
    /// Whether the host has closed its side: a read after its last bytes says so without asking again.
    private let ended = OSAllocatedUnfairLock(initialState: false)
    private static let queue = DispatchQueue(label: "com.charles.relayformac.tailscale-transport")

    private init(_ connection: NWConnection) {
        self.connection = connection
    }

    // A connection opened just as its request timed out is dropped unread: it closes all the same.
    deinit {
        connection.cancel()
    }

    /// Connects to `url`'s host through `interface`, at `address` when there is one and otherwise wherever the system
    /// resolves its name, over TLS unless `tls` is false, and returns once the connection is ready. TLS names the host
    /// as `url` does either way, so its certificate is checked against that name.
    static func open(_ url: URL, at address: NWEndpoint.Host? = nil, through interface: NWInterface,
                     tls: Bool) async throws -> NWChannel {
        guard let host = url.host(), !host.isEmpty, let number = UInt16(exactly: url.port ?? (tls ? 443 : 80)),
              let port = NWEndpoint.Port(rawValue: number) else {
            throw URLError.relay(.badURL)
        }
        var options: NWProtocolTLS.Options?
        if tls {
            let secure = NWProtocolTLS.Options()
            // The host's name for SNI and for checking its certificate, which tailscale serve has for *.ts.net.
            if IPv4Address(host) == nil, IPv6Address(host) == nil {
                sec_protocol_options_set_tls_server_name(secure.securityProtocolOptions, host)
            }
            sec_protocol_options_add_tls_application_protocol(secure.securityProtocolOptions, "http/1.1")
            options = secure
        }
        let parameters = NWParameters(tls: options, tcp: NWProtocolTCP.Options())
        parameters.requiredInterface = interface
        // No proxy reaches the tailnet: another VPN's proxy took these connections whenever it could.
        parameters.preferNoProxies = true
        let channel = NWChannel(NWConnection(host: address ?? NWEndpoint.Host(host), port: port, using: parameters))
        try await channel.start()
        return channel
    }

    /// The interface named `name` as Network.framework knows it now, or nil when there's none by that name. Path
    /// monitors list them, loopback only to one that asks for it.
    static func interface(named name: String) async -> NWInterface? {
        if let found = await interfaces(NWPathMonitor()).first(where: { $0.name == name }) { return found }
        return await interfaces(NWPathMonitor(requiredInterfaceType: .loopback)).first { $0.name == name }
    }

    private static func interfaces(_ monitor: NWPathMonitor) async -> [NWInterface] {
        let pending = OSAllocatedUnfairLock<CheckedContinuation<[NWInterface], Never>?>(initialState: nil)
        let interfaces = await withTaskCancellationHandler {
            await withCheckedContinuation { continuation in
                pending.withLock { $0 = continuation }
                monitor.pathUpdateHandler = { path in
                    pending.withLock { $0.take() }?.resume(returning: path.availableInterfaces)
                }
                monitor.start(queue: queue)
            }
        } onCancel: {
            pending.withLock { $0.take() }?.resume(returning: [])
        }
        monitor.cancel()
        return interfaces
    }

    private func start() async throws {
        try await Self.ready(start: { [connection] report in
            connection.stateUpdateHandler = report
            connection.start(queue: Self.queue)
        }, cancel: { [weak connection] in
            connection?.cancel()
        })
    }

    /// Starts a connection with `start`, which hands the connection's states to the closure it's given, and waits
    /// until it's ready. `cancel` cancels the connection. A cancel before or during the wait ends it at once, whether
    /// or not the connection goes on to say it was cancelled, and one before it never starts the connection.
    static func ready(start: (@escaping @Sendable (NWConnection.State) -> Void) -> Void,
                      cancel: @escaping @Sendable () -> Void) async throws {
        let pending = OSAllocatedUnfairLock<CheckedContinuation<Void, any Error>?>(initialState: nil)
        try await withTaskCancellationHandler {
            try await withCheckedThrowingContinuation { (continuation: CheckedContinuation<Void, any Error>) in
                pending.withLock { $0 = continuation }
                // A cancel that came first had no wait to end.
                if Task.isCancelled {
                    pending.withLock { $0.take() }?.resume(throwing: URLError.relay(.cancelled))
                    return
                }
                start { state in
                    let outcome: Result<Void, any Error>
                    switch state {
                    case .ready:
                        outcome = .success(())
                    case .waiting(let error), .failed(let error):
                        // Waiting means there's no way to the host for now: URLSession, which doesn't wait for
                        // connectivity here, fails at once too.
                        cancel()
                        outcome = .failure(Self.urlError(error, connecting: true))
                    case .cancelled:
                        outcome = .failure(URLError.relay(.cancelled))
                    default:
                        return
                    }
                    pending.withLock { $0.take() }?.resume(with: outcome)
                }
            }
        } onCancel: {
            cancel()
            pending.withLock { $0.take() }?.resume(throwing: URLError.relay(.cancelled))
        }
    }

    func write(_ data: Data) async throws {
        let connection = connection
        try await withTaskCancellationHandler {
            try await withCheckedThrowingContinuation { (continuation: CheckedContinuation<Void, any Error>) in
                // The default context leaves the connection open: .finalMessage would half-close it, which a server
                // may take for the client leaving.
                connection.send(content: data, completion: .contentProcessed { error in
                    if let error {
                        continuation.resume(throwing: Self.urlError(error, connecting: false))
                    } else {
                        continuation.resume()
                    }
                })
            }
        } onCancel: {
            connection.cancel()
        }
    }

    func read() async throws -> Data? {
        guard !ended.withLock({ $0 }) else { return nil }
        let connection = connection
        let ended = ended
        return try await withTaskCancellationHandler {
            try await withCheckedThrowingContinuation { (continuation: CheckedContinuation<Data?, any Error>) in
                connection.receive(minimumIncompleteLength: 1, maximumLength: 65_536) { data, _, isComplete, error in
                    if isComplete { ended.withLock { $0 = true } }
                    if let data, !data.isEmpty {
                        continuation.resume(returning: data)
                    } else if let error {
                        continuation.resume(throwing: Self.urlError(error, connecting: false))
                    } else {
                        continuation.resume(returning: isComplete ? nil : Data())
                    }
                }
            }
        } onCancel: {
            connection.cancel()
        }
    }

    func close() {
        connection.cancel()
    }

    /// URLSession's error for what Network.framework reports, while connecting or once connected.
    static func urlError(_ error: NWError, connecting: Bool) -> URLError {
        let code: URLError.Code = switch error {
        case .dns: .cannotFindHost
        case .tls: .secureConnectionFailed
        case .posix(.ETIMEDOUT): .timedOut
        case .posix(.ECANCELED): .cancelled
        default: connecting ? .cannotConnectToHost : .networkConnectionLost
        }
        return .relay(code, underlying: error)
    }
}
