import Foundation

/// Why an automatic switch is waiting, in the words the panel shows.
///
/// Covers what the source window shows. Whether the destination's own copy of the
/// conversation has a draft needs conversation IDs, so the engine reports that one.
public enum SwitchHold {
    public static func reason(source: Account) -> String? {
        let place = source.selectedTitle.map { "“\($0)”" } ?? "this conversation"
        if source.unsentDraft == true { return "Waiting to switch: unsent text in \(place) (\(source.label))" }
        if source.backgroundWork == true { return "Waiting to switch: background work in \(place) (\(source.label))" }
        return nil
    }

    /// The quiet line for a wait the engine reported during an automatic attempt.
    public static func waiting(_ message: String) -> String { "Waiting to switch: " + message }
}

/// The line under the Switch button: the conversation on screen, and every other one the switch takes along.
public enum SwitchSummary {
    public static func moves(title: String, others: Int?) -> String {
        switch others ?? 0 {
        case 0: return "Moves “\(title)”"
        case 1: return "Moves “\(title)” and 1 other conversation"
        case let count: return "Moves “\(title)” and \(count) other conversations"
        }
    }
}

/// A switch whose wait message is on screen, rechecked so the message clears once its cause does.
public struct WaitingSwitch: Equatable, Sendable {
    public var source: String
    public var target: String
    public var message: String

    public init(source: String, target: String, message: String) {
        self.source = source
        self.target = target
        self.message = message
    }

    /// Whether a recheck that started for this wait may still change the panel: nothing else
    /// replaced the message, no switch cleared it, and nothing is running meanwhile.
    public func stillShown(current: WaitingSwitch?, error: String?, busy: Bool) -> Bool {
        current == self && error == message && !busy
    }
}

/// What a switch still has to fix in the destination's copy of the conversation.
public enum SettingsRepair {
    public static func needsEffort(_ mismatch: [String]?) -> Bool { mismatch?.contains("effort") == true }

    public static func needsPermissionMode(_ mismatch: [String]?) -> Bool { mismatch?.contains("permissionMode") == true }

    public static func permissionMessage(mode: String?, target: String, title: String?) -> String {
        let name = mode.flatMap { PermissionReading.name(mode: $0) } ?? "the same permission mode"
        let place = title.map { "“\($0)”" } ?? "this conversation"
        return "Pick “\(name)” in \(target)’s copy of \(place), then switch again. Claude didn’t keep it when it opened the conversation there."
    }
}

/// What "move all conversations" did: the engine's `moveAll` result.
public struct MoveAllResult: Codable, Sendable, Equatable {
    public var moved: [String]
    public var kept: [KeptConversation]
    public var owners: Int

    public func summary(target: String) -> String { Self.summary(count: moved.count, target: target) }

    public static func summary(count: Int, target: String) -> String {
        switch count {
        case 0: return "No other conversations needed moving to \(target)."
        case 1: return "Moved 1 conversation to \(target)."
        default: return "Moved \(count) conversations to \(target)."
        }
    }

    /// The toast after a switch that also carried the source's other conversations over.
    public func afterSwitch(target: String) -> String {
        switch moved.count {
        case 0: return "Now in \(target)"
        case 1: return "Now in \(target), with 1 other conversation."
        default: return "Now in \(target), with \(moved.count) other conversations."
        }
    }

    public func keptNotice(source: String) -> String? {
        guard !kept.isEmpty else { return nil }
        let names = kept.map { "“\($0.title)” (\($0.reason))" }.joined(separator: ", ")
        return "Kept in \(source): \(names)."
    }
}

public struct KeptConversation: Codable, Sendable, Equatable {
    public var title: String
    public var reason: String
}
