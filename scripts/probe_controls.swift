// Development tool: record how a Claude window lays out one composer control's menu.
//
//   swiftc -O scripts/probe_controls.swift -o .build/probe_controls
//   .build/probe_controls <claude-pid> model|permission|usage [effort]
//
// Presses the control once through Accessibility, records control text that appears
// (roles, labels, enabled and checked state; never conversation text), and closes it
// again. With "effort" after "model", it also opens the Model menu's Effort item.
import AppKit
import ApplicationServices
import Foundation

func attr(_ e: AXUIElement, _ n: String) -> AnyObject? { var v: AnyObject?; return AXUIElementCopyAttributeValue(e, n as CFString, &v) == .success ? v : nil }
func str(_ e: AXUIElement, _ n: String) -> String? { attr(e, n) as? String }
func label(_ e: AXUIElement) -> String { [str(e, kAXTitleAttribute), str(e, kAXDescriptionAttribute)].compactMap { $0 }.first(where: { !$0.isEmpty }) ?? "" }
func children(_ e: AXUIElement) -> [AXUIElement] { attr(e, kAXChildrenAttribute) as? [AXUIElement] ?? [] }

struct Entry: Hashable, Codable { var role: String; var subrole: String; var label: String; var value: String; var enabled: Bool; var path: String }

let controlRoles: Set<String> = ["AXButton", "AXPopUpButton", "AXMenuButton", "AXMenu", "AXMenuItem", "AXRadioButton", "AXCheckBox",
                                 "AXStaticText", "AXGroup", "AXSlider", "AXProgressIndicator", "AXList", "AXRow", "AXCell"]

/// Control text in every window except chat history, artifacts, browser, terminal and file panes.
func snapshot(_ app: AXUIElement) -> [Entry: AXUIElement] {
    var found: [Entry: AXUIElement] = [:]
    let windows = (attr(app, kAXWindowsAttribute) as? [AXUIElement]) ?? []
    var stack: [(AXUIElement, String)] = windows.map { ($0, "") }
    var visited = 0
    while let (element, path) = stack.popLast(), visited < 20_000 {
        visited += 1
        let role = str(element, kAXRoleAttribute) ?? ""
        let name = label(element)
        if role == kAXGroupRole && ["Chat messages", "Artifacts", "Browser", "Terminal", "Files", "Sidebar"].contains(name) { continue }
        if controlRoles.contains(role) && !(role == "AXStaticText" && path.contains("Prompt")) {
            let value = attr(element, kAXValueAttribute).map { String(describing: $0) } ?? ""
            let entry = Entry(role: role, subrole: str(element, kAXSubroleAttribute) ?? "", label: String(name.prefix(120)),
                              value: role == "AXStaticText" ? String(value.prefix(120)) : String(value.prefix(20)),
                              enabled: (attr(element, kAXEnabledAttribute) as? Bool) ?? true, path: String(path.suffix(160)))
            found[entry] = element
        }
        let next = name.isEmpty ? path : path + " > " + name
        stack.append(contentsOf: children(element).reversed().map { ($0, next) })
    }
    return found
}

func control(_ app: AXUIElement, _ kind: String) -> AXUIElement? {
    let modes = ["Ask permissions", "Ask before edits", "Accept edits", "Edit automatically", "Plan mode", "Plan", "Auto", "Auto mode",
                 "Bypass permissions", "Default"]
    for (entry, element) in snapshot(app) where entry.role == "AXPopUpButton" {
        switch kind {
        case "model" where entry.label.hasPrefix("Model:"): return element
        case "usage" where entry.label.hasPrefix("Usage:"): return element
        case "permission" where modes.contains(entry.label): return element
        default: continue
        }
    }
    return nil
}

func press(_ element: AXUIElement) -> AXError {
    let result = AXUIElementPerformAction(element, kAXPressAction as CFString)
    return result == .success ? result : AXUIElementPerformAction(element, kAXShowMenuAction as CFString)
}

func escape(_ pid: pid_t) {
    for down in [true, false] {
        let event = CGEvent(keyboardEventSource: nil, virtualKey: 53, keyDown: down)
        event?.postToPid(pid)
    }
}

let args = CommandLine.arguments
guard args.count >= 3, let pid = pid_t(args[1]) else { print("usage: probe_controls <pid> model|permission|usage [effort]"); exit(2) }
guard AXIsProcessTrusted() else { print("Accessibility access is required"); exit(2) }
let app = AXUIElementCreateApplication(pid)
AXUIElementSetMessagingTimeout(app, 0.5)
guard let target = control(app, args[2]) else { print("no \(args[2]) control in pid \(pid)"); exit(1) }
let before = snapshot(app)
print("control:", label(target), "| actions result:", press(target).rawValue)
Thread.sleep(forTimeInterval: 0.6)
var after = snapshot(app)
var appeared = Set(after.keys).subtracting(before.keys)
if args.count >= 4, args[3] == "effort",
   let opener = after.first(where: { appeared.contains($0.key) && $0.key.label.lowercased().contains("effort") })?.value {
    print("effort opener:", label(opener), "| result:", press(opener).rawValue)
    Thread.sleep(forTimeInterval: 0.6)
    let deeper = snapshot(app)
    let more = Set(deeper.keys).subtracting(after.keys)
    after = deeper
    appeared.formUnion(more)
}
let encoder = JSONEncoder()
encoder.outputFormatting = [.prettyPrinted, .sortedKeys]
let ordered = appeared.sorted { ($0.path, $0.role, $0.label) < ($1.path, $1.role, $1.label) }
print(String(data: try! encoder.encode(ordered), encoding: .utf8)!)
// Close whatever opened: Escape to that app, then confirm the tree is back to how it was.
for attempt in 0..<3 {
    escape(pid)
    Thread.sleep(forTimeInterval: 0.4)
    let now = Set(snapshot(app).keys)
    let left = now.subtracting(before.keys).filter { appeared.contains($0) }
    if left.isEmpty { print("closed after \(attempt + 1) Escape"); exit(0) }
}
_ = press(target)
Thread.sleep(forTimeInterval: 0.4)
print(Set(snapshot(app).keys).subtracting(before.keys).filter { appeared.contains($0) }.isEmpty ? "closed by pressing the control again" : "WARNING: something stayed open")
