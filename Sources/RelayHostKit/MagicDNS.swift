import Foundation
import Network
import os

/// Tailscale's own resolver, at 100.100.100.100 on every Mac on a tailnet, asked over Tailscale's interface for a
/// host's address there. The system's resolver knows tailnet names only while Use Tailscale DNS is on, and another
/// VPN can answer in its place: Shadowrocket's DNS gives every name an address of its own in 198.18.0.0/15, which only
/// its tunnel understands, so a connection bound to Tailscale's interface went nowhere until its request timed out
/// (the MacBook, 2026-12-06, with Use Tailscale DNS turned off because Tailscale forwarding all its DNS had stopped
/// iMessage).
///
/// A wrong address can't pass for the host: TLS still checks its certificate against the name.
enum MagicDNS {
    /// The records asked for: a host's IPv4 address, or its IPv6 one.
    enum RecordType: UInt16, Sendable {
        case a = 1
        case aaaa = 28
    }

    /// Where Tailscale's resolver answers, whether or not this Mac uses it for its own DNS.
    static let resolver = NWEndpoint.hostPort(host: "100.100.100.100", port: 53)

    /// How long Tailscale's resolver gets to answer, in seconds. It runs on this Mac and answers tailnet names at once.
    static let wait: TimeInterval = 1

    private static let queue = DispatchQueue(label: "com.charles.relayformac.magicdns")

    /// `name`'s address from `resolver`, asked over `interface`: its IPv4 address, or else its IPv6 one. Nil for a name
    /// that's an address already, and when the resolver doesn't know the name or doesn't answer within `wait`, which
    /// leaves the name to the system's resolver.
    static func address(of name: String, through interface: NWInterface, resolver: NWEndpoint = resolver,
                        wait: TimeInterval = wait) async -> NWEndpoint.Host? {
        let bare = name.trimmingCharacters(in: CharacterSet(charactersIn: "[]"))
        guard IPv4Address(bare) == nil, IPv6Address(bare) == nil else { return nil }
        for type in [RecordType.a, .aaaa] {
            let id = UInt16.random(in: .min ... .max)
            guard let query = query(name, type: type, id: id) else { return nil }
            // A resolver that doesn't answer at all isn't there, and isn't asked again.
            guard let response = await exchange(query, with: resolver, through: interface, wait: wait) else {
                return nil
            }
            if let address = addresses(in: response, id: id, type: type).first { return address }
        }
        return nil
    }

    /// The query with `id` for `name`'s records of `type`, recursion desired, as any resolver reads it. Nil for a name
    /// a resolver can't be asked: none, a label longer than 63 bytes, or longer than 255 bytes in all.
    static func query(_ name: String, type: RecordType, id: UInt16) -> Data? {
        let labels = name.split(separator: ".")
        guard !labels.isEmpty, labels.allSatisfy({ $0.utf8.count <= 63 }) else { return nil }
        var bytes: [UInt8] = [UInt8(id >> 8), UInt8(id & 0xFF), 0x01, 0x00, 0, 1, 0, 0, 0, 0, 0, 0]
        for label in labels {
            bytes.append(UInt8(label.utf8.count))
            bytes += label.utf8
        }
        bytes.append(0)
        guard bytes.count - 12 <= 255 else { return nil }
        bytes += [UInt8(type.rawValue >> 8), UInt8(type.rawValue & 0xFF), 0, 1]
        return Data(bytes)
    }

    /// The addresses of `type` an answer to the query with `id` gives, in its order. None for anything but an answer
    /// to that query, one that reports an error, and one cut short or not written as an answer is.
    static func addresses(in response: Data, id: UInt16, type: RecordType) -> [NWEndpoint.Host] {
        let bytes = [UInt8](response)
        func number(at index: Int) -> Int? {
            index >= 0 && index + 1 < bytes.count ? Int(bytes[index]) << 8 | Int(bytes[index + 1]) : nil
        }
        // The query's ID, an answer rather than a query, and no error.
        guard bytes.count >= 12, number(at: 0) == Int(id), bytes[2] & 0x80 != 0, bytes[3] & 0x0F == 0,
              let questions = number(at: 4), let records = number(at: 6) else { return [] }
        var index = 12
        for _ in 0..<questions {
            guard let end = endOfName(in: bytes, at: index) else { return [] }
            index = end + 4
        }
        var found: [NWEndpoint.Host] = []
        for _ in 0..<records {
            // Each record: its name, type, class, time to live, and its data's length, then the data.
            guard let end = endOfName(in: bytes, at: index), let kind = number(at: end),
                  let recordClass = number(at: end + 2), let length = number(at: end + 8),
                  end + 10 + length <= bytes.count else { return [] }
            let data = Data(bytes[(end + 10)..<(end + 10 + length)])
            index = end + 10 + length
            guard kind == Int(type.rawValue), recordClass == 1 else { continue }
            switch type {
            case .a: if length == 4, let address = IPv4Address(data) { found.append(.ipv4(address)) }
            case .aaaa: if length == 16, let address = IPv6Address(data) { found.append(.ipv6(address)) }
            }
        }
        return found
    }

    /// Where the name at `start` ends: past its labels' closing zero, or past the pointer that ends it, which points
    /// back to a name written earlier. Nil for a name that runs past the message or isn't written as one.
    private static func endOfName(in bytes: [UInt8], at start: Int) -> Int? {
        var index = start
        while index < bytes.count {
            let length = Int(bytes[index])
            switch length & 0xC0 {
            case 0x00:
                if length == 0 { return index + 1 }
                index += 1 + length
            case 0xC0:
                guard index + 1 < bytes.count, (length & 0x3F) << 8 | Int(bytes[index + 1]) < start else { return nil }
                return index + 2
            default:
                return nil
            }
        }
        return nil
    }

    /// `query` sent to `resolver` over `interface`, and the first reply; nil when none comes within `wait`, or the
    /// resolver can't be reached.
    private static func exchange(_ query: Data, with resolver: NWEndpoint, through interface: NWInterface,
                                 wait: TimeInterval) async -> Data? {
        let parameters = NWParameters.udp
        parameters.requiredInterface = interface
        let connection = NWConnection(to: resolver, using: parameters)
        let pending = OSAllocatedUnfairLock<CheckedContinuation<Data?, Never>?>(initialState: nil)
        let finish: @Sendable (Data?) -> Void = { reply in pending.withLock { $0.take() }?.resume(returning: reply) }
        let reply = await withTaskCancellationHandler {
            await withCheckedContinuation { (continuation: CheckedContinuation<Data?, Never>) in
                pending.withLock { $0 = continuation }
                // A cancel that came first had no wait to end.
                if Task.isCancelled { return finish(nil) }
                connection.stateUpdateHandler = { [weak connection] state in
                    switch state {
                    case .ready:
                        guard let ready = connection else { return finish(nil) }
                        ready.send(content: query, completion: .contentProcessed { error in
                            guard error == nil else { return finish(nil) }
                            ready.receiveMessage { data, _, _, _ in finish(data) }
                        })
                    case .waiting, .failed, .cancelled:
                        finish(nil)
                    default:
                        break
                    }
                }
                connection.start(queue: queue)
                queue.asyncAfter(deadline: .now() + wait) { finish(nil) }
            }
        } onCancel: {
            finish(nil)
        }
        connection.cancel()
        return reply
    }
}
