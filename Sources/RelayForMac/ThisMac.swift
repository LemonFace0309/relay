import AppKit
import Foundation
import SystemConfiguration

/// This Mac: its name, as Sharing settings has it, and its kind ("Mac mini", "MacBook Pro"), read once.
struct ThisMac: Sendable {
    let name: String
    let model: String?

    static let current: ThisMac = {
        let name = SCDynamicStoreCopyComputerName(nil, nil) as String? ?? Host.current().localizedName ?? "This Mac"
        let model = RelayEnvironment.current.modelOverride ?? Self.readModel()
        return ThisMac(name: name, model: model)
    }()

    /// A laptop sleeps when its lid closes, whatever Relay asks: setup says so, and keeping it awake starts off.
    var isLaptop: Bool { MacKind(model).isLaptop }

    var symbol: String { MacKind(model).symbol }

    /// system_profiler's machine name, about a tenth of a second the first time.
    private static func readModel() -> String? {
        let process = Process()
        process.executableURL = URL(fileURLWithPath: "/usr/sbin/system_profiler")
        process.arguments = ["SPHardwareDataType", "-json"]
        let pipe = Pipe()
        process.standardOutput = pipe
        process.standardError = FileHandle.nullDevice
        do {
            try process.run()
        } catch {
            return nil
        }
        let data = pipe.fileHandleForReading.readDataToEndOfFile()
        process.waitUntilExit()
        guard let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let items = json["SPHardwareDataType"] as? [[String: Any]],
              let name = items.first?["machine_name"] as? String else { return nil }
        return name
    }
}

/// A kind of Mac, as a host names its own, and the picture that goes with it.
struct MacKind: Hashable {
    let model: String?

    init(_ model: String?) {
        self.model = model
    }

    var isLaptop: Bool { model?.localizedCaseInsensitiveContains("MacBook") == true }

    /// The SF Symbol for it: a Mac mini, a MacBook, an iMac, a Mac Studio, a Mac Pro, or a Mac of no known kind.
    var symbol: String {
        let model = (model ?? "").lowercased()
        if model.contains("mini") { return "macmini" }
        if model.contains("macbook") { return "laptopcomputer" }
        if model.contains("studio") { return "macstudio" }
        if model.contains("imac") { return "desktopcomputer" }
        if model.contains("mac pro") { return "macpro.gen3" }
        return "macmini"
    }
}
