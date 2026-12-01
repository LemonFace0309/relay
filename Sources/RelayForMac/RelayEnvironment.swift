import AppKit
import Foundation
import RelayHostKit

/// Where Relay for Mac keeps what it keeps, and the Relay Host it sets up on this Mac: the real places, or a trial's.
///
/// With RELAY_FOR_MAC_SANDBOX set to a folder, a run is a trial that touches nothing of the real setup: its own
/// defaults, tokens in a file in that folder instead of the Keychain, no login item, and a Relay Host of its own on
/// another port and LaunchAgent, whose root is in that folder. RELAY_FOR_MAC_SANDBOX_RESET=1 starts it from nothing.
/// RELAY_FOR_MAC_MODEL ("MacBook Pro") and RELAY_FOR_MAC_APPEARANCE (light, dark) show the app as on another Mac.
struct RelayEnvironment {
    /// The trial's folder, or nil for the real setup.
    let sandbox: URL?
    let defaults: UserDefaults
    let tokens: any TokenStore
    /// Relay Host on this Mac: where it listens, its token file, the folder Relay for Mac installs it to, and the
    /// variables its commands run with.
    let localURL: URL
    let localTokenFile: URL
    let runtime: URL
    let label: String
    let hostVariables: [String: String]
    let modelOverride: String?
    /// A development tour's stand-in for installing Relay Host, in a trial only (RELAY_FOR_MAC_TOUR_FAKE_INSTALL=1):
    /// setting This Mac up walks through its steps, installs nothing, and leaves this file to say it's set up. The
    /// trial's port is then whatever answers there with the token in the trial's local-token file, as
    /// scripts/mock-host.py does.
    let fakeInstallMarker: URL?

    static let current = RelayEnvironment(ProcessInfo.processInfo.environment)

    static let support = FileManager.default.homeDirectoryForCurrentUser
        .appending(path: "Library/Application Support/Claude Relay", directoryHint: .isDirectory)

    init(_ environment: [String: String]) {
        modelOverride = environment["RELAY_FOR_MAC_MODEL"].flatMap { $0.isEmpty ? nil : $0 }
        if let path = environment["RELAY_FOR_MAC_SANDBOX"], !path.isEmpty {
            let folder = URL(fileURLWithPath: (path as NSString).expandingTildeInPath, isDirectory: true)
            try? FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
            sandbox = folder
            // FNV-1a of the folder's path: the same suite at every launch, which Swift's own hashValue isn't.
            let fnv = folder.path.utf8.reduce(UInt64(0xcbf29ce484222325)) { ($0 ^ UInt64($1)) &* 0x100000001b3 }
            let suite = "dev.relay.mac.sandbox." + String(fnv, radix: 36)
            if environment["RELAY_FOR_MAC_SANDBOX_RESET"] == "1" {
                UserDefaults().removePersistentDomain(forName: suite)
                try? FileManager.default.removeItem(at: folder.appending(path: "tokens.json"))
            }
            defaults = UserDefaults(suiteName: suite) ?? .standard
            tokens = FileTokenStore(file: folder.appending(path: "tokens.json"))
            let port = environment["RELAY_FOR_MAC_SANDBOX_PORT"].flatMap(Int.init) ?? 7790
            localURL = URL(string: "http://127.0.0.1:\(port)")!
            let root = folder.appending(path: "host-root", directoryHint: .isDirectory)
            localTokenFile = root.appending(path: "host/local-token")
            runtime = folder.appending(path: "runtime", directoryHint: .isDirectory)
            label = "dev.relay.host.sandbox"
            hostVariables = ["RELAY_HOST_ROOT": root.path, "RELAY_HOST_PORT": String(port), "RELAY_HOST_LABEL": label]
            fakeInstallMarker = environment["RELAY_FOR_MAC_TOUR_FAKE_INSTALL"] == "1"
                ? folder.appending(path: "fake-install") : nil
            if fakeInstallMarker != nil, environment["RELAY_FOR_MAC_SANDBOX_RESET"] == "1" {
                try? FileManager.default.removeItem(at: folder.appending(path: "fake-install"))
            }
        } else {
            sandbox = nil
            defaults = .standard
            tokens = KeychainTokenStore()
            localURL = PairingPolicy.localHost
            localTokenFile = PairingPolicy.localTokenFile(home: FileManager.default.homeDirectoryForCurrentUser)
            runtime = Self.support.appending(path: "runtime", directoryHint: .isDirectory)
            label = "dev.relay.host"
            hostVariables = [:]
            fakeInstallMarker = nil
        }
    }

    var isSandbox: Bool { sandbox != nil }

    /// The token Relay Host keeps for a screen on this Mac, as its file holds it now.
    func readLocalToken() -> String? {
        PairingPolicy.localToken(in: localTokenFile)
    }

    /// Light or dark, when a trial asks for one.
    static func applyAppearance() {
        switch ProcessInfo.processInfo.environment["RELAY_FOR_MAC_APPEARANCE"] {
        case "light": NSApp.appearance = NSAppearance(named: .aqua)
        case "dark": NSApp.appearance = NSAppearance(named: .darkAqua)
        default: break
        }
    }
}

/// Tokens in a JSON file only this user can read, for a trial: the Keychain is the real setup's.
@MainActor
final class FileTokenStore: TokenStore {
    private let file: URL
    nonisolated init(file: URL) { self.file = file }

    private func read() -> [String: String] {
        guard let data = try? Data(contentsOf: file),
              let tokens = try? JSONDecoder().decode([String: String].self, from: data) else { return [:] }
        return tokens
    }

    private func write(_ tokens: [String: String]) throws {
        try JSONEncoder().encode(tokens).write(to: file, options: .atomic)
        try FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: file.path)
    }

    func token(for host: URL) -> String? { read()[host.absoluteString] }

    func save(_ token: String, for host: URL) throws {
        var tokens = read()
        tokens[host.absoluteString] = token
        try write(tokens)
    }

    func delete(for host: URL) {
        var tokens = read()
        tokens[host.absoluteString] = nil
        try? write(tokens)
    }
}

/// The Keychain, as the paired Macs' tokens have always been kept: one generic password per host address.
@MainActor
final class KeychainTokenStore: TokenStore {
    nonisolated init() {}
    func token(for host: URL) -> String? { Keychain.token(for: host) }
    func save(_ token: String, for host: URL) throws { try Keychain.save(token, for: host) }
    func delete(for host: URL) { Keychain.delete(for: host) }
}
