import Foundation
import Testing
@testable import RelayHostKit

private let now = Date(timeIntervalSince1970: 1_764_020_000)

private func plan(signedIn: Bool = true, email: String? = "pe•••@example.com", subscription: String? = "max",
                  status: PlanStatus = .ok, expiresIn: Double? = nil) -> Plan {
    Plan(id: "a", label: "Personal", priority: 0, current: false, signedIn: signedIn, emailMasked: email,
         subscription: subscription, status: status, loginExpiresAt: expiresIn.map { now.timeIntervalSince1970 + $0 })
}

private func folder(_ state: String, url: String? = nil, detail: String? = nil) -> ServedFolder {
    ServedFolder(name: "gleam", path: "/Users/someone/Developer/gleam", spawn: "same-dir", state: state, url: url,
                 detail: detail)
}

// MARK: Plans

@Test func aPlanSaysWhoItSignsInAsAndOnWhat() {
    #expect(plan().account == "pe•••@example.com · Max")
    #expect(plan(email: nil, subscription: "pro").account == "Pro")
    #expect(plan(subscription: nil).account == "pe•••@example.com")
    #expect(plan(subscription: "claude_team").account == "pe•••@example.com · Claude team")
    #expect(plan(email: nil, subscription: nil).account == nil)
}

@Test func signingOutOrALimitKeepsAMoveAway() {
    #expect(plan().takesMoves(at: now))
    // A hand move may go to a plan cooling off after a failed one.
    #expect(plan(status: .cooling).takesMoves(at: now))
    #expect(!plan(status: .limited).takesMoves(at: now))
    #expect(!plan(signedIn: false, status: .signedOut).takesMoves(at: now))
    #expect(!plan(signedIn: false).takesMoves(at: now))
}

@Test func aSignedOutAccountSaysSoInPlaceOfItsUsage() {
    let signedOut = AccountNote(text: "Signed out", warns: true, replacesUsage: true)
    #expect(plan(signedIn: false, status: .signedOut).note(at: now) == signedOut)
    #expect(plan(signedIn: false).note(at: now) == signedOut)
    #expect(plan(status: .signedOut).note(at: now) == signedOut)
    // However soon its sign-in would have run out.
    #expect(plan(signedIn: false, status: .limited, expiresIn: 3600).note(at: now) == signedOut)
    // A plan that's fine says nothing.
    #expect(plan().note(at: now) == nil)
    #expect(plan(status: .cooling).note(at: now) == nil)
}

@Test func aSignInAboutToRunOutSaysWhenAmberInItsLastThreeDays() {
    #expect(plan(expiresIn: 7.5 * 86_400).note(at: now) == nil)
    // Within a week, quietly, under the usage.
    #expect(plan(expiresIn: 5 * 86_400 + 60).note(at: now)
            == AccountNote(text: "Sign-in expires in 5 days", warns: false, replacesUsage: false))
    // Within three days, in amber.
    #expect(plan(expiresIn: 2.5 * 86_400).note(at: now)
            == AccountNote(text: "Sign-in expires in 2 days", warns: true, replacesUsage: false))
    #expect(plan(expiresIn: 1.2 * 86_400).note(at: now)?.text == "Sign-in expires in 1 day")
    #expect(plan(expiresIn: 5 * 3600 - 60).note(at: now)?.text == "Sign-in expires in 5h")
    #expect(plan(expiresIn: 20 * 60).note(at: now)?.text == "Sign-in expires in 1h")
    // It can still take a move until then.
    #expect(plan(expiresIn: 3600).takesMoves(at: now))
    // A limit is the usage line's to say, with when it resets; the sign-in still gets its note.
    #expect(plan(status: .limited).note(at: now) == nil)
    #expect(plan(status: .limited, expiresIn: 2.5 * 86_400).note(at: now)?.text == "Sign-in expires in 2 days")
}

@Test func anExpiredSignInTakesNoMove() {
    // Claude Code can still call it signed in, but nothing could carry on under it.
    #expect(!plan(expiresIn: -60).takesMoves(at: now))
    #expect(!plan(expiresIn: 0).takesMoves(at: now))
    #expect(plan(expiresIn: 60).takesMoves(at: now))
    #expect(plan(expiresIn: nil).takesMoves(at: now))
    // Its row says so in place of its usage, which can't be read until it's signed in again.
    #expect(plan(expiresIn: -60).note(at: now)
            == AccountNote(text: "Sign-in expired", warns: true, replacesUsage: true))
    #expect(plan(expiresIn: 0).note(at: now)?.text == "Sign-in expired")
}

