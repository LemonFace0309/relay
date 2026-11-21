import Foundation

/// Parses native control metadata only. Callers must exclude chat and preview
/// trees before assigning an Environment or Code Settings scope.
public enum RemoteControlReading {
    public enum Scope: Sendable { case environment, codeSettings, other }

    public struct Control: Sendable {
        public var role: String
        public var label: String
        public var value: String?
        public var frameURL: String?
        public var scope: Scope

        public init(role: String, label: String, value: String?, frameURL: String?, scope: Scope) {
            self.role = role
            self.label = label
            self.value = value
            self.frameURL = frameURL
            self.scope = scope
        }
    }

    public static func isTrustedFrame(_ address: String?) -> Bool {
        guard let address, let parts = URLComponents(string: address) else { return false }
        return parts.scheme == "https" && parts.host?.lowercased() == "claude.ai" &&
            (parts.port == nil || parts.port == 443) && parts.user == nil && parts.password == nil &&
            !parts.path.hasPrefix("/code/artifact/")
    }

    public static func localSessionID(frameURL: String?) -> String? {
        guard isTrustedFrame(frameURL), let frameURL, let url = URL(string: frameURL) else { return nil }
        let components = url.path.split(separator: "/", omittingEmptySubsequences: false)
        guard components.count == 3, components[0].isEmpty,
              ["epitaxy", "code"].contains(String(components[1])),
              components[2].hasPrefix("local_") else { return nil }
        let identifier = String(components[2].dropFirst(6))
        guard let uuid = UUID(uuidString: identifier) else { return nil }
        return "local_" + uuid.uuidString.lowercased()
    }

    public static func isCodeSettingsFrame(_ address: String?) -> Bool {
        guard isTrustedFrame(address), let address, let url = URL(string: address) else { return false }
        return url.fragment == "settings/claude-code" || url.path == "/settings/claude-code"
    }

    private static func isSwitch(_ role: String) -> Bool { ["AXCheckBox", "AXSwitch"].contains(role) }

    public static func switchValue(_ value: String?) -> Bool? {
        switch value?.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() {
        case "1", "true", "on": true
        case "0", "false", "off": false
        default: nil
        }
    }

    public static func environmentState(controls: [Control], selectedSessionIDs: Set<String>,
                                        expectedSessionID: String) -> Bool? {
        guard selectedSessionIDs == [expectedSessionID] else { return nil }
        let matches = controls.filter {
            $0.scope == .environment && isSwitch($0.role) && $0.label == "Remote Control" &&
                localSessionID(frameURL: $0.frameURL) == expectedSessionID
        }
        guard matches.count == 1 else { return nil }
        return switchValue(matches[0].value)
    }

    public static func settingsState(controls: [Control]) -> Bool? {
        let matches = controls.filter {
            $0.scope == .codeSettings && isSwitch($0.role) &&
                $0.label == "Connect new sessions to Remote Control" && isCodeSettingsFrame($0.frameURL)
        }
        guard matches.count == 1 else { return nil }
        return switchValue(matches[0].value)
    }

    public static func matchesProfile(arguments: [String], expectedDirectory: String,
                                      defaultDirectory: String, isDefault: Bool) -> Bool {
        guard expectedDirectory.hasPrefix("/"), defaultDirectory.hasPrefix("/") else { return false }
        var directories: [String] = []
        var index = 1
        while index < arguments.count {
            let argument = arguments[index]
            if argument == "--user-data-dir" {
                index += 1
                guard index < arguments.count else { return false }
                directories.append(arguments[index])
            } else if argument.hasPrefix("--user-data-dir=") {
                directories.append(String(argument.dropFirst("--user-data-dir=".count)))
            }
            index += 1
        }
        func normalized(_ path: String) -> String { URL(fileURLWithPath: path).standardizedFileURL.path }
        if directories.isEmpty {
            return isDefault && !arguments.isEmpty && normalized(expectedDirectory) == normalized(defaultDirectory)
        }
        return directories.count == 1 && directories[0].hasPrefix("/") &&
            normalized(directories[0]) == normalized(expectedDirectory)
    }
}
