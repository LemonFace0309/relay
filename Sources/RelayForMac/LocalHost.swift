import Foundation
import Observation
import RelayHostKit

/// Setting Relay Host up on this Mac: what it needs, installing it from the copy inside Relay for Mac, and turning it
/// off. Relay Host is Python from the system's Command Line Tools, with tmux and Claude Code; Relay for Mac copies
/// its own Relay Host into Application Support (`runtime`) and installs its LaunchAgent from there, so moving or
/// updating the app never pulls it out from under the chats. A Relay Host installed some other way, as from a checkout
/// of the repository, is left to whoever installed it: Relay for Mac only connects to it.
@MainActor
@Observable
final class LocalHost {
    enum Requirement: String, CaseIterable, Identifiable, Sendable {
        case commandLineTools, tmux, claude
        var id: String { rawValue }
    }

    enum Found: Equatable, Sendable {
        case checking
        /// There, with its version when it says one.
        case ok(String?)
        /// Not there, or too old: what to run, and why it won't do when that's more than missing ("" when it isn't).
        case missing(command: String?, note: String)
    }

    enum Install: Equatable {
        case idle
        case working(String)
        case done
        case failed(String)
    }

    /// How Relay Host stands on this Mac before setup.
    enum Existing: Equatable {
        /// Not installed.
        case none
        /// Installed by Relay for Mac, from `runtime`.
        case ours
        /// Installed some other way, from that folder: Relay for Mac connects to it and leaves it be.
        case elsewhere(String)
    }

    private(set) var found: [Requirement: Found] = [:]
    private(set) var install: Install = .idle
    private(set) var existing: Existing = .none
    private let environment: RelayEnvironment

    init(environment: RelayEnvironment) {
        self.environment = environment
        for requirement in Requirement.allCases { found[requirement] = .checking }
    }

    var ready: Bool { Requirement.allCases.allSatisfy { if case .ok = found[$0] { true } else { false } } }

    /// Some requirement is still being looked for, as on the first look.
    var checking: Bool { found.values.contains(.checking) }

    // MARK: What it needs

    /// Looks for each requirement afresh. Nothing here runs /usr/bin/python3, which asks to install the Command Line
    /// Tools in a dialog of its own when they aren't there: whether they are is xcode-select's to say.
    func check() async {
        existing = Self.existing(environment)
        if let missing = SetupTour.missingRequirements {
            // A development tour's look at a Mac with nothing installed (SetupTour).
            found = missing
            return
        }
        async let tools = Self.commandLineTools()
        async let tmux = Self.tmux()
        async let claude = Self.claude()
        let results = await (tools, tmux, claude)
        found[.commandLineTools] = results.0
        found[.tmux] = results.1
        found[.claude] = results.2
    }

    nonisolated private static func commandLineTools() async -> Found {
        let result = await Shell.run("/usr/bin/xcode-select", ["-p"])
        guard result.status == 0, !result.out.isEmpty else {
            return .missing(command: "xcode-select --install", note: "")
        }
        return .ok(nil)
    }

    nonisolated private static func tmux() async -> Found {
        let brew = ["/opt/homebrew/bin/brew", "/usr/local/bin/brew"].first(where: Shell.isExecutable)
        guard let tmux = ["/opt/homebrew/bin/tmux", "/usr/local/bin/tmux", "/opt/local/bin/tmux"]
            .first(where: Shell.isExecutable) else {
            return brew == nil ? .missing(command: nil, note: "Install Homebrew from brew.sh, then: brew install tmux")
                : .missing(command: "brew install tmux", note: "")
        }
        let said = await Shell.run(tmux, ["-V"]).out
        guard let version = Versions.tmux(said) else { return .ok(nil) }
        guard version >= (3, 3) else {
            return .missing(command: brew == nil ? nil : "brew upgrade tmux",
                            note: "tmux \(version.0).\(version.1) is too old: Relay needs 3.3 or newer")
        }
        return .ok(said.replacingOccurrences(of: "tmux ", with: ""))
    }

    nonisolated private static func claude() async -> Found {
        let home = FileManager.default.homeDirectoryForCurrentUser.path
        guard let claude = ["\(home)/.local/bin/claude", "/opt/homebrew/bin/claude", "/usr/local/bin/claude"]
            .first(where: Shell.isExecutable) else {
            return .missing(command: "curl -fsSL https://claude.ai/install.sh | bash", note: "")
        }
        return .ok(Versions.claude(await Shell.run(claude, ["--version"], timeout: 20).out))
    }

    /// How the LaunchAgent stands: none, Relay for Mac's own, or one that runs from another folder.
    nonisolated static func existing(_ environment: RelayEnvironment) -> Existing {
        if let marker = environment.fakeInstallMarker {
            return FileManager.default.fileExists(atPath: marker.path) ? .ours : .none
        }
        let plist = FileManager.default.homeDirectoryForCurrentUser
            .appending(path: "Library/LaunchAgents/\(environment.label).plist")
        guard let data = try? Data(contentsOf: plist),
              let agent = try? PropertyListSerialization.propertyList(from: data, format: nil) as? [String: Any] else {
            return .none
        }
        let folder = (agent["WorkingDirectory"] as? String).map { URL(fileURLWithPath: $0).standardizedFileURL.path }
        return folder == environment.runtime.standardizedFileURL.path ? .ours : .elsewhere(folder ?? "another folder")
    }

