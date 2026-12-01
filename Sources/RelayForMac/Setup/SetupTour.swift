import AppKit
import Foundation
import Observation
import RelayHostKit
import SwiftUI

/// A development aid: with RELAY_FOR_MAC_SETUP_TOUR set, the setup window walks itself through Relay, so it can be
/// captured from a shell that can't click. It opens no browser and touches no pasteboard.
///
///     1            every step and the states worth seeing in each, each capture labelled for DevelopmentSnapshots;
///                  point the app at scripts/mock-host.py --fresh with RELAY_FOR_MAC_HOST and RELAY_FOR_MAC_TOKEN
///     install      in a trial, sets Relay Host up for real, as This Mac does, holds RELAY_FOR_MAC_TOUR_HOLD
///                  seconds, then turns it off
///     video        as a person would: This Mac set up (RELAY_FOR_MAC_TOUR_FAKE_INSTALL=1, with the mock on the
///                  trial's port), two accounts, three folders, the end; then the panel, a switch, and Settings
///     video-pair   Another Mac, paired with RELAY_FOR_MAC_TOUR_LINK, to the end
///
/// The video tours log the pointer's moves and clicks to tour.jsonl beside the captures (TourLog), on their clock,
/// for scripts/tour-video.py, which draws them over the captures.
@MainActor
enum SetupTour {
    static var mode: String? { ProcessInfo.processInfo.environment["RELAY_FOR_MAC_SETUP_TOUR"] }
    static var requested: Bool { mode != nil }

    /// What a tour shows This Mac as having, in place of looking (LocalHost.check).
    static var missingRequirements: [LocalHost.Requirement: LocalHost.Found]?
    /// Where each control a tour clicks is, in its window's own space, as its view last said (tourTarget).
    static var targets: [String: CGRect] = [:]
    /// What the tour's pointer is over, and what it opened, for the views that show it.
    static let state = TourState()

    static func run(_ flow: SetupFlow) async {
        flow.opensPages = false
        try? await Task.sleep(for: .milliseconds(300))
        activate("setup")
        switch mode {
        case "install": await install(flow)
        case "video": await video(flow)
        case "video-pair": await videoPair(flow)
        default: await states(flow)
        }
    }

    // MARK: Every state

    private static func states(_ flow: SetupFlow) async {
        let pause = ProcessInfo.processInfo.environment["RELAY_FOR_MAC_TOUR_SECONDS"].flatMap(Double.init) ?? 3.2
        func show(_ label: String, _ change: () -> Void) async {
            DevelopmentSnapshots.label = label
            change()
            try? await Task.sleep(for: .seconds(pause))
        }
        await show("1 welcome") { flow.go(.welcome) }
        await show("2 place this mac") { flow.place = .thisMac; flow.go(.place) }
        await show("3 place another mac") { flow.place = .anotherMac }
        await show("4 this mac") { flow.place = .thisMac; flow.go(.thisMac) }
        await show("4b this mac working") { flow.settingUp = true }
        await show("4c this mac problem") {
            flow.settingUp = false
            flow.setUpProblem = "Relay Host couldn't be set up: Bootstrap failed: 5: Input/output error"
        }
        flow.setUpProblem = nil
        missingRequirements = [
            .commandLineTools: .missing(command: "xcode-select --install", note: ""),
            .tmux: .missing(command: "brew install tmux", note: ""),
            .claude: .missing(command: "curl -fsSL https://claude.ai/install.sh | bash", note: ""),
        ]
        await show("4d nothing installed") { Task { await flow.model.localHost.check() } }
        missingRequirements = nil
        await flow.model.localHost.check()
        await show("4e approvals") { flow.go(.approvals) }
        await show("4f approvals ask") { flow.approvals = .ask }
        await show("5 pair") { flow.place = .anotherMac; flow.linkText = ""; flow.go(.pair) }
        await show("6 pair with a link") {
            flow.linkText = "relay://pair?host=https%3A%2F%2Fmac-mini.tailnet.ts.net&code=mock-code&name=Mock%20Mac%20mini"
        }
        await show("6b pair working") { flow.pairing = true }
        await show("7 pair not a link") { flow.pairing = false; flow.linkText = "https://claude.ai/code" }
        await show("8 account") { flow.go(.account) }
        await show("9 account code") { flow.accountName = "Personal"; flow.startSignIn() }
        await show("10 account signed in") { flow.code = "mock"; flow.finishSignIn() }
        await show("11 folders") { flow.go(.folders) }
        await show("12 folders chosen") {
            for project in (flow.projects?.projects ?? []).prefix(3) { flow.toggle(project.path) }
        }
        await show("13 ready") { flow.serveChosen() }
        DevelopmentSnapshots.label = "14 end"
    }

