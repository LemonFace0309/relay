import Foundation
import Testing
@testable import RelayHostKit

private let base = URL(string: "https://charless-mac-mini-m6.tailnet.ts.net")!

private let planJSON = #"{"id": "b", "label": "work", "priority": 1, "current": false, "signedIn": true, "emailMasked": null, "subscription": "max", "status": "ok", "loginExpiresAt": null, "usage": null}"#

@Test func everyRouteSendsItsMethodPathBodyAndToken() async throws {
    let transport = MockTransport()
    await transport.on("GET /v1/state") { _, _ in
        (200, #"{"plans": [], "folders": [], "claude": null, "lastSeq": 0, "host": null}"#)
    }
    await transport.on("POST /v1/transfer") { _, _ in (202, #"{"transfer": {"id": "t1", "target": "b", "phase": "started"}}"#) }
    await transport.on("POST /v1/plans") { _, _ in (201, "{\"plan\": \(planJSON), \"signin\": {\"url\": \"https://claude.ai/oauth\"}}") }
    await transport.on("POST /v1/plans/b/code") { _, _ in (200, "{\"plan\": \(planJSON)}") }
    await transport.on("GET /v1/projects") { _, _ in (200, #"{"root": "/Users/charles/Developer", "projects": []}"#) }
    await transport.on("GET /v1/doctor") { _, _ in (200, #"{"checks": []}"#) }
    let client = APIClient(baseURL: base, token: "device-token", transport: transport)

    _ = try await client.state()
    let transfer = try await client.transfer(to: "b")
    let signIn = try await client.addPlan(label: "work")
    _ = try await client.submitSignInCode("abc123", plan: "b")
    _ = try await client.projects()
    _ = try await client.doctor()

    #expect(transfer.target == "b")
    #expect(signIn.signin.url == "https://claude.ai/oauth")

    let requests = await transport.requests
    #expect(requests.allSatisfy { $0.value(forHTTPHeaderField: "Authorization") == "Bearer device-token" })
    #expect(requests.allSatisfy { $0.url?.host() == "charless-mac-mini-m6.tailnet.ts.net" })

    // Bodies follow the contract.
    #expect(await transport.requests(to: "POST /v1/transfer").map(body(of:)) == [["plan": .string("b")]])
    #expect(await transport.requests(to: "POST /v1/plans").map(body(of:)) == [["label": .string("work")]])  // the mini picks the ID
    #expect(await transport.requests(to: "POST /v1/plans/b/code").map(body(of:)) == [["code": .string("abc123")]])
}

@Test func signingInAgainStartsTheSameSignInByItsID() async throws {
    let transport = MockTransport()
    await transport.on("POST /v1/plans") { _, _ in (201, "{\"plan\": \(planJSON), \"signin\": {\"url\": \"https://claude.ai/oauth\"}}") }
    let client = APIClient(baseURL: base, token: "device-token", transport: transport)

    let again = try await client.signIn(plan: "b", label: "work")

    #expect(again.plan.id == "b")
    #expect(again.signin.url == "https://claude.ai/oauth")
    // The host keeps the plan it has under that ID and starts its sign-in again (Host/api.py add_plan).
    let post = try #require(await transport.requests(to: "POST /v1/plans").first)
    #expect(body(of: post) == ["id": .string("b"), "label": .string("work")])
    #expect(post.timeoutInterval >= 90)
}

@Test func errorsComeBackTyped() async throws {
    let transport = MockTransport()
    await transport.on("GET /v1/state") { _, _ in (401, #"{"error": "unauthorized"}"#) }
    await transport.on("POST /v1/transfer") { _, _ in (409, #"{"error": "Plan B is signed out."}"#) }
    await transport.on("GET /v1/doctor") { _, _ in (500, #"{"error": "The database is locked."}"#) }
    await transport.on("GET /v1/projects") { _, _ in (200, "not json") }
    let client = APIClient(baseURL: base, token: "wrong", transport: transport)

    await #expect(throws: APIError.unauthorized) { try await client.state() }
    await #expect(throws: APIError.conflict("Plan B is signed out.")) { try await client.transfer(to: "b") }
    await #expect(throws: APIError.http(status: 500, message: "The database is locked.")) { try await client.doctor() }
    await #expect(throws: APIError.self) { try await client.projects() }
}

@Test func theEventsRequestResumesWithTheLastEventID() {
    let client = APIClient(baseURL: URL(string: "http://127.0.0.1:7788/")!, token: "t")
    let resumed = client.eventsRequest(lastEventID: "42")
    #expect(resumed.url?.absoluteString == "http://127.0.0.1:7788/v1/events")
    #expect(resumed.value(forHTTPHeaderField: "Last-Event-ID") == "42")
    #expect(resumed.value(forHTTPHeaderField: "Accept") == "text/event-stream")
    #expect(client.eventsRequest(lastEventID: nil).value(forHTTPHeaderField: "Last-Event-ID") == nil)
    #expect(client.eventsRequest(lastEventID: "").value(forHTTPHeaderField: "Last-Event-ID") == nil)
}

@Test func hostAddressesAreNormalised() {
    #expect(APIClient.hostURL(from: " https://charless-mac-mini-m6.tailnet.ts.net/ ")?.absoluteString == "https://charless-mac-mini-m6.tailnet.ts.net")
    #expect(APIClient.hostURL(from: "http://127.0.0.1:7788")?.absoluteString == "http://127.0.0.1:7788")
    #expect(APIClient.hostURL(from: "charless-mac-mini-m6.tailnet.ts.net")?.absoluteString == "https://charless-mac-mini-m6.tailnet.ts.net")
    #expect(APIClient.hostURL(from: "ftp://example.com") == nil)
    #expect(APIClient.hostURL(from: "") == nil)
}

@Test func foldersAreAddedWithTheirPathAndRemovedByName() async throws {
    let transport = MockTransport()
    let folder = #"{"name": "relay", "path": "/Users/charles/Developer/relay", "spawn": "worktree", "state": "starting", "url": null, "detail": null}"#
    await transport.on("POST /v1/folders") { _, _ in (201, "{\"folder\": \(folder)}") }
    await transport.on("DELETE /v1/folders/relay") { _, _ in (200, "{}") }
    let client = APIClient(baseURL: base, token: "device-token", transport: transport)

    let added = try await client.addFolder(path: "/Users/charles/Developer/relay", spawn: "worktree")
    try await client.removeFolder(name: "relay")

    #expect(added.name == "relay")
    #expect(added.state == "starting")
    let post = try #require(await transport.requests(to: "POST /v1/folders").first)
    #expect(body(of: post)["path"]?.stringValue == "/Users/charles/Developer/relay")
    #expect(body(of: post)["spawn"]?.stringValue == "worktree")
    let delete = try #require(await transport.requests(to: "DELETE /v1/folders/relay").first)
    #expect(delete.value(forHTTPHeaderField: "Authorization") == "Bearer device-token")
}

@Test func aFolderIsRemovedByItsNameWhateverLettersItHas() async throws {
    let transport = MockTransport()
    let names = ["My App", "café", "a+b"]
    for name in names { await transport.on("DELETE /v1/folders/\(name)") { _, _ in (200, "{}") } }
    let client = APIClient(baseURL: base, token: "device-token", transport: transport)

    for name in names { try await client.removeFolder(name: name) }

    // The host reads the name back from the path: Tests/test_host_api.py removes folders by these same paths.
    let requests = await transport.requests
    #expect(requests.map { $0.url?.path(percentEncoded: true) } == ["/v1/folders/My%20App", "/v1/folders/caf%C3%A9",
                                                                    "/v1/folders/a+b"])
    // Removing a folder waits for its server, which gives a busy chat 30 s, and more: up to about 55 s in all.
    #expect(requests.allSatisfy { $0.timeoutInterval >= 75 })
}
