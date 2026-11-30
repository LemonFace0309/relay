import AppKit
import RelayHostKit
import SwiftUI

/* ─────────────────────────────────────────────────────────────────────────────────────────────────────────────────
 * SETUP WINDOW
 *
 *   ┌──────────────────────────────────────────────┐  600 × 560, no title bar
 *   │  ● ● ●                                         │
 *   │            the stage (Stage.swift)             │  188: one cast, re-posed for each step
 *   │                                                │
 *   │              Title, 26 semibold                │  the page: slides 24 pt and fades, the way the step went
 *   │        what it's for, 13, two lines at most    │
 *   │            the step's own controls             │  440 wide
 *   │                                                │
 *   │  ● ━ ● ● ● ●                  [Back] [Continue] │  64: stays put; its buttons cross-fade
 *   └──────────────────────────────────────────────┘
 * ───────────────────────────────────────────────────────────────────────────────────────────────────────────────── */

enum SetupMetrics {
    static let window = CGSize(width: 600, height: 560)
    static let column: CGFloat = 440
    static let page = Animation.spring(response: 0.45, dampingFraction: 0.9)
    static let shift: CGFloat = 24
    static let title = Font.system(size: 26, weight: .semibold)
}

struct SetupWindow: View {
    let model: AppModel
    @State private var flow: SetupFlow?
    @Environment(\.openSettings) private var openSettings

    var body: some View {
        Group {
            if let flow {
                SetupContent(flow: flow)
            } else {
                Color.clear
            }
        }
        .frame(width: SetupMetrics.window.width, height: SetupMetrics.window.height)
        .background(SetupBackground())
        .onAppear {
            if flow == nil { flow = SetupFlow(model: model, start: model.setupStart) }
        }
        .task {
            if SetupTour.requested, let flow { await SetupTour.run(flow) }
            // A development capture of Settings (DevelopmentCapture).
            while ProcessInfo.processInfo.environment["RELAY_FOR_MAC_CAPTURE"] == "settings", !Task.isCancelled {
                if DevelopmentCapture.wantsSettings {
                    DevelopmentCapture.wantsSettings = false
                    openSettings()
                    break
                }
                try? await Task.sleep(for: .milliseconds(200))
            }
        }
        // A pairing link opened while setup is open: its step, with the link in it.
        .onOpenURL { url in
            model.open(url)
            flow = SetupFlow(model: model, start: model.setupStart)
        }
        .onDisappear {
            flow = nil
            model.setupStart = model.hosts.hosts.isEmpty ? .welcome : .place
        }
    }
}

private struct SetupBackground: View {
    var body: some View {
        ZStack(alignment: .top) {
            Color(nsColor: .windowBackgroundColor)
            LinearGradient(colors: [Theme.primary.opacity(0.035), Theme.primary.opacity(0)], startPoint: .top,
                           endPoint: .bottom)
                .frame(height: 260)
        }
        .ignoresSafeArea()
    }
}

private struct SetupContent: View {
    let flow: SetupFlow
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        VStack(spacing: 0) {
            Color.clear.frame(height: 18)
            Stage(pose: pose)
                .frame(maxWidth: .infinity)
            ZStack(alignment: .top) {
                page
                    .id(flow.step)
                    .transition(pageTransition)
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top)
            .clipped()
            SetupBar(flow: flow, close: { dismiss() })
        }
        .animation(reduceMotion ? .easeOut(duration: 0.2) : SetupMetrics.page, value: flow.step)
    }

    @ViewBuilder private var page: some View {
        switch flow.step {
        case .welcome: WelcomeStep()
        case .place: PlaceStep(flow: flow)
        case .thisMac: ThisMacStep(flow: flow)
        case .pair: PairStep(flow: flow)
        case .approvals: ApprovalsStep(flow: flow)
        case .account: AccountStep(flow: flow)
        case .folders: FoldersStep(flow: flow)
        case .ready: ReadyStep(flow: flow)
        }
    }

    /// Out, then in, never both at once: the page that leaves lifts 6 pt and fades (0.1 s, ease in); the page that
    /// comes rises 8 pt into place from the way the step went (0.22 s, ease out), starting as the first is gone.
    private var pageTransition: AnyTransition {
        guard !reduceMotion else { return .opacity.animation(.easeInOut(duration: 0.15)) }
        let way: CGFloat = flow.forward ? 1 : -1
        let arriving = AnyTransition.offset(x: 10 * way, y: 8).combined(with: .opacity)
            .animation(.easeOut(duration: 0.22).delay(0.09))
        let leaving = AnyTransition.offset(y: -6).combined(with: .opacity).animation(.easeIn(duration: 0.1))
        return .asymmetric(insertion: arriving, removal: leaving)
    }

    /// The stage's pose for the step and what's under way in it.
    private var pose: StagePose {
        let thisMac = ThisMac.current
        let here = thisMac.model ?? "Mac mini"
        let running = flow.place == .thisMac ? here : (flow.model.activeHost?.model ?? "Mac mini")
        var pose = StagePose(kind: .welcome, host: thisMac.isLaptop ? "Mac mini" : here, local: here)
        switch flow.step {
        case .welcome:
            break
        case .place:
            pose.kind = flow.place == .thisMac ? .here : .there
            pose.host = flow.place == .thisMac ? here : "Mac mini"
        case .thisMac:
            pose.kind = .here
            pose.host = here
            pose.working = flow.settingUp
        case .pair:
            pose.kind = .there
            pose.host = "Mac mini"
            pose.working = flow.pairing
        case .approvals:
            pose.kind = .here
            pose.host = here
        case .account:
            pose.kind = .account
            pose.host = running
            let plans = flow.store?.plans.filter(\.signedIn) ?? []
            pose.accounts = plans.map(\.displayName)
            pose.current = plans.firstIndex(where: \.current)
        case .folders:
            pose.kind = .folders
            pose.host = running
            pose.folders = flow.chosen.count + (flow.store?.folders.count ?? 0)
        case .ready:
            pose.kind = .ready
            pose.host = running
        }
        return pose
    }
}