    // MARK: A real install

    /// Sets Relay Host up on this Mac for real, as This Mac does, in a trial's sandbox (RELAY_FOR_MAC_SANDBOX): its
    /// own LaunchAgent, port and folder. Then, after RELAY_FOR_MAC_TOUR_HOLD seconds to look at it, turns it off.
    private static func install(_ flow: SetupFlow) async {
        guard flow.model.environment.isSandbox else { return say("refused: installs only in a sandbox") }
        DevelopmentSnapshots.label = "1 this mac"
        flow.place = .thisMac
        flow.go(.thisMac)
        await flow.model.localHost.check()
        say("ready=\(flow.model.localHost.ready) existing=\(flow.model.localHost.existing)")
        DevelopmentSnapshots.label = "2 setting up"
        flow.setUpHere()
        while flow.settingUp { try? await Task.sleep(for: .milliseconds(100)) }
        say("set up: problem=\(flow.setUpProblem ?? "none") step=\(flow.step) store=\(flow.model.store?.isLoaded == true)")
        DevelopmentSnapshots.label = "3 after"
        let hold = ProcessInfo.processInfo.environment["RELAY_FOR_MAC_TOUR_HOLD"].flatMap(Double.init) ?? 20
        try? await Task.sleep(for: .seconds(hold))
        do {
            try await flow.model.turnOffHere()
            say("turned off: existing=\(flow.model.localHost.existing) store=\(flow.model.store == nil ? "none" : "some")")
        } catch {
            say("turn off failed: \(error.localizedDescription)")
        }
    }

    // MARK: As a person would

