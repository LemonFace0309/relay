import Foundation
import Observation
import RelayHostKit
import ServiceManagement

/// The host Relay for Mac follows, and the store that follows it: the one PairingPolicy picks at launch, or one paired
/// by hand. And whether Relay for Mac opens at login.
@Observable
final class AppModel {
    let connector: HostConnector
    let openAtLogin = OpenAtLogin(service: MainAppLoginItem(), defaults: .standard)

    private enum Keys {
        static let host = "hostURL"
    }

    init() {
        connector = HostConnector(localToken: Self.readLocalToken) { link in
            HostStore(client: APIClient(baseURL: link.url, token: link.token), defaults: .standard)
        }
        let environment = ProcessInfo.processInfo.environment
        let link = PairingPolicy.link(environment: environment, paired: Self.pairing(),
                                      localToken: Self.readLocalToken())
        if environment["RELAY_FOR_MAC_HOST"] != nil, link?.source != .environment {
            let warning = "RELAY_FOR_MAC_HOST needs RELAY_FOR_MAC_TOKEN too, and an http(s) address.\n"
            FileHandle.standardError.write(Data(warning.utf8))
        }
        if let link { connector.connect(link) }
        openAtLogin.launched()
    }

    var store: HostStore? { connector.store }
    /// The host it follows, and where its token came from.
    var link: HostLink? { connector.link }
    var hostURL: URL? { connector.link?.url }

    /// The pairing this Mac keeps: the host's address in the defaults, and its token in the Keychain.
    private static func pairing() -> HostLink? {
        guard let host = pairedHost, let token = Keychain.token(for: host) else { return nil }
        return HostLink(url: host, token: token, source: .paired)
    }

    private static var pairedHost: URL? {
        UserDefaults.standard.string(forKey: Keys.host).flatMap(URL.init(string:))
    }

    /// The token Relay Host keeps for a screen on this Mac, as the file holds it now: the file is its source, and the
    /// host makes a new one when it loses the file or its device.
    private static func readLocalToken() -> String? {
        let home = FileManager.default.homeDirectoryForCurrentUser
        return PairingPolicy.localToken(in: PairingPolicy.localTokenFile(home: home))
    }

    /// Checks the address and token against the host, then connects. The pairing is kept, in the Keychain and the
    /// defaults, in place of the one before, and comes before Relay Host's own token at the next launch.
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
        if let forgotten = PairingPolicy.tokenToForget(previous: Self.pairedHost, new: url) {
            Keychain.delete(for: forgotten)
        }
        UserDefaults.standard.set(url.absoluteString, forKey: Keys.host)
        connector.connect(HostLink(url: url, token: token, source: .paired))
    }

    /// Forgets the pairing and its token, and disconnects.
    func unpair() {
        connector.disconnect()
        if let host = Self.pairedHost { Keychain.delete(for: host) }
        UserDefaults.standard.removeObject(forKey: Keys.host)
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

/// Relay for Mac itself as a login item, through SMAppService. It needs nothing in the app's Info.plist.
struct MainAppLoginItem: LoginItemService {
    var isEnabled: Bool { SMAppService.mainApp.status == .enabled }
    /// Only an app opens at login: a build run bare, from swift run, has no app around it to register.
    var isAvailable: Bool { Bundle.main.bundleURL.pathExtension == "app" }
    func register() throws { try SMAppService.mainApp.register() }
    func unregister() throws { try SMAppService.mainApp.unregister() }
}
