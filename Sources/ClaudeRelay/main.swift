import AppKit
import ClaudeCopies

// Claude · Relay: opens Claude as the account in use on the Mac Relay follows, then quits. It's a way in for
// Spotlight, Raycast or the Dock whose name never changes with an account's. Relay for Mac keeps which copy is in use
// in in-use.json, so this opens it whether or not Relay is running.

let application = NSApplication.shared
application.setActivationPolicy(.accessory)

Task {
    // Opened from Spotlight or the Dock, it's the app in front, which lets the copy it opens come in front of it.
    NSApp.activate()
    let root = ClaudeInUse.root(ProcessInfo.processInfo.environment)
    if let inUse = ClaudeInUse.read(in: root) {
        do {
            let copy = ClaudeCopy(folder: URL(fileURLWithPath: inUse.folder, isDirectory: true))
            try await ClaudeApp.open(copy, in: root)
        } catch {
            tell("Claude didn't open as \(inUse.account).", error.localizedDescription)
        }
    } else {
        tell("Relay hasn't opened Claude as an account yet.",
             "In Relay's settings, under Claude, turn on Open Claude when you switch.")
    }
    exit(0)
}
application.run()

func tell(_ message: String, _ detail: String) {
    NSApp.activate()
    let alert = NSAlert()
    alert.messageText = message
    alert.informativeText = detail
    alert.runModal()
}
