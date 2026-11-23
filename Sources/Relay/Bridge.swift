import Foundation
import RelayCore

enum BridgeError: LocalizedError {
    case message(String)
    case waiting(String)
    var errorDescription: String? {
        switch self { case .message(let text), .waiting(let text): text }
    }
}

actor Bridge {
    let engine: URL

    init(engine: URL) { self.engine = engine }

    func request(_ action: String, payload: Data = Data("{}".utf8)) throws -> Snapshot {
        let process = Process()
        process.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
        process.environment = ProcessInfo.processInfo.environment.merging(["PYTHONDONTWRITEBYTECODE": "1"]) { _, new in new }
        process.arguments = [engine.path, action.hasPrefix("desktop-") ? "desktop-api" : "api",
                             action.hasPrefix("desktop-") ? String(action.dropFirst(8)) : action]
        let input = Pipe(), output = Pipe()
        process.standardInput = input
        process.standardOutput = output
        process.standardError = FileHandle.nullDevice
        // Weak: a cancelled item stays queued until its deadline and must not keep the process and its pipes.
        let timeout = DispatchWorkItem { [weak process] in if process?.isRunning == true { process?.terminate() } }
        try process.run()
        let allowedTime: Double = ["desktop-shared-tools", "desktop-move-all"].contains(action) ? 180 : 50
        DispatchQueue.global().asyncAfter(deadline: .now() + allowedTime, execute: timeout)
        input.fileHandleForWriting.write(payload)
        try? input.fileHandleForWriting.close()
        let data = output.fileHandleForReading.readDataToEndOfFile()
        process.waitUntilExit()
        timeout.cancel()
        struct Response: Decodable {
            var ok: Bool
            var error: String?
            var data: Snapshot?
            var retryable: Bool?
        }
        guard let response = try? JSONDecoder().decode(Response.self, from: data) else {
            throw BridgeError.message("Relay couldn’t reach its local helper. Check that Xcode Command Line Tools are installed.")
        }
        guard response.ok, let snapshot = response.data else {
            if response.retryable == true { throw BridgeError.waiting(response.error ?? "Claude is still working.") }
            throw BridgeError.message(response.error ?? "The operation did not finish. Try again.")
        }
        return snapshot
    }

    func loadLocal(directory: URL) throws -> Snapshot { try Snapshot.load(directory: directory) }
}
