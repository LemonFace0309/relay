import AppKit
import Foundation
import Observation
import RelayHostKit

/// Setting Relay up, step by step: where Claude runs (this Mac, or another Mac paired with a link), a Claude account
/// on it, the folders it serves, and what's next. Each step's work moves it on; Back goes where the person came from.
@MainActor
@Observable
final class SetupFlow {
    /// Where a setup window starts: the welcome on a first launch, choosing a Mac from Add a Mac…, pairing with a
    /// link that was opened, or the account for a Mac set up with none.
    enum Start: Equatable {
        case welcome, place, account
        case pair(PairingLink?)
    }

    enum Step: Int, Comparable {
        case welcome, place, thisMac, pair, approvals, account, folders, ready

        static func < (a: Step, b: Step) -> Bool { a.rawValue < b.rawValue }

        /// Its dot among the steps that do something: setting up this Mac and pairing are one step, two ways. The
        /// welcome and the end are no steps, and have none.
        var dot: Int? {
            switch self {
            case .welcome, .ready: nil
            case .place: 0
            case .thisMac, .pair, .approvals: 1
            case .account: 2
            case .folders: 3
            }
        }

        static let dots = 4
    }

    enum Place: Equatable {
        case thisMac, anotherMac
    }

    let model: AppModel
    /// Opens Claude's sign-in page in the browser as a sign-in starts: off for a development tour of the steps.
    var opensPages = true
    private(set) var step: Step
    /// Which way the last step change went, for the way the next step comes in.
    private(set) var forward = true
    var place: Place
    /// Whether this run came straight to pairing from a link, so Back doesn't lead into choosing a Mac.
    private let cameWithLink: Bool

    // This Mac
    var keepAwake: Bool
    /// Whether this Mac's chats run their tools without asking, or ask in Claude's apps: chosen as it's set up.
    var approvals: HostSettings.Approvals = .bypass
    private(set) var savingApprovals = false
    var settingUp = false
    var setUpProblem: String?

    // Another Mac
    var linkText = ""
    var address = ""
    var token = ""
    var usesToken = false
    var pairing = false
    var pairProblem: String?

    // The account
    /// Naming another account before signing it in, with accounts there already.
    var naming = false
    var accountName = ""
    var code = ""
    private(set) var signIn: PlanSignInFlow?
    private(set) var signingIn = false
    var accountProblem: String?
    /// The account just signed in, to say so.
    private(set) var justSignedIn: String?

    // Folders
    private(set) var projects: ProjectList?
    /// Folders chosen that the host doesn't serve yet, by path.
    var chosen: [String] = []
    private(set) var serving = false
    var foldersProblem: String?

    init(model: AppModel, start: Start) {
        self.model = model
        place = ThisMac.current.isLaptop ? .anotherMac : .thisMac
        keepAwake = !ThisMac.current.isLaptop
        switch start {
        case .welcome:
            step = .welcome
            cameWithLink = false
        case .place:
            step = .place
            cameWithLink = false
        case .account:
            step = .account
            cameWithLink = false
        case .pair(let link):
            step = .pair
            place = .anotherMac
            cameWithLink = link != nil
            linkText = link?.url.absoluteString ?? ""
        }
    }

    var store: HostStore? { model.store }

    // MARK: Moving

    func go(_ next: Step) {
        forward = next >= step
        step = next
    }

    /// Back, where there's somewhere to go back to.
    var back: Step? {
        switch step {
        case .welcome: nil
        case .place: model.hosts.hosts.isEmpty ? .welcome : nil
        case .thisMac: .place
        case .pair: cameWithLink ? nil : .place
        case .approvals: nil
        case .account: nil
        case .folders: .account
        case .ready: nil
        }
    }

    /// The step after a Mac is reached: its account, its folders, or the end, as far as it's already set up.
    func afterConnecting() async {
        guard let store else { return }
        try? await model.waitUntilLoaded(store)
        if !store.plans.contains(where: \.signedIn) {
            go(.account)
        } else if store.folders.isEmpty {
            go(.folders)
        } else {
            go(.ready)
        }
    }

    // MARK: This Mac

    func setUpHere() {
        guard !settingUp else { return }  // Return pressed again while it works
        setUpProblem = nil
        settingUp = true
        Task {
            do {
                try await model.setUpHere(keepAwake: keepAwake)
                approvals = store?.settings?.approvals ?? .bypass
                go(.approvals)
            } catch {
                setUpProblem = error.localizedDescription
            }
            settingUp = false
        }
    }

    /// Keeps the choice, when it's a change, then on to the account.
    func saveApprovals() {
        guard let store, !savingApprovals else { return }
        savingApprovals = true
        setUpProblem = nil
        Task {
            do {
                if (store.settings?.approvals ?? .bypass) != approvals { try await store.setApprovals(approvals) }
                await afterConnecting()
            } catch {
                setUpProblem = error.localizedDescription
            }
            savingApprovals = false
        }
    }

