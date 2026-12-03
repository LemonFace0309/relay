import AppKit
import ClaudeCopies
import Foundation
import Observation
import RelayHostKit

/// Claude as each account, so changing account never means signing out of Claude: a copy of the Claude app for each
/// account on the Mac the panel follows (ClaudeCopy), each signed in once.
///
/// While Open Claude when you switch is on, a switch on that Mac, made here or anywhere else, opens the copy for the
/// account everything moves to and then quits the one for the account it left. in-use.json says which copy is in use,
/// for Claude · Relay, which is in Applications. Every copy opens from Relay's own copy of the Claude app, in `root`'s
/// App.noindex (ClaudeApp.relayCopy), so the Claude app as it usually opens stays an app of its own, and is never
/// touched.
@Observable
final class ClaudeApps {
    /// Open Claude when you switch.
    private(set) var isOn: Bool
    /// The user's own Claude app, as installed, or nil: never Relay's copy of it.
    private(set) var claude: URL?
    /// Copies opened since Relay started, by folder, so Settings shows them opened at once.
    private(set) var opened: Set<URL> = []
    /// What went wrong last, to show in Settings.
    var problem: String?

    /// The copies and in-use.json, and where Claude · Relay goes.
    @ObservationIgnored let root: URL
    @ObservationIgnored let applications: URL
    @ObservationIgnored private let defaults: UserDefaults
    @ObservationIgnored private weak var model: AppModel?
    /// The store followed when last looked at, and the account in use on it then. A change on the same store is a
    /// switch. Another store is another Mac followed, or the same Mac paired again.
    @ObservationIgnored private var seen: (store: ObjectIdentifier, plan: String?)?
    /// What in-use.json said as Relay started, until the account in use is first known: a switch made while Relay
    /// wasn't open left that account's Claude open, which that first look follows as any switch.
    @ObservationIgnored private var atStart: ClaudeInUse?
    /// What in-use.json says, once written.
    @ObservationIgnored private var noted: ClaudeInUse?
    @ObservationIgnored private var hasNoted = false

    static let settingKey = "openClaudeWhenSwitching"
    static let launcherName = "Claude · Relay.app"
    static let launcherIdentifier = "com.charles.relayformac.claude"

    init(environment: RelayEnvironment) {
        root = environment.claudeCopies
        applications = environment.applications
        defaults = environment.defaults
        // RELAY_FOR_MAC_CLAUDE_APPS=1 turns it on for a trial.
        isOn = ProcessInfo.processInfo.environment["RELAY_FOR_MAC_CLAUDE_APPS"] == "1"
            || environment.defaults.bool(forKey: Self.settingKey)
        claude = ClaudeApp.installed(outside: root)
        atStart = ClaudeInUse.read(in: root)
    }

    /// Follows the Mac the panel follows from now on, and puts Claude · Relay in Applications while it's on.
    func follow(_ model: AppModel) {
        self.model = model
        if isOn { placeLauncher() }
        watch()
    }

    /// Turns it on or off. Off takes Claude · Relay away and leaves every copy as it is, open or not.
    func set(_ on: Bool) {
        guard on != isOn else { return }
        isOn = on
        defaults.set(on, forKey: Self.settingKey)
        problem = nil
        if on {
            claude = ClaudeApp.installed(outside: root)
            placeLauncher()
        } else {
            removeLauncher()
            note(nil)
        }
    }

    /// Looks for the Claude app again, as it may have been installed since.
    func lookForClaude() {
        claude = ClaudeApp.installed(outside: root)
        if isOn { placeLauncher() }
    }

    // MARK: Copies

    /// The folder name of the Mac the panel follows, or nil with none.
    private var mac: String? {
        guard let model, let url = model.hostURL else { return nil }
        return ClaudeCopy.macFolder(for: url, local: model.activeHost?.isLocal == true)
    }

    /// The copy for an account on the Mac the panel follows, by its plan's letter.
    func copy(of plan: String) -> ClaudeCopy? {
        mac.map { ClaudeCopy(root: root, mac: $0, plan: plan) }
    }

    /// Whether that account's Claude has been opened on this Mac: signed in, or waiting to be.
    func hasOpened(_ plan: Plan) -> Bool {
        guard let copy = copy(of: plan.id) else { return false }
        return opened.contains(copy.folder) || FileManager.default.fileExists(atPath: copy.profile.path)
    }

    /// Opens Claude as that account: its copy brought forward, or opened.
    func open(_ plan: Plan) async {
        guard let copy = copy(of: plan.id) else { return }
        await open(copy, as: plan)
    }