    // MARK: Installing

    /// The Relay Host inside Relay for Mac, or a checkout's when it runs from one, as it does while it's built.
    nonisolated static func bundledHost() -> URL? {
        let fileManager = FileManager.default
        if let resources = Bundle.main.resourceURL?.appending(path: "RelayHost", directoryHint: .isDirectory),
           fileManager.fileExists(atPath: resources.appending(path: "Host/__main__.py").path) {
            return resources
        }
        if let source = ProcessInfo.processInfo.environment["RELAY_HOST_SOURCE"] {
            return URL(fileURLWithPath: source, isDirectory: true)
        }
        // A build run from .build/<configuration>/RelayForMac in a checkout.
        var folder = Bundle.main.executableURL?.deletingLastPathComponent()
        for _ in 0..<4 {
            guard let candidate = folder else { break }
            if fileManager.fileExists(atPath: candidate.appending(path: "Host/__main__.py").path) { return candidate }
            folder = candidate.deletingLastPathComponent()
        }
        return nil
    }

    /// The build of the Relay Host inside Relay for Mac, as its BUILD file names it: what's installed is updated when
    /// it differs.
    nonisolated static func build(at folder: URL) -> String? {
        (try? String(contentsOf: folder.appending(path: "BUILD"), encoding: .utf8))?
            .trimmingCharacters(in: .whitespacesAndNewlines)
    }

    /// Installs Relay Host on this Mac and waits for it to answer. A Relay Host installed some other way is left as
    /// it is, and only waited for.
    func installHere() async throws {
        install = .working("Copying Relay Host")
        do {
            if let marker = environment.fakeInstallMarker {
                // A development tour's stand-in: the same steps at about their real pace, installing nothing.
                try await Task.sleep(for: .seconds(1.1))
                install = .working("Starting Relay Host")
                try await Task.sleep(for: .seconds(1.4))
                FileManager.default.createFile(atPath: marker.path, contents: Data())
            } else if case .elsewhere = Self.existing(environment) {
                install = .working("Waiting for Relay Host")
            } else {
                try await copyRuntime()
                install = .working("Starting Relay Host")
                try await runHost(["install"])
            }
            install = .working("Connecting")
            try await waitForHost()
            install = .done
        } catch {
            install = .failed(error.localizedDescription)
            throw error
        }
    }

    /// Brings the installed Relay Host up to the one inside Relay for Mac, when it's Relay for Mac's own and differs:
    /// its chats run on in tmux while it restarts. True when it was updated.
    @discardableResult
    func updateIfNeeded() async -> Bool {
        guard environment.fakeInstallMarker == nil, Self.existing(environment) == .ours, let source = Self.bundledHost(),
              let bundled = Self.build(at: source), bundled != Self.build(at: environment.runtime) else { return false }
        do {
            try await copyRuntime()
            try await runHost(["install"])
            return true
        } catch {
            return false
        }
    }

    /// Stops Relay Host and its chats on this Mac, and keeps it from starting at login. Its accounts stay.
    func turnOff() async throws {
        if let marker = environment.fakeInstallMarker {
            try? FileManager.default.removeItem(at: marker)
        } else {
            try await runHost(["uninstall"])
        }
        existing = Self.existing(environment)
    }

    private func copyRuntime() async throws {
        guard let source = Self.bundledHost() else { throw SetupError.noBundledHost }
        let runtime = environment.runtime
        try await Task.detached {
            let fileManager = FileManager.default
            let fresh = runtime.deletingLastPathComponent().appending(path: runtime.lastPathComponent + ".new")
            let old = runtime.deletingLastPathComponent().appending(path: runtime.lastPathComponent + ".old")
            try fileManager.createDirectory(at: runtime.deletingLastPathComponent(), withIntermediateDirectories: true)
            try? fileManager.removeItem(at: fresh)
            try fileManager.createDirectory(at: fresh, withIntermediateDirectories: true)
            for part in ["Host", "Contracts"] {
                try fileManager.copyItem(at: source.appending(path: part), to: fresh.appending(path: part))
            }
            for entry in try fileManager.subpathsOfDirectory(atPath: fresh.path) where entry.hasSuffix("__pycache__") {
                try? fileManager.removeItem(at: fresh.appending(path: entry))
            }
            if let build = Self.build(at: source) {
                try build.write(to: fresh.appending(path: "BUILD"), atomically: true, encoding: .utf8)
            }
            try? fileManager.removeItem(at: old)
            if fileManager.fileExists(atPath: runtime.path) { try fileManager.moveItem(at: runtime, to: old) }
            try fileManager.moveItem(at: fresh, to: runtime)
            try? fileManager.removeItem(at: old)
        }.value
    }

