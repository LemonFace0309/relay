import Foundation
import os

/// A prompt written on this Mac, kept until Claude has it.
public struct OutboxPrompt: Codable, Hashable, Sendable, Identifiable {
    /// Where a prompt is on its way to Claude. It only moves forward.
    public enum Status: String, Codable, Comparable, Sendable {
        /// The host hasn't answered for it yet.
        case unsent
        /// The host has it, and pastes it once the session is idle.
        case queued
        /// Pasted into the session's terminal.
        case sent
        /// Claude Code's UserPromptSubmit hook saw it.
        case delivered
        /// The host refused it, or couldn't deliver it.
        case failed

        init(_ status: PromptStatus) {
            switch status {
            case .sent: self = .sent
            case .delivered: self = .delivered
            case .failed: self = .failed
            default: self = .queued
            }
        }

        public static func < (lhs: Status, rhs: Status) -> Bool { lhs.rank < rhs.rank }

        private var rank: Int {
            switch self {
            case .unsent: 0
            case .queued: 1
            case .sent: 2
            case .delivered: 3
            case .failed: 4
            }
        }
    }

    /// The prompt's own ID. Every retry sends it again, so the host never takes the prompt twice.
    public let id: UUID
    public let session: String
    public let text: String
    public let created: Date
    public internal(set) var status: Status
    /// Why the last try didn't get through, or why the host refused it.
    public internal(set) var lastError: String?
    /// Whether the host has answered for this prompt since the store started. It isn't saved:
    /// after a relaunch every prompt not yet delivered is sent again, and the host's answer
    /// to the repeated ID brings back its status.
    var acknowledged = false

    private enum CodingKeys: String, CodingKey { case id, session, text, created, status, lastError }

    init(id: UUID = UUID(), session: String, text: String, created: Date = .now, status: Status = .unsent) {
        self.id = id
        self.session = session
        self.text = text
        self.created = created
        self.status = status
    }
}

/// The outbox on disk, as JSON in Application Support.
struct OutboxFile {
    let url: URL
    private static let log = Logger(subsystem: "com.charles.relayformac", category: "outbox")

    /// The file for this Mac's user: `~/Library/Application Support/Relay for Mac/outbox.json`.
    static var standardURL: URL {
        URL.applicationSupportDirectory.appending(components: "Relay for Mac", "outbox.json")
    }

    func load() -> [OutboxPrompt] {
        guard FileManager.default.fileExists(atPath: url.path) else { return [] }
        do {
            let decoder = JSONDecoder()
            decoder.dateDecodingStrategy = .iso8601
            return try decoder.decode([OutboxPrompt].self, from: Data(contentsOf: url))
        } catch {
            Self.log.error("Couldn't read the outbox at \(url.path, privacy: .public): \(String(describing: error), privacy: .public)")
            return []
        }
    }

    func save(_ prompts: [OutboxPrompt]) {
        do {
            let encoder = JSONEncoder()
            encoder.dateEncodingStrategy = .iso8601
            encoder.outputFormatting = [.prettyPrinted, .sortedKeys]
            try FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
            try encoder.encode(prompts).write(to: url, options: .atomic)
        } catch {
            Self.log.error("Couldn't save the outbox at \(url.path, privacy: .public): \(String(describing: error), privacy: .public)")
        }
    }
}
