import AppKit
import Foundation
import Observation
import RelayHostKit
import ServiceManagement

/// The Macs Relay for Mac knows and the one its panel follows, the store that follows it, setting Relay Host up on
/// this Mac, and whether Relay for Mac opens at login.
@Observable
final class AppModel {
    let environment = RelayEnvironment.current
    /// How Relay for Mac reaches a Mac's host: over Tailscale's own interface for a Mac on the tailnet, so another
    /// VPN's routes can't take it, and through URLSession for any other.
    let transport = AutomaticTransport()
    let hosts: HostList
    let connector: HostConnector
    let openAtLogin: OpenAtLogin
    let localHost: LocalHost
    /// Claude as each account, opened as the one in use (Settings › Claude).
    let claudeApps: ClaudeApps
    /// Whether a chat that finishes notifies, and the notifications themselves.
    let chatNotifySetting: ChatNotifySetting
    let chatNotifier = ChatNotifier()
    let thisMac = ThisMac.current
    /// A host from RELAY_FOR_MAC_HOST and RELAY_FOR_MAC_TOKEN, a development aid: followed for this run alone, in
    /// place of the list's.
    let override: HostLink?
    /// Where the setup window starts the next time it opens.
    var setupStart: SetupFlow.Start = .welcome

    init() {
        let environment = self.environment
        let transport = self.transport
        // Relay Host on this Mac is there while its LaunchAgent is installed: its token file outlives it, so a token
        // alone, after it was turned off, never makes it look reachable.
        let localToken: @MainActor @Sendable () -> String? = {
            LocalHost.existing(environment) == .none ? nil : environment.readLocalToken()
        }
        hosts = HostList(defaults: environment.defaults, tokens: environment.tokens, localURL: environment.localURL,
                         localToken: localToken)
        let notifySetting = ChatNotifySetting(defaults: environment.defaults)
        chatNotifySetting = notifySetting
        let notifier = chatNotifier
        connector = HostConnector(localToken: localToken) { link in
            let store = HostStore(client: APIClient(baseURL: link.url, token: link.token, transport: transport),
                                  defaults: environment.defaults)
            store.wantsChatNotifications = { notifySetting.isOn }
            store.onChatNotification = { notification in Task { await notifier.post(notification) } }
            return store
        }
        // A tour's trial opens at login as a real setup does, in memory only.
        let loginItem: any LoginItemService = if !environment.isSandbox { MainAppLoginItem() }
            else if SetupTour.requested { TourLoginItem() } else { NoLoginItem() }
        openAtLogin = OpenAtLogin(service: loginItem, defaults: environment.defaults)
        localHost = LocalHost(environment: environment)
        claudeApps = ClaudeApps(environment: environment)
        // A click on a chat's notification opens Claude as the account in use, while Relay opens Claude for each.
        chatNotifier.openClaude = { [claudeApps] in await claudeApps.openInUse() }
        let variables = ProcessInfo.processInfo.environment
        override = PairingPolicy.link(environment: variables, paired: nil, localToken: nil)
        if variables["RELAY_FOR_MAC_HOST"] != nil, override == nil {
            let warning = "RELAY_FOR_MAC_HOST needs RELAY_FOR_MAC_TOKEN too, and an http(s) address.\n"
            FileHandle.standardError.write(Data(warning.utf8))
        }
        setupStart = hosts.hosts.isEmpty ? .welcome : .place
        connectActive()
        claudeApps.follow(self)
        openAtLogin.launched()
        Task { await localHost.updateIfNeeded() }
        DevelopmentCapture.runIfRequested(self)
        // macOS 14 can't open a window at launch by itself (defaultLaunchBehavior is macOS 15's): the app opens its
        // own relay://setup, which the setup window takes, as it takes a pairing link.
        if needsSetup, #unavailable(macOS 15) {
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) {
                NSWorkspace.shared.open(URL(string: "relay://setup")!)
            }
        }
    }

    var store: HostStore? { connector.store }
    var link: HostLink? { connector.link }
    var hostURL: URL? { connector.link?.url }
    /// The Mac the panel follows, from the list. Nil with none, and for a development host.
    var activeHost: SavedHost? { override == nil ? hosts.active : nil }
    /// Nothing set up yet: the setup window opens at launch.
    var needsSetup: Bool { override == nil && hosts.hosts.isEmpty }

    /// What the panel calls the Mac it follows: "Mac mini", "This Mac", or the development host's name.
    var activeName: String {
        if let override { return HostStore.shortName(of: override.url) }
        return activeHost?.name ?? "No Mac"
    }

    // MARK: Following a Mac

    /// Follows the list's active Mac, or the development host, or none.
    func connectActive() {
        if let override {
            if connector.link != override { connector.connect(override) }
            return
        }
        hosts.noticeLocalHost()
        guard let host = hosts.active, let link = hosts.link(for: host) else {
            connector.disconnect()
            return
        }
        if connector.link != link || connector.store == nil {
            connector.connect(link)
            learn(from: host.id)
        }
        connector.store?.hostLabel = host.isLocal ? nil : host.name
    }

    /// Follows that Mac in the panel from now on.
    func activate(_ id: String) {
        hosts.activate(id)
        connectActive()
    }

    /// Forgets a Mac: its token, and the panel follows the next. Relay Host on that Mac runs on.
    func forget(_ id: String) {
        let wasActive = hosts.active?.id == id
        hosts.remove(id)
        if wasActive { connectActive() }
    }

    /// Takes in what the Mac's host says of itself once its state arrives: its name and kind.
    private func learn(from id: String) {
        guard let store = connector.store else { return }
        if let info = store.host { hosts.learn(id, name: info.name, model: info.model) }
        if let host = hosts.host(id), !host.isLocal { store.hostLabel = host.name }
        withObservationTracking {
            _ = store.host
        } onChange: { [weak self] in
            Task { @MainActor in
                guard let self, self.connector.store === store else { return }
                self.learn(from: id)
            }
        }
    }

    // MARK: Pairing

    /// Pairs this Mac with the Mac a pairing link names, keeps its token, and follows it.
    func pair(_ link: PairingLink) async throws {
        let paired = try await APIClient.redeem(link, device: thisMac.name, transport: transport)
        try hosts.addRemote(url: link.host, token: paired.token, name: paired.host?.name ?? link.name,
                            model: paired.host?.model)
        connectActive()
    }

    /// Pairs with an address and a token from `python3 -m Host pair` on that Mac: checked against it first.
    func pair(address: String, token: String) async throws {
        guard let url = APIClient.hostURL(from: address) else { throw PairingError.badAddress }
        let token = token.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !token.isEmpty else { throw PairingError.noToken }
        let state: HostState
        do {
            state = try await APIClient(baseURL: url, token: token, transport: transport).state()
        } catch APIError.unauthorized {
            throw PairingError.refused
        }
        try hosts.addRemote(url: url, token: token, name: state.host?.name, model: state.host?.model)
        connectActive()
    }

    // MARK: Relay Host on this Mac

    /// Sets Relay Host up on this Mac, or takes up one already running here, and follows it.
    func setUpHere(keepAwake: Bool) async throws {
        try await localHost.installHere()
        hosts.addLocal(model: thisMac.model)
        connectActive()
        if keepAwake, let store {
            try? await waitUntilLoaded(store)
            try? await store.setKeepAwake(true)
        }
    }

    /// Waits for the store's first state, ten seconds at most.
    func waitUntilLoaded(_ store: HostStore) async throws {
        let deadline = Date.now.addingTimeInterval(10)
        while !store.isLoaded, Date.now < deadline { try await Task.sleep(for: .milliseconds(100)) }
    }

    /// Turns Relay Host off on this Mac: its servers and chats stop, and it no longer starts at login. The panel
    /// follows another Mac if there is one; This Mac stays in the list, to set up again.
    func turnOffHere() async throws {
        try await localHost.turnOff()
        if hosts.active?.isLocal == true, let other = hosts.hosts.first(where: { !$0.isLocal }) {
            hosts.activate(other.id)
        }
        connectActive()
    }

    // MARK: Opening links

    /// relay://pair?… starts setup at its pairing step, with the link in it.
    func open(_ url: URL) {
        guard let link = PairingLink(url.absoluteString) else { return }
        setupStart = .pair(link)
    }
}

