import Foundation
import Observation

/// A host to connect to, the token to send it, and where they came from.
public struct HostLink: Hashable, Sendable {
    public enum Source: Hashable, Sendable {
        /// RELAY_FOR_MAC_HOST and RELAY_FOR_MAC_TOKEN, a development aid: a mock or test host, for this run only.
        case environment
        /// A pairing typed into the pairing window, kept in the Keychain.
        case paired
        /// Relay Host on this Mac, with the token it keeps in its local-token file for a screen here, as on the mini.
        case local
    }

    public var url: URL
    public var token: String
    public var source: Source

    public init(url: URL, token: String, source: Source) {
        self.url = url
        self.token = token
        self.source = source
    }
}

public enum PairingPolicy {
    /// Relay Host on this Mac, as a screen on the mini reaches it.
    public static let localHost = URL(string: "http://127.0.0.1:7788")!

    /// Where Relay Host keeps the token of a screen on its own Mac: `<host>/local-token`, in its Application Support
    /// folder.
    public static func localTokenFile(home: URL) -> URL {
        home.appending(path: "Library/Application Support/Claude Relay/host/local-token", directoryHint: .notDirectory)
    }

    /// The token in that file, or nil when there's no file, this user can't read it, or it holds nothing.
    public static func localToken(in file: URL) -> String? {
        guard let text = try? String(contentsOf: file, encoding: .utf8) else { return nil }
        let token = text.trimmingCharacters(in: .whitespacesAndNewlines)
        return token.isEmpty ? nil : token
    }

    /// Which host Relay for Mac connects to at launch, the first that applies:
    /// 1. RELAY_FOR_MAC_HOST and RELAY_FOR_MAC_TOKEN, both set, for a mock or test host;
    /// 2. the pairing this Mac keeps, as on the MacBook;
    /// 3. Relay Host on this Mac, when its local-token file holds a token, as on the mini.
    /// Nil when none does: the pairing screen.
    public static func link(environment: [String: String], paired: HostLink?, localToken: String?) -> HostLink? {
        if let host = environment["RELAY_FOR_MAC_HOST"].flatMap(APIClient.hostURL(from:)),
           let token = environment["RELAY_FOR_MAC_TOKEN"]?.trimmingCharacters(in: .whitespacesAndNewlines),
           !token.isEmpty {
            return HostLink(url: host, token: token, source: .environment)
        }
        if let paired { return paired }
        return localToken.map { HostLink(url: localHost, token: $0, source: .local) }
    }

    /// What Relay for Mac does once the host refuses `link`'s token.
    public enum AfterRefusal: Hashable, Sendable {
        /// Connect with this instead: the local-token file's token, read again.
        case retry(HostLink)
        /// Give up on the host, so the panel offers pairing.
        case unpair
        /// Go on showing the refusal, with Pair again… beside it.
        case stay
    }

    /// What to do once the host refuses `link`'s token, `retried` saying whether it's the local token read again
    /// after a refusal. The local-token file is the token's source, and Relay Host makes a new token when it loses
    /// the file or its device, so the file is read again and its token tried, once; refused again, or with no token
    /// to read, Relay for Mac gives up for the pairing screen. A token typed in or from the environment stays refused.
    public static func afterRefusal(of link: HostLink, retried: Bool, localToken: String?) -> AfterRefusal {
        guard link.source == .local else { return .stay }
        guard !retried, let localToken else { return .unpair }
        return .retry(HostLink(url: link.url, token: localToken, source: .local))
    }

    /// The host whose saved token to drop when this Mac pairs with `new`: the one it was paired with before, unless
    /// it pairs with that one again, which replaces its token.
    public static func tokenToForget(previous: URL?, new: URL) -> URL? {
        guard let previous, previous != new else { return nil }
        return previous
    }
}

/// The store that follows the host Relay for Mac connects to, and what happens when that host refuses its token, as
/// PairingPolicy says: a local token is read again and tried once more, then the panel offers pairing, and any other
/// stays refused.
@MainActor
@Observable
public final class HostConnector {
    /// The host it connects to, and where its token came from. Nil before the first link, and once it gives up.
    public private(set) var link: HostLink?
    /// The store following `link`'s host.
    public private(set) var store: HostStore?
    /// Whether `link` is the local token read again after the host refused the one before it.
    @ObservationIgnored private var retried = false
    @ObservationIgnored private let localToken: @MainActor () -> String?
    @ObservationIgnored private let makeStore: @MainActor (HostLink) -> HostStore

    /// `localToken` reads the local-token file afresh; `makeStore` makes the store that follows a link's host.
    public init(localToken: @escaping @MainActor () -> String?,
                makeStore: @escaping @MainActor (HostLink) -> HostStore) {
        self.localToken = localToken
        self.makeStore = makeStore
    }

    /// Follows `link`'s host from now on, in place of any other.
    public func connect(_ link: HostLink) {
        connect(link, retried: false)
    }

    /// Follows no host.
    public func disconnect() {
        store?.stop()
        store = nil
        link = nil
    }

    private func connect(_ link: HostLink, retried: Bool) {
        store?.stop()
        let store = makeStore(link)
        self.link = link
        self.store = store
        self.retried = retried
        store.start()
        watch(store)
    }

    /// Acts on the store's connection each time it changes, while it's the store this follows.
    private func watch(_ store: HostStore) {
        withObservationTracking {
            _ = store.connection
        } onChange: { [weak self] in
            Task { @MainActor in self?.connectionChanged(store) }
        }
    }

    private func connectionChanged(_ store: HostStore) {
        guard store === self.store, let link else { return }
        if store.connection == .unauthorized {
            // A retry the host took, then refused later, had a token of its own that the host replaced: that gets a
            // retry of its own.
            switch PairingPolicy.afterRefusal(of: link, retried: retried && !store.isLoaded, localToken: localToken()) {
            case .retry(let next):
                connect(next, retried: true)
                return
            case .unpair:
                disconnect()
                return
            case .stay:
                break
            }
        }
        watch(store)
    }
}
