import Foundation

/// What Relay reads from Claude's own app: its trusted frames, the conversation a frame
/// shows, switch values, and the app profile a process runs. No chat contents.
public enum NativeReading {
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

    public static func switchValue(_ value: String?) -> Bool? {
        switch value?.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() {
        case "1", "true", "on": true
        case "0", "false", "off": false
        default: nil
        }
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