// MARK: The bar

/// Where the steps stand, and what to do next: stays put while the pages change.
private struct SetupBar: View {
    let flow: SetupFlow
    let close: () -> Void

    var body: some View {
        HStack(spacing: 8) {
            StepDots(current: flow.step.dot)
            Spacer()
            if let back = flow.back {
                Button("Back") { flow.go(back) }
                    .buttonStyle(PillButtonStyle())
                    .keyboardShortcut("[", modifiers: .command)
                    .disabled(busy)
            }
            actions
        }
        .padding(.horizontal, 28)
        .frame(height: 64)
        // A label changes while the page between is blank: no cross-fade of two words over each other.
        .transaction { $0.animation = nil }
    }

    private var busy: Bool { flow.settingUp || flow.pairing || flow.signingIn || flow.serving || flow.savingApprovals }

    @ViewBuilder private var actions: some View {
        switch flow.step {
        case .welcome:
            primary("Get Started") { flow.go(.place) }
        case .place:
            primary("Continue") { flow.go(flow.place == .thisMac ? .thisMac : .pair) }
        case .thisMac:
            if case .elsewhere = flow.model.localHost.existing {
                primary("Connect", busy: flow.settingUp) { flow.setUpHere() }
            } else if flow.model.localHost.ready {
                primary("Set Up Relay", busy: flow.settingUp) { flow.setUpHere() }
            } else {
                primary("Check Again") { Task { await flow.model.localHost.check() } }
            }
        case .pair:
            primary("Pair", busy: flow.pairing, enabled: flow.canPair) { flow.pair() }
        case .approvals:
            primary("Continue", busy: flow.savingApprovals) { flow.saveApprovals() }
        case .account:
            if flow.signIn?.started != nil {
                Button("Cancel") { flow.cancelSignIn() }.buttonStyle(PillButtonStyle()).disabled(flow.signingIn)
                primary("Finish", busy: flow.signingIn, enabled: !flow.code.trimmingCharacters(in: .whitespaces).isEmpty) {
                    flow.finishSignIn()
                }
            } else if flow.naming {
                Button("Cancel") { flow.cancelSignIn() }.buttonStyle(PillButtonStyle())
                primary("Sign In…", busy: flow.signingIn,
                        enabled: !flow.accountName.trimmingCharacters(in: .whitespaces).isEmpty) { flow.startSignIn() }
            } else if flow.signedIn.isEmpty {
                primary("Sign In…", busy: flow.signingIn) { flow.startSignIn() }
            } else {
                primary("Continue") { Task { await flow.afterAccount() } }
            }
        case .folders:
            primary(foldersTitle, busy: flow.serving) { flow.serveChosen() }
        case .ready:
            Button("Done", action: close).buttonStyle(PillButtonStyle())
            primary("Open Claude") {
                NSWorkspace.shared.open(URL(string: "https://claude.ai/code")!)
                close()
            }
        }
    }

    private var foldersTitle: String {
        switch flow.chosen.count {
        case 0: (flow.store?.folders.isEmpty ?? true) ? "Skip" : "Continue"
        case 1: "Add 1 Folder"
        default: "Add \(flow.chosen.count) Folders"
        }
    }

    private func primary(_ title: String, busy: Bool = false, enabled: Bool = true,
                         action: @escaping () -> Void) -> some View {
        Button(action: action) {
            HStack(spacing: 7) {
                if busy { ProgressView().controlSize(.mini).tint(.white) }
                Text(title)
            }
        }
        .buttonStyle(PillButtonStyle(prominent: true))
        .keyboardShortcut(.defaultAction)
        // Working isn't unavailable: a busy button keeps its strength, and only stops taking clicks.
        .disabled(!enabled)
        .allowsHitTesting(!busy)
    }
}

/// The steps as dots, the current one drawn out long.
private struct StepDots: View {
    let current: Int

