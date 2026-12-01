import Foundation
import os
import Testing
@testable import RelayHostKit

// Which hosts Relay for Mac reaches over Tailscale's own interface, past another VPN's routes, and which through
// URLSession as before.

/// The MacBook's interfaces with Tailscale connected, as measured on 2026-12-01, and another VPN's tunnel.
private let macBook = [
    InterfaceAddress(interface: "lo0", address: "127.0.0.1"),
    InterfaceAddress(interface: "lo0", address: "::1"),
    InterfaceAddress(interface: "lo0", address: "fe80::1%lo0"),
    InterfaceAddress(interface: "en0", address: "172.20.10.2"),
    InterfaceAddress(interface: "utun9", address: "fe80::4c76:a45b:209f:1c39%utun9"),
    InterfaceAddress(interface: "utun9", address: "100.68.129.98"),
    InterfaceAddress(interface: "utun9", address: "fd7a:115c:a1e0::d138:8163"),
    InterfaceAddress(interface: "utun10", address: "198.18.0.1")
]
private let offTailnet = macBook.filter { $0.interface != "utun9" }
private let mini = URL(string: "https://charless-mac-mini-m6.tailb7fddc.ts.net")!

// MARK: This Mac on the tailnet

@Test func thisMacsTailscaleAddressIsFoundAmongItsInterfaces() {
    #expect(Tailscale.address(in: macBook) == InterfaceAddress(interface: "utun9", address: "100.68.129.98"))
    // A tailnet without IPv4 addresses.
    #expect(Tailscale.address(in: macBook.filter { $0.address != "100.68.129.98" }) ==
            InterfaceAddress(interface: "utun9", address: "fd7a:115c:a1e0::d138:8163"))
    // Tailscale disconnected.
    #expect(Tailscale.address(in: offTailnet) == nil)
    #expect(Tailscale.address(in: []) == nil)
}

@Test func onlyTailscalesRangesCount() {
    for address in ["100.64.0.0", "100.100.100.100", "100.127.255.255", "fd7a:115c:a1e0::", "fd7a:115c:a1e0:ffff::1"] {
        #expect(Tailscale.address(in: [InterfaceAddress(interface: "utun4", address: address)]) != nil, "\(address)")
    }
    for address in ["100.63.255.255", "100.128.0.0", "10.0.0.1", "192.168.1.20", "127.0.0.1", "fd7a:115c:a1e1::1",
                    "fd7b:115c:a1e0::1", "::ffff:100.64.0.1", "fe80::1%utun9", "not an address", ""] {
        #expect(Tailscale.address(in: [InterfaceAddress(interface: "utun4", address: address)]) == nil, "\(address)")
    }
}

@Test func tailscalesOwnInterfaceComesFirstWhereOthersUseItsRange() {
    // 100.64.0.0/10 is the carrier-grade NAT range: a hotspot or another VPN can hand out addresses in it too.
    let hotspot = InterfaceAddress(interface: "en0", address: "100.80.12.7")
    let otherVPN = InterfaceAddress(interface: "utun3", address: "100.96.0.2")
    // Tailscale's own IPv6 prefix marks its interface.
    #expect(Tailscale.address(in: [hotspot, otherVPN] + macBook) ==
            InterfaceAddress(interface: "utun9", address: "100.68.129.98"))
    // Without it, a tunnel comes before a network's own interface: Tailscale's is a tunnel on every Mac.
    let tailscale = InterfaceAddress(interface: "utun9", address: "100.68.129.98")
    #expect(Tailscale.address(in: [hotspot, tailscale]) == tailscale)
}

@Test func thisMacsInterfacesAreRead() {
    // Every Mac has loopback.
    #expect(Tailscale.interfaceAddresses().contains(InterfaceAddress(interface: "lo0", address: "127.0.0.1")))
}

// MARK: Choosing the transport

@Test func aTailnetHostIsAMagicDNSNameOrAnAddressInTailscalesRanges() {
    for host in ["charless-mac-mini-m6.tailb7fddc.ts.net", "MINI.TAILNET.TS.NET", "mini.tailnet.ts.net.",
                 "100.71.90.24", "fd7a:115c:a1e0::3"] {
        #expect(Tailscale.isTailnetHost(host), "\(host)")
    }
    for host in ["127.0.0.1", "localhost", "mini.local", "192.168.1.20", "ts.net", "nots.net",
                 "mini.ts.net.example.com", "100.128.0.1", "::1", ""] {
        #expect(!Tailscale.isTailnetHost(host), "\(host)")
    }
}

@Test func aMacOnTheTailnetIsReachedOverTailscaleWhileThisMacIsOnIt() {
    for url in ["https://charless-mac-mini-m6.tailb7fddc.ts.net", "https://mini.tailnet.ts.net/v1/state",
                "HTTPS://100.71.90.24", "https://[fd7a:115c:a1e0::3]"] {
        #expect(TransportChoice(for: URL(string: url)!, addresses: macBook) == .tailscale(interface: "utun9"), "\(url)")
    }
}

@Test func everyOtherHostAndAnyHostOffTheTailnetKeepsURLSession() {
    for url in ["http://127.0.0.1:7788", "http://localhost:7788", "https://mini.local", "http://192.168.1.20:7788"] {
        #expect(TransportChoice(for: URL(string: url)!, addresses: macBook) == .urlSession, "\(url)")
    }
    #expect(TransportChoice(for: mini, addresses: offTailnet) == .urlSession)
    #expect(TransportChoice(for: nil, addresses: macBook) == .urlSession)
}

@Test func plainHTTPToTheTailnetKeepsURLSessionAndItsTransportSecurity() {
    // App Transport Security allows plain HTTP only to the local network, and only URLSession applies it.
    for url in ["http://charless-mac-mini-m6.tailb7fddc.ts.net", "http://100.71.90.24:7788",
                "http://[fd7a:115c:a1e0::3]:7788"] {
        #expect(TransportChoice(for: URL(string: url)!, addresses: macBook) == .urlSession, "\(url)")
    }
    let transport = AutomaticTransport(addresses: { macBook })
    #expect(transport.transport(for: URLRequest(url: URL(string: "http://mini.tailnet.ts.net")!)) is URLSessionTransport)
}

@Test func theAppsTransportChoosesAfreshForEveryRequest() {
    let addresses = OSAllocatedUnfairLock(initialState: macBook)
    let transport = AutomaticTransport(addresses: { addresses.withLock { $0 } })
    let toMini = URLRequest(url: mini)

    #expect((transport.transport(for: toMini) as? TailscaleTransport)?.interface == "utun9")
    #expect(transport.transport(for: URLRequest(url: PairingPolicy.localHost)) is URLSessionTransport)

    // Tailscale disconnects, then comes back on another interface.
    addresses.withLock { $0 = offTailnet }
    #expect(transport.transport(for: toMini) is URLSessionTransport)
    addresses.withLock { $0 = [InterfaceAddress(interface: "utun4", address: "100.68.129.98")] }
    #expect((transport.transport(for: toMini) as? TailscaleTransport)?.interface == "utun4")
}
