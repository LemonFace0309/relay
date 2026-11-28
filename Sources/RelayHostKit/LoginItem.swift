import Foundation
import Observation
import os

/// Relay for Mac as a login item, as the system has it: SMAppService.mainApp in the app. The protocol keeps the system
/// out of the kit, so the toggle's logic can be tested.
@MainActor
public protocol LoginItemService {
    /// It opens at login: registered, and allowed in System Settings.
    var isEnabled: Bool { get }
    /// It can open at login at all: it runs as an app, not as a build run bare from the command line.
    var isAvailable: Bool { get }
    func register() throws
    func unregister() throws
}

/// The "Open at login" toggle in the panel's gear menu. Relay for Mac opens at login from its first launch, until
/// Charles turns the toggle off. The toggle shows what the system has, whatever registering did, so a registration that
/// fails leaves it off, with nothing to dismiss.
@MainActor
@Observable
public final class OpenAtLogin {
    /// Relay for Mac opens at login, as the system has it.
    public private(set) var isOn: Bool
    @ObservationIgnored private let service: any LoginItemService
    @ObservationIgnored private let defaults: UserDefaults
    /// Charles's choice, kept once it's made: on from the first launch, until he turns it off.
    static let choice = "openAtLogin"
    private static let log = Logger(subsystem: "com.charles.relayformac", category: "login")

    public init(service: any LoginItemService, defaults: UserDefaults) {
        self.service = service
        self.defaults = defaults
        isOn = service.isEnabled
    }

    /// At launch: the first time, with no choice made yet, Relay for Mac opens at login from now on. After that the
    /// choice stands as the system has it, so one made in System Settings sticks too.
    public func launched() {
        if service.isAvailable, defaults.object(forKey: Self.choice) == nil {
            set(true)
        } else {
            refresh()
        }
    }

    /// Charles's choice in the gear menu.
    public func set(_ on: Bool) {
        defaults.set(on, forKey: Self.choice)
        do {
            if on { try service.register() } else { try service.unregister() }
        } catch {
            let verb = on ? "register" : "unregister"
            Self.log.error("Couldn't \(verb, privacy: .public) the login item: \(error, privacy: .public)")
        }
        refresh()
    }

    /// Reads what the system has, which System Settings can change too.
    public func refresh() {
        isOn = service.isEnabled
    }
}