    var body: some View {
        HStack(spacing: 6) {
            ForEach(0..<SetupFlow.Step.dots, id: \.self) { index in
                // Each step legible as a step: 3:1 or more against the window, the current one strongest.
                Capsule()
                    .fill(Theme.primary.opacity(index == current ? 0.85 : index < current ? 0.5 : 0.32))
                    .frame(width: index == current ? 18 : 6, height: 6)
            }
        }
        .animation(Theme.spring, value: current)
        .accessibilityElement()
        .accessibilityLabel("Step \(current + 1) of \(SetupFlow.Step.dots)")
    }
}

// MARK: What every page shares

/// A page's title, what it's for, and its controls, in the window's one column.
private struct SetupPage<Content: View>: View {
    let title: String
    let subtitle: String?
    @ViewBuilder let content: Content

    var body: some View {
        VStack(spacing: 0) {
            Text(title)
                .font(SetupMetrics.title)
                .tracking(-0.4)
                .foregroundStyle(Theme.primary)
                .multilineTextAlignment(.center)
                .accessibilityAddTraits(.isHeader)
            if let subtitle {
                Text(subtitle)
                    .font(.system(size: 13))
                    .foregroundStyle(Theme.secondary)
                    .multilineTextAlignment(.center)
                    .lineSpacing(2.5)
                    .fixedSize(horizontal: false, vertical: true)
                    .padding(.top, 8)
            }
            content
                .padding(.top, 22)
        }
        .frame(width: SetupMetrics.column)
        .padding(.top, 10)
    }
}

/// A choice among a few, each with its picture, name and a line about it.
private struct ChoiceRow: View {
    let symbol: String
    let title: String
    let detail: String
    let selected: Bool
    let choose: () -> Void
    @State private var hovering = false

    var body: some View {
        Button(action: choose) {
            HStack(spacing: 14) {
                Image(systemName: symbol)
                    .font(.system(size: 22, weight: .light))
                    .foregroundStyle(Theme.primary)
                    .frame(width: 40)
                VStack(alignment: .leading, spacing: 2) {
                    Text(title).font(.system(size: 13, weight: .medium)).foregroundStyle(Theme.primary)
                    Text(detail).font(.system(size: 12)).foregroundStyle(Theme.secondary).lineLimit(2)
                }
                Spacer(minLength: 8)
                ZStack {
                    Circle().strokeBorder(Theme.primary.opacity(0.25), lineWidth: 1).opacity(selected ? 0 : 1)
                    Image(systemName: "checkmark.circle.fill")
                        .font(.system(size: 17))
                        .foregroundStyle(.white, Color.accentColor)
                        .scaleEffect(selected ? 1 : 0.5)
                        .opacity(selected ? 1 : 0)
                }
                .frame(width: 17, height: 17)
            }
            .padding(.horizontal, 14)
            .frame(height: 62)
            .background(RoundedRectangle(cornerRadius: 12, style: .continuous)
                .fill(selected ? Color.accentColor.opacity(0.09) : Theme.primary.opacity(hovering ? 0.06 : 0.035)))
            .overlay(RoundedRectangle(cornerRadius: 12, style: .continuous)
                .strokeBorder(selected ? Color.accentColor.opacity(0.7) : Theme.primary.opacity(0.07), lineWidth: 1))
            .contentShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
        }
        .buttonStyle(PressStyle(scale: 0.985))
        .onHover { hovering = $0 }
        .animation(Theme.quick, value: selected)
        .animation(.easeOut(duration: 0.15), value: hovering)
        .accessibilityAddTraits(selected ? [.isSelected] : [])
    }
}

// MARK: 1. Welcome

private struct WelcomeStep: View {
    var body: some View {
        SetupPage(title: "Keep Claude Code running",
                  subtitle: "Relay runs your Claude Code chats on a Mac that stays on. Use them from Claude on your phone, laptop or the web, and when an account runs out, move every chat to another.") {
            // What it takes, before it starts.
            HStack(spacing: 22) {
                Need(symbol: "macmini", text: "A Mac that stays on")
                Need(symbol: "person.crop.circle", text: "A Claude subscription")
                Need(symbol: "clock", text: "About five minutes")
            }
            .padding(.top, 14)
        }
    }
}

private struct Need: View {
    let symbol: String
    let text: String

    var body: some View {
        HStack(spacing: 6) {
            Image(systemName: symbol).font(.system(size: 11.5)).foregroundStyle(Theme.muted)
            Text(text).font(.system(size: 12)).foregroundStyle(Theme.secondary)
        }
        .fixedSize()
    }
}

// MARK: 2. Where Claude runs

private struct PlaceStep: View {
    let flow: SetupFlow