    /// `python3 -m Host <arguments>` from the installed copy, or from where an install elsewhere runs.
    private func runHost(_ arguments: [String]) async throws {
        var folder = environment.runtime.path
        if case .elsewhere(let other) = Self.existing(environment) { folder = other }
        let home = FileManager.default.homeDirectoryForCurrentUser.path
        var variables = ["HOME": home, "LANG": "en_US.UTF-8",
                         "PATH": "/opt/homebrew/bin:\(home)/.local/bin:/usr/local/bin:/opt/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"]
        variables.merge(environment.hostVariables) { $1 }
        let result = await Shell.run("/usr/bin/python3", ["-B", "-m", "Host"] + arguments, environment: variables,
                                     directory: folder, timeout: 120)
        guard result.status == 0 else {
            let said = (result.out + "\n" + result.err).trimmingCharacters(in: .whitespacesAndNewlines)
            throw SetupError.hostCommand(said.split(separator: "\n").last.map(String.init) ?? "exit \(result.status)")
        }
    }

    /// Waits up to a minute for Relay Host to make this Mac's token and answer with it.
    private func waitForHost() async throws {
        let deadline = Date.now.addingTimeInterval(60)
        while Date.now < deadline {
            if let token = environment.readLocalToken(),
               (try? await APIClient(baseURL: environment.localURL, token: token).state()) != nil {
                existing = Self.existing(environment)
                return
            }
            try await Task.sleep(for: .milliseconds(500))
        }
        throw SetupError.hostSilent
    }
}

enum SetupError: LocalizedError {
    case noBundledHost, hostSilent, hostCommand(String)

    var errorDescription: String? {
        switch self {
        case .noBundledHost: "This copy of Relay doesn't include Relay Host. Download Relay again."
        case .hostSilent: "Relay Host didn't start within a minute. Its log is in ~/Library/Application Support/Claude Relay/host/logs."
        case .hostCommand(let said): "Relay Host couldn't be set up: \(said)"
        }
    }
}

/// Reading what tools say of their version.
nonisolated enum Versions {
    /// "tmux 3.5a" as (3, 5); "tmux next-3.6" as (3, 6).
    static func tmux(_ said: String) -> (Int, Int)? {
        guard let match = said.firstMatch(of: /(\d+)\.(\d+)/), let major = Int(match.1), let minor = Int(match.2) else {
            return nil
        }
        return (major, minor)
    }

    /// "2.1.332 (Claude Code)" as "2.1.332".
    static func claude(_ said: String) -> String? {
        said.firstMatch(of: /\d+\.\d+\.\d+/).map { String($0.output) }
    }
}

/// What one reader thread fills while another waits on a DispatchGroup for it.
private final class DataBox: @unchecked Sendable {
    nonisolated(unsafe) var data = Data()
    nonisolated init() {}
}

/// Running a tool and reading what it says, off the main thread.
enum Shell {
    struct Result: Sendable {
        let status: Int32
        let out: String
        let err: String
    }

    nonisolated static func isExecutable(_ path: String) -> Bool {
        FileManager.default.isExecutableFile(atPath: path)
    }

    nonisolated static func run(_ executable: String, _ arguments: [String], environment: [String: String]? = nil,
                                directory: String? = nil, timeout: TimeInterval = 10) async -> Result {
        await withCheckedContinuation { continuation in
            DispatchQueue.global(qos: .userInitiated).async {
                let process = Process()
                process.executableURL = URL(fileURLWithPath: executable)
                process.arguments = arguments
                if let environment { process.environment = environment }
                if let directory { process.currentDirectoryURL = URL(fileURLWithPath: directory) }
                let out = Pipe(), err = Pipe()
                process.standardOutput = out
                process.standardError = err
                process.standardInput = FileHandle.nullDevice
                do {
                    try process.run()
                } catch {
                    continuation.resume(returning: Result(status: -1, out: "", err: error.localizedDescription))
                    return
                }
                let timer = DispatchWorkItem { if process.isRunning { process.terminate() } }
                DispatchQueue.global().asyncAfter(deadline: .now() + timeout, execute: timer)
                // Read both to their end before waiting, so a full pipe never holds the tool up: stdout on a queue of
                // its own, into a box only that queue writes until the group says it's done.
                let outBox = DataBox()
                let group = DispatchGroup()
                group.enter()
                DispatchQueue.global().async {
                    outBox.data = out.fileHandleForReading.readDataToEndOfFile()
                    group.leave()
                }
                let errData = err.fileHandleForReading.readDataToEndOfFile()
                group.wait()
                process.waitUntilExit()
                timer.cancel()
                continuation.resume(returning: Result(
                    status: process.terminationStatus,
                    out: String(decoding: outBox.data, as: UTF8.self).trimmingCharacters(in: .whitespacesAndNewlines),
                    err: String(decoding: errData, as: UTF8.self).trimmingCharacters(in: .whitespacesAndNewlines)))
            }
        }
    }
}
