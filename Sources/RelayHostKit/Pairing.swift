import Foundation

public enum PairingPolicy {
    /// The host whose saved token to drop when this Mac pairs with `new`. A pairing taken from the environment
    /// (a mock or test host) leaves the real host's token alone, and pairing again with the same host replaces it.
    public static func tokenToForget(previous: URL?, new: URL, fromEnvironment: Bool) -> URL? {
        guard !fromEnvironment, let previous, previous != new else { return nil }
        return previous
    }
}