    var body: some View {
        let thisMac = ThisMac.current
        SetupPage(title: "Where should Claude run?", subtitle: "Pick a Mac that stays on. You can add more later.") {
            VStack(spacing: 10) {
                ChoiceRow(symbol: thisMac.symbol, title: "This Mac", detail: thisMacDetail,
                          selected: flow.place == .thisMac) { flow.place = .thisMac }
                ChoiceRow(symbol: thisMac.isLaptop ? "macmini" : "link", title: "Another Mac",
                          detail: "Connect to a Mac already running Relay",
                          selected: flow.place == .anotherMac) { flow.place = .anotherMac }
                if flow.place == .thisMac, thisMac.isLaptop {
                    Label("Your chats pause while this MacBook sleeps.", systemImage: "moon.zzz")
                        .font(.system(size: 12))
                        .foregroundStyle(Theme.muted)
                        .padding(.top, 4)
                        .transition(.opacity)
                }
            }
            .animation(Theme.spring, value: flow.place)
        }
        .task { await flow.model.localHost.check() }
    }

    private var thisMacDetail: String {
        if flow.model.localHost.existing != .none { return "Relay is already set up here" }
        return "Set up Relay on this \(ThisMac.current.model ?? "Mac")"
    }
}

// MARK: 3a. This Mac

private struct ThisMacStep: View {
    let flow: SetupFlow

    var body: some View {
        let local = flow.model.localHost
        SetupPage(title: "Set up this Mac", subtitle: subtitle(local)) {
            VStack(spacing: 0) {
                if case .elsewhere(let folder) = local.existing {
                    Note(symbol: "checkmark.circle", text: "Relay Host already runs here, from \(tilde(folder)). Relay connects to it and leaves it as it is.")
                } else {
                    VStack(spacing: 0) {
                        RequirementRow(symbol: "hammer", title: "Command Line Tools",
                                       detail: "Apple's developer tools",
                                       found: local.found[.commandLineTools] ?? .checking,
                                       install: { Task { _ = await Shell.run("/usr/bin/xcode-select", ["--install"]) } })
                        Divider().opacity(0.5).padding(.leading, 46)
                        RequirementRow(symbol: "rectangle.split.3x1", title: "tmux",
                                       detail: "Keeps your chats running in the background",
                                       found: local.found[.tmux] ?? .checking, install: nil)
                        Divider().opacity(0.5).padding(.leading, 46)
                        RequirementRow(symbol: "terminal", title: "Claude Code",
                                       detail: "Runs your chats",
                                       found: local.found[.claude] ?? .checking, install: nil)
                    }
                    .padding(.horizontal, 14)
                    .background(RoundedRectangle(cornerRadius: 12, style: .continuous).fill(Theme.primary.opacity(0.035)))
                }
                keepAwake
                    .padding(.top, 14)
                if let problem = flow.setUpProblem {
                    ProblemText(text: problem).padding(.top, 10).frame(maxWidth: .infinity, alignment: .leading)
                } else if case .working(let what) = local.install, flow.settingUp {
                    Text(what + "…").font(.system(size: 12)).foregroundStyle(Theme.secondary).padding(.top, 10)
                        .contentTransition(.opacity)
                }
            }
        }
        .task {
            // Installs made in Terminal meanwhile show without a click: a look every few seconds while it waits.
            while !Task.isCancelled {
                await local.check()
                if local.ready { break }
                try? await Task.sleep(for: .seconds(3))
            }
        }
    }

    private var keepAwake: some View {
        @Bindable var flow = flow
        return Toggle(isOn: $flow.keepAwake) {
            VStack(alignment: .leading, spacing: 2) {
                Text("Keep this Mac awake while it's plugged in").font(.system(size: 13)).foregroundStyle(Theme.primary)
                Text(ThisMac.current.isLaptop ? "A MacBook still sleeps when its lid closes."
                     : "Chats stop while a Mac sleeps. The display can still turn off.")
                    .font(.system(size: 11.5)).foregroundStyle(Theme.muted)
            }
        }
        .toggleStyle(.switch)
        .controlSize(.small)
        .padding(.horizontal, 14)
        .disabled(flow.settingUp)
    }

    private func subtitle(_ local: LocalHost) -> String {
        if case .elsewhere = local.existing { return "Relay is already installed on this Mac." }
        return local.ready ? "Everything Relay needs is here." : "Relay needs these on this Mac. Install what's missing, and this page notices."
    }
}

/// One thing Relay needs: there (a quiet check and its version), being looked for, or missing with what to run.
private struct RequirementRow: View {
    let symbol: String
    let title: String
    let detail: String
    let found: LocalHost.Found
    let install: (() -> Void)?