@Test @MainActor func anAccountOffersASwitchOnlyWhileItCanTakeOne() {
    let store = HostStore(client: APIClient(baseURL: URL(string: "https://studio-mac-mini.tail1234.ts.net")!,
                                            token: "t"))
    func account(_ id: String, current: Bool = false, signedIn: Bool = true, status: PlanStatus = .ok,
                 expiresIn: Double? = nil) -> Plan {
        Plan(id: id, label: id, priority: 0, current: current, signedIn: signedIn, status: status,
             loginExpiresAt: expiresIn.map { Date.now.timeIntervalSince1970 + $0 })
    }
    let plans = [account("personal", current: true), account("client"),
                 account("work", signedIn: false, status: .signedOut), account("spare", status: .limited),
                 account("old", expiresIn: -60)]
    store.load(HostState(plans: plans, lastSeq: 1))
    store.handle(.open)
    func offers() -> [SwitchOffer] { store.plans.map { store.switchOffer(for: $0, at: .now) } }
    #expect(offers() == [
        .current, .available,
        // A signed-out account signs in on its own line instead.
        .signIn,
        .unavailable("spare has no room until its usage resets."),
        .unavailable("old's sign-in expired. Sign in to it again first.")
    ])
    // Not connected, nothing can switch.
    store.handle(.dropped(.closed, retryIn: .seconds(1), failures: 1))
    #expect(store.switchOffer(for: plans[1], at: .now) == .unavailable("Not connected to the mini."))
    store.handle(.open)
    // A switch under way, from this Mac or another: its account says Switching…, and the rest wait for it.
    let started = TransferProgress(id: "t1", target: "client", phase: .started, reason: "button")
    store.apply(Event(seq: 2, t: 1_764_020_000, session: nil, data: .transfer(started)))
    #expect(Array(offers().prefix(2)) == [.current, .switching])
    store.apply(Event(seq: 3, t: 1_764_020_000, session: nil,
                      data: .transfer(TransferProgress(id: "t2", target: "spare", phase: .started, reason: "button"))))
    #expect(store.switchOffer(for: plans[1], at: .now) == .unavailable("A move is under way."))
}

// MARK: Folders

@Test func aFolderSaysHowItsServerIsDoing() {
    #expect(folder("serving").stateLabel == "Serving")
    #expect(folder("starting").stateLabel == "Starting…")
    #expect(folder("blocked").stateLabel == "Blocked")
    #expect(folder("stopped").stateLabel == "Stopped")
    #expect(folder("error").stateLabel == "Error")
    #expect(folder("paused_for_update").stateLabel == "Paused for update")
    #expect([folder("serving"), folder("starting"), folder("blocked"), folder("stopped"), folder("error")].map(\.tone)
            == [.serving, .starting, .blocked, .stopped, .error])
    #expect(folder("paused_for_update").tone == .stopped)
}

@Test func aFolderKeepsTheHostsWordsAndDropsAnEmptyDetail() {
    let fix = "The Claude app on the mini serves gleam. Turn Remote Control off for it there, and Relay serves it again "
        + "within 5 minutes."
    #expect(folder("blocked", detail: fix).note == fix)
    #expect(folder("serving", detail: "").note == nil)
    #expect(folder("serving", detail: " ").note == nil)
    #expect(folder("serving").note == nil)
    // The mini's home reads as ~, as folders do everywhere else.
    #expect(folder("error", detail: "Folder not found: /Users/studiomini/Developer/humanpost").note
            == "Folder not found: ~/Developer/humanpost")
}

@Test func aFolderWaitingForAnOldRegistrationIsStartingWithTheHostsWordsNotAWarning() {
    // After a restart of the mini Claude's service still holds each old server's registration for about 3 minutes, and
    // Relay Host says so in the starting state: the row shows the spinner and the words, and is no warning.
    let waiting = "Waiting for the old Remote Control registration to expire (about 3 minutes)."
    let status = folder("starting", detail: waiting).status
    #expect(status == FolderStatus(tone: .starting, label: "Starting…", note: waiting))
    #expect(status?.warns == false)
    // Refused so for longer than that, it's the host's error, which warns.
    let refused = folder("error", detail: "Remote Control exited with status 69. Relay will start it again.").status
    #expect(refused?.warns == true)
}