    /// Opens Claude as the account in use, for a click on a chat's notification: once the Mac's state is in, the account
    /// a switch opens, made ready as Settings' Open makes it; before then, the copy in-use.json names, as Claude · Relay
    /// opens it. False while Open Claude when you switch is off, while neither knows an account, and when it didn't
    /// open, which `problem` says.
    func openInUse() async -> Bool {
        guard isOn else { return false }
        if let store = model?.store, store.isLoaded {
            guard let plan = store.accountInUse, let copy = copy(of: plan.id) else { return false }
            return await open(copy, as: plan)
        }
        guard let inUse = ClaudeInUse.read(in: root) else { return false }
        do {
            let copy = ClaudeCopy(folder: URL(fileURLWithPath: inUse.folder, isDirectory: true))
            try await ClaudeApp.open(copy, in: root)
            problem = nil
            return true
        } catch {
            problem = "Claude didn't open as \(inUse.account). \(error.localizedDescription)"
            return false
        }
    }

    /// True when it opened.
    @discardableResult
    private func open(_ copy: ClaudeCopy, as plan: Plan) async -> Bool {
        do {
            try await ready(copy, for: plan)
            try await ClaudeApp.open(copy, in: root)
            opened.insert(copy.folder)
            problem = nil
            return true
        } catch {
            problem = "Claude didn't open as \(plan.displayName). \(error.localizedDescription)"
            return false
        }
    }

    /// Gets a copy's folder ready for an account. A folder last made ready for another account, whose plan letter
    /// the Mac has since given this one, goes to the Trash first with its sign-in, so this account starts signed out
    /// rather than signed in as the other.
    private func ready(_ copy: ClaudeCopy, for plan: Plan) async throws {
        var before = copy.readRecord()
        if let record = before, record.isOtherAccount(than: plan.emailMasked) {
            guard await ClaudeApp.quit(copy) else { throw ClaudeAppError.stillQuitting }
            try FileManager.default.trashItem(at: copy.folder, resultingItemURL: nil)
            opened.remove(copy.folder)
            before = nil
        }
        let record = ClaudeCopy.Record(account: plan.displayName, email: plan.emailMasked ?? before?.email,
                                       mac: model?.activeName ?? "")
        if record != before { try copy.write(record) }
    }

    // MARK: Following switches

    private func watch() {
        withObservationTracking {
            check()
        } onChange: { [weak self] in
            Task { @MainActor in self?.watch() }
        }
    }

    /// Looks at the account in use on the Mac the panel follows: the one a move goes to, from when the host takes the
    /// move on, else the current one (HostStore.accountInUse). Opening Claude then, while Switch was just clicked,
    /// brings it in front.
    private func check() {
        guard let model, let store = model.store, store.isLoaded else { return }
        let inUse = store.accountInUse
        let id = ObjectIdentifier(store)
        let before = seen?.store == id ? seen?.plan : nil
        seen = (id, inUse?.id)
        let started = atStart
        atStart = nil
        guard isOn else { return }
        let changed = note(inUse)
        guard let inUse, let going = copy(of: inUse.id) else { return }
        if let before, before != inUse.id, let leaving = copy(of: before) {
            // A switch, made here or anywhere else: Claude as the account it goes to, in front, then none as the one
            // it left, whose chats have stopped.
            Task {
                await open(going, as: inUse)
                await ClaudeApp.quit(leaving)
            }
        } else if before == nil, let left = started?.left(for: going), !ClaudeApp.running(left).isEmpty {
            // A switch made while Relay wasn't open, whose account's Claude is still open: followed now, as above.
            Task {
                await open(going, as: inUse)
                await ClaudeApp.quit(left)
            }
        } else if changed {
            Task { try? await ready(going, for: inUse) }
        }
    }

    /// Keeps in-use.json saying which copy is in use, for Claude · Relay. True when it changed.
    @discardableResult
    private func note(_ plan: Plan?) -> Bool {
        var inUse: ClaudeInUse?
        if let plan, let copy = copy(of: plan.id) {
            inUse = ClaudeInUse(folder: copy.folder.path, account: plan.displayName, mac: model?.activeName ?? "",
                                email: plan.emailMasked)
        }
        guard !hasNoted || inUse != noted else { return false }
        do {
            try ClaudeInUse.write(inUse, in: root)
            noted = inUse
            hasNoted = true
            return true
        } catch {
            problem = "Relay couldn't keep the account in use for Claude · Relay. \(error.localizedDescription)"
            return false
        }
    }

    // MARK: Claude · Relay

    /// Claude · Relay in Applications.
    var launcher: URL { applications.appending(path: Self.launcherName, directoryHint: .isDirectory) }

    /// Whether Claude · Relay is in Applications. Something else of that name isn't it.
    var hasLauncher: Bool { Self.info(of: launcher)?["CFBundleIdentifier"] as? String == Self.launcherIdentifier }

    /// Claude · Relay inside this app. A build run bare, from swift run, has none.
    private var bundledLauncher: URL? {
        let url = Bundle.main.bundleURL.appending(path: "Contents/Helpers/\(Self.launcherName)",
                                                  directoryHint: .isDirectory)
        return FileManager.default.fileExists(atPath: url.path) ? url : nil
    }