enum PairingError: LocalizedError {
    case badAddress, noToken, refused

    var errorDescription: String? {
        switch self {
        case .badAddress: "Enter the Mac's address, such as https://mac-mini.your-tailnet.ts.net."
        case .noToken: "Paste the token that python3 -m Host pair printed on that Mac."
        case .refused: "That Mac didn't accept this token. Make a new one there and paste it again."
        }
    }
}

/// Relay for Mac itself as a login item, through SMAppService. It needs nothing in the app's Info.plist.
struct MainAppLoginItem: LoginItemService {
    var isEnabled: Bool { SMAppService.mainApp.status == .enabled }
    /// Only an app opens at login: a build run bare, from swift run, has no app around it to register.
    var isAvailable: Bool { Bundle.main.bundleURL.pathExtension == "app" }
    func register() throws { try SMAppService.mainApp.register() }
    func unregister() throws { try SMAppService.mainApp.unregister() }
}

/// A trial run registers nothing to open at login.
struct NoLoginItem: LoginItemService {
    var isEnabled: Bool { false }
    var isAvailable: Bool { false }
    func register() throws {}
    func unregister() throws {}
}

/// A tour's trial: opens at login as far as it shows, and registers nothing with the system.
final class TourLoginItem: LoginItemService {
    private(set) var isEnabled = false
    var isAvailable: Bool { true }
    func register() throws { isEnabled = true }
    func unregister() throws { isEnabled = false }
}