@Test func aServingFolderSaysNothingAndAnyOtherSaysHowItIs() {
    #expect(folder("serving").status == nil)
    #expect(folder("serving", detail: "Serving since 9:02 AM.").status == nil)
    #expect(folder("starting").status == FolderStatus(tone: .starting, label: "Starting…", note: nil))
    #expect(folder("stopped").status == FolderStatus(tone: .stopped, label: "Stopped", note: nil))
    #expect(folder("paused_for_update").status?.label == "Paused for update")
    // Blocked and in error are the warnings, with the host's words.
    let fix = "The Claude app on the mini serves gleam. Turn Remote Control off for it there, and Relay serves it "
        + "again within 5 minutes."
    let blocked = folder("blocked", detail: fix).status
    #expect(blocked == FolderStatus(tone: .blocked, label: "Blocked", note: fix))
    #expect(blocked?.warns == true)
    let missing = folder("error", detail: "Folder not found: /Users/studiomini/Developer/gleam").status
    #expect(missing == FolderStatus(tone: .error, label: "Error", note: "Folder not found: ~/Developer/gleam"))
    #expect(missing?.warns == true)
    #expect(folder("starting").status?.warns == false)
    #expect(folder("stopped").status?.warns == false)
}

@Test func aFolderOpensInClaudeOnlyWhileItHasAnEnvironment() {
    #expect(folder("serving", url: "https://claude.ai/code?environment=env_01").environmentURL
            == URL(string: "https://claude.ai/code?environment=env_01"))
    #expect(folder("starting").environmentURL == nil)
    #expect(folder("serving", url: "").environmentURL == nil)
}

@Test @MainActor func aFolderOpensAtTheEnvironmentOfItsLatestServer() {
    let store = HostStore(client: APIClient(baseURL: URL(string: "http://127.0.0.1:7788")!, token: "t"))
    store.load(HostState(plans: [], lastSeq: 10,
                         folders: [folder("serving", url: "https://claude.ai/code?environment=env_01")]))
    // Every start of a server gives its folder a new environment.
    for (seq, state, url) in [(11, "starting", nil), (12, "serving", "https://claude.ai/code?environment=env_02")] {
        let restarted = folder(state, url: url)
        store.apply(Event(seq: seq, t: 1_764_020_000, session: nil, data: .folderState(FolderStateChange(folder: restarted))))
    }
    #expect(store.folders.map(\.environmentURL) == [URL(string: "https://claude.ai/code?environment=env_02")])
}

@Test @MainActor func onlyFoldersRelayDoesntServeYetCanBeAdded() {
    let store = HostStore(client: APIClient(baseURL: URL(string: "http://127.0.0.1:7788")!, token: "t"))
    store.load(HostState(plans: [], lastSeq: 1, folders: [folder("serving")]))
    let list = ProjectList(root: "/Users/someone/Developer", projects: [
        Project(name: "claude-editing", path: "/Users/someone/Developer/claude-editing"),
        Project(name: "gleam", path: "/Users/someone/Developer/gleam"),
        Project(name: "relay", path: "/Users/someone/Developer/relay")
    ])
    #expect(store.addableProjects(in: list).map(\.name) == ["claude-editing", "relay"])
}

