import Foundation

// How a plan's usage reads in its account's row: a short meter a window, "Week ▬▬▬▭ 86% · resets Fri 3:59 AM", with
// each model's own week under it, "Fable ▬▬▭▭ 51%", and when the reading is old, how old, beside the account's name.

extension UsageWindow {
    /// The share used now, from 0 to 100. Nil when unknown, or when the window has reset since it was read.
    public func percent(at date: Date) -> Double? {
        guard usedPercentage.isFinite else { return nil }
        if let resetsAt, resetsAt <= date.timeIntervalSince1970 { return nil }
        return min(100, max(0, usedPercentage))
    }

    /// When it resets, short enough to follow its amount: "resets 2h 14m" within a day, "resets Fri 3:59 AM" after
    /// that, in this Mac's time zone.
    public func shortReset(at date: Date) -> String? {
        guard let resetsAt else { return nil }
        let interval = resetsAt - date.timeIntervalSince1970
        return "resets " + (interval >= 86_400 ? day(resetsAt) : span(interval))
    }

    /// When it resets, for the tooltip: "resets in 4h 44m", or "resets Mon 5:59 AM" more than a day away.
    func reset(at date: Date) -> String? {
        guard let resetsAt else { return nil }
        let interval = resetsAt - date.timeIntervalSince1970
        return interval >= 86_400 ? "resets " + day(resetsAt) : "resets in " + span(interval)
    }

