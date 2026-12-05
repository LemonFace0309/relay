import Foundation

/// A run of Relay for Mac started to try a build: one that follows a mock host (RELAY_FOR_MAC_HOST), runs a trial
/// (RELAY_FOR_MAC_SANDBOX), captures its windows (RELAY_FOR_MAC_SNAPSHOTS, RELAY_FOR_MAC_CAPTURE) or tours itself
/// (RELAY_FOR_MAC_SETUP_TOUR), or a build run bare, from swift run. Its icon in the menu bar is the app's own, so one
/// left running reads as a second Relay beside the real one, and one aimed at a host that isn't there says it can't
/// reach Relay Host. So it quits by itself after an hour: RELAY_FOR_MAC_QUIT_AFTER sets another span in seconds, and 0
/// keeps it until it's quit.
public enum DevelopmentRun {
    /// The variables that make a run a development run.
    static let variables = ["RELAY_FOR_MAC_HOST", "RELAY_FOR_MAC_SANDBOX", "RELAY_FOR_MAC_SNAPSHOTS",
                            "RELAY_FOR_MAC_CAPTURE", "RELAY_FOR_MAC_SETUP_TOUR"]
    /// How long a development run lasts, unless RELAY_FOR_MAC_QUIT_AFTER says otherwise.
    public static let standardLifetime: TimeInterval = 60 * 60

    /// The seconds a run lasts before it quits itself, or nil for one that lasts until it's quit: the app's own run,
    /// which no variable starts, or a development run with RELAY_FOR_MAC_QUIT_AFTER=0. `isApp` says it runs as an
    /// app, not as a build run bare.
    public static func lifetime(environment: [String: String], isApp: Bool) -> TimeInterval? {
        guard !isApp || variables.contains(where: { environment[$0]?.isEmpty == false }) else { return nil }
        guard let text = environment["RELAY_FOR_MAC_QUIT_AFTER"],
              let seconds = TimeInterval(text.trimmingCharacters(in: .whitespacesAndNewlines)) else {
            return standardLifetime
        }
        return seconds.isFinite && seconds > 0 ? seconds : nil
    }
}