@Test @MainActor func changesWaitForTheMiniAndForAnyTransfer() {
    let mini = HostStore(client: APIClient(baseURL: URL(string: "https://studio-mac-mini.tail1234.ts.net")!,
                                           token: "t"))
    mini.load(HostState(plans: [], lastSeq: 1))
    #expect(mini.waitReason == "Not connected to the mini.")
    // On the mini itself, the panel waits for its own Relay Host.
    let store = HostStore(client: APIClient(baseURL: URL(string: "http://127.0.0.1:7788")!, token: "t"))
    store.load(HostState(plans: [], lastSeq: 1))
    #expect(store.waitReason == "Not connected to Relay Host.")
    store.handle(.open)
    #expect(store.waitReason == nil)

    let update = TransferProgress(id: "t1", target: "a", phase: .started, reason: "update")
    store.apply(Event(seq: 2, t: 1_764_020_000, session: nil, data: .transfer(update)))
    #expect(store.waitReason == "Claude Code is starting everything again for its update.")
    store.apply(Event(seq: 3, t: 1_764_020_000, session: nil,
                      data: .transfer(TransferProgress(id: "t1", target: "a", phase: .done, reason: "update"))))
    let settings = TransferProgress(id: "t2", target: "a", phase: .started, reason: "settings", relaunch: true)
    store.apply(Event(seq: 4, t: 1_764_020_000, session: nil, data: .transfer(settings)))
    #expect(store.waitReason == "Relay is starting the folders again for a settings change.")
    store.apply(Event(seq: 5, t: 1_764_020_000, session: nil,
                      data: .transfer(TransferProgress(id: "t2", target: "a", phase: .done, reason: "settings", relaunch: true))))
    // A relaunch for a reason this client doesn't know is worded for neither an update nor settings.
    let other = TransferProgress(id: "t3", target: "a", phase: .started, reason: "repair", relaunch: true)
    store.apply(Event(seq: 6, t: 1_764_020_000, session: nil, data: .transfer(other)))
    #expect(store.waitReason == "Relay is starting everything again.")
    store.apply(Event(seq: 7, t: 1_764_020_000, session: nil,
                      data: .transfer(TransferProgress(id: "t3", target: "a", phase: .done, reason: "repair", relaunch: true))))
    store.apply(Event(seq: 8, t: 1_764_020_000, session: nil,
                      data: .transfer(TransferProgress(id: "t4", target: "b", phase: .started, reason: "button"))))
    #expect(store.waitReason == "A move is under way.")
}

// MARK: Claude Code

private func claude(_ result: ReleaseResult?, candidate: String? = "2.1.340", step: String? = nil,
                    detail: String? = nil, checkedAgo: Double? = 2 * 3600) -> ClaudeStatus {
    ClaudeStatus(version: "2.1.332", candidate: candidate, checkedAt: checkedAgo.map { now.timeIntervalSince1970 - $0 },
                 result: result, step: step, detail: detail)
}

@Test func claudeCodeSaysWhenRelayLastLooked() {
    #expect(claude(.current, checkedAgo: 20).lastCheck(at: now) == "Relay looked for a newer Claude Code just now")
    #expect(claude(.current, checkedAgo: 12 * 60).lastCheck(at: now) == "Relay looked for a newer Claude Code 12m ago")
    #expect(claude(.current, checkedAgo: 5 * 3600 + 59 * 60).lastCheck(at: now)
            == "Relay looked for a newer Claude Code 5h ago")
    #expect(claude(.current, checkedAgo: 50 * 3600).lastCheck(at: now) == "Relay looked for a newer Claude Code 2d ago")
    // The mini's clock can run a little ahead.
    #expect(claude(.current, checkedAgo: -30).lastCheck(at: now) == "Relay looked for a newer Claude Code just now")
    #expect(claude(nil, candidate: nil, checkedAgo: nil).lastCheck(at: now)
            == "Relay hasn't looked for a newer Claude Code yet")
}

@Test func beingUpToDateIsNoNews() {
    #expect(claude(.current, candidate: nil).news == nil)
    #expect(claude(.passed, detail: "The server, chat, move and usage steps passed.").news == nil)
    #expect(claude(nil, candidate: nil, checkedAgo: nil).news == nil)
}

@Test func aReleaseThatFailedSaysWhichCheckInWords() {
    let detail = "The chat resumed under Plan B didn't reply within 60 seconds."
    #expect(claude(.failed, step: "move", detail: detail).news
            == ReleaseNews(headline: "Claude Code 2.1.340 didn't pass Relay's checks: moving a chat to another plan",
                           detail: detail, tone: .attention))
    #expect(["server", "chat", "usage", "network"].map { claude(.failed, step: $0).news?.headline } == [
        "Claude Code 2.1.340 didn't pass Relay's checks: serving a folder",
        "Claude Code 2.1.340 didn't pass Relay's checks: running a chat",
        "Claude Code 2.1.340 didn't pass Relay's checks: reading usage",
        "Claude Code 2.1.340 didn't pass Relay's checks: network"
    ])
    #expect(claude(.failed, candidate: nil).news?.headline == "Claude Code's latest release didn't pass Relay's checks")
}

@Test func aReleaseCharlesWentBackFromIsHisChoice() {
    let held = claude(.held, detail: "You went back from it by hand, so Relay waits for a newer release.")
    #expect(held.news == ReleaseNews(headline: "Claude Code 2.1.340 is held: you went back to 2.1.332", detail: nil,
                                     tone: .quiet))
}