    /// This Mac, from the welcome to the end, then the panel and Settings.
    private static func video(_ flow: SetupFlow) async {
        let model = flow.model
        let log = TourLog()
        await pause(1.0)
        log.write(["kind": "start"])
        // The welcome: the work thrown from the Mac to a laptop and a phone, twice.
        await pause(5.2)
        await click("setup.primary", log: log) { flow.go(.place) }
        await pause(1.5)
        // Where: This Mac, as a Mac mini has it chosen already.
        await move("setup.place.thisMac", log: log)
        await pause(1.0)
        await click("setup.primary", log: log) { flow.go(.thisMac) }
        await pause(2.4)
        // This Mac: everything's here.
        await click("setup.primary", log: log) { flow.setUpHere() }
        await until { flow.step == .approvals }
        await pause(1.6)
        // Asking first: a look at both, and the one Relay starts with.
        await move("setup.approvals.ask", log: log)
        await pause(1.1)
        await move("setup.approvals.bypass", log: log, travel: 0.4)
        await pause(0.6)
        await click("setup.primary", log: log) { flow.saveApprovals() }
        await until { flow.step == .account }
        await pause(1.4)
        // The first account: named, signed in on Claude's page, its code pasted.
        await type("Personal") { flow.accountName = $0 }
        await pause(0.5)
        await click("setup.primary", log: log) { flow.startSignIn() }
        await until { flow.signIn?.started != nil }
        log.write(["kind": "caption", "text": "Claude's sign-in page opens in the browser. Sign in, then copy the code it shows."])
        await pause(3.0)
        log.write(["kind": "caption", "text": ""])
        await click("setup.field", log: log) {}
        await pause(0.35)
        flow.code = "Kp7RzM2vQ9xW4tLbc1Hn8Yd#rl3"
        await pause(0.9)
        await click("setup.primary", log: log) { flow.finishSignIn() }
        await until { flow.signIn == nil && !flow.signingIn }
        await pause(2.0)
        // Another, to switch to when the first runs out.
        await click("setup.addAnother", log: log) {
            flow.accountName = ""
            flow.naming = true
        }
        await pause(0.9)
        await type("Work") { flow.accountName = $0 }
        await pause(0.5)
        await click("setup.primary", log: log) { flow.startSignIn() }
        await until { flow.signIn?.started != nil }
        await pause(1.6)
        await click("setup.field", log: log) {}
        await pause(0.3)
        flow.code = "Wq3Tn8Lc5Jx1Rv6Zbk2Pm7Hs#v8q"
        await pause(0.8)
        await click("setup.primary", log: log) { flow.finishSignIn() }
        await until { flow.signIn == nil && !flow.signingIn }
        await pause(2.2)
        await click("setup.primary", log: log) { Task { await flow.afterAccount() } }
        await until { flow.step == .folders && flow.projects != nil }
        await pause(1.6)
        // Three folders.
        for name in ["Daygram", "OpenCut", "gleam"] {
            await click("setup.folder.\(name)", log: log, travel: 0.45) {
                if let project = flow.projects?.projects.first(where: { $0.name == name }) { flow.toggle(project.path) }
            }
            await pause(0.3)
        }
        await pause(0.9)
        await click("setup.primary", log: log) { flow.serveChosen() }
        await until { flow.step == .ready }
        // The end: Relay rises into the menu bar.
        await pause(4.8)
        await click("setup.done", log: log) { closeSetup() }
        await pause(1.0)
        // The panel, from Relay's icon in the menu bar.
        log.write(["kind": "menubar", "open": true])
        let panel = DevelopmentCapture.showPanel(model)
        await pause(0.2)
        log.write(["kind": "pointer", "window": "panel", "x": 160, "y": -12])
        await pause(2.8)
        // Switch to Work: Switch shows under the pointer, and every chat moves.
        if let work = model.store?.plans.first(where: { $0.label == "Work" }) {
            await move("panel.row.\(work.id)", log: log)
            state.hoverPlan = work.id
            await pause(0.9)
            await click("panel.switch.\(work.id)", log: log, travel: 0.4) {
                Task { await model.store?.transferAll(to: work.id) }
            }
            await pause(3.6)
            state.hoverPlan = nil
            await pause(1.0)
        }
        // A second Mac, from the Mac's name at the top of the panel, paired by a link made on it.
        let link = ProcessInfo.processInfo.environment["RELAY_FOR_MAC_TOUR_LINK"]
        if let link {
            await click("panel.mac", log: log) {}
            await pause(0.35)
            log.write(["kind": "caption", "text": "Add a Mac…"])
            await pause(0.8)
            log.write(["kind": "caption", "text": ""])
            panel.orderOut(nil)
            log.write(["kind": "menubar", "open": false])
            flow.linkText = ""
            flow.go(.place)
            openSetup()
            await pause(1.6)
            await click("setup.place.anotherMac", log: log) { flow.place = .anotherMac }
            await pause(1.0)
            await click("setup.primary", log: log) { flow.go(.pair) }
            await pause(1.7)
            log.write(["kind": "caption", "text": "The link was made on the Mac Studio, with Make Link…, under \"Access to …\" in Relay's Settings"])
            await click("setup.paste", log: log) { flow.linkText = link }
            await pause(2.4)
            log.write(["kind": "caption", "text": ""])
            await click("setup.primary", log: log) { flow.pair() }
            await until { flow.step == .ready }
            await pause(3.6)
            await click("setup.done", log: log) { closeSetup() }
            await pause(0.9)
            // The panel names the Mac it shows now: the chats in these folders run there.
            log.write(["kind": "menubar", "open": true])
            panel.orderFrontRegardless()
            log.write(["kind": "pointer", "window": "panel", "x": 160, "y": -12])
            await pause(1.2)
            await move("panel.mac", log: log, travel: 0.5)
            await pause(2.6)
        }
        // Settings, from the gear's menu.
        await click("panel.gear", log: log) {}
        await pause(0.35)
        log.write(["kind": "caption", "text": "Settings…"])
        await pause(0.7)
        log.write(["kind": "caption", "text": ""])
        panel.orderOut(nil)
        log.write(["kind": "menubar", "open": false])
        state.settingsTab = "macs"
        DevelopmentCapture.ask(.settings)
        await pause(0.4)
        activate("settings")
        await pause(3.2)
        if link != nil {
            // This Mac is a page of its own; the menu bar shows the Mac Studio until it's asked to show this one.
            await click("settings.mac.local", log: log) { state.settingsTab = "local" }
            await pause(2.4)
            await click("settings.show", log: log) {
                model.activate(SavedHost.localID)
                state.settingsTab = "local"
            }
            await pause(2.6)
        }
        await scrollSettings(by: 420)
        await pause(1.6)
        await click("settings.pair", log: log) { state.pairSheet = true }
        await pause(3.6)
        await click("sheet.done", log: log) { state.pairSheet = false }
        await pause(1.4)
        await click("settings.claude", log: log) { state.settingsTab = "claude" }
        await pause(2.6)
        await click("settings.general", log: log) { state.settingsTab = "general" }
        await pause(2.4)
        log.write(["kind": "end"])
    }

