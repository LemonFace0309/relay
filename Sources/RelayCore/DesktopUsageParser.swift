import Foundation

/// Only parses the official Code usage control, never arbitrary assistant prose.
public enum DesktopUsageParser {
    public static func parse(_ label: String, now: Date = Date(), calendar: Calendar = .current) -> [String: UsageWindow] {
        guard label.hasPrefix("Usage:") else { return [:] }
        let formats = [
            (#"(?i)(session|five.hour|5.hour|weekly|7.day)[^:;%]*:\s*(\d+(?:\.\d+)?)\s*%"#, 1, 2),
            (#"(?i)(\d+(?:\.\d+)?)\s*%\s+of\s+(?:your\s+|the\s+)?(session|five.hour|5.hour|weekly|7.day)"#, 2, 1)
        ]
        let range = NSRange(label.startIndex..., in: label)
        var windows: [String: UsageWindow] = [:]
        for (pattern, kindGroup, valueGroup) in formats {
            let expression = try! NSRegularExpression(pattern: pattern)
            for match in expression.matches(in: label, range: range) {
            guard let kindRange = Range(match.range(at: kindGroup), in: label),
                  let valueRange = Range(match.range(at: valueGroup), in: label),
                  let value = Double(label[valueRange]) else { continue }
            let kind = label[kindRange].lowercased()
            let key = kind.contains("week") || kind.contains("7") ? "seven_day" : "five_hour"
            let window = UsageWindow(usedPercentage: min(100, max(0, value)), resetsAt: nil)
            if windows[key]?.usedPercentage ?? -1 < window.usedPercentage { windows[key] = window }
            }
        }
        // A single reported window can carry an unambiguous English weekday reset.
        // Missing/localized/ambiguous times remain unknown.
        let reset = try! NSRegularExpression(pattern: #"(?i)\bResets\s+(Sun|Mon|Tue|Wed|Thu|Fri|Sat)\s+(\d{1,2}):(\d{2})\s*(AM|PM)\b"#)
        if windows.count == 1, let key = windows.keys.first,
           let match = reset.firstMatch(in: label, range: range),
           let dayRange = Range(match.range(at: 1), in: label),
           let hourRange = Range(match.range(at: 2), in: label),
           let minuteRange = Range(match.range(at: 3), in: label),
           let periodRange = Range(match.range(at: 4), in: label),
           let weekday = ["sun", "mon", "tue", "wed", "thu", "fri", "sat"].firstIndex(of: label[dayRange].lowercased()),
           let hour = Int(label[hourRange]), (1...12).contains(hour),
           let minute = Int(label[minuteRange]), (0...59).contains(minute) {
            let hour24 = hour % 12 + (label[periodRange].lowercased() == "pm" ? 12 : 0)
            let components = DateComponents(hour: hour24, minute: minute, weekday: weekday + 1)
            windows[key]?.resetsAt = calendar.nextDate(after: now, matching: components, matchingPolicy: .nextTime)?.timeIntervalSince1970
        }
        let clock = try! NSRegularExpression(pattern: #"(?i)\bResets\s+at\s+(\d{1,2}):(\d{2})\s*(AM|PM)\b"#)
        if windows.count == 1, let key = windows.keys.first, key == "five_hour",
           let match = clock.firstMatch(in: label, range: range),
           let h = Range(match.range(at: 1), in: label), let m = Range(match.range(at: 2), in: label),
           let p = Range(match.range(at: 3), in: label),
           let hour = Int(label[h]), (1...12).contains(hour),
           let minute = Int(label[m]), (0...59).contains(minute) {
            let components = DateComponents(hour: hour % 12 + (label[p].lowercased() == "pm" ? 12 : 0), minute: minute)
            if let date = calendar.nextDate(after: now, matching: components, matchingPolicy: .nextTime) {
                if date.timeIntervalSince(now) <= 6 * 3600 {
                    windows[key]?.resetsAt = date.timeIntervalSince1970
                } else if let passed = calendar.date(byAdding: .day, value: -1, to: date) {
                    // A 5-hour window can't reset that far ahead: the time already passed, and a background
                    // window kept showing it. The window has reset, so the reading is over.
                    windows[key]?.resetsAt = passed.timeIntervalSince1970
                }
            }
        }
        return windows
    }
}

/// An unchanged UI label must not move its reset into the next week as time passes.
public struct DesktopUsageReading: Sendable {
    private var label: String?
    private var windows: [String: UsageWindow] = [:]
    public init() {}
    public mutating func update(_ label: String, now: Date = Date(), calendar: Calendar = .current) -> [String: UsageWindow] {
        if self.label != label {
            self.label = label
            windows = DesktopUsageParser.parse(label, now: now, calendar: calendar)
        }
        return windows
    }
}
