import Foundation
import Testing
@testable import RelayCore

private let remoteSession = "local_4daf38af-c01b-4b5d-83fa-df69d6d50f8b"
private let remoteURL = "https://claude.ai/epitaxy/local_4daf38af-c01b-4b5d-83fa-df69d6d50f8b"

private func remoteSwitch(role: String = "AXCheckBox", label: String = "Remote Control",
                          value: String? = "1", frameURL: String? = remoteURL,
                          scope: RemoteControlReading.Scope = .environment) -> RemoteControlReading.Control {
    .init(role: role, label: label, value: value, frameURL: frameURL, scope: scope)
}

@Test(arguments: ["1", "true", "on", "On"])
func remoteSwitchReadsNativeOnRepresentations(_ value: String) {
    #expect(RemoteControlReading.environmentState(controls: [remoteSwitch(value: value)],
        selectedSessionIDs: [remoteSession], expectedSessionID: remoteSession) == true)
}

@Test(arguments: ["0", "false", "off", "Off"])
func remoteSwitchReadsNativeOffRepresentations(_ value: String) {
    #expect(RemoteControlReading.environmentState(controls: [remoteSwitch(value: value)],
        selectedSessionIDs: [remoteSession], expectedSessionID: remoteSession) == false)
}

@Test(arguments: [nil, "", "mixed", "2", "yes", "Remote Control is on"] as [String?])
func remoteSwitchDoesNotGuessAMissingOrUnrecognizedValue(_ value: String?) {
    #expect(RemoteControlReading.environmentState(controls: [remoteSwitch(value: value)],
        selectedSessionIDs: [remoteSession], expectedSessionID: remoteSession) == nil)
}

@Test func remoteSwitchRequiresExactlyOneNativeControl() {
    #expect(RemoteControlReading.environmentState(controls: [],
        selectedSessionIDs: [remoteSession], expectedSessionID: remoteSession) == nil)
    #expect(RemoteControlReading.environmentState(controls: [remoteSwitch(), remoteSwitch()],
        selectedSessionIDs: [remoteSession], expectedSessionID: remoteSession) == nil)
    #expect(RemoteControlReading.environmentState(controls: [remoteSwitch(), remoteSwitch(value: nil)],
        selectedSessionIDs: [remoteSession], expectedSessionID: remoteSession) == nil)
}

@Test func remoteSwitchCannotBeImpersonatedByChatTextOrOtherPanes() {
    for control in [remoteSwitch(role: "AXStaticText"), remoteSwitch(role: "AXButton"),
                    remoteSwitch(label: "Remote Control on"), remoteSwitch(scope: .other),
                    remoteSwitch(scope: .codeSettings)] {
        #expect(RemoteControlReading.environmentState(controls: [control],
            selectedSessionIDs: [remoteSession], expectedSessionID: remoteSession) == nil)
    }
}

private let invalidRemoteFrames: [String] = ["https://example.test/epitaxy/" + remoteSession,
    "https://claude.ai.example.test/epitaxy/" + remoteSession,
    "http://claude.ai/epitaxy/" + remoteSession,
    "https://claude.ai:1234/epitaxy/" + remoteSession,
    "https://user@claude.ai/epitaxy/" + remoteSession,
    "https://claude.ai/code/artifact/" + remoteSession,
    "https://claude.ai/epitaxy/" + remoteSession + "/preview",
    "file:///epitaxy/" + remoteSession]

@Test(arguments: invalidRemoteFrames)
func remoteSwitchRejectsUntrustedAndPreviewFrames(_ address: String) {
    #expect(RemoteControlReading.environmentState(controls: [remoteSwitch(frameURL: address)],
        selectedSessionIDs: [remoteSession], expectedSessionID: remoteSession) == nil)
}

@Test func remoteSwitchRequiresTheSameUnambiguousSelectedLocalSession() {
    let other = "local_c6c2eb84-08bc-4ec1-8d86-57f90cc3c41c"
    #expect(RemoteControlReading.environmentState(controls: [remoteSwitch()],
        selectedSessionIDs: [], expectedSessionID: remoteSession) == nil)
    #expect(RemoteControlReading.environmentState(controls: [remoteSwitch()],
        selectedSessionIDs: [remoteSession, other], expectedSessionID: remoteSession) == nil)
    #expect(RemoteControlReading.environmentState(controls: [remoteSwitch()],
        selectedSessionIDs: [remoteSession], expectedSessionID: other) == nil)
    #expect(RemoteControlReading.localSessionID(frameURL: "https://claude.ai/code/" + remoteSession) == remoteSession)
    #expect(RemoteControlReading.localSessionID(frameURL: "https://claude.ai/code/local_not-a-uuid") == nil)
}

@Test func remoteDefaultsRequireTheExactCodeSettingsSwitchAndContainer() {
    let address = "https://claude.ai/epitaxy#settings/claude-code"
    let control = remoteSwitch(label: "Connect new sessions to Remote Control", value: "off",
        frameURL: address, scope: .codeSettings)
    #expect(RemoteControlReading.settingsState(controls: [control]) == false)
    #expect(RemoteControlReading.settingsState(controls: [control, control]) == nil)
    #expect(RemoteControlReading.settingsState(controls: [remoteSwitch(
        label: "Let phone and claude.ai start sessions", frameURL: address, scope: .codeSettings)]) == nil)
    #expect(RemoteControlReading.settingsState(controls: [remoteSwitch(
        label: "Connect new sessions to Remote Control", frameURL: address, scope: .other)]) == nil)
    #expect(RemoteControlReading.settingsState(controls: [remoteSwitch(
        label: "Connect new sessions to Remote Control", frameURL: remoteURL, scope: .codeSettings)]) == nil)
}

@Test func remoteProfileRequiresAnExactUniqueUserDataDirectory() {
    let executable = "/Applications/Claude.app/Contents/MacOS/Claude"
    let expected = "/profiles/Second Account"
    let original = "/Users/example/Library/Application Support/Claude"
    #expect(RemoteControlReading.matchesProfile(arguments: [executable, "--user-data-dir=" + expected],
        expectedDirectory: expected, defaultDirectory: original, isDefault: false))
    #expect(RemoteControlReading.matchesProfile(arguments: [executable, "--user-data-dir", expected],
        expectedDirectory: expected, defaultDirectory: original, isDefault: false))
    for arguments in [[executable], [executable, "--user-data-dir=" + expected + "-other"],
                      [executable, "--user-data-dir=" + expected, "--user-data-dir=/other"],
                      [executable, "--user-data-dir"]] {
        #expect(!RemoteControlReading.matchesProfile(arguments: arguments,
            expectedDirectory: expected, defaultDirectory: original, isDefault: false))
    }
    #expect(RemoteControlReading.matchesProfile(arguments: [executable],
        expectedDirectory: original, defaultDirectory: original, isDefault: true))
    #expect(!RemoteControlReading.matchesProfile(arguments: [executable],
        expectedDirectory: expected, defaultDirectory: original, isDefault: true))
}
