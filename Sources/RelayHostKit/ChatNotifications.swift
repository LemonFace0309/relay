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

// MARK: What macOS allows

/// Whether macOS lets Relay for Mac show notifications, as its notification settings say.
public enum NotificationPermission: Hashable, Sendable {
    /// No app around the build (swift run), so no notifications.
    case unavailable
    /// macOS hasn't asked yet. It asks when Allow… is clicked, in the panel or Settings.
    case undecided
    case allowed
    /// Off in System Settings, or Don't Allow when macOS asked.
    case denied
}

/// What becomes of a chat's notification, and why, for the log.
public enum NotificationPost: Hashable, Sendable {
    case post
    case skip(String)

    /// Posted only once macOS allows it. While it hasn't decided, it isn't asked: a question asked as a chat finishes
    /// would come up with no one there to answer it, and the notification would wait on it. Allow… asks instead.
    public init(permission: NotificationPermission) {
        switch permission {
        case .allowed: self = .post
        case .undecided: self = .skip("macOS hasn't asked yet, and isn't asked from here: the panel's Allow… asks")
        case .denied: self = .skip("off in System Settings")
        case .unavailable: self = .skip("no app around this build")
        }
    }
}

/// The quiet row at the foot of the panel, while a notification when a chat finishes is wanted and macOS won't show
/// one: the way to allow them, or where they're off.
public enum NotificationAsk: Hashable, Sendable {
    /// macOS hasn't asked. Allow… asks, from a click, while Relay is in front.
    case allow
    /// macOS is asking, after Allow…: in a notification banner, which a Focus can hide, so System Settings is the
    /// other way to allow them.
    case asking
    /// Off in System Settings, which Open Settings… opens.
    case turnedOff

    /// Nil while they show, aren't wanted, or can't be: there's nothing to say then.
    public init?(wanted: Bool, permission: NotificationPermission, asking: Bool = false) {
        guard wanted else { return nil }
        switch permission {
        case .undecided: self = asking ? .asking : .allow
        case .denied: self = .turnedOff
        case .allowed, .unavailable: return nil
        }
    }

    public var text: String {
        switch self {
        case .allow: "Get a notification when a chat finishes"
        case .asking: "macOS asks at the top right. Focus can hide its banner."
        case .turnedOff: "Notifications for Relay are off in System Settings"
        }
    }

    /// Its button.
    public var action: String {
        switch self {
        case .allow: "Allow…"
        case .asking, .turnedOff: "Open Settings…"
        }
    }
}