    var body: some View {
        HStack(alignment: .center, spacing: 12) {
            Image(systemName: symbol)
                .font(.system(size: 13, weight: .regular))
                .foregroundStyle(Theme.secondary)
                .frame(width: 32, height: 32)
                .background(RoundedRectangle(cornerRadius: 8, style: .continuous).fill(Theme.primary.opacity(0.06)))
            VStack(alignment: .leading, spacing: 2) {
                Text(title).font(.system(size: 13, weight: .medium)).foregroundStyle(Theme.primary)
                Text(missingNote ?? detail).font(.system(size: 11.5)).foregroundStyle(Theme.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            Spacer(minLength: 8)
            status
        }
        .padding(.vertical, 10)
        .animation(Theme.quick, value: found)
        .accessibilityElement(children: .combine)
    }

    private var missingNote: String? {
        if case .missing(_, let note) = found { return note }
        return nil
    }

    @ViewBuilder private var status: some View {
        switch found {
        case .checking:
            Spinner(size: 10)
        case .ok(let version):
            HStack(spacing: 6) {
                if let version { Text(version).font(.system(size: 11.5)).monospacedDigit().foregroundStyle(Theme.muted) }
                Image(systemName: "checkmark").font(.system(size: 11, weight: .semibold)).foregroundStyle(Theme.secondary)
            }
            .transition(.opacity)
        case .missing(let command, _):
            if let install {
                Button("Install…", action: install).buttonStyle(PillButtonStyle(compact: true))
            } else if let command {
                CopyCommand(command: command)
            } else {
                Dot(color: Theme.signal, size: 7)
            }
        }
    }
}

/// A command to run in Terminal, small, with a click that copies it.
private struct CopyCommand: View {
    let command: String
    @State private var copied = false

    var body: some View {
        Button {
            NSPasteboard.general.clearContents()
            NSPasteboard.general.setString(command, forType: .string)
            withAnimation(Theme.quick) { copied = true }
            Task {
                try? await Task.sleep(for: .seconds(1.6))
                withAnimation(Theme.quick) { copied = false }
            }
        } label: {
            HStack(spacing: 6) {
                Text(command).font(.system(size: 11, design: .monospaced)).lineLimit(1).truncationMode(.middle)
                Image(systemName: copied ? "checkmark" : "doc.on.doc").font(.system(size: 9.5, weight: .semibold))
                    .contentTransition(.symbolEffect(.replace))
            }
            .foregroundStyle(Theme.primary)
            .padding(.horizontal, 9)
            .frame(height: 24)
            .frame(maxWidth: 210)
            .background(Capsule().fill(Theme.primary.opacity(0.07)))
        }
        .buttonStyle(PressStyle())
        .help(copied ? "Copied" : "Copy \(command), then run it in Terminal")
        .accessibilityLabel("Copy the command: \(command)")
    }
}

/// A line that says something settled, with its mark.
private struct Note: View {
    let symbol: String
    let text: String

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 10) {
            Image(systemName: symbol).font(.system(size: 13)).foregroundStyle(Theme.secondary)
            Text(text).font(.system(size: 12.5)).foregroundStyle(Theme.secondary)
                .fixedSize(horizontal: false, vertical: true)
            Spacer(minLength: 0)
        }
        .padding(14)
        .background(RoundedRectangle(cornerRadius: 12, style: .continuous).fill(Theme.primary.opacity(0.035)))
    }
}

// MARK: 3b. Another Mac

private struct PairStep: View {
    let flow: SetupFlow
    @FocusState private var focused: Bool

    var body: some View {
        @Bindable var flow = flow
        SetupPage(title: "Pair with your other Mac",
                  subtitle: "In Relay on that Mac, open Settings, then Macs, and choose Pair a Mac. Paste its link here.") {
            VStack(alignment: .leading, spacing: 10) {
                if flow.usesToken {
                    Field(label: "Address", prompt: "https://mac-mini.your-tailnet.ts.net", text: $flow.address)
                    Field(label: "Token", prompt: "From python3 -m Host pair on that Mac", text: $flow.token,
                          secure: true, mono: true)
                } else if let link = flow.link {
                    // A link that reads: the Mac it pairs with, not its percent-encoded text.
                    HStack(spacing: 12) {
                        Image(systemName: "link")
                            .font(.system(size: 13, weight: .medium))
                            .foregroundStyle(Color.accentColor)
                            .frame(width: 30, height: 30)
                            .background(Circle().fill(Color.accentColor.opacity(0.12)))
                        VStack(alignment: .leading, spacing: 2) {
                            Text(link.displayName).font(.system(size: 13, weight: .medium)).foregroundStyle(Theme.primary)
                                .lineLimit(1)
                            Text("\(HostStore.shortName(of: link.host)) · works once, for 15 minutes")
                                .font(.system(size: 11.5)).foregroundStyle(Theme.secondary).lineLimit(1)
                        }
                        Spacer(minLength: 8)
                        Button("Change") { flow.linkText = "" }
                            .buttonStyle(QuietButtonStyle(font: .system(size: 12), rest: Color.accentColor))
                            .disabled(flow.pairing)
                    }
                    .padding(.horizontal, 12)
                    .frame(height: 54)
                    .background(RoundedRectangle(cornerRadius: 10, style: .continuous).fill(Theme.primary.opacity(0.05)))
                    .transition(.opacity)
                } else {
                    HStack(spacing: 8) {
                        TextField("", text: $flow.linkText, prompt: Text("relay://pair?…"))
                            .textFieldStyle(.plain)
                            .font(.system(size: 12.5, design: .monospaced))
                            .focused($focused)
                            .onSubmit { if flow.canPair { flow.pair() } }
                        Button("Paste") { flow.pasteLink() }
                            .buttonStyle(PillButtonStyle(compact: true))
                    }
                    .padding(.leading, 12)
                    .padding(.trailing, 5)
                    .frame(height: 36)
                    .background(RoundedRectangle(cornerRadius: 10, style: .continuous).fill(Theme.primary.opacity(0.06)))
                    .overlay(RoundedRectangle(cornerRadius: 10, style: .continuous)
                        .strokeBorder(Color.accentColor.opacity(focused ? 0.55 : 0), lineWidth: 1))
                    .animation(Theme.quick, value: focused)
                    .accessibilityLabel("Pairing link")
                    linkState
                }
                if let problem = flow.pairProblem { ProblemText(text: problem) }
                Button(flow.usesToken ? "Use a pairing link instead" : "Use an address and token instead") {
                    withAnimation(Theme.spring) { flow.usesToken.toggle() }
                    flow.pairProblem = nil
                }
                .buttonStyle(QuietButtonStyle(font: .system(size: 12), rest: Color.accentColor))
                .padding(.top, 2)
            }
        }
        .onAppear { focused = !flow.usesToken && flow.linkText.isEmpty }
    }

