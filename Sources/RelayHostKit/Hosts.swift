import Foundation
import Observation

/// Where the token of a Mac paired by link or by hand is kept, by the Mac's address: the Keychain in the app, memory
/// or a file in tests and trial runs.
@MainActor
public protocol TokenStore: AnyObject {
    func token(for host: URL) -> String?
    func save(_ token: String, for host: URL) throws
    func delete(for host: URL)
}

/// A Mac whose Relay Host this Mac knows: this Mac itself, where Relay Host keeps the token for a screen here, or
/// another Mac, paired once, whose token is in the TokenStore.
public struct SavedHost: Codable, Hashable, Identifiable, Sendable {
    public enum Kind: String, Codable, Hashable, Sendable {
        /// Relay Host on this Mac, reached over loopback with the token in its local-token file.
        case local
        /// Relay Host on another Mac, reached over the tailnet with a token of this Mac's own.
        case remote
    }

    /// The one local host's ID.
    public static let localID = "local"

    public var id: String
    /// What the list calls it: the Mac's own name, or one chosen in Settings.
    public var name: String
    public var url: URL
    public var kind: Kind
    /// "Mac mini", "MacBook Pro": its picture. Nil until its host says.
    public var model: String?
    /// The name was chosen in Settings, so the host's own name doesn't replace it.
    public var customName: Bool

    public init(id: String, name: String, url: URL, kind: Kind, model: String? = nil, customName: Bool = false) {
        self.id = id
        self.name = name
        self.url = url
        self.kind = kind
        self.model = model
        self.customName = customName
    }

    public var isLocal: Bool { kind == .local }
}

/// The Macs Relay for Mac knows, and which one its panel follows. It keeps the list in the defaults and each paired
/// Mac's token in the TokenStore, and moves a pairing from before there was a list (one host address in the defaults,
/// its token in the Keychain) into it the first time. Relay Host on this Mac joins the list by itself once its
/// local-token file holds a token, as on a Mac mini that runs it.
@MainActor
@Observable
public final class HostList {
    /// This Mac first, then the others in the order they were added.
    public private(set) var hosts: [SavedHost] = []
    /// The Mac the panel follows. Nil with no Mac at all.
    public private(set) var activeID: String?

    @ObservationIgnored private let defaults: UserDefaults
    @ObservationIgnored private let tokens: any TokenStore
    @ObservationIgnored private let localURL: URL
    @ObservationIgnored private let localToken: @MainActor () -> String?

    static let hostsKey = "hosts"
    static let activeKey = "activeHost"
    /// Where the one pairing before the list kept the host's address.
    static let legacyKey = "hostURL"

    /// `localToken` reads Relay Host's local-token file on this Mac afresh; `localURL` is where that host listens.
    public init(defaults: UserDefaults, tokens: any TokenStore, localURL: URL = PairingPolicy.localHost,
                localToken: @escaping @MainActor () -> String?) {
        self.defaults = defaults
        self.tokens = tokens
        self.localURL = localURL
        self.localToken = localToken
        load()
        noticeLocalHost()
    }

    /// The Mac the panel follows: the one chosen, else the first.
    public var active: SavedHost? {
        hosts.first { $0.id == activeID } ?? hosts.first
    }

    public var local: SavedHost? { hosts.first(where: \.isLocal) }

    public func host(_ id: String?) -> SavedHost? {
        hosts.first { $0.id == id }
    }

    /// How to reach the Mac: its address and a token. Nil while there's no token, as when Relay Host on this Mac isn't
    /// set up or was turned off, or a paired Mac's token was removed from the Keychain.
    public func link(for host: SavedHost) -> HostLink? {
        switch host.kind {
        case .local:
            return localToken().map { HostLink(url: host.url, token: $0, source: .local) }
        case .remote:
            return tokens.token(for: host.url).map { HostLink(url: host.url, token: $0, source: .paired) }
        }
    }

    // MARK: Changing the list

    /// Keeps a Mac paired by link or by hand, with its token, and follows it. Pairing again with a Mac already in
    /// the list replaces its token and keeps its place, and any name chosen for it.
    @discardableResult
    public func addRemote(url: URL, token: String, name: String?, model: String?) throws -> SavedHost {
        try tokens.save(token, for: url)
        let named = name?.trimmingCharacters(in: .whitespacesAndNewlines)
        let id: String
        if let index = hosts.firstIndex(where: { $0.kind == .remote && $0.url == url }) {
            if let named, !named.isEmpty, !hosts[index].customName { hosts[index].name = named }
            if let model { hosts[index].model = model }
            id = hosts[index].id
        } else {
            let host = SavedHost(id: UUID().uuidString, name: named?.isEmpty == false ? named! : HostStore.shortName(of: url),
                                 url: url, kind: .remote, model: model)
            hosts.append(host)
            id = host.id
        }
        activeID = id
        save()
        return host(id)!
    }

