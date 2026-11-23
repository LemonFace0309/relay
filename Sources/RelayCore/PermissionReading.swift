import Foundation

/// Claude's permission-mode control: the names its button and menu show, and the modes they save.
public enum PermissionReading {
    /// Current names first; older Claude builds used the rest.
    private static let names: [(name: String, mode: String)] = [
        ("Bypass permissions", "bypassPermissions"), ("Accept edits", "acceptEdits"), ("Plan", "plan"),
        ("Auto", "auto"), ("Manual", "default"),
        ("Ask permissions", "default"), ("Ask before edits", "default"), ("Default", "default"),
        ("Edit automatically", "acceptEdits"), ("Plan mode", "plan"), ("Auto mode", "auto"),
    ]

    /// The mode the permission button shows, such as "Bypass permissions".
    public static func mode(label: String) -> String? {
        names.first { $0.name == label }?.mode
    }

    /// The mode a menu item chooses. Items read "<name> <description>",
    /// such as "Accept edits Automatically accept all file edits".
    public static func mode(menuItem label: String) -> String? {
        names.sorted { $0.name.count > $1.name.count }
            .first { label == $0.name || label.hasPrefix($0.name + " ") }?.mode
    }

    /// The open permission menu: a group named after the current mode, holding a group named "Mode".
    public static func isMenuGroup(label: String) -> Bool {
        label == "Mode" || mode(label: label) != nil
    }

    /// The name Claude shows for a mode today.
    public static func name(mode: String) -> String? {
        names.first { $0.mode == mode }?.name
    }
}