    /// What the link in the field reads as: the Mac it pairs with, or why it's no link.
    @ViewBuilder private var linkState: some View {
        let text = flow.linkText.trimmingCharacters(in: .whitespacesAndNewlines)
        if !text.isEmpty {
            Label("That isn't a pairing link. It starts with relay://pair", systemImage: "exclamationmark.circle")
                .font(.system(size: 12))
                .foregroundStyle(Theme.signal)
        } else {
            Label("Both Macs need Tailscale, signed in to the same account", systemImage: "network")
                .font(.system(size: 12))
                .foregroundStyle(Theme.muted)
        }
    }
}

// MARK: 3c. Asking first

/// Whether this Mac's chats run their tools without asking or ask first: a choice for the whole Mac, made as it's set
/// up, and changed later in Settings › Macs.
private struct ApprovalsStep: View {
    let flow: SetupFlow

    var body: some View {
        SetupPage(title: "Should Claude ask first?",
                  subtitle: "For every chat on this Mac, from any of your devices. Change it any time in Settings.") {
            VStack(spacing: 10) {
                ChoiceRow(symbol: "bolt", title: "Run without asking",
                          detail: "Claude works while you're away. Its questions and plans still come to you.",
                          selected: flow.approvals == .bypass) { flow.approvals = .bypass }
                ChoiceRow(symbol: "hand.raised", title: "Ask in Claude's apps",
                          detail: "Claude asks before it runs a command or changes a file.",
                          selected: flow.approvals == .ask) { flow.approvals = .ask }
                if let problem = flow.setUpProblem {
                    ProblemText(text: problem).frame(maxWidth: .infinity, alignment: .leading)
                }
            }
            .animation(Theme.spring, value: flow.approvals)
        }
    }
}

// MARK: 4. The account

private struct AccountStep: View {
    let flow: SetupFlow
    @FocusState private var focused: Bool

    var body: some View {
        @Bindable var flow = flow
        let mac = flow.model.activeName
        SetupPage(title: flow.naming ? "Add another account"
                  : flow.signedIn.isEmpty ? "Add your Claude account" : "Your Claude accounts",
                  subtitle: subtitle(mac: mac)) {
            VStack(alignment: .leading, spacing: 12) {
                if !flow.signedIn.isEmpty, flow.signIn?.started == nil, !flow.naming {
                    VStack(spacing: 0) {
                        ForEach(flow.signedIn) { plan in
                            AccountLine(plan: plan)
                            if plan.id != flow.signedIn.last?.id { Divider().opacity(0.5).padding(.leading, 30) }
                        }
                    }
                    .padding(.horizontal, 14)
                    .background(RoundedRectangle(cornerRadius: 12, style: .continuous).fill(Theme.primary.opacity(0.035)))
                    Button {
                        flow.accountName = ""
                        flow.naming = true
                    } label: {
                        Label("Add Another Account…", systemImage: "plus").font(.system(size: 12.5))
                    }
                    .buttonStyle(QuietButtonStyle(font: .system(size: 12.5), rest: Theme.secondary))
                    .disabled(flow.signingIn)
                    .help("Each account is a Claude subscription. Switch moves every chat to one when another runs out.")
                } else if flow.signIn?.started != nil {
                    Field(label: "Code", prompt: "Paste the code the page shows", text: $flow.code, mono: true)
                        .focused($focused)
                        .onSubmit { if !flow.code.isEmpty { flow.finishSignIn() } }
                    Button("Open the sign-in page again") { flow.reopenSignInPage() }
                        .buttonStyle(QuietButtonStyle(font: .system(size: 12), rest: Color.accentColor))
                } else if let unfinished = flow.unfinished {
                    Note(symbol: "person.crop.circle.badge.clock",
                         text: "\(unfinished.displayName) is waiting to be signed in. Sign In opens Claude's page in your browser.")
                } else {
                    Field(label: "Name", prompt: flow.signedIn.isEmpty ? "Personal" : "Work", text: $flow.accountName,
                          note: "What Relay calls it. Its Claude account comes with the sign-in.")
                        .focused($focused)
                        .onSubmit { flow.startSignIn() }
                }
                if let problem = flow.accountProblem { ProblemText(text: problem) }
            }
            .animation(Theme.spring, value: flow.signIn?.started != nil)
        }
        .onAppear { focused = true }
        .onChange(of: flow.signIn?.started != nil) { _, started in focused = started }
    }

