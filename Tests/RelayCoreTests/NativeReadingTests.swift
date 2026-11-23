import Foundation
import Testing
@testable import RelayCore

private let session = "local_4daf38af-c01b-4b5d-83fa-df69d6d50f8b"

@Test(arguments: ["1", "true", "on", "On"])
func switchReadsNativeOnRepresentations(_ value: String) {
    #expect(NativeReading.switchValue(value) == true)
}

@Test(arguments: ["0", "false", "off", "Off"])
func switchReadsNativeOffRepresentations(_ value: String) {
    #expect(NativeReading.switchValue(value) == false)
}

@Test(arguments: [nil, "", "mixed", "2", "yes", "Remote Control is on"] as [String?])
func switchDoesNotGuessAMissingOrUnrecognizedValue(_ value: String?) {
    #expect(NativeReading.switchValue(value) == nil)
}

@Test func frameNamesItsLocalConversation() {
    #expect(NativeReading.localSessionID(frameURL: "https://claude.ai/epitaxy/" + session) == session)
    #expect(NativeReading.localSessionID(frameURL: "https://claude.ai/code/" + session) == session)
    #expect(NativeReading.localSessionID(frameURL: "https://claude.ai/code/local_not-a-uuid") == nil)
}

private let untrustedFrames: [String] = ["https://example.test/epitaxy/" + session,
    "https://claude.ai.example.test/epitaxy/" + session,
    "http://claude.ai/epitaxy/" + session,
    "https://claude.ai:1234/epitaxy/" + session,
    "https://user@claude.ai/epitaxy/" + session,
    "https://claude.ai/code/artifact/" + session,
    "https://claude.ai/epitaxy/" + session + "/preview",
    "file:///epitaxy/" + session]

@Test(arguments: untrustedFrames)
func untrustedAndPreviewFramesNameNoConversation(_ address: String) {
    #expect(NativeReading.localSessionID(frameURL: address) == nil)
}

@Test func profileRequiresAnExactUniqueUserDataDirectory() {
    let executable = "/Applications/Claude.app/Contents/MacOS/Claude"
    let expected = "/profiles/Second Account"
    let original = "/Users/example/Library/Application Support/Claude"
    #expect(NativeReading.matchesProfile(arguments: [executable, "--user-data-dir=" + expected],
        expectedDirectory: expected, defaultDirectory: original, isDefault: false))
    #expect(NativeReading.matchesProfile(arguments: [executable, "--user-data-dir", expected],
        expectedDirectory: expected, defaultDirectory: original, isDefault: false))
    for arguments in [[executable], [executable, "--user-data-dir=" + expected + "-other"],
                      [executable, "--user-data-dir=" + expected, "--user-data-dir=/other"],
                      [executable, "--user-data-dir"]] {
        #expect(!NativeReading.matchesProfile(arguments: arguments,
            expectedDirectory: expected, defaultDirectory: original, isDefault: false))
    }
    #expect(NativeReading.matchesProfile(arguments: [executable],
        expectedDirectory: original, defaultDirectory: original, isDefault: true))
    #expect(!NativeReading.matchesProfile(arguments: [executable],
        expectedDirectory: expected, defaultDirectory: original, isDefault: true))
}
