import Foundation
import Testing
@testable import RelayHostKit

private let mini = URL(string: "https://charless-mac-mini-m6.tailnet.ts.net")!
private let mock = URL(string: "http://127.0.0.1:7788")!

@Test func aPairingFromTheEnvironmentNeverForgetsAnotherHostsToken() {
    #expect(PairingPolicy.tokenToForget(previous: mini, new: mock, fromEnvironment: true) == nil)
    #expect(PairingPolicy.tokenToForget(previous: mini, new: mock, fromEnvironment: false) == mini)
    #expect(PairingPolicy.tokenToForget(previous: mini, new: mini, fromEnvironment: false) == nil)
    #expect(PairingPolicy.tokenToForget(previous: nil, new: mini, fromEnvironment: false) == nil)
}