    /// Another Mac, paired by a link, to the end.
    private static func videoPair(_ flow: SetupFlow) async {
        let log = TourLog()
        let link = ProcessInfo.processInfo.environment["RELAY_FOR_MAC_TOUR_LINK"] ?? ""
        await pause(1.0)
        log.write(["kind": "start"])
        await pause(2.6)
        await click("setup.primary", log: log) { flow.go(.place) }
        await pause(1.4)
        await click("setup.place.anotherMac", log: log) { flow.place = .anotherMac }
        await pause(1.2)
        await click("setup.primary", log: log) { flow.go(.pair) }
        await pause(1.8)
        log.write(["kind": "caption", "text": "The link was made on the other Mac, with Make Link…, under \"Access to …\" in Relay's Settings"])
        await click("setup.paste", log: log) { flow.linkText = link }
        await pause(2.4)
        log.write(["kind": "caption", "text": ""])
        await click("setup.primary", log: log) { flow.pair() }
        await until { flow.step == .ready }
        await pause(4.8)
        await click("setup.done", log: log) { closeSetup() }
        await pause(1.0)
        log.write(["kind": "end"])
    }

    // MARK: The pointer

    private static func pause(_ seconds: Double) async {
        try? await Task.sleep(for: .seconds(seconds))
    }

    /// Waits, fifteen seconds at most, for what a step does to land.
    private static func until(_ done: () -> Bool) async {
        let deadline = Date.now.addingTimeInterval(15)
        while !done(), Date.now < deadline { try? await Task.sleep(for: .milliseconds(50)) }
    }

    /// Types into a field, a key at a time.
    private static func type(_ text: String, _ set: (String) -> Void) async {
        var typed = ""
        for character in text {
            typed.append(character)
            set(typed)
            try? await Task.sleep(for: .milliseconds(85))
        }
    }

    /// A control's middle in its window, from the top left of the window's frame.
    private static func point(_ target: String) -> (window: String, point: CGPoint)? {
        guard let rect = targets[target] else { return nil }
        let name = String(target.prefix { $0 != "." })
        guard let window = window(name) else { return nil }
        let top = window.frame.height - (window.contentView?.frame.height ?? window.frame.height)
        return (name, CGPoint(x: rect.midX, y: rect.midY + top))
    }

    private static func window(_ name: String) -> NSWindow? {
        switch name {
        case "setup": NSApp.windows.first { $0.title == "Set Up Relay" }
        case "panel": NSApp.windows.first { $0.title == "Panel" }
        case "settings": NSApp.windows.first { !$0.isSheet && $0.title == "Settings" }
        case "sheet": NSApp.windows.first { $0.isSheet && $0.isVisible }
        default: nil
        }
    }

    /// Glides the pointer to a control.
    private static func move(_ target: String, log: TourLog, travel: Double = 0.65) async {
        guard let at = point(target) else { return say("no target \(target)") }
        log.write(["kind": "move", "window": at.window, "x": at.point.x, "y": at.point.y, "d": travel])
        await pause(travel + 0.1)
    }

    /// Glides the pointer to a control, clicks it, and does what the click does.
    private static func click(_ target: String, log: TourLog, travel: Double = 0.65, _ action: () -> Void) async {
        if let at = point(target) {
            await click(at: at.point, in: at.window, log: log, travel: travel, action)
        } else {
            say("no target \(target)")
            action()
        }
    }

