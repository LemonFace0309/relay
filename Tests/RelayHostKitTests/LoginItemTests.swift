import Foundation
import Testing
@testable import RelayHostKit

/// Relay for Mac as a login item, as the system would have it.
@MainActor
private final class FakeLoginItem: LoginItemService {
    var isEnabled = false
    var isAvailable = true
    /// What registering throws, if it fails.
    var failure: (any Error)?
    /// Turned off in System Settings: registering doesn't make it open at login until Charles allows it there.
    var needsApproval = false
    private(set) var calls: [String] = []

    func register() throws {
        calls.append("register")
        if let failure { throw failure }
        isEnabled = !needsApproval
    }

    func unregister() throws {
        calls.append("unregister")
        if let failure { throw failure }
        isEnabled = false
    }
}

/// Defaults of their own, as a Mac where Relay for Mac has never run, gone when `body` ends.
private func freshDefaults(_ body: (UserDefaults) throws -> Void) throws {
    let suite = "RelayHostKitTests.login.\(UUID().uuidString)"
    let defaults = try #require(UserDefaults(suiteName: suite))
    defer { defaults.removePersistentDomain(forName: suite) }
    try body(defaults)
}

@Test @MainActor func relayForMacOpensAtLoginFromItsFirstLaunch() throws {
    try freshDefaults { defaults in
        let service = FakeLoginItem()
        let first = OpenAtLogin(service: service, defaults: defaults)
        #expect(!first.isOn)
        first.launched()
        #expect(service.calls == ["register"])
        #expect(first.isOn)
        // Every later launch keeps the choice made, and doesn't register again.
        let next = OpenAtLogin(service: service, defaults: defaults)
        next.launched()
        #expect(service.calls == ["register"])
        #expect(next.isOn)
    }
}

@Test @MainActor func turningOpenAtLoginOffUnregistersItForGood() throws {
    try freshDefaults { defaults in
        let service = FakeLoginItem()
        let model = OpenAtLogin(service: service, defaults: defaults)
        model.launched()
        model.set(false)
        #expect(service.calls == ["register", "unregister"])
        #expect(!model.isOn)
        // It stays off at the next launch.
        let next = OpenAtLogin(service: service, defaults: defaults)
        next.launched()
        #expect(service.calls == ["register", "unregister"])
        #expect(!next.isOn)
        next.set(true)
        #expect(service.calls.last == "register")
        #expect(next.isOn)
    }
}

@Test @MainActor func aRegistrationThatFailsShowsTheToggleOffAndNothingElse() throws {
    try freshDefaults { defaults in
        let service = FakeLoginItem()
        service.failure = CocoaError(.featureUnsupported)
        let model = OpenAtLogin(service: service, defaults: defaults)
        model.launched()  // nothing thrown, nothing to dismiss
        #expect(!model.isOn)
    }
    try freshDefaults { defaults in
        // Registered, but System Settings waits for Charles to allow it: it doesn't open at login yet.
        let service = FakeLoginItem()
        service.needsApproval = true
        let model = OpenAtLogin(service: service, defaults: defaults)
        model.launched()
        #expect(service.calls == ["register"])
        #expect(!model.isOn)
    }
}

@Test @MainActor func theToggleShowsWhatTheSystemHas() throws {
    try freshDefaults { defaults in
        let service = FakeLoginItem()
        let model = OpenAtLogin(service: service, defaults: defaults)
        model.launched()
        // Charles turns it off in System Settings; the menu says so when the panel next opens.
        service.isEnabled = false
        model.refresh()
        #expect(!model.isOn)
        // And Relay for Mac leaves his choice there alone at the next launch.
        let next = OpenAtLogin(service: service, defaults: defaults)
        next.launched()
        #expect(service.calls == ["register"])
        #expect(!next.isOn)
    }
}

@Test @MainActor func aBuildThatIsntAnAppNeverRegisters() throws {
    try freshDefaults { defaults in
        // Run bare from swift run, it has no app to register; its first launch as an app still does.
        let service = FakeLoginItem()
        service.isAvailable = false
        OpenAtLogin(service: service, defaults: defaults).launched()
        #expect(service.calls.isEmpty)
        service.isAvailable = true
        OpenAtLogin(service: service, defaults: defaults).launched()
        #expect(service.calls == ["register"])
    }
}
