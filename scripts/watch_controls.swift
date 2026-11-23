// Development tool, watch-only: record how Claude lays out its composer menus while a person opens them by hand.
//
//   swiftc -O scripts/watch_controls.swift -o .build/watch_controls
//   .build/watch_controls <seconds> <out.jsonl> <claude-pid>...
//
// Each sample lists the window's control text (never chat history or side panes). While one of the
// composer's pop-up buttons is expanded, the entries that weren't there just before it opened are logged
// with that button. It never presses or sends keys: an agent must not drive the Claude app it runs in,
// and Escape sent to Claude can open its Rewind dialog. Tests/RelayCoreTests/Fixtures came from this.
import ApplicationServices
import Foundation
func attr(_ e: AXUIElement, _ n: String) -> AnyObject? { var v: AnyObject?; return AXUIElementCopyAttributeValue(e, n as CFString, &v) == .success ? v : nil }
func s(_ e: AXUIElement, _ n: String) -> String { (attr(e, n) as? String) ?? "" }
func kids(_ e: AXUIElement) -> [AXUIElement] { attr(e, kAXChildrenAttribute) as? [AXUIElement] ?? [] }
func label(_ e: AXUIElement) -> String { [s(e, kAXTitleAttribute), s(e, kAXDescriptionAttribute)].first { !$0.isEmpty } ?? "" }
let skipped: Set<String> = ["Chat messages", "Artifacts", "Browser", "Terminal", "Files", "Sidebar"]
let sidebarNames: Set<String> = ["Group and sort", "View options", "More navigation items", "New from a template", "Add",
                                 "Idle", "Working", "Done", "Needs input", "Charles Ultra", "Changes", "Connectors", "Environment"]
struct Entry: Hashable { var role, subrole, label, value, mark, path: String; var enabled, selected: Bool
    var json: [String: Any] { var o: [String: Any] = ["role": role, "path": path]
        if !subrole.isEmpty { o["subrole"] = subrole }; if !label.isEmpty { o["label"] = label }; if !value.isEmpty { o["value"] = value }
        if !mark.isEmpty { o["mark"] = mark }; if !enabled { o["enabled"] = false }; if selected { o["selected"] = true }; return o } }
func sample(_ pid: pid_t) -> (entries: Set<Entry>, openers: [String], buttons: [String]) {
    let app = AXUIElementCreateApplication(pid)
    AXUIElementSetMessagingTimeout(app, 0.5)
    var stack: [(AXUIElement, String)] = ((attr(app, kAXWindowsAttribute) as? [AXUIElement]) ?? []).map { ($0, "") }
    var entries = Set<Entry>(), openers: [String] = [], buttons: [String] = [], seen = 0
    while let (e, path) = stack.popLast(), seen < 40_000 {
        seen += 1
        let role = s(e, kAXRoleAttribute), name = label(e)
        if role == kAXGroupRole && skipped.contains(name) { continue }
        let expanded = (attr(e, "AXExpanded") as? Bool) == true
        if role == kAXPopUpButtonRole && !name.hasPrefix("More options for") && !sidebarNames.contains(name) {
            buttons.append(String(name.prefix(120)) + (expanded ? " [expanded]" : ""))
            if expanded { openers.append(String(name.prefix(120))) }
        }
        var value = ""; if let v = attr(e, kAXValueAttribute) { value = (v as? String) ?? (v as? NSNumber)?.stringValue ?? "" }
        if role != kAXGroupRole || !name.isEmpty || !value.isEmpty {
            entries.insert(Entry(role: role, subrole: s(e, kAXSubroleAttribute), label: String(name.prefix(160)),
                                 value: String(value.prefix(160)), mark: s(e, "AXMenuItemMarkChar"), path: String(path.suffix(120)),
                                 enabled: (attr(e, kAXEnabledAttribute) as? Bool) ?? true, selected: (attr(e, "AXSelected") as? Bool) == true))
        }
        let next = name.isEmpty ? path : path + " > " + String(name.prefix(40))
        stack.append(contentsOf: kids(e).reversed().map { ($0, next) })
    }
    return (entries, openers, buttons)
}
let args = CommandLine.arguments
let seconds = Double(args[1])!, out = URL(fileURLWithPath: args[2]), pids = args.dropFirst(3).compactMap { pid_t($0) }
FileManager.default.createFile(atPath: out.path, contents: nil)
let handle = try! FileHandle(forWritingTo: out)
var logged = Set<String>(), baseline: [pid_t: Set<Entry>] = [:]
func log(_ object: [String: Any]) {
    let key = String(data: try! JSONSerialization.data(withJSONObject: object, options: [.sortedKeys]), encoding: .utf8)!
    guard logged.insert(key).inserted else { return }
    var stamped = object; stamped["t"] = Date().timeIntervalSince1970
    handle.write(try! JSONSerialization.data(withJSONObject: stamped, options: [.sortedKeys])); handle.write("\n".data(using: .utf8)!)
}
let end = Date().addingTimeInterval(seconds)
while Date() < end {
    for pid in pids {
        let (entries, openers, buttons) = sample(pid)
        log(["pid": Int(pid), "buttons": buttons])
        if baseline[pid] == nil || openers.isEmpty { baseline[pid] = entries; continue }
        let appeared = entries.subtracting(baseline[pid]!).sorted { ($0.path, $0.role, $0.label) < ($1.path, $1.role, $1.label) }
        if !appeared.isEmpty { log(["pid": Int(pid), "openers": openers, "appeared": appeared.map(\.json)]) }
    }
    Thread.sleep(forTimeInterval: 0.3)
}