    // MARK: Another Mac

    /// The link in the field, read as pasted.
    var link: PairingLink? { PairingLink(linkText) }

    var canPair: Bool {
        usesToken ? !address.trimmingCharacters(in: .whitespaces).isEmpty && !token.isEmpty : link != nil
    }

    func pair() {
        guard !pairing else { return }
        pairProblem = nil
        pairing = true
        Task {
            do {
                if usesToken {
                    try await model.pair(address: address, token: token)
                } else if let link {
                    try await model.pair(link)
                }
                await afterConnecting()
            } catch {
                pairProblem = Self.words(for: error)
            }
            pairing = false
        }
    }

    /// Paste: the pasteboard's text, read only when asked, as macOS asks people before an app reads it unbidden. A
    /// link copied on the other Mac arrives here by Universal Clipboard.
    func pasteLink() {
        if let text = NSPasteboard.general.string(forType: .string) { linkText = text.trimmingCharacters(in: .whitespacesAndNewlines) }
    }

    // MARK: The account

    /// An account the host has that's signed out, as one whose sign-in was left part way: it's signed in again,
    /// keeping its name, rather than another made.
    var unfinished: Plan? {
        store?.plans.first { !$0.signedIn || $0.status == .signedOut }
    }

    var signedIn: [Plan] { store?.plans.filter(\.signedIn) ?? [] }

    /// Starts the account's sign-in on the Mac, and opens its page here.
    func startSignIn() {
        guard let store, !signingIn else { return }
        accountProblem = nil
        signingIn = true
        let flow = signIn ?? PlanSignInFlow(store: store, again: unfinished?.id)
        signIn = flow
        let label = accountName.trimmingCharacters(in: .whitespaces)
        Task {
            do {
                try await flow.start(label: label.isEmpty ? (flow.plan?.label ?? "Personal") : label)
                code = ""
                if opensPages, let page = flow.started?.signin.url, let url = URL(string: page) {
                    NSWorkspace.shared.open(url)
                }
            } catch {
                accountProblem = error.localizedDescription
            }
            signingIn = false
        }
    }

    func finishSignIn() {
        guard let store, let plan = signIn?.started?.plan, !signingIn else { return }
        accountProblem = nil
        signingIn = true
        Task {
            do {
                try await store.submitSignInCode(code.trimmingCharacters(in: .whitespacesAndNewlines), plan: plan.id)
                justSignedIn = store.plan(plan.id)?.displayName ?? plan.displayName
                signIn = nil
                code = ""
                accountName = ""
                naming = false
            } catch {
                accountProblem = error.localizedDescription
            }
            signingIn = false
        }
    }

    /// Opens the sign-in page again, as after closing its tab.
    func reopenSignInPage() {
        if let page = signIn?.started?.signin.url, let url = URL(string: page) { NSWorkspace.shared.open(url) }
    }

    func cancelSignIn() {
        signIn = nil
        code = ""
        accountProblem = nil
        naming = false
    }

    // MARK: Folders

    func loadProjects(path: String? = nil) {
        guard let store else { return }
        Task {
            do {
                projects = try await store.projects(path: path)
                foldersProblem = nil
            } catch {
                foldersProblem = "Couldn't list the folders on \(model.activeName). \(error.localizedDescription)"
            }
        }
    }

    func isServed(_ path: String) -> Bool { store?.folders.contains { $0.path == path } ?? false }

    func toggle(_ path: String) {
        if let index = chosen.firstIndex(of: path) { chosen.remove(at: index) } else { chosen.append(path) }
    }

    /// Adds folders chosen with the Finder's panel, on this Mac's own host.
    func choose(_ urls: [URL]) {
        for url in urls where !chosen.contains(url.path) && !isServed(url.path) { chosen.append(url.path) }
    }

    func serveChosen() {
        guard let store, !serving else { return }
        guard !chosen.isEmpty else {
            go(.ready)
            return
        }
        serving = true
        foldersProblem = nil
        Task {
            for path in chosen where !isServed(path) {
                await store.addFolder(path: path)
            }
            serving = false
            if let problem = store.problem {
                foldersProblem = problem
                store.dismissProblem()
            } else {
                chosen = []
                go(.ready)
            }
        }
    }

    // MARK: Words

    /// A pairing error in words for the setup window.
    static func words(for error: Error) -> String {
        if let urlError = error as? URLError {
            switch urlError.code {
            case .cannotFindHost, .dnsLookupFailed, .cannotConnectToHost, .timedOut, .networkConnectionLost,
                 .notConnectedToInternet:
                return "This Mac couldn't reach that Mac. Check that both are on your tailnet, with Tailscale connected."
            case .serverCertificateUntrusted, .secureConnectionFailed, .serverCertificateHasBadDate:
                return "That Mac's HTTPS address didn't check out. Turn on remote access again in Relay's settings there."
            default:
                break
            }
        }
        return error.localizedDescription
    }
}
