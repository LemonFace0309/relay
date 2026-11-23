import Foundation

public enum EffortReading {
    public enum GuardDecision: Sendable { case ready, retry, reject }

    public enum Level: String, CaseIterable, Hashable, Sendable {
        case low, medium, high, xhigh, max

        public var label: String {
            switch self {
            case .low: "Low"
            case .medium: "Medium"
            case .high: "High"
            case .xhigh: "Extra"
            case .max: "Max"
            }
        }
    }

    public struct Choice: Sendable {
        public var role: String
        public var label: String
        public var value: String?
        public var enabled: Bool
        public var frameURL: String?
        public var inEffortMenu: Bool

        public init(role: String, label: String, value: String?, enabled: Bool,
                    frameURL: String?, inEffortMenu: Bool) {
            self.role = role
            self.label = label
            self.value = value
            self.enabled = enabled
            self.frameURL = frameURL
            self.inEffortMenu = inEffortMenu
        }
    }

    public struct Selection: Sendable {
        public var current: Level
        public var available: Set<Level>

        public init(current: Level, available: Set<Level>) {
            self.current = current
            self.available = available
        }
    }

    /// A choice's level, ignoring the notes Claude appends: "Medium Recommended", "Max 3.5× or more usage".
    public static func choiceLevel(label: String) -> Level? {
        let pattern = #"^(Low|Medium|High|Extra|Max)(?: Recommended)?(?: Less usage| [0-9]+(?:\.[0-9]+)?[×x](?: or more)? usage)?$"#
        guard label.range(of: pattern, options: .regularExpression) != nil,
              let name = label.split(separator: " ").first else { return nil }
        return Level.allCases.first { $0.label == name }
    }

    /// The level the Model menu's "Effort …" item, or the submenu it opens, names: "Effort Max".
    public static func currentLevel(effortLabel: String) -> Level? {
        guard effortLabel.hasPrefix("Effort ") else { return nil }
        return choiceLevel(label: String(effortLabel.dropFirst("Effort ".count)))
    }

    /// Choices that carry a checked state decide the current level themselves. Claude 6.28899.6 marks
    /// none of them, so `currentLabel` (the "Effort …" item's label) must name one of the choices instead.
    public static func selection(choices: [Choice], selectedSessionIDs: Set<String>,
                                 expectedSessionID: String, currentLabel: String? = nil) -> Selection? {
        guard selectedSessionIDs == [expectedSessionID] else { return nil }
        let candidates = choices.filter {
            $0.inEffortMenu && ["AXMenuItem", "AXRadioButton"].contains($0.role) &&
                RemoteControlReading.localSessionID(frameURL: $0.frameURL) == expectedSessionID &&
                choiceLevel(label: $0.label) != nil
        }
        if !candidates.isEmpty, candidates.allSatisfy({ $0.value == nil }) {
            guard let current = currentLabel.flatMap({ currentLevel(effortLabel: $0) }) else { return nil }
            var seen = Set<Level>()
            var available = Set<Level>()
            for candidate in candidates {
                guard let level = choiceLevel(label: candidate.label), seen.insert(level).inserted else { return nil }
                if candidate.enabled { available.insert(level) }
            }
            return available.contains(current) ? Selection(current: current, available: available) : nil
        }
        var seen = Set<Level>()
        var available = Set<Level>()
        var selected: [Level] = []
        for candidate in candidates {
            guard let level = choiceLevel(label: candidate.label), seen.insert(level).inserted,
                  let checked = RemoteControlReading.switchValue(candidate.value) else { return nil }
            if candidate.enabled { available.insert(level) }
            if checked {
                guard candidate.enabled else { return nil }
                selected.append(level)
            }
        }
        guard selected.count == 1 else { return nil }
        return Selection(current: selected[0], available: available)
    }

    /// Whether a restore took: the Model button shows the level, and a menu that marks its choices agrees.
    /// An unmarked menu's "Effort …" label can lag while it stays open, so only the button counts there.
    public static func confirms(level: Level, modelLabel: String, choices: [Choice], selectedSessionIDs: Set<String>,
                                expectedSessionID: String, currentLabel: String?) -> Bool {
        guard displayedEffort(modelLabel: modelLabel) == level else { return false }
        let menu = choices.filter { $0.inEffortMenu && choiceLevel(label: $0.label) != nil }
        if menu.isEmpty || menu.allSatisfy({ $0.value == nil }) { return true }
        return selection(choices: choices, selectedSessionIDs: selectedSessionIDs, expectedSessionID: expectedSessionID,
                         currentLabel: currentLabel)?.current == level
    }

    /// Re-selecting an inherited default can be a no-op in Claude's native menu.
    /// A supported alternate forces a per-session save before restoring it.
    public static func restorationSteps(requested: String, selection: Selection) -> [Level]? {
        guard let desired = Level(rawValue: requested.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()),
              selection.available.contains(desired), selection.available.contains(selection.current) else { return nil }
        if selection.current != desired { return [desired] }
        let levels = Level.allCases
        guard let rank = levels.firstIndex(of: desired) else { return nil }
        let alternatives = levels.enumerated().filter { $0.element != desired && selection.available.contains($0.element) }
        guard let alternate = alternatives.min(by: {
            let first = abs($0.offset - rank), second = abs($1.offset - rank)
            return first == second ? $0.offset < $1.offset : first < second
        })?.element else { return nil }
        return [alternate, desired]
    }

    public static func displayedEffort(modelLabel: String) -> Level? {
        modelParts(label: modelLabel)?.effort
    }

    public static func guardDecision(selectedSessionIDs: Set<String>, expectedSessionID: String,
                                     modelLabels: [String], expectedModel: String?,
                                     initialReadiness: Bool) -> GuardDecision {
        guard selectedSessionIDs == [expectedSessionID] else { return .reject }
        if modelLabels.isEmpty && initialReadiness { return .retry }
        guard modelLabels.count == 1, let identity = modelIdentity(label: modelLabels[0]),
              expectedModel == nil || identity == expectedModel else { return .reject }
        return .ready
    }

    public static func modelIdentity(label: String) -> String? {
        modelParts(label: label)?.identity
    }

    private static func modelParts(label: String) -> (identity: String, effort: Level?)? {
        guard label.hasPrefix("Model:") else { return nil }
        var model = String(label.dropFirst("Model:".count)).trimmingCharacters(in: .whitespacesAndNewlines)
        var effort: Level?
        let suffix = #" (Low|Medium|High|Extra|Max)(?: Less usage| [0-9]+(?:\.[0-9]+)?[×x](?: or more)? usage)?$"#
        if let range = model.range(of: suffix, options: .regularExpression),
           let name = model[range].split(separator: " ").first,
           let level = choiceLevel(label: String(name)) {
            effort = level
            model = String(model[..<range.lowerBound]).trimmingCharacters(in: .whitespacesAndNewlines)
        }
        return model.isEmpty ? nil : (model, effort)
    }
}
