import Foundation

/// A development aid: with RELAY_FOR_MAC_SETUP_TOUR=1, the setup window walks itself through every step and the states
/// worth seeing in each, labelling each one for DevelopmentSnapshots, so the whole flow can be captured from a shell
/// that can't click. It opens no browser. Point the app at `scripts/mock-host.py --fresh` with RELAY_FOR_MAC_HOST and
/// RELAY_FOR_MAC_TOKEN, so the account and folder steps have a host to talk to.
@MainActor
enum SetupTour {
    static var requested: Bool { ProcessInfo.processInfo.environment["RELAY_FOR_MAC_SETUP_TOUR"] != nil }

    static func run(_ flow: SetupFlow) async {
        flow.opensPages = false
        if ProcessInfo.processInfo.environment["RELAY_FOR_MAC_SETUP_TOUR"] == "install" {
            await install(flow)
            return
        }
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
        await show("4c approvals") { flow.settingUp = false; flow.go(.approvals) }
        await show("4d approvals ask") { flow.approvals = .ask }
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

    /// Sets Relay Host up on this Mac for real, as This Mac does, in a trial's sandbox (RELAY_FOR_MAC_SANDBOX): its
    /// own LaunchAgent, port and folder. Then, after RELAY_FOR_MAC_TOUR_HOLD seconds to look at it, turns it off.
    private static func install(_ flow: SetupFlow) async {
        func say(_ line: String) { FileHandle.standardError.write(Data("tour: \(line)\n".utf8)) }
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
}