@Test func aCheckThatCouldntRunSaysSoAndWhyWithoutBlamingTheRelease() {
    let waiting = "Relay tests each new Claude Code with a move to another plan. Sign in to Plan B again, and the next "
        + "look tests 2.1.340."
    #expect(claude(.error, detail: waiting).news
            == ReleaseNews(headline: "Relay couldn't check Claude Code 2.1.340 yet", detail: waiting, tone: .attention))
    // A look that couldn't reach the release server says so in the host's words alone, and quietly: Relay looks again
    // by itself, and nothing waits on Charles.
    let unreachable = "Relay couldn't look for a new Claude Code: Claude's release server's answer was cut short or "
        + "unreadable."
    #expect(claude(.error, candidate: nil, detail: unreachable).news
            == ReleaseNews(headline: unreachable, detail: nil, tone: .quiet))
    #expect(claude(.error, candidate: nil).news
            == ReleaseNews(headline: "Relay couldn't look for a new Claude Code", detail: nil, tone: .quiet))
    // A result this client doesn't know still shows what the host wrote for the panel.
    #expect(claude(ReleaseResult(rawValue: "paused"), detail: "Relay doesn't look while the mini is on battery.").news
            == ReleaseNews(headline: "Relay doesn't look while the mini is on battery.", detail: nil, tone: .quiet))
}

@Test @MainActor func releaseNewsWaitsAmongTheNoticesUntilDismissedAndComesBackOnlyWhenItChanges() {
    let store = HostStore(client: APIClient(baseURL: URL(string: "http://127.0.0.1:7788")!, token: "t"))
    let failed = claude(.failed, step: "move", detail: "The chat resumed under Plan B didn't reply within 60 seconds.")
    store.load(HostState(plans: [], lastSeq: 1, claude: failed))
    #expect(store.releaseNews == failed.news)
    store.dismissReleaseNews()
    #expect(store.releaseNews == nil)
    func look(_ seq: Int, _ status: ClaudeStatus) {
        let change = ClaudeStatusChange(claude: status)
        store.apply(Event(seq: seq, t: 1_764_020_000, session: nil, data: .claudeStatus(change)))
    }
    // The next look finding the same says nothing new.
    look(2, failed)
    #expect(store.releaseNews == nil)
    // Anything else it finds is news again.
    let newer = claude(.failed, candidate: "2.1.341", step: "chat", detail: "The chat didn't reply within 60 seconds.")
    look(3, newer)
    #expect(store.releaseNews == newer.news)
    look(4, claude(.current, candidate: nil))
    #expect(store.releaseNews == nil)
}

@Test @MainActor func releaseNewsDismissedStaysDismissedAfterARelaunch() throws {
    let suite = "RelayHostKitTests.news.\(UUID().uuidString)"
    let defaults = try #require(UserDefaults(suiteName: suite))
    defer { defaults.removePersistentDomain(forName: suite) }
    let failed = claude(.failed, step: "move", detail: "The chat resumed under Plan B didn't reply within 60 seconds.")
    func launch(_ defaults: UserDefaults?) -> HostStore {
        let store = HostStore(client: APIClient(baseURL: URL(string: "http://127.0.0.1:7788")!, token: "t"),
                              defaults: defaults)
        store.load(HostState(plans: [], lastSeq: 1, claude: failed))
        return store
    }
    let first = launch(defaults)
    #expect(first.releaseNews == failed.news)
    first.dismissReleaseNews()

    // Relay for Mac opens again, as at the next login: the release it dismissed stays dismissed.
    let again = launch(defaults)
    #expect(again.releaseNews == nil)
    // What a later look finds that's different is news again.
    let newer = claude(.failed, candidate: "2.1.341", step: "chat", detail: "The chat didn't reply within 60 seconds.")
    again.apply(Event(seq: 2, t: 1_764_020_000, session: nil, data: .claudeStatus(ClaudeStatusChange(claude: newer))))
    #expect(again.releaseNews == newer.news)
    // A store with nowhere to keep it, as in a test, forgets it when it goes.
    #expect(launch(nil).releaseNews == failed.news)
}

// MARK: The foot

