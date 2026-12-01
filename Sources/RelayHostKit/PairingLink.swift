import Foundation

/// A link that pairs this Mac with Relay on another Mac: `relay://pair?host=<its address>&code=<a one-time
/// code>&name=<its name>`. Relay on that Mac makes it (Make Link…, under "Access to …" on the Mac's page in Relay's Settings), and it works once, for 15
/// minutes. The address is the host as Tailscale publishes it on the tailnet.
public struct PairingLink: Hashable, Sendable {
    public static let scheme = "relay"

    /// The host's address, such as https://mini.tailnet.ts.net.
    public var host: URL
    public var code: String
    /// The Mac's own name, to show before it's reached.
    public var name: String?

    public init(host: URL, code: String, name: String? = nil) {
        self.host = host
        self.code = code
        self.name = name
    }

    /// The link in `text` however it was pasted: alone, or inside a sentence, quotes or angle brackets, with spaces
    /// or a line break around it. Nil when there's no pairing link with an http(s) address and a code in it.
    public init?(_ text: String) {
        guard let start = text.range(of: "\(Self.scheme)://", options: .caseInsensitive) else { return nil }
        let tail = text[start.lowerBound...]
        let end = tail.firstIndex { $0.isWhitespace || "\"'<>`)]".contains($0) } ?? tail.endIndex
        guard let components = URLComponents(string: String(tail[..<end])),
              components.scheme?.lowercased() == Self.scheme, components.host?.lowercased() == "pair" else {
            return nil
        }
        let items = Dictionary((components.queryItems ?? []).compactMap { item in item.value.map { (item.name, $0) } },
                               uniquingKeysWith: { first, _ in first })
        guard let address = items["host"], let host = APIClient.hostURL(from: address),
              let code = items["code"]?.trimmingCharacters(in: .whitespaces), !code.isEmpty else { return nil }
        let name = items["name"]?.trimmingCharacters(in: .whitespacesAndNewlines)
        self.init(host: host, code: code, name: name?.isEmpty == false ? name : nil)
    }

    /// The link, every part percent-encoded.
    public var url: URL {
        var components = URLComponents()
        components.scheme = Self.scheme
        components.host = "pair"
        components.queryItems = [URLQueryItem(name: "host", value: host.absoluteString),
                                 URLQueryItem(name: "code", value: code)]
            + (name.map { [URLQueryItem(name: "name", value: $0)] } ?? [])
        // URLQueryItem leaves ":" "/" "&" "=" "+" as they are in a value; the host does too, so it reads back whole.
        components.percentEncodedQuery = components.queryItems?.map { item in
            "\(item.name)=\(Self.encode(item.value ?? ""))"
        }.joined(separator: "&")
        return components.url!
    }

    /// What to call the Mac before it's reached: its name, or its address's first label.
    public var displayName: String { name ?? HostStore.shortName(of: host) }

    /// RFC 3986's unreserved characters, ASCII only: everything else, a letter with an accent among it, is encoded.
    private static let unreserved = CharacterSet(
        charactersIn: "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~")

    private static func encode(_ value: String) -> String {
        value.addingPercentEncoding(withAllowedCharacters: unreserved) ?? ""
    }
}