    /// Puts Claude · Relay in Applications, or brings it up to date with this app's, with Claude's icon and Relay's
    /// mark on it.
    private func placeLauncher() {
        guard let source = bundledLauncher else { return }
        let version = { (bundle: URL) in Self.info(of: bundle)?["CFBundleVersion"] as? String }
        if hasLauncher, version(launcher) == version(source) {
            // Put there before the Claude app was installed: Claude's icon now.
            if let claude, !FileManager.default.fileExists(atPath: launcher.appending(path: "Icon\r").path) {
                NSWorkspace.shared.setIcon(Self.icon(claude: claude), forFile: launcher.path, options: [])
            }
            return
        }
        let files = FileManager.default
        do {
            if files.fileExists(atPath: launcher.path) {
                guard hasLauncher else {
                    problem = "Something else called Claude · Relay is in \(tilde(applications.path)). Move it, then "
                        + "turn this on again."
                    return
                }
                try files.removeItem(at: launcher)
            }
            try files.createDirectory(at: applications, withIntermediateDirectories: true)
            try files.copyItem(at: source, to: launcher)
            if let claude { NSWorkspace.shared.setIcon(Self.icon(claude: claude), forFile: launcher.path, options: []) }
        } catch {
            problem = "Claude · Relay couldn't go in \(tilde(applications.path)). \(error.localizedDescription)"
        }
    }

    private func removeLauncher() {
        guard hasLauncher else { return }
        try? FileManager.default.removeItem(at: launcher)
    }

    private static func info(of bundle: URL) -> NSDictionary? {
        NSDictionary(contentsOf: bundle.appending(path: "Contents/Info.plist"))
    }

    /// Claude's own icon, with Relay's mark on a badge at its corner, as macOS badges an alias: Claude, by way of
    /// Relay. Drawn from the Claude app installed here, so Relay never carries Claude's icon itself.
    static func icon(claude: URL) -> NSImage {
        let side = 1024
        let claudeIcon = NSWorkspace.shared.icon(forFile: claude.path)
        guard let bitmap = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: side, pixelsHigh: side,
                                            bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false,
                                            colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0),
              let context = NSGraphicsContext(bitmapImageRep: bitmap) else { return claudeIcon }
        NSGraphicsContext.saveGraphicsState()
        NSGraphicsContext.current = context
        claudeIcon.draw(in: NSRect(x: 0, y: 0, width: side, height: side))
        // Relay's cream disc and copper mark, as scripts/make-icon.swift draws them, lifted by a soft shadow.
        let disc = NSRect(x: 628, y: 84, width: 324, height: 324)
        let shadow = NSShadow()
        shadow.shadowColor = NSColor.black.withAlphaComponent(0.3)
        shadow.shadowBlurRadius = 24
        shadow.shadowOffset = NSSize(width: 0, height: -8)
        shadow.set()
        NSColor(srgbRed: 0.97, green: 0.955, blue: 0.93, alpha: 1).setFill()
        NSBezierPath(ovalIn: disc).fill()
        NSShadow().set()
        let copper = NSColor(srgbRed: 0.70, green: 0.36, blue: 0.25, alpha: 1)
        let configuration = NSImage.SymbolConfiguration(pointSize: 200, weight: .semibold)
            .applying(NSImage.SymbolConfiguration(paletteColors: [copper]))
        if let mark = NSImage(systemSymbolName: "arrow.triangle.swap", accessibilityDescription: nil)?
            .withSymbolConfiguration(configuration) {
            let scale = min(190 / mark.size.width, 190 / mark.size.height)
            let size = NSSize(width: mark.size.width * scale, height: mark.size.height * scale)
            mark.draw(in: NSRect(x: disc.midX - size.width / 2, y: disc.midY - size.height / 2,
                                 width: size.width, height: size.height))
        }
        NSGraphicsContext.restoreGraphicsState()
        let image = NSImage(size: NSSize(width: side, height: side))
        image.addRepresentation(bitmap)
        return image
    }
}

extension RelayEnvironment {
    /// The Claude copies and in-use.json: Claude Relay's Claude apps folder, or a trial's own.
    var claudeCopies: URL {
        sandbox.map { $0.appending(path: "claude-apps", directoryHint: .isDirectory) } ?? ClaudeInUse.defaultRoot
    }

    /// Where Claude · Relay goes: the Applications folder in the home folder, or a trial's own.
    var applications: URL {
        sandbox.map { $0.appending(path: "Applications", directoryHint: .isDirectory) }
            ?? FileManager.default.homeDirectoryForCurrentUser.appending(path: "Applications",
                                                                        directoryHint: .isDirectory)
    }
}
