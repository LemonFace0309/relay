import Foundation

// How a plan's usage reads in its account's row: one short meter a window, "5h ▬▬▭▭ 3%   Week ▬▬▬▭ 86%", with the
// reset times in the row's tooltip until a window is nearly used up.

extension UsageWindow {
    /// The share used now, from 0 to 100. Nil when unknown, or when the window has reset since it was read.
    public func percent(at date: Date) -> Double? {
        guard usedPercentage.isFinite else { return nil }
        if let resetsAt, resetsAt <= date.timeIntervalSince1970 { return nil }
        return min(100, max(0, usedPercentage))
    }

    /// When it resets, short enough to follow its amount: "resets 2h 14m" within a day, "resets Mon" after that.
    public func shortReset(at date: Date) -> String? {
        guard let resetsAt else { return nil }
        let interval = resetsAt - date.timeIntervalSince1970
        if interval >= 86_400 {
            return "resets " + Date(timeIntervalSince1970: resetsAt).formatted(.dateTime.weekday(.abbreviated))
        }
        return "resets " + span(interval)
    }

    /// When it resets, for the tooltip: "resets in 4h 44m", or "resets Mon 5:59 AM" more than a day away.
    func reset(at date: Date) -> String? {
        guard let resetsAt else { return nil }
        let interval = resetsAt - date.timeIntervalSince1970
        if interval >= 86_400 {
            let day = Date(timeIntervalSince1970: resetsAt).formatted(.dateTime.weekday(.abbreviated).hour().minute())
            return "resets " + day
        }
        return "resets in " + span(interval)
    }
}

/// "<1m", "44m", "2h" or "4h 44m": a span under a day, in hours and minutes.
private func span(_ interval: Double) -> String {
    if interval < 60 { return "<1m" }
    if interval < 3600 { return "\(Int((interval / 60).rounded(.up)))m" }
    let hours = Int(interval) / 3600
    let minutes = (Int(interval) % 3600) / 60
    return "\(hours)h" + (minutes > 0 ? " \(minutes)m" : "")
}

/// One usage window in an account's row: "5h ▬▬▭▭ 3%", or "Week ▬▬▬▬ 96% · resets Mon" once it's nearly used up.
public struct UsageMeter: Hashable, Sendable, Identifiable {
    public enum Window: Hashable, Sendable { case fiveHour, sevenDay }

    public var window: Window
    /// The share used, from 0 to 100.
    public var percent: Double
    /// Amber: 90% or more used, or the window that holds a limited account.
    public var warns: Bool
    /// "resets Mon" or "resets 2h 14m", only while it warns. Otherwise the row's tooltip says it.
    public var reset: String?

    public var id: Window { window }
    /// "5h" or "Week".
    public var label: String { window == .fiveHour ? "5h" : "Week" }
    /// "3%", rounded down, as Claude's own /usage reads.
    public var amount: String { "\(Int(percent.rounded(.down)))%" }
}

/// What an account's row says in place of its meters, when no window shows: "No usage reported yet", or "Limited".
public struct UsageNote: Hashable, Sendable {
    public var text: String
    /// Amber: the host says the account is full.
    public var warns: Bool
}

extension Plan {
    /// From this share used, a window is close enough to running out to say when it resets.
    static let nearlyUsedUp: Double = 90

    /// The windows its row shows, 5 hours first: each one it reports, and not one it doesn't, nor one that has reset
    /// since it was read, which is unknown until the next reading.
    public func meters(at date: Date) -> [UsageMeter] {
        var meters = windows.compactMap { kind, window -> UsageMeter? in
            guard let percent = window.percent(at: date) else { return nil }
            let warns = percent >= Self.nearlyUsedUp
            return UsageMeter(window: kind, percent: percent, warns: warns,
                              reset: warns ? window.shortReset(at: date) : nil)
        }
        // Limited on a reading from before it ran out: the fuller window is the one that holds it.
        if status == .limited, !meters.contains(where: \.warns),
           let fullest = meters.indices.max(by: { meters[$0].percent < meters[$1].percent }) {
            meters[fullest].warns = true
            meters[fullest].reset = windows.first { $0.0 == meters[fullest].window }?.1.shortReset(at: date)
        }
        return meters
    }

    /// What its row says in place of its meters when none shows: "Limited" in amber while the host says it's full, as
    /// after a usage limit that still counts whose windows have all reset since their reading, or "No usage reported
    /// yet". Nil while a meter shows. Only the host's status says it's limited: the host decides that itself.
    public func usageNote(at date: Date) -> UsageNote? {
        guard meters(at: date).isEmpty else { return nil }
        return status == .limited ? UsageNote(text: "Limited", warns: true)
            : UsageNote(text: "No usage reported yet", warns: false)
    }

    /// The row's tooltip: who it signs in as and on what, when each window it shows resets, and how old an old reading
    /// is. "c5•••@gmail.com · Max\n5h resets in 4h 44m\nWeek resets Mon 5:59 AM".
    public func usageHelp(at date: Date) -> String {
        let resets = windows.compactMap { kind, window -> String? in
            guard window.percent(at: date) != nil, let reset = window.reset(at: date) else { return nil }
            return "\(kind == .fiveHour ? "5h" : "Week") \(reset)"
        }
        let age = PlanUsage.readAgo(usage?.observedAt, at: date)
        return ([account] + resets + [age]).compactMap { $0 }.joined(separator: "\n")
    }

    /// The windows it reports, 5 hours first.
    private var windows: [(UsageMeter.Window, UsageWindow)] {
        let reported: [(UsageMeter.Window, UsageWindow?)] = [(.fiveHour, usage?.fiveHour), (.sevenDay, usage?.sevenDay)]
        return reported.compactMap { kind, window in window.map { (kind, $0) } }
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
