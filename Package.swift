// swift-tools-version: 6.2
import PackageDescription

let package = Package(
    name: "Relay",
    platforms: [.macOS(.v14)],
    products: [
        .executable(name: "RelayForMac", targets: ["RelayForMac"]),
        .executable(name: "ClaudeRelay", targets: ["ClaudeRelay"]),
        .library(name: "RelayHostKit", targets: ["RelayHostKit"])
    ],
    targets: [
        // The Relay Host API client: models, the HTTP client, the event stream and the store.
        .target(name: "RelayHostKit"),
        .testTarget(name: "RelayHostKitTests", dependencies: ["RelayHostKit"]),
        // A copy of the Claude app for each account, each signed in once: finding, opening and quitting them.
        .target(name: "ClaudeCopies"),
        .testTarget(name: "ClaudeCopiesTests", dependencies: ["ClaudeCopies"]),
        // Relay for Mac: a menu bar panel for the Mac mini's accounts, folders and Claude Code, through Relay Host.
        .executableTarget(name: "RelayForMac", dependencies: ["RelayHostKit", "ClaudeCopies"],
                          swiftSettings: [.defaultIsolation(MainActor.self)]),
        // Claude · Relay, the app Relay for Mac puts in Applications: it opens Claude as the account in use.
        .executableTarget(name: "ClaudeRelay", dependencies: ["ClaudeCopies"],
                          swiftSettings: [.defaultIsolation(MainActor.self)])
    ]
)
