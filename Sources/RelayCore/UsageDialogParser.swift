import Foundation

/// One element of Claude's Usage dialog, in the order Accessibility lists them: a text, or a meter and its label.
public struct UsageDialogItem: Codable, Sendable, Equatable {
    public enum Kind: String, Codable, Sendable { case text, meter }
    public var kind: Kind
    public var label: String?
    public var value: String
    /// A meter's maximum, when Accessibility reports one: it says whether a bare number is a percent or a fraction.
    public var maximum: String?

    public init(kind: Kind, label: String? = nil, value: String, maximum: String? = nil) {
        self.kind = kind
        self.label = label
        self.value = value
        self.maximum = maximum
    }
}

/// What Claude's Usage dialog showed: every limit window it lists, read.
public struct UsageDialogReading: Sendable, Equatable {
    public var windows: [String: UsageWindow]
    /// The windows the dialog lists, such as ["seven_day"] for a plan without a 5-hour limit.
    public var listed: [String]

    public init(windows: [String: UsageWindow], listed: [String]) {
        self.windows = windows
        self.listed = listed
    }

    /// Keep the Usage button's reset time for a window whose dialog row showed none, when both show the same amount.
    public func merged(withButton button: [String: UsageWindow]) -> UsageDialogReading {
        var merged = self
        for (key, window) in windows where window.resetsAt == nil {
            if let shown = button[key], shown.usedPercentage == window.usedPercentage { merged.windows[key]?.resetsAt = shown.resetsAt }
        }
        return merged
    }
}

/// When Relay may open Claude's Usage dialog itself, and when it must close it again.
public enum UsageDialogPolicy {
    /// Only in a Claude window in front, with an empty composer and nothing running, through a real press
    /// (Claude's "show menu" action opens a different menu), and not again within two minutes.
    public static func mayOpen(appActive: Bool, drafts: [Bool], busy: Bool, background: Bool,
                               offersPress: Bool, lastReadAge: TimeInterval?) -> Bool {
        appActive && drafts == [false] && !busy && !background && offersPress && (lastReadAge.map { $0 >= 120 } ?? true)
    }

    /// Whatever Relay opened gets closed, including a press that left the button expanded with nothing drawn.
    public static func needsClosing(openedByRelay: Bool, expanded: Bool, dialogPresent: Bool) -> Bool {
        openedByRelay && (expanded || dialogPresent)
    }

    /// A reading counts once two reads in a row agree, so a half-drawn dialog can't say a window isn't listed.
    public static func settled(previous: UsageDialogReading?, current: UsageDialogReading) -> UsageDialogReading? {
        previous == current ? current : nil
    }
}

/// Reads Claude's Usage dialog, where each limit window is a row: its name, a meter, and when it resets.
/// The Usage button's own label shows just one of these windows.
public enum UsageDialogParser {
    public static func parse(_ items: [UsageDialogItem], now: Date = Date(), calendar: Calendar = .current) -> UsageDialogReading? {
        struct Row { var label: String; var value: String?; var maximum: String?; var details: [String] = [] }
        // A row starts at the text naming one of the meters; reset lines belong to the row they appear in,
        // whether Claude puts them before or after the meter.
        let meterLabels = Set(items.filter { $0.kind == .meter }.compactMap(\.label))
        var rows: [Row] = []
        for item in items {
            switch item.kind {
            case .text:
                let text = item.value.trimmingCharacters(in: .whitespacesAndNewlines)
                if meterLabels.contains(text) {
                    rows.append(Row(label: text))
                } else if !rows.isEmpty, text.hasPrefix("Resets") || text.hasPrefix("Starts") {
                    rows[rows.count - 1].details.append(text)
                }
            case .meter:
                guard let label = item.label else { continue }
                if rows.last?.label != label || rows.last?.value != nil { rows.append(Row(label: label)) }
                rows[rows.count - 1].value = item.value
                rows[rows.count - 1].maximum = item.maximum
            }
        }
        var windows: [String: UsageWindow] = [:]
        for key in Set(rows.compactMap { windowKey($0.label) }) {
            let mine = rows.filter { windowKey($0.label) == key }
            let read = mine.compactMap { row in row.value.flatMap { percent($0, maximum: row.maximum) } }
            // One readable meter per window, or the reading isn't trusted at all.
            guard read.count == 1, mine.filter({ $0.value != nil }).count == 1 else { return nil }
            var window = UsageWindow(usedPercentage: read[0], resetsAt: nil)
            if let reset = mine.flatMap(\.details).first(where: { $0.hasPrefix("Resets") }) {
                window.resetsAt = resetDate(reset, key: key, now: now, calendar: calendar)
            }
            windows[key] = window
        }
        guard !windows.isEmpty else { return nil }
        return UsageDialogReading(windows: windows, listed: windows.keys.sorted())
    }