@Test @MainActor func theFootSaysTheMiniIsConnectedAndWhichClaudeCodeItRuns() {
    let mini = URL(string: "https://studio-mac-mini.tail1234.ts.net")!
    let store = HostStore(client: APIClient(baseURL: mini, token: "t"))
    store.load(HostState(plans: [], lastSeq: 1, host: HostInfo(version: "1", claudeVersion: "2.1.332"),
                         claude: claude(.current, candidate: nil, checkedAgo: 4 * 3600)))
    store.handle(.open)
    // When Relay last looked for a newer Claude Code is for the tooltip, with the host's address.
    #expect(store.footLine(at: now) == FootLine(
        text: "Mini connected · Claude Code 2.1.332", short: "Connected", tone: .quiet,
        help: "https://studio-mac-mini.tail1234.ts.net\nRelay looked for a newer Claude Code 4h ago"))
    // A host from before Relay pinned its Claude Code says only its version, and one without even that, nothing.
    let older = HostStore(client: APIClient(baseURL: mini, token: "t"))
    older.load(HostState(plans: [], lastSeq: 1, host: HostInfo(version: "1", claudeVersion: "2.1.330")))
    older.handle(.open)
    #expect(older.footLine(at: now).text == "Mini connected · Claude Code 2.1.330")
    #expect(older.footLine(at: now).help == "https://studio-mac-mini.tail1234.ts.net")
    let bare = HostStore(client: APIClient(baseURL: mini, token: "t"))
    bare.load(HostState(plans: [], lastSeq: 1))
    bare.handle(.open)
    #expect(bare.footLine(at: now).text == "Mini connected")
}

@Test @MainActor func theFootSaysWhenTheMiniIsOutOfReachInAmberAndHowToGetItBack() {
    let store = HostStore(client: APIClient(baseURL: URL(string: "https://studio-mac-mini.tail1234.ts.net")!,
                                            token: "t"))
    store.load(HostState(plans: [], lastSeq: 1, host: HostInfo(version: "1", claudeVersion: "2.1.332")))
    store.handle(.open)
    // A first drop is the stream finding its way back, so it says so quietly, with the spinner.
    store.handle(.dropped(.closed, retryIn: .seconds(1), failures: 1))
    #expect(store.footLine(at: now) == FootLine(
        text: "Reconnecting to the mini…", short: "Reconnecting…", tone: .working,
        help: "https://studio-mac-mini.tail1234.ts.net\nThe host closed the stream.\nCheck that the mini is "
            + "awake and on your tailnet. Relay for Mac keeps trying."))
    store.handle(.dropped(.failed("Could not connect to the server."), retryIn: .seconds(8), failures: 3))
    #expect(store.footLine(at: now) == FootLine(
        text: "Mini not connected", short: "Not connected", tone: .warning,
        help: "https://studio-mac-mini.tail1234.ts.net\nCould not connect to the server.\nCheck that the mini "
            + "is awake and on your tailnet. Relay for Mac keeps trying."))
    store.handle(.unauthorized)
    #expect(store.footLine(at: now) == FootLine(
        text: "Mini refused this Mac's token", short: "Token refused", tone: .warning,
        help: "https://studio-mac-mini.tail1234.ts.net\nPair again with a new token from the mini."))
}

@Test @MainActor func onTheMiniItselfTheFootSaysThisMacAndTheClaudeCodeItRuns() {
    let local = URL(string: "http://127.0.0.1:7788")!
    let store = HostStore(client: APIClient(baseURL: local, token: "t"))
    store.load(HostState(plans: [], lastSeq: 1, host: HostInfo(version: "1", claudeVersion: "2.1.332"),
                         claude: claude(.current, candidate: nil, checkedAgo: 4 * 3600)))
    store.handle(.open)
    // The accounts and the Claude Code are this Mac's own, so the line names it, as the MacBook's names the mini.
    #expect(store.footLine(at: now) == FootLine(
        text: "This Mac · Claude Code 2.1.332", short: "Connected", tone: .quiet,
        help: "http://127.0.0.1:7788\nRelay looked for a newer Claude Code 4h ago"))
    // A host that hasn't pinned a Claude Code yet says only that it's there.
    let bare = HostStore(client: APIClient(baseURL: local, token: "t"))
    bare.load(HostState(plans: [], lastSeq: 1))
    bare.handle(.open)
    #expect(bare.footLine(at: now).text == "Relay Host connected")
    store.handle(.dropped(.closed, retryIn: .seconds(1), failures: 1))
    #expect(store.footLine(at: now).text == "Reconnecting to Relay Host…")
    // Out of reach on this Mac, it has stopped or doesn't answer.
    store.handle(.dropped(.failed("Could not connect to the server."), retryIn: .seconds(8), failures: 3))
    #expect(store.footLine(at: now) == FootLine(
        text: "Relay Host not answering", short: "Not answering", tone: .warning,
        help: "http://127.0.0.1:7788\nCould not connect to the server.\nCheck that Relay Host is running on this Mac. "
            + "Relay for Mac keeps trying."))
    store.handle(.unauthorized)
    #expect(store.footLine(at: now).text == "Relay Host refused this Mac's token")
    #expect(store.footLine(at: now).help == "http://127.0.0.1:7788\nPair again with a new token from Relay Host.")
}

