import Foundation

// How a plan's usage reads in a usage row, the way Relay 0.3 reads it.

extension UsageWindow {
    /// The share used now, from 0 to 100. Nil when unknown, or when the window has reset since it was read.
    public func percent(at date: Date) -> Double? {
        guard usedPercentage.isFinite else { return nil }
        if let resetsAt, resetsAt <= date.timeIntervalSince1970 { return nil }
        return min(100, max(0, usedPercentage))
    }

    /// What a row shows beside the amount: an old reading's age, otherwise when the window resets.
    public func detail(observedAt: Double?, at date: Date) -> String {
        if percent(at: date) == nil { return "Awaiting report" }
        if let ago = PlanUsage.readAgo(observedAt, at: date) { return ago }
        guard let resetsAt else { return "" }
        let interval = resetsAt - date.timeIntervalSince1970
        if interval < 60 { return "Resets <1m" }
        if interval < 3600 { return "Resets \(Int((interval / 60).rounded(.up)))m" }
        if interval < 86_400 {
            let hours = Int(interval) / 3600
            let minutes = (Int(interval) % 3600) / 60
            return "Resets \(hours)h" + (minutes > 0 ? " \(minutes)m" : "")
        }
        return "Resets " + Date(timeIntervalSince1970: resetsAt).formatted(.dateTime.weekday(.abbreviated).hour().minute())
    }
}

extension PlanUsage {
    /// Read more than 45 minutes ago, so the numbers may have moved: the host reads every plan's `/usage` every
    /// 30 minutes, so an older reading means a read was missed.
    public func isStale(at date: Date) -> Bool {
        Self.readAgo(observedAt, at: date) != nil
    }

    /// "Read 50m ago" for a reading older than 45 minutes.
    static func readAgo(_ observedAt: Double?, at date: Date) -> String? {
        guard let observedAt else { return nil }
        let seconds = date.timeIntervalSince1970 - observedAt
        guard seconds > 2700 else { return nil }
        return "Read " + shortAgo(seconds)
    }
}

/// "12m ago", "3h ago" or "2d ago": how long ago a moment at least a minute back was, in its largest whole unit.
func shortAgo(_ seconds: Double) -> String {
    if seconds < 3600 { return "\(Int(seconds / 60))m ago" }
    if seconds < 86_400 { return "\(Int(seconds / 3600))h ago" }
    return "\(Int(seconds / 86_400))d ago"
}