    /// Whether it resets when `other` does: within a minute, as a status line gives a week's reset to the second and
    /// /usage to the minute.
    func resetsWith(_ other: UsageWindow?) -> Bool {
        guard let resetsAt, let theirs = other?.resetsAt else { return false }
        return abs(resetsAt - theirs) <= 60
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

/// "Fri 3:59 AM", or "Fri 4 AM" on the hour, as Claude's own /usage leaves out ":00": a moment more than a day away,
/// in this Mac's time zone.
private func day(_ seconds: Double) -> String {
    let date = Date(timeIntervalSince1970: seconds)
    let style = Date.FormatStyle.dateTime.weekday(.abbreviated).hour()
    return date.formatted(Calendar.current.component(.minute, from: date) == 0 ? style : style.minute())
}

/// One usage window in an account's row: "5h ▬▬▭▭ 3%", "Week ▬▬▬▬ 96% · resets 9h 39m", or "Fable ▬▭▭▭ 12%".
public struct UsageMeter: Hashable, Sendable, Identifiable {
    public enum Window: Hashable, Sendable {
        case fiveHour, sevenDay
        /// A model's own week, by the name /usage gives it: "Fable", "Sonnet only".
        case model(String)

        /// A model's own week, which goes on a line of its own under the week.
        public var isModel: Bool {
            if case .model = self { return true }
            return false
        }

        /// The session or the week, all models: what can hold a limited account.
        var holdsLimits: Bool { !isModel }
    }

    public var window: Window
    /// The share used, from 0 to 100.
    public var percent: Double
    /// Amber: 90% or more used, or the window that holds a limited account.
    public var warns: Bool
    /// When it resets: on the week's line always, on a model's line when that isn't the week's, and on the 5-hour
    /// line only while it warns. Otherwise the row's tooltip says it.
    public var reset: String?

    public var id: Window { window }
    /// "5h", "Week", or the model's name.
    public var label: String {
        switch window {
        case .fiveHour: "5h"
        case .sevenDay: "Week"
        case .model(let name): name
        }
    }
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
    /// From this share used, a window is close enough to running out to show in amber.
    static let nearlyUsedUp: Double = 90
    /// How often the host reads the plan's /usage: the active plan's every 5 minutes, and every other one's every 15
    /// (Host/usage_probe.py, ACTIVE_SECONDS and OTHERS_SECONDS).
    static let activeCadence: Double = 300
    static let othersCadence: Double = 900

    /// The windows its row shows, a line each: the 5 hours, the week, and each model's own week by its name. Each
    /// one it reports, and not one it doesn't, nor one that has reset since it was read, which is unknown until the
    /// next reading.
    public func meters(at date: Date) -> [UsageMeter] {
        let week = usage?.sevenDay
        var meters = windows.compactMap { kind, window -> UsageMeter? in
            guard let percent = window.percent(at: date) else { return nil }
            let warns = percent >= Self.nearlyUsedUp
            let reset: String? = switch kind {
            case .fiveHour: warns ? window.shortReset(at: date) : nil
            case .sevenDay: window.shortReset(at: date)
            case .model: window.resetsWith(week) && week?.percent(at: date) != nil ? nil : window.shortReset(at: date)
            }
            return UsageMeter(window: kind, percent: percent, warns: warns, reset: reset)
        }
        // Limited on a reading from before it ran out: the fuller of the session and the week is the one that holds
        // it, as a model's week never does.
        let holding = meters.indices.filter { meters[$0].window.holdsLimits }
        if status == .limited, !holding.contains(where: { meters[$0].warns }),
           let fullest = holding.max(by: { meters[$0].percent < meters[$1].percent }) {
            meters[fullest].warns = true
            meters[fullest].reset = windows.first { $0.0 == meters[fullest].window }?.1.shortReset(at: date)
        }
        return meters
    }

    /// What its row says when neither the session nor the week shows: "Limited" in amber while the host says it's
    /// full, as after a usage limit that still counts whose windows have all reset since their reading, or "No usage
    /// reported yet" when no window shows at all. Nil otherwise. Only the host's status says it's limited: the host
    /// decides that itself.
    public func usageNote(at date: Date) -> UsageNote? {
        let shown = meters(at: date)
        if status == .limited, !shown.contains(where: \.window.holdsLimits) {
            return UsageNote(text: "Limited", warns: true)
        }
        return shown.isEmpty ? UsageNote(text: "No usage reported yet", warns: false) : nil
    }

    /// How old its reading is, "as of 25m ago", once it's older than twice how often the host reads it, so a read
    /// or more was missed. Nil while it's fresh, or before there's one.
    public func readingAge(at date: Date) -> String? {
        guard let observedAt = usage?.observedAt else { return nil }
        let seconds = date.timeIntervalSince1970 - observedAt
        guard seconds > 2 * (current ? Self.activeCadence : Self.othersCadence) else { return nil }
        return "as of " + shortAgo(seconds)
    }

    /// Its reading is old enough to say so (readingAge): its meters are drawn fainter.
    public func isStale(at date: Date) -> Bool {
        readingAge(at: date) != nil
    }

    /// The row's tooltip: who it signs in as and on what, and when each window it shows resets. "c5•••@gmail.com ·
    /// Max\n5h resets in 4h 44m\nWeek resets Mon 5:59 AM\nFable resets Mon 5:59 AM".
    public func usageHelp(at date: Date) -> String {
        let resets = windows.compactMap { kind, window -> String? in
            guard window.percent(at: date) != nil, let reset = window.reset(at: date) else { return nil }
            return "\(UsageMeter(window: kind, percent: 0, warns: false).label) \(reset)"
        }
        return ([account] + resets).compactMap { $0 }.joined(separator: "\n")
    }

    /// The windows it reports: the 5 hours, the week, then each model's own week by name.
    private var windows: [(UsageMeter.Window, UsageWindow)] {
        let models = (usage?.models ?? [:]).sorted { $0.key < $1.key }
        let reported: [(UsageMeter.Window, UsageWindow?)] = [(.fiveHour, usage?.fiveHour), (.sevenDay, usage?.sevenDay)]
            + models.map { (.model($0.key), $0.value) }
        return reported.compactMap { kind, window in window.map { (kind, $0) } }
    }
}

/// "12m ago", "3h ago" or "2d ago": how long ago a moment at least a minute back was, in its largest whole unit.
func shortAgo(_ seconds: Double) -> String {
    if seconds < 3600 { return "\(Int(seconds / 60))m ago" }
    if seconds < 86_400 { return "\(Int(seconds / 3600))h ago" }
    return "\(Int(seconds / 86_400))d ago"
}