    private static func click(at point: CGPoint, in window: String, log: TourLog, travel: Double = 0.65,
                              _ action: () -> Void) async {
        log.write(["kind": "move", "window": window, "x": point.x, "y": point.y, "d": travel])
        await pause(travel + 0.12)
        log.write(["kind": "click", "window": window, "x": point.x, "y": point.y])
        await pause(0.1)
        action()
    }

    /// Brings the app and a window forward, as a person's click would, so the window is drawn as it is in use.
    private static func activate(_ name: String) {
        NSApp.activate()
        if !NSApp.isActive {
            // Cooperative activation waits for a person's say; a tour's window has none to wait for.
            NSRunningApplication.current.activate(from: NSWorkspace.shared.frontmostApplication ?? .current)
        }
        window(name)?.makeKeyAndOrderFront(nil)
    }

    /// The setup window again, as Add a Mac… opens it.
    private static func openSetup() {
        guard let window = window("setup") else { return }
        window.ignoresMouseEvents = false
        NSAnimationContext.runAnimationGroup { context in
            context.duration = 0.2
            window.animator().alphaValue = 1
        }
        activate("setup")
    }

    /// The setup window goes as Done closes it, while its view stays, to take the tour's requests.
    private static func closeSetup() {
        guard let window = window("setup") else { return }
        NSAnimationContext.runAnimationGroup { context in
            context.duration = 0.2
            window.animator().alphaValue = 0
        }
        window.ignoresMouseEvents = true
    }

    /// Scrolls Settings' Macs pane down, as a trackpad would.
    private static func scrollSettings(by distance: CGFloat) async {
        guard let window = window("settings"), let root = window.contentView else { return }
        func scrollViews(in view: NSView) -> [NSScrollView] {
            (view as? NSScrollView).map { [$0] } ?? [] + view.subviews.flatMap(scrollViews)
        }
        guard let scroll = scrollViews(in: root).max(by: { $0.frame.width < $1.frame.width }),
              let document = scroll.documentView else { return }
        let clip = scroll.contentView
        let room = max(0, document.frame.height - clip.bounds.height)
        let steps = 24
        let start = clip.bounds.origin.y
        let end = document.isFlipped ? min(room, start + distance) : max(0, start - distance)
        for step in 1...steps {
            let u = Double(step) / Double(steps)
            let eased = 1 - pow(1 - u, 3)
            clip.scroll(to: NSPoint(x: 0, y: start + (end - start) * eased))
            scroll.reflectScrolledClipView(clip)
            try? await Task.sleep(for: .milliseconds(25))
        }
    }

    private static func say(_ line: String) {
        FileHandle.standardError.write(Data("tour: \(line)\n".utf8))
    }
}

/// What a tour's pointer is over, and what it opened, for the views that show it.
@MainActor
@Observable
final class TourState {
    /// The account row the pointer is over, so its Switch shows (AccountRow).
    var hoverPlan: String?
    /// Settings' tab (SettingsWindow).
    var settingsTab: String?
    /// The sheet that pairs another Mac, open (MacDetail).
    var pairSheet = false
}

/// The pointer's moves and clicks and a video tour's captions, a JSON line each in tour.jsonl beside the captures,
/// stamped on the captures' own clock.
@MainActor
struct TourLog {
    private let file = DevelopmentSnapshots.folder?.appending(path: "tour.jsonl")

    func write(_ fields: [String: Any]) {
        guard let file else { return }
        var line = fields
        line["t"] = Date.now.timeIntervalSince1970
        guard let data = try? JSONSerialization.data(withJSONObject: line) else { return }
        let text = data + Data("\n".utf8)
        if let handle = try? FileHandle(forWritingTo: file) {
            handle.seekToEndOfFile()
            handle.write(text)
            try? handle.close()
        } else {
            try? text.write(to: file)
        }
    }
}

extension View {
    /// Says where this control is, in its window, to a tour's pointer (SetupTour). Nothing at all otherwise.
    @ViewBuilder func tourTarget(_ name: String) -> some View {
        if SetupTour.requested {
            onGeometryChange(for: CGRect.self) { $0.frame(in: .global) } action: { SetupTour.targets[name] = $0 }
        } else {
            self
        }
    }
}
