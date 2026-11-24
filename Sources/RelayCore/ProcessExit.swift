import Foundation

/// Waiting for an app to quit. Claude's quit handler cancels the first request and quits once it has cleaned
/// up, so the request can report failure for a quit that goes ahead: what counts is the process exiting.
public enum ProcessExit {
    /// True once no process has this pid, checking every `interval`; false if one still does after `timeout`.
    public static func wait(pid: Int32, timeout: Duration, interval: Duration = .milliseconds(500)) async -> Bool {
        let clock = ContinuousClock()
        let deadline = clock.now.advanced(by: timeout)
        while true {
            if kill(pid, 0) != 0 && errno == ESRCH { return true }
            if clock.now >= deadline { return false }
            try? await Task.sleep(for: interval)
        }
    }
}