// MARK: Commands in the host's words

@Test func aCommandToRunOnTheMiniComesApartFromTheWordsBeforeIt() {
    let notice = HostText("Relay couldn't start gleam: Fix it again. Try again on the mini with: python3 -m Host resume "
                          + "7f3c9a1e")
    #expect(notice == HostText(prose: "Relay couldn't start gleam: Fix it again. Try again on the mini with:",
                               command: "python3 -m Host resume 7f3c9a1e"))
    #expect(HostText("Restarted Claude Code on Plan A") == HostText(prose: "Restarted Claude Code on Plan A", command: nil))
    // Only a command that ends the text: one a sentence follows stays part of it.
    #expect(HostText("Run python3 -m Host doctor on the mini. Then try again.").command == nil)
}

@Test func aParagraphNeverEndsOnAWordAlone() {
    #expect("Bring it back on the mini with:".joiningItsLastTwoWords() == "Bring it back on the mini\u{00A0}with:")
    #expect("Relay serves it again within 5 minutes.".joiningItsLastTwoWords()
            == "Relay serves it again within 5\u{00A0}minutes.")
    #expect("Serving".joiningItsLastTwoWords() == "Serving")
    #expect("".joiningItsLastTwoWords() == "")
}

// MARK: The connection

@Test func theHostGoesByItsOwnName() {
    #expect(HostStore.shortName(of: URL(string: "https://studio-mac-mini.tail1234.ts.net")!) == "studio-mac-mini")
    #expect(HostStore.shortName(of: URL(string: "http://127.0.0.1:7788")!) == "127.0.0.1")
    #expect(HostStore.shortName(of: URL(string: "http://localhost:7788")!) == "localhost")
}

@Test @MainActor func aHostOnThisMacIsRelayHost() {
    for local in ["http://127.0.0.1:7788", "http://localhost:7788", "http://[::1]:7788", "http://127.0.0.2:7788"] {
        #expect(HostStore.isLocal(URL(string: local)!), "\(local)")
    }
    let remotes = ["https://studio-mac-mini.tail1234.ts.net", "http://100.101.102.103:7788",
                   "http://10.0.0.127:7788"]
    for remote in remotes {
        #expect(!HostStore.isLocal(URL(string: remote)!), "\(remote)")
    }
    // Before the panel's first state too: "Connecting to Relay Host…".
    let local = HostStore(client: APIClient(baseURL: URL(string: "http://127.0.0.1:7788")!, token: "t"))
    #expect(local.hostName == "Relay Host")
    #expect(local.connection.summary(host: local.hostName) == "Connecting to Relay Host…")
    let mini = HostStore(client: APIClient(baseURL: URL(string: "https://studio-mac-mini.tail1234.ts.net")!,
                                           token: "t"))
    #expect(mini.hostName == "studio-mac-mini")
}

@Test func theConnectionSaysWhereItStands() {
    let host = "studio-mac-mini"
    #expect(HostStore.Connection.live.summary(host: host) == "Connected to studio-mac-mini")
    #expect(HostStore.Connection.connecting.summary(host: host) == "Connecting to studio-mac-mini…")
    #expect(HostStore.Connection.reconnecting.summary(host: host) == "Reconnecting to studio-mac-mini…")
    #expect(HostStore.Connection.offline.summary(host: host) == "Can't reach studio-mac-mini")
    #expect(HostStore.Connection.unauthorized.summary(host: host) == "studio-mac-mini refused this Mac's token")
}
