import Foundation
import Testing
@testable import RelayHostKit

private let now = Date(timeIntervalSince1970: 1_764_020_000)

private func plan(signedIn: Bool = true, email: String? = "ch•••@gmail.com", subscription: String? = "max",
                  status: PlanStatus = .ok, expiresIn: Double? = nil) -> Plan {
    Plan(id: "a", label: "Personal", priority: 0, current: false, signedIn: signedIn, emailMasked: email,
         subscription: subscription, status: status, loginExpiresAt: expiresIn.map { now.timeIntervalSince1970 + $0 })
}

private func folder(_ state: String, url: String? = nil, detail: String? = nil) -> ServedFolder {
    ServedFolder(name: "gleam", path: "/Users/charles/Developer/gleam", spawn: "same-dir", state: state, url: url,
                 detail: detail)
}

// MARK: Plans

@Test func aPlanSaysWhoItSignsInAsAndOnWhat() {
    #expect(plan().account == "ch•••@gmail.com · Max")
    #expect(plan(email: nil, subscription: "pro").account == "Pro")
    #expect(plan(subscription: nil).account == "ch•••@gmail.com")
    #expect(plan(subscription: "claude_team").account == "ch•••@gmail.com · Claude team")
    #expect(plan(email: nil, subscription: nil).account == nil)
}

@Test func signingOutOrALimitKeepsAMoveAway() {
    #expect(plan().standing(at: now) == nil)
    #expect(plan().takesMoves(at: now))
    // A hand move may go to a plan cooling off after a failed one.
    #expect(plan(status: .cooling).standing(at: now) == nil)
    #expect(plan(status: .cooling).takesMoves(at: now))
    #expect(plan(status: .limited).standing(at: now) == .limited)
    #expect(!plan(status: .limited).takesMoves(at: now))
    #expect(plan(signedIn: false, status: .signedOut).standing(at: now) == .signedOut)
    #expect(!plan(signedIn: false, status: .signedOut).takesMoves(at: now))
    #expect(!plan(signedIn: false).takesMoves(at: now))
    #expect(plan(signedIn: false, status: .limited, expiresIn: 3600).standing(at: now) == .signedOut)
    #expect(PlanStanding.signedOut.label == "Signed out")
    #expect(PlanStanding.limited.label == "Limited")
}

@Test func aSignInAboutToRunOutSaysWhen() {
    #expect(plan(expiresIn: 5 * 86_400).standing(at: now) == nil)
    #expect(plan(expiresIn: 2.5 * 86_400).standing(at: now)?.label == "Sign-in expires in 2 days")
    #expect(plan(expiresIn: 1.2 * 86_400).standing(at: now)?.label == "Sign-in expires in 1 day")
    #expect(plan(expiresIn: 5 * 3600 - 60).standing(at: now)?.label == "Sign-in expires in 5h")
    #expect(plan(expiresIn: 20 * 60).standing(at: now)?.label == "Sign-in expires in 1h")
    #expect(plan(expiresIn: -60).standing(at: now)?.label == "Sign-in expired")
    // It can still take a move, and a limit is the more pressing news.
    #expect(plan(expiresIn: 3600).takesMoves(at: now))
    #expect(plan(status: .limited, expiresIn: 3600).standing(at: now) == .limited)
}

@Test func aPlanSignedOutOrRunningOutOffersToSignInAgain() {
    // Signed out, past its sign-in, or within a week of it: its row offers Sign in again….
    #expect(plan(signedIn: false, status: .signedOut).wantsSignIn(at: now))
    #expect(plan(signedIn: false).wantsSignIn(at: now))
    #expect(plan(expiresIn: -60).wantsSignIn(at: now))
    #expect(plan(expiresIn: 6.5 * 86_400).wantsSignIn(at: now))
    #expect(!plan(expiresIn: 7.5 * 86_400).wantsSignIn(at: now))
    #expect(!plan().wantsSignIn(at: now))
    // Beside it, when the sign-in runs out, unless the plan's standing says so already.
    #expect(plan(expiresIn: 5 * 86_400 + 60).signInNote(at: now) == "Sign-in expires in 5 days")
    #expect(plan(expiresIn: 2.5 * 86_400).signInNote(at: now) == nil)
    #expect(plan(signedIn: false, status: .signedOut).signInNote(at: now) == nil)
    #expect(plan(expiresIn: 7.5 * 86_400).signInNote(at: now) == nil)
}

@Test func anExpiredSignInTakesNoMove() {
    // Claude Code can still call it signed in, but nothing could carry on under it.
    #expect(!plan(expiresIn: -60).takesMoves(at: now))
    #expect(!plan(expiresIn: 0).takesMoves(at: now))
    #expect(plan(expiresIn: 60).takesMoves(at: now))
    #expect(plan(expiresIn: nil).takesMoves(at: now))
    // A move into it waits until it's signed in again, as the panel's line says.
    #expect(plan(expiresIn: -60).standing(at: now)?.label == "Sign-in expired")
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
    #expect(folder("error", detail: "Folder not found: /Users/charlesliu/Developer/humanpost").note
            == "Folder not found: ~/Developer/humanpost")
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
    let list = ProjectList(root: "/Users/charles/Developer", projects: [
        Project(name: "claude-editing", path: "/Users/charles/Developer/claude-editing"),
        Project(name: "gleam", path: "/Users/charles/Developer/gleam"),
        Project(name: "relay", path: "/Users/charles/Developer/relay")
    ])
    #expect(store.addableProjects(in: list).map(\.name) == ["claude-editing", "relay"])
}

