import Foundation
import Observation

/// What Relay for Mac says when a chat finishes a turn: the notification's title (the chat), subtitle (its folder)
/// and body, and the chat it belongs to, so a busy chat's latest replaces its earlier one.
public struct ChatNotification: Hashable, Sendable {
    public var chat: String
    public var title: String
    public var subtitle: String?
    public var body: String

    public init(chat: String, title: String, subtitle: String? = nil, body: String) {
        self.chat = chat
        self.title = title
        self.subtitle = subtitle
        self.body = body
    }
}

/// Which change of a chat's state is worth a notification, and in what words.
public enum ChatFinish {
    /// What a chat is called when no `session.created` or `session.updated` has told this Mac its title yet.
    public static let untitled = "A chat"

    /// The notification for `change`, a chat's new state, or nil. Only a chat that was running notifies, once, as it
    /// leaves running for idle, needs you or error, and only for a change that happens while this Mac is connected
    /// (`live`), not for state it learns on connecting or reconnecting, and not (`transferring`) while a move or a
    /// restart stops chats and brings them back.
    public static func notification(chat: String, title: String?, project: String?, from previous: SessionState?,
                                    to change: SessionStateChange, live: Bool, transferring: Bool) -> ChatNotification? {
        guard live, !transferring, previous == .running else { return nil }
        let body: String
        switch change.state {
        case .idle: body = "Finished"
        case .needsYou: body = "Needs you"
        case .error: body = "Stopped: " + plainError(change.error)
        default: return nil
        }
        let name = title?.trimmingCharacters(in: .whitespacesAndNewlines)
        let folder = project?.trimmingCharacters(in: .whitespacesAndNewlines)
        return ChatNotification(chat: chat, title: name?.isEmpty == false ? name! : untitled,
                                subtitle: folder?.isEmpty == false ? folder : nil, body: body)
    }

    /// StopFailure's type in plain words.
    static func plainError(_ type: String?) -> String {
        type == "rate_limit" ? "hit a usage limit" : "stopped with an error"
    }
}

/// Whether Relay for Mac notifies when a chat finishes: on until Charles turns it off, kept on this Mac.
@MainActor
@Observable
public final class ChatNotifySetting {
    public private(set) var isOn: Bool
    @ObservationIgnored private let defaults: UserDefaults
    static let key = "notifyWhenChatFinishes"

    public init(defaults: UserDefaults) {
        self.defaults = defaults
        isOn = defaults.object(forKey: Self.key) as? Bool ?? true
    }

    public func set(_ on: Bool) {
        isOn = on
        defaults.set(on, forKey: Self.key)
    }
}