    /// "5-hour limit" and "Weekly · all models"; other rows (usage credits, per-model weeks) aren't windows Relay tracks.
    static func windowKey(_ label: String) -> String? {
        let lower = label.lowercased()
        if lower.contains("5-hour") || lower.contains("five-hour") || lower == "current session" { return "five_hour" }
        if lower == "weekly" || lower.hasPrefix("weekly · all") { return "seven_day" }
        return nil
    }

    /// "36% used" on 6.28899.6, a bare "0" on 6.6395.1. A bare number needs no scale when it is 0 or above 1;
    /// between those it could be a fraction, so it counts only with the meter's maximum.
    static func percent(_ value: String, maximum: String? = nil) -> Double? {
        guard value.range(of: #"^\s*[0-9]+(?:\.[0-9]+)?\s*%?(?:\s+used)?\s*$"#, options: .regularExpression) != nil,
              let number = Double(value.filter { $0.isNumber || $0 == "." }) else { return nil }
        if value.contains("%") { return min(100, max(0, number)) }
        if let top = maximum.flatMap({ Double($0.trimmingCharacters(in: .whitespaces)) }), top > 0 {
            return min(100, max(0, number / top * 100))
        }
        guard number == 0 || number > 1 else { return nil }
        return min(100, number)
    }

    /// "Resets Fri 6:00 PM" or "Resets at 9:40 PM". A time that can't belong to the window is dropped, not guessed.
    static func resetDate(_ text: String, key: String, now: Date, calendar: Calendar) -> Double? {
        let range = NSRange(text.startIndex..., in: text)
        let weekdayPattern = try! NSRegularExpression(pattern: #"(?i)^Resets\s+(Sun|Mon|Tue|Wed|Thu|Fri|Sat)\w*\s+(\d{1,2}):(\d{2})\s*(AM|PM)$"#)
        let clockPattern = try! NSRegularExpression(pattern: #"(?i)^Resets\s+(?:at\s+)?(\d{1,2}):(\d{2})\s*(AM|PM)$"#)
        func number(_ match: NSTextCheckingResult, _ group: Int) -> Int? {
            Range(match.range(at: group), in: text).flatMap { Int(text[$0]) }
        }
        func pm(_ match: NSTextCheckingResult, _ group: Int) -> Bool {
            Range(match.range(at: group), in: text).map { text[$0].lowercased() == "pm" } ?? false
        }
        var components: DateComponents?
        if let match = weekdayPattern.firstMatch(in: text, range: range),
           let dayRange = Range(match.range(at: 1), in: text),
           let weekday = ["sun", "mon", "tue", "wed", "thu", "fri", "sat"].firstIndex(of: text[dayRange].lowercased()),
           let hour = number(match, 2), (1...12).contains(hour), let minute = number(match, 3), (0...59).contains(minute) {
            components = DateComponents(hour: hour % 12 + (pm(match, 4) ? 12 : 0), minute: minute, weekday: weekday + 1)
        } else if key == "five_hour", let match = clockPattern.firstMatch(in: text, range: range),
                  let hour = number(match, 1), (1...12).contains(hour), let minute = number(match, 2), (0...59).contains(minute) {
            components = DateComponents(hour: hour % 12 + (pm(match, 3) ? 12 : 0), minute: minute)
        }
        guard let components,
              let date = calendar.nextDate(after: now, matching: components, matchingPolicy: .nextTime) else { return nil }
        let horizon: TimeInterval = key == "five_hour" ? 6 * 3600 : 8 * 86_400
        return date.timeIntervalSince(now) <= horizon ? date.timeIntervalSince1970 : nil
    }
}
