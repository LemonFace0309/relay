// swift-tools-version: 6.2
import PackageDescription

let package = Package(
    name: "Relay",
    platforms: [.macOS(.v14)],
    products: [
        .executable(name: "Relay", targets: ["Relay"]),
        .executable(name: "RelayForMac", targets: ["RelayForMac"]),
        .library(name: "RelayHostKit", targets: ["RelayHostKit"])
    ],
    targets: [
        .target(name: "RelayCore"),
        .executableTarget(name: "Relay", dependencies: ["RelayCore"],
                          swiftSettings: [.defaultIsolation(MainActor.self)]),
        .testTarget(name: "RelayCoreTests", dependencies: ["RelayCore"], resources: [.copy("Fixtures")]),
        // The Relay Host API client: models, the HTTP client, the event stream and the store.
        .target(name: "RelayHostKit"),
        .testTarget(name: "RelayHostKitTests", dependencies: ["RelayHostKit"]),
        // Relay for Mac: drives the sessions on the Mac mini through Relay Host.
        .executableTarget(name: "RelayForMac", dependencies: ["RelayHostKit"],
                          swiftSettings: [.defaultIsolation(MainActor.self)])
    ]
)
