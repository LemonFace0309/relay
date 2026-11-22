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
