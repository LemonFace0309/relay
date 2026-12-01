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
    /// The notification for `change`, a chat's new state, or nil. A turn ends at the first idle, needs you or error
    /// after a state of running, or after none known (a chat already running when this Mac connected). Only a change
    /// that happens while this Mac is connected (`live`) notifies, not state it learns on connecting or reconnecting,
    /// and not (`transferring`) while a move or a restart stops chats and brings them back.
    public static func notification(chat: String, title: String?, project: String?, from previous: SessionState?,
                                    to change: SessionStateChange, live: Bool, transferring: Bool) -> ChatNotification? {
        guard live, !transferring, previous == nil || previous == .running else { return nil }
        let phrase: String
        let body: String
        switch change.state {
        case .idle: (phrase, body) = ("finished", "Finished")
        case .needsYou: (phrase, body) = ("needs you", "Needs you")
        case .error:
            let words = change.error == "rate_limit" ? "hit a usage limit" : "stopped with an error"
            (phrase, body) = (words, change.error == "rate_limit" ? "Stopped: hit a usage limit" : "Stopped with an error")
        default: return nil
        }
        let name = title?.trimmingCharacters(in: .whitespacesAndNewlines)
        let folder = project?.trimmingCharacters(in: .whitespacesAndNewlines)
        let hasFolder = folder?.isEmpty == false
        if let name, !name.isEmpty {
            return ChatNotification(chat: chat, title: name, subtitle: hasFolder ? folder : nil, body: body)
        }
        // A chat whose title this Mac doesn't know reads as a sentence: "A chat in pathlete finished".
        return ChatNotification(chat: chat, title: "A chat" + (hasFolder ? " in \(folder!)" : "") + " " + phrase, body: "")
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
