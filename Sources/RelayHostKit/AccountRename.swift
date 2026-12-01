import Foundation

/// An account's name being changed in place, in Settings: the name the field opened with, what's typed, whether the
/// host is answering, and its words for a name it refused.
public struct AccountRename: Hashable, Sendable {
    /// What Return, or a click away from the field, does.
    public enum Save: Hashable, Sendable {
        /// Nothing: the host is answering, or it refused this name and nothing has been typed since.
        case stay
        /// The field closes, and nothing is sent: the name is the one it opened with, or that with spaces around it.
        case close
        /// The name to send, trimmed.
        case send(String)
    }

    /// The account's plan.
    public let plan: String
    /// The name the field opened with. Left as it was, nothing is sent, whatever the account has been called since:
    /// another screen's rename stands.
    public let start: String
    public private(set) var text: String
    /// The host is answering: the field takes no typing and no Esc until it has.
    public private(set) var saving = false
    /// The host's words for the name it refused. They stand, and that name isn't sent again, until something's typed.
    public private(set) var problem: String?

    public init(_ plan: Plan) {
        self.plan = plan.id
        start = plan.displayName
        text = plan.displayName
    }

    public var save: Save {
        guard !saving, problem == nil else { return .stay }
        let name = text.trimmingCharacters(in: .whitespacesAndNewlines)
        return name == start.trimmingCharacters(in: .whitespacesAndNewlines) ? .close : .send(name)
    }

    /// Esc gives the old name back, except while the host answers.
    public var cancels: Bool { !saving }

    /// What's typed, except while the host answers. Typing after a refusal takes its words away.
    public mutating func type(_ text: String) {
        guard !saving, text != self.text else { return }
        self.text = text
        problem = nil
    }

    /// The name has gone to the host.
    public mutating func send() {
        saving = true
        problem = nil
    }

    /// The host refused it, in `words`: the field takes typing again, with the words under it.
    public mutating func refuse(_ words: String) {
        saving = false
        problem = words
    }
}