    private func subtitle(mac: String) -> String {
        if flow.signIn?.started != nil { return "Sign in on the page that opened, then paste the code it shows here." }
        if flow.naming { return "Name it, then sign in with its Claude account. Switch moves every chat to it when another runs out." }
        if !flow.signedIn.isEmpty { return "Relay runs every chat on one account at a time. Add another to switch to when one runs out." }
        let place = flow.model.activeHost?.isLocal == false ? mac : "this Mac"
        return "Sign in with the Claude account to run your chats on. It stays signed in on \(place)."
    }
}

/// An account as the panel shows it: its dot, its name, who it is.
private struct AccountLine: View {
    let plan: Plan

    var body: some View {
        HStack(spacing: 0) {
            ZStack {
                Circle().strokeBorder(Theme.muted, lineWidth: 1).opacity(plan.current ? 0 : 1)
                if plan.current { Circle().fill(Theme.primary) }
            }
            .frame(width: 7, height: 7)
            .frame(width: 30, alignment: .leading)
            Text(plan.displayName).font(.system(size: 13, weight: plan.current ? .medium : .regular))
                .foregroundStyle(Theme.primary)
            Spacer(minLength: 8)
            if let account = plan.account {
                Text(account).font(.system(size: 12)).foregroundStyle(Theme.muted).lineLimit(1)
            }
        }
        .frame(height: 38)
        .accessibilityElement(children: .combine)
        .accessibilityValue(plan.current ? "Current account" : "")
    }
}

extension SetupFlow {
    /// From the accounts to the folders, or the end when the Mac serves some already.
    func afterAccount() async {
        go((store?.folders.isEmpty ?? true) ? .folders : .ready)
    }
}

// MARK: 5. Folders

private struct FoldersStep: View {
    let flow: SetupFlow

    var body: some View {
        SetupPage(title: "Choose folders to work in",
                  subtitle: "Each one shows up in Claude as a place to start chats. Add more any time from the menu bar.") {
            VStack(alignment: .leading, spacing: 8) {
                HStack(spacing: 8) {
                    Image(systemName: "folder").font(.system(size: 11)).foregroundStyle(Theme.muted)
                    Text(flow.projects.map { tilde($0.root) } ?? "Reading folders…")
                        .font(.system(size: 12)).foregroundStyle(Theme.secondary).lineLimit(1).truncationMode(.middle)
                    Spacer()
                    Button("Choose…", action: choose)
                        .buttonStyle(QuietButtonStyle(font: .system(size: 12), rest: Color.accentColor))
                        .help(flow.model.activeHost?.isLocal == true ? "Choose any folder on this Mac"
                              : "Choose a folder by its path on \(flow.model.activeName)")
                }
                .padding(.horizontal, 4)
                FolderList(flow: flow)
                if let problem = flow.foldersProblem { ProblemText(text: problem) }
            }
        }
        .onAppear { if flow.projects == nil { flow.loadProjects() } }
    }

    private func choose() {
        if flow.model.activeHost?.isLocal == true {
            let panel = NSOpenPanel()
            panel.canChooseDirectories = true
            panel.canChooseFiles = false
            panel.allowsMultipleSelection = true
            panel.prompt = "Choose"
            panel.message = "Choose folders for Relay to serve to Claude"
            if let root = flow.projects?.root { panel.directoryURL = URL(fileURLWithPath: root) }
            if panel.runModal() == .OK { flow.choose(panel.urls) }
        } else {
            let alert = NSAlert()
            alert.messageText = "Show a folder on \(flow.model.activeName)"
            alert.informativeText = "Type its path there, such as ~/Code."
            let field = NSTextField(frame: NSRect(x: 0, y: 0, width: 260, height: 24))
            field.placeholderString = "~/Code"
            alert.accessoryView = field
            alert.addButton(withTitle: "Show")
            alert.addButton(withTitle: "Cancel")
            alert.window.initialFirstResponder = field
            if alert.runModal() == .alertFirstButtonReturn, !field.stringValue.isEmpty {
                flow.loadProjects(path: field.stringValue)
            }
        }
    }
}

