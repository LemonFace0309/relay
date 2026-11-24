import Foundation

/// Why an automatic switch is waiting, in the words the panel shows. A switch stops everything else,
/// replies and background work included; it only waits while you're typing in the conversation on screen.
public enum SwitchHold {
    public static func reason(source: Account) -> String? {
        let place = source.selectedTitle.map { "“\($0)”" } ?? "this conversation"
        return source.unsentDraft == true ? "Waiting to switch: unsent text in \(place) (\(source.label))" : nil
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

/// What a switch still has to fix in the destination's copy of the conversation.
public enum SettingsRepair {
    public static func needsEffort(_ mismatch: [String]?) -> Bool { mismatch?.contains("effort") == true }

    public static func needsPermissionMode(_ mismatch: [String]?) -> Bool { mismatch?.contains("permissionMode") == true }

    public static func permissionMessage(mode: String?, target: String, title: String?) -> String {
        let name = mode.flatMap { PermissionReading.name(mode: $0) } ?? "the same permission mode"
        let place = title.map { "“\($0)”" } ?? "this conversation"
        return "Pick “\(name)” in \(target)’s copy of \(place). Claude didn’t keep it when it opened the conversation there."
    }
}

/// What a switch did: the engine's `switched` result. Every conversation the old account ran moved,
/// replies in progress included ("paused"); `kept` are the ones that cannot move, with the reason.
public struct SwitchResult: Codable, Sendable, Equatable {
    public var moved: [String]
    public var paused: [String]
    public var kept: [KeptConversation]
    /// The journal entry of the conversation this switch moved from the screen; nil when it moved none.
    public var opened: String?

    /// After the move, a problem opening its copy in the other account: everything has moved regardless.
    public static func reopenFailed(target: String, title: String?) -> String {
        "Everything moved to \(target). Open \(title.map { "“\($0)”" } ?? "the conversation") there from its sidebar."
    }

    /// The new account's app was running with an older list, and its quit prompt stopped the reload.
    public static func targetAskingToQuit(target: String, title: String?) -> String {
        "Everything moved to \(target), but Claude there is asking before it quits. Answer it, then open \(title.map { "“\($0)”" } ?? "the conversation") from its sidebar."
    }

    /// The old account's Claude app didn't quit: its quit prompt is up, or an installed app keeps it running.
    /// While it runs it can warm a copy of a conversation that moved, and that copy saves when it closes.
    public static func sourceStillOpen(source: String, target: String) -> String {
        "Claude in \(source) is still open. Quit it before you continue in \(target), so it can’t save over a conversation that moved."
    }

    public func toast(target: String) -> String {
        switch moved.count {
        case 0: return "Now in \(target)"
        case 1: return "Now in \(target) · 1 conversation"
        case let count: return "Now in \(target) · \(count) conversations"
        }
    }

    /// Stays in the panel until the next switch, so the list is there when you go to resume them.
    public var pausedNotice: String? {
        guard !paused.isEmpty else { return nil }
        let names = paused.prefix(3).map { "“\($0)”" }.joined(separator: ", ")
            + (paused.count > 3 ? " and \(paused.count - 3) more" : "")
        return "Paused mid-reply: \(names). Say “continue”\(paused.count == 1 ? "" : " in each") to pick it back up."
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