    /// Adds Relay Host on this Mac, once it's set up here, and follows it.
    @discardableResult
    public func addLocal(model: String?) -> SavedHost {
        if local == nil {
            hosts.insert(SavedHost(id: SavedHost.localID, name: "This Mac", url: localURL, kind: .local, model: model),
                         at: 0)
        }
        activeID = SavedHost.localID
        save()
        return local!
    }

    /// Forgets a Mac, and a paired Mac's token with it. The panel follows the next one.
    public func remove(_ id: String) {
        guard let index = hosts.firstIndex(where: { $0.id == id }) else { return }
        let removed = hosts.remove(at: index)
        if removed.kind == .remote { tokens.delete(for: removed.url) }
        if activeID == id { activeID = hosts.first?.id }
        save()
    }

    /// Names a Mac in Settings; an empty name gives it back its own.
    public func rename(_ id: String, to name: String, own: String? = nil) {
        guard let index = hosts.firstIndex(where: { $0.id == id }) else { return }
        let trimmed = name.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmed.isEmpty {
            hosts[index].customName = false
            if let own, !own.isEmpty { hosts[index].name = own }
        } else {
            hosts[index].name = trimmed
            hosts[index].customName = true
        }
        save()
    }

    /// Follows that Mac in the panel.
    public func activate(_ id: String) {
        guard host(id) != nil, activeID != id else { return }
        activeID = id
        save()
    }

    /// What a Mac's host says of itself: its name, unless one was chosen here, and its kind. This Mac keeps its name.
    public func learn(_ id: String, name: String?, model: String?) {
        guard let index = hosts.firstIndex(where: { $0.id == id }) else { return }
        var host = hosts[index]
        if host.kind == .remote, !host.customName, let name, !name.isEmpty { host.name = name }
        if let model, !model.isEmpty { host.model = model }
        guard host != hosts[index] else { return }
        hosts[index] = host
        save()
    }

    /// Adds Relay Host on this Mac once its token file holds a token, as when it was set up from Terminal, or by a
    /// trial of it. True when it was added.
    @discardableResult
    public func noticeLocalHost() -> Bool {
        guard local == nil, localToken() != nil else { return false }
        hosts.insert(SavedHost(id: SavedHost.localID, name: "This Mac", url: localURL, kind: .local), at: 0)
        if activeID == nil { activeID = SavedHost.localID }
        save()
        return true
    }

    // MARK: Keeping it

    private func load() {
        if let data = defaults.data(forKey: Self.hostsKey),
           let saved = try? JSONDecoder().decode([SavedHost].self, from: data) {
            hosts = saved
            activeID = defaults.string(forKey: Self.activeKey)
            return
        }
        // The one pairing from before the list: it came before Relay Host on this Mac, so the panel follows it.
        if let address = defaults.string(forKey: Self.legacyKey), let url = URL(string: address),
           tokens.token(for: url) != nil {
            let host = SavedHost(id: UUID().uuidString, name: HostStore.shortName(of: url), url: url, kind: .remote)
            hosts = [host]
            activeID = host.id
        }
        save()
        defaults.removeObject(forKey: Self.legacyKey)
    }

    private func save() {
        hosts = hosts.filter(\.isLocal) + hosts.filter { !$0.isLocal }  // this Mac first, the rest as they came
        if let data = try? JSONEncoder().encode(hosts) { defaults.set(data, forKey: Self.hostsKey) }
        defaults.set(activeID, forKey: Self.activeKey)
    }
}

/// A TokenStore in memory, for tests and previews.
@MainActor
public final class MemoryTokenStore: TokenStore {
    public private(set) var tokens: [URL: String]

    public init(_ tokens: [URL: String] = [:]) {
        self.tokens = tokens
    }

    public func token(for host: URL) -> String? { tokens[host] }
    public func save(_ token: String, for host: URL) throws { tokens[host] = token }
    public func delete(for host: URL) { tokens[host] = nil }
}
