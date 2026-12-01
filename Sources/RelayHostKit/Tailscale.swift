import Darwin
import Foundation
import Network

/// An address one of this Mac's network interfaces holds.
public struct InterfaceAddress: Hashable, Sendable {
    /// The interface's name, such as utun9.
    public var interface: String
    /// The address as text, such as 100.68.129.98 or fd7a:115c:a1e0::d138:8163.
    public var address: String

    public init(interface: String, address: String) {
        self.interface = interface
        self.address = address
    }
}

/// Which hosts are on a tailnet, and this Mac's own address there.
public enum Tailscale {
    /// This Mac's address on its tailnet, among the addresses its interfaces hold: one in 100.64.0.0/10, or in
    /// fd7a:115c:a1e0::/48, Tailscale's own IPv6 prefix. Other networks hand out addresses in 100.64.0.0/10 too, the
    /// carrier-grade NAT range, so an interface with Tailscale's IPv6 prefix comes first, then a tunnel (Tailscale's
    /// is a utun on every Mac), and an interface's IPv4 address before its IPv6 one. Nil off the tailnet.
    public static func address(in addresses: [InterfaceAddress]) -> InterfaceAddress? {
        let held = addresses.compactMap { address in family(of: address.address).map { (address, $0) } }
        let marked = Set(held.filter { $0.1 == .ipv6 }.map(\.0.interface))
        func rank(_ index: Int) -> (Int, Int, Int, Int) {
            let (address, family) = held[index]
            return (marked.contains(address.interface) ? 0 : 1, address.interface.hasPrefix("utun") ? 0 : 1,
                    family == .ipv4 ? 0 : 1, index)
        }
        return held.indices.min { rank($0) < rank($1) }.map { held[$0].0 }
    }

    /// Whether `host`, a URL's host, is a Mac on a tailnet: a MagicDNS name, under ts.net, or an address in
    /// Tailscale's ranges.
    public static func isTailnetHost(_ host: String) -> Bool {
        var name = host.lowercased()
        if name.hasSuffix(".") { name.removeLast() }
        return name.hasSuffix(".ts.net") || family(of: host) != nil
    }

    /// The addresses this Mac's interfaces hold now, on those that are up and running.
    public static func interfaceAddresses() -> [InterfaceAddress] {
        var first: UnsafeMutablePointer<ifaddrs>?
        guard getifaddrs(&first) == 0, let first else { return [] }
        defer { freeifaddrs(first) }
        var addresses: [InterfaceAddress] = []
        for entry in sequence(first: first, next: { $0.pointee.ifa_next }) {
            let flags = entry.pointee.ifa_flags
            guard flags & UInt32(IFF_UP) != 0, flags & UInt32(IFF_RUNNING) != 0, let address = entry.pointee.ifa_addr,
                  [AF_INET, AF_INET6].contains(Int32(address.pointee.sa_family)) else { continue }
            var text = [CChar](repeating: 0, count: Int(NI_MAXHOST))
            guard getnameinfo(address, socklen_t(address.pointee.sa_len), &text, socklen_t(text.count), nil, 0,
                              NI_NUMERICHOST) == 0 else { continue }
            let numeric = text.withUnsafeBufferPointer { String(cString: $0.baseAddress!) }
            addresses.append(InterfaceAddress(interface: String(cString: entry.pointee.ifa_name), address: numeric))
        }
        return addresses
    }

    private enum Family { case ipv4, ipv6 }

    /// Which family of Tailscale's addresses `address` belongs to, or nil when it's in neither range.
    private static func family(of address: String) -> Family? {
        if let ipv4 = IPv4Address(address) {
            let bytes = [UInt8](ipv4.rawValue)
            return bytes[0] == 100 && bytes[1] & 0xC0 == 0x40 ? .ipv4 : nil  // 100.64.0.0/10
        }
        if let ipv6 = IPv6Address(address) {
            return ipv6.rawValue.starts(with: [0xFD, 0x7A, 0x11, 0x5C, 0xA1, 0xE0]) ? .ipv6 : nil
        }
        return nil
    }
}

/// How a request reaches its host.
public enum TransportChoice: Hashable, Sendable {
    /// URLSessionTransport, the way the system routes it.
    case urlSession
    /// TailscaleTransport, its connections bound to this Mac's interface on the tailnet, such as utun9.
    case tailscale(interface: String)

    /// The way to `url`'s host. A Mac on the tailnet, by its MagicDNS name or an address in Tailscale's ranges, at an
    /// https address, is reached over Tailscale's own interface while this Mac has an address there, so another VPN's
    /// routes can't take it. Any other host, an http address (whose plain HTTP only URLSession's App Transport
    /// Security judges), and any host while this Mac is off the tailnet go through URLSession. `addresses`, this
    /// Mac's, are read only for an https address on a tailnet.
    public init(for url: URL?, addresses: @autoclosure () -> [InterfaceAddress]) {
        guard let url, url.scheme?.lowercased() == "https", let host = url.host(), Tailscale.isTailnetHost(host),
              let local = Tailscale.address(in: addresses()) else {
            self = .urlSession
            return
        }
        self = .tailscale(interface: local.interface)
    }
}

/// Relay for Mac's transport to any host: each request goes the way TransportChoice says, chosen as it's sent,
/// since Tailscale connects, disconnects and changes interface while the app runs.
public struct AutomaticTransport: HTTPTransport {
    private let urlSession: URLSessionTransport
    private let addresses: @Sendable () -> [InterfaceAddress]

    /// `addresses` reads this Mac's interface addresses afresh.
    public init(urlSession: URLSessionTransport = URLSessionTransport(),
                addresses: @escaping @Sendable () -> [InterfaceAddress] = Tailscale.interfaceAddresses) {
        self.urlSession = urlSession
        self.addresses = addresses
    }

    /// The transport for `request`, chosen now.
    func transport(for request: URLRequest) -> any HTTPTransport {
        switch TransportChoice(for: request.url, addresses: addresses()) {
        case .urlSession: urlSession
        case .tailscale(let interface): TailscaleTransport(interface: interface)
        }
    }

    public func send(_ request: URLRequest) async throws -> (Data, HTTPURLResponse) {
        try await transport(for: request).send(request)
    }

    public func stream(_ request: URLRequest) async throws -> AsyncThrowingStream<Data, any Error> {
        try await transport(for: request).stream(request)
    }
}