private struct FolderList: View {
    let flow: SetupFlow

    var body: some View {
        let projects = flow.projects?.projects ?? []
        let extra = flow.chosen.filter { path in !projects.contains { $0.path == path } }
        ScrollView {
            VStack(spacing: 0) {
                if projects.isEmpty && extra.isEmpty && flow.projects != nil {
                    Text("No folders here. Choose… finds one anywhere.")
                        .font(.system(size: 12)).foregroundStyle(Theme.muted)
                        .frame(maxWidth: .infinity, minHeight: 120)
                }
                ForEach(extra, id: \.self) { path in
                    FolderLine(name: URL(fileURLWithPath: path).lastPathComponent, served: false, chosen: true) {
                        flow.toggle(path)
                    }
                }
                ForEach(projects) { project in
                    FolderLine(name: project.name, served: flow.isServed(project.path),
                               chosen: flow.chosen.contains(project.path)) { flow.toggle(project.path) }
                }
            }
            .padding(.vertical, 4)
        }
        .scrollBounceBehavior(.basedOnSize)
        // Five whole rows, and the sixth out of sight until it scrolls: never half a row.
        .frame(height: 158)
        .background(RoundedRectangle(cornerRadius: 12, style: .continuous).fill(Theme.primary.opacity(0.035)))
        .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
    }
}

private struct FolderLine: View {
    let name: String
    let served: Bool
    let chosen: Bool
    let toggle: () -> Void
    @State private var hovering = false

    var body: some View {
        Button(action: toggle) {
            HStack(spacing: 10) {
                ZStack {
                    RoundedRectangle(cornerRadius: 4, style: .continuous)
                        .strokeBorder(Theme.primary.opacity(0.3), lineWidth: 1)
                        .opacity(chosen || served ? 0 : 1)
                    if chosen || served {
                        RoundedRectangle(cornerRadius: 4, style: .continuous)
                            .fill(served ? Theme.primary.opacity(0.25) : Color.accentColor)
                        Image(systemName: "checkmark").font(.system(size: 8.5, weight: .bold)).foregroundStyle(.white)
                    }
                }
                .frame(width: 14, height: 14)
                Text(name).font(.system(size: 13)).foregroundStyle(served ? Theme.secondary : Theme.primary).lineLimit(1)
                Spacer()
                if served { Text("Served").font(.system(size: 11.5)).foregroundStyle(Theme.muted) }
            }
            .padding(.horizontal, 14)
            .frame(height: 30)
            .background(Theme.primary.opacity(hovering && !served ? 0.05 : 0))
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .disabled(served)
        .onHover { hovering = $0 }
        .animation(Theme.quick, value: chosen)
        .accessibilityAddTraits(chosen || served ? [.isSelected] : [])
    }
}

// MARK: 6. Ready

private struct ReadyStep: View {
    let flow: SetupFlow

    var body: some View {
        let store = flow.store
        let current = store?.currentPlan
        let folders = store?.folders.map(\.name) ?? []
        SetupPage(title: "Relay is running",
                  subtitle: "Start a chat from Claude on any device, in one of your folders. Relay lives in the menu bar.") {
            VStack(spacing: 0) {
                SummaryLine(symbol: MacKind(flow.model.activeHost?.model).symbol, title: "Mac", value: flow.model.activeName)
                Divider().opacity(0.5).padding(.leading, 40)
                SummaryLine(symbol: "person.crop.circle", title: "Account",
                            value: current.map { [$0.displayName, $0.account].compactMap { $0 }.joined(separator: " · ") } ?? "None yet")
                Divider().opacity(0.5).padding(.leading, 40)
                SummaryLine(symbol: "folder", title: "Folders",
                            value: folders.isEmpty ? "None yet" : ListFormatter.localizedString(byJoining: folders))
                Divider().opacity(0.5).padding(.leading, 40)
                SummaryLine(symbol: "iphone", title: "On your phone", value: "Claude app, then Code")
            }
            .padding(.horizontal, 14)
            .background(RoundedRectangle(cornerRadius: 12, style: .continuous).fill(Theme.primary.opacity(0.035)))
        }
    }
}

private struct SummaryLine: View {
    let symbol: String
    let title: String
    let value: String

    var body: some View {
        HStack(spacing: 0) {
            Image(systemName: symbol).font(.system(size: 13)).foregroundStyle(Theme.secondary).frame(width: 40, alignment: .leading)
            Text(title).font(.system(size: 13)).foregroundStyle(Theme.secondary)
            Spacer(minLength: 16)
            Text(value).font(.system(size: 13, weight: .medium)).foregroundStyle(Theme.primary).lineLimit(1)
                .truncationMode(.tail)
        }
        .frame(height: 36)
        .accessibilityElement(children: .combine)
    }
}

/// "/Users/charles/Developer" as "~/Developer".
func tilde(_ path: String) -> String {
    path.replacing(/^\/Users\/[^\/]+/, with: "~")
}