@Test @MainActor func changesWaitForTheMiniAndForAnyTransfer() {
    let store = HostStore(client: APIClient(baseURL: URL(string: "http://127.0.0.1:7788")!, token: "t"))
    store.load(HostState(plans: [], lastSeq: 1))
    #expect(store.waitReason == "Not connected to the mini.")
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
    #expect(claude(.current, checkedAgo: 20).lastCheck(at: now) == "Checked just now")
    #expect(claude(.current, checkedAgo: 12 * 60).lastCheck(at: now) == "Checked 12m ago")
    #expect(claude(.current, checkedAgo: 5 * 3600 + 59 * 60).lastCheck(at: now) == "Checked 5h ago")
    #expect(claude(.current, checkedAgo: 50 * 3600).lastCheck(at: now) == "Checked 2d ago")
    // The mini's clock can run a little ahead.
    #expect(claude(.current, checkedAgo: -30).lastCheck(at: now) == "Checked just now")
    #expect(claude(nil, candidate: nil, checkedAgo: nil).lastCheck(at: now) == "Not checked yet")
}

@Test func beingUpToDateIsNoNews() {
    #expect(claude(.current, candidate: nil).news == nil)
    #expect(claude(.passed, detail: "The server, chat, move and usage steps passed.").news == nil)
    #expect(claude(nil, candidate: nil, checkedAgo: nil).news == nil)
}

@Test func aReleaseThatFailedSaysWhichCheckInWords() {
    let detail = "The chat resumed under Plan B didn't reply within 60 seconds."
    #expect(claude(.failed, step: "move", detail: detail).news
            == ReleaseNews(headline: "2.1.340 didn't pass Relay's checks: moving a chat to another plan", detail: detail,
                           tone: .attention))
    #expect(["server", "chat", "usage", "network"].map { claude(.failed, step: $0).news?.headline } == [
        "2.1.340 didn't pass Relay's checks: serving a folder",
        "2.1.340 didn't pass Relay's checks: running a chat",
        "2.1.340 didn't pass Relay's checks: reading usage",
        "2.1.340 didn't pass Relay's checks: network"
    ])
}

@Test func aReleaseCharlesWentBackFromIsHisChoice() {
    let held = claude(.held, detail: "You went back from it by hand, so Relay waits for a newer release.")
    #expect(held.news == ReleaseNews(headline: "2.1.340 is held: you went back to 2.1.332", detail: nil, tone: .quiet))
}

@Test func aCheckThatCouldntRunSaysSoAndWhyWithoutBlamingTheRelease() {
    let waiting = "Relay tests each new Claude Code with a move to another plan. Sign in to Plan B again, and the next "
        + "look tests 2.1.340."
    #expect(claude(.error, detail: waiting).news
            == ReleaseNews(headline: "Couldn't check 2.1.340 yet", detail: waiting, tone: .attention))
    let unreachable = "Relay couldn't look for a new Claude Code: Claude's release server's answer was cut short or "
        + "unreadable."
    #expect(claude(.error, candidate: nil, detail: unreachable).news
            == ReleaseNews(headline: "Couldn't check for a new release", detail: unreachable, tone: .attention))
    // A result this client doesn't know still shows what the host wrote for the panel.
    #expect(claude(ReleaseResult(rawValue: "paused"), detail: "Relay doesn't look while the mini is on battery.").news
            == ReleaseNews(headline: "Relay doesn't look while the mini is on battery.", detail: nil, tone: .quiet))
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
    #expect(HostStore.shortName(of: URL(string: "https://charless-mac-mini-m6.tailb7fddc.ts.net")!) == "charless-mac-mini-m6")
    #expect(HostStore.shortName(of: URL(string: "http://127.0.0.1:7788")!) == "127.0.0.1")
    #expect(HostStore.shortName(of: URL(string: "http://localhost:7788")!) == "localhost")
}

@Test func theConnectionSaysWhereItStands() {
    let host = "charless-mac-mini-m6"
    #expect(HostStore.Connection.live.summary(host: host) == "Connected to charless-mac-mini-m6")
    #expect(HostStore.Connection.connecting.summary(host: host) == "Connecting to charless-mac-mini-m6…")
    #expect(HostStore.Connection.reconnecting.summary(host: host) == "Reconnecting to charless-mac-mini-m6…")
    #expect(HostStore.Connection.offline.summary(host: host) == "Can't reach charless-mac-mini-m6")
    #expect(HostStore.Connection.unauthorized.summary(host: host) == "charless-mac-mini-m6 refused this Mac's token")
    // Where there's no room for the host's name.
    #expect([HostStore.Connection.live, .connecting, .reconnecting, .offline, .unauthorized].map(\.label)
            == ["Connected", "Connecting…", "Reconnecting…", "Offline", "Token refused"])
}
