import AppKit
import Observation
import RelayHostKit

/// The paired host, the store that follows it, and what the window shows.
@Observable
final class AppModel {
    private(set) var store: HostStore?
    private(set) var hostURL: URL?
    var selection: String? {
        didSet { UserDefaults.standard.set(selection, forKey: Keys.selection) }
    }
    /// Unsent text in each session's composer.
    var drafts: [String: String] = [:]
    var showsPairing = false
    var showsNewSession = false
    var showsAddPlan = false
    var showsChecks = false

    @ObservationIgnored let notifier = Notifier()

    private enum Keys {
        static let host = "hostURL"
        static let selection = "selectedSession"
    }

    init() {
        selection = UserDefaults.standard.string(forKey: Keys.selection)
        notifier.onOpen = { [weak self] session in self?.selection = session }
        if let saved = UserDefaults.standard.string(forKey: Keys.host).flatMap(URL.init(string:)),
           let token = Keychain.token(for: saved) {
            connect(to: saved, token: token)
        } else {
            showsPairing = true
        }
        pairFromEnvironment()
    }

    /// A development aid. With RELAY_FOR_MAC_HOST and RELAY_FOR_MAC_TOKEN set, the app pairs at launch as the
    /// Pair sheet would, so a build can run against scripts/mock-host.py without typing into the sheet.
    private func pairFromEnvironment() {
        let environment = ProcessInfo.processInfo.environment
        guard let host = environment["RELAY_FOR_MAC_HOST"], let token = environment["RELAY_FOR_MAC_TOKEN"] else { return }
        Task {
            do {
                try await pair(host: host, token: token)
            } catch {
                FileHandle.standardError.write(Data("Pairing with \(host) failed: \(error.localizedDescription)\n".utf8))
            }
        }
    }

    /// Checks the address and token against the host, then keeps the token in the Keychain and connects.
    func pair(host: String, token: String) async throws {
        guard let url = APIClient.hostURL(from: host) else { throw PairingError.badAddress }
        let token = token.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !token.isEmpty else { throw PairingError.noToken }
        do {
            _ = try await APIClient(baseURL: url, token: token).state()
        } catch APIError.unauthorized {
            throw PairingError.refused
        }
        try Keychain.save(token, for: url)
        if let old = hostURL, old != url { Keychain.delete(for: old) }
        UserDefaults.standard.set(url.absoluteString, forKey: Keys.host)
        connect(to: url, token: token)
        showsPairing = false
    }

    /// Forgets the host and its token.
    func unpair() {
        store?.stop()
        store = nil
        if let hostURL { Keychain.delete(for: hostURL) }
        hostURL = nil
        UserDefaults.standard.removeObject(forKey: Keys.host)
        showsPairing = true
    }

    private func connect(to url: URL, token: String) {
        store?.stop()
        let store = HostStore(client: APIClient(baseURL: url, token: token), outboxURL: HostStore.standardOutboxURL)
        store.onRequestOpened = { [weak self, weak store] request in
            guard let self, let store else { return }
            notifier.requestOpened(request, in: store)
        }
        store.start()
        self.store = store
        hostURL = url
        // macOS asks once; after that this returns the answer already given.
        Task { await notifier.requestAuthorization() }
    }
}

enum PairingError: LocalizedError {
    case badAddress, noToken, refused

    var errorDescription: String? {
        switch self {
        case .badAddress: "Enter the host's address, such as https://charless-mac-mini-m6.tailnet.ts.net."
        case .noToken: "Paste the token from python3 -m Host pair on the mini."
        case .refused: "The host didn't accept this token. Run python3 -m Host pair on the mini again and paste the new one."
        }
    }
}
