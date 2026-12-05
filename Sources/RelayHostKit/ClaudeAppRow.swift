import Foundation

/// What an account's row says on Settings › Claude app, where each account has a Claude of its own, and its button.
public struct ClaudeAppRow: Hashable, Sendable {
    /// "cl•••@example.com · Signed in · In use": who it signs in as, then its state in words.
    public var detail: String
    /// "Open", or "Sign In…" for a Claude never opened. Both open that account's Claude, where it signs in.
    public var action: String

    public init(detail: String, action: String) {
        self.detail = detail
        self.action = action
    }
}

extension Plan {
    /// Its row on Settings › Claude app, for an account whose Claude has been `opened` on this Mac, or never.
    ///
    /// "Signed in" means opened before. Relay never reads what Claude keeps in a copy's folder, its sign-in included,
    /// so a Claude that has been opened is as far as it can tell; one never opened can't be signed in.
    public func claudeAppRow(opened: Bool) -> ClaudeAppRow {
        let email = emailMasked.flatMap { $0.isEmpty ? nil : $0 }
        let words = [email, opened ? "Signed in" : "Needs signing in", current ? "In use" : nil].compactMap { $0 }
        return ClaudeAppRow(detail: words.joined(separator: " · "), action: opened ? "Open" : "Sign In…")
    }
}
