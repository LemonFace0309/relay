import Foundation
import Testing
@testable import RelayHostKit

private let base = URL(string: "https://charless-mac-mini-m6.tailnet.ts.net")!

private let planJSON = #"{"id": "b", "label": "work", "priority": 1, "current": false, "signedIn": true, "emailMasked": null, "subscription": "max", "status": "ok", "loginExpiresAt": null, "usage": null}"#
private let sessionJSON = #"{"id": "s1", "plan": "a", "cwd": "/Users/charles/Developer/relay", "project": "relay", "title": null, "state": "starting", "created": 1764020000.0, "updated": 1764020000.0, "model": null, "permissionMode": null}"#

@Test func everyRouteSendsItsMethodPathBodyAndToken() async throws {
    let transport = MockTransport()
    await transport.on("GET /v1/state") { _, _ in
        (200, #"{"plans": [], "sessions": [], "requests": [], "settings": {"autoTransfer": true}, "lastSeq": 0, "host": null}"#)
    }
    await transport.on("GET /v1/sessions/s1/timeline") { _, _ in (200, #"{"events": [], "more": true}"#) }
    await transport.on("POST /v1/sessions") { _, _ in (201, "{\"session\": \(sessionJSON)}") }
    await transport.on("POST /v1/sessions/s1/prompts") { request, _ in
        (202, "{\"id\": \"\(body(of: request)["id"]?.stringValue ?? "")\", \"status\": \"queued\"}")
    }
    await transport.on("POST /v1/sessions/s1/interrupt") { _, _ in (202, "{}") }
    await transport.on("GET /v1/sessions/s1/terminal") { _, _ in (200, #"{"text": "> "}"#) }
    await transport.on("POST /v1/transfer") { _, _ in (202, #"{"transfer": {"id": "t1", "target": "b", "phase": "started"}}"#) }
    await transport.on("POST /v1/requests/s1-toolu_01") { _, _ in (200, #"{"id": "s1-toolu_01", "status": "answered"}"#) }
    await transport.on("POST /v1/plans") { _, _ in (201, "{\"plan\": \(planJSON), \"signin\": {\"url\": \"https://claude.ai/oauth\"}}") }
    await transport.on("POST /v1/plans/b/code") { _, _ in (200, "{\"plan\": \(planJSON)}") }
    await transport.on("GET /v1/projects") { _, _ in (200, #"{"root": "/Users/charles/Developer", "projects": []}"#) }
    await transport.on("GET /v1/doctor") { _, _ in (200, #"{"checks": []}"#) }
    let client = APIClient(baseURL: base, token: "device-token", transport: transport)
    let promptID = UUID(uuidString: "0F8FAD5B-D9CB-469F-A165-70867728950E")!

    _ = try await client.state()
    let page = try await client.timeline(session: "s1", before: 43, limit: 200)
    let session = try await client.createSession(cwd: "/Users/charles/Developer/relay")
    let receipt = try await client.sendPrompt(id: promptID, text: "Fix the coupon bug", session: "s1")
    try await client.interrupt(session: "s1")
    let terminal = try await client.terminal(session: "s1")
    let transfer = try await client.transfer(to: "b")
    _ = try await client.answer(request: "s1-toolu_01", with: .allow)
    _ = try await client.answer(request: "s1-toolu_01", with: .deny(message: "Not on main"))
    _ = try await client.answer(request: "s1-toolu_01", with: .answers(["Red", "Blue, Green"]))
    let signIn = try await client.addPlan(label: "work")
    _ = try await client.submitSignInCode("abc123", plan: "b")
    _ = try await client.projects()
    _ = try await client.doctor()

    #expect(page.more)
    #expect(session.id == "s1")
    #expect(receipt == PromptReceipt(id: "0f8fad5b-d9cb-469f-a165-70867728950e", status: .queued))
    #expect(terminal == "> ")
    #expect(transfer.target == "b")
    #expect(signIn.signin.url == "https://claude.ai/oauth")

    let requests = await transport.requests
    #expect(requests.allSatisfy { $0.value(forHTTPHeaderField: "Authorization") == "Bearer device-token" })
    #expect(requests.allSatisfy { $0.url?.host() == "charless-mac-mini-m6.tailnet.ts.net" })

    let timeline = try #require(requests.first { $0.url?.path == "/v1/sessions/s1/timeline" })
    let query = URLComponents(url: try #require(timeline.url), resolvingAgainstBaseURL: false)?.queryItems ?? []
    #expect(query.contains(URLQueryItem(name: "before", value: "43")))
    #expect(query.contains(URLQueryItem(name: "limit", value: "200")))

    // Bodies follow the contract, nulls included.
    let created = try #require(await transport.requests(to: "POST /v1/sessions").first)
    #expect(body(of: created) == ["cwd": .string("/Users/charles/Developer/relay"), "plan": .null, "model": .null, "permissionMode": .null])
    let prompt = try #require(await transport.requests(to: "POST /v1/sessions/s1/prompts").first)
    #expect(body(of: prompt) == ["id": .string("0f8fad5b-d9cb-469f-a165-70867728950e"), "text": .string("Fix the coupon bug")])
    let answers = await transport.requests(to: "POST /v1/requests/s1-toolu_01").map(body(of:))
    #expect(answers == [
        ["behavior": .string("allow")],
        ["behavior": .string("deny"), "message": .string("Not on main")],
        ["answers": .array([.string("Red"), .string("Blue, Green")])]
    ])
    #expect(await transport.requests(to: "POST /v1/transfer").map(body(of:)) == [["plan": .string("b")]])
    #expect(await transport.requests(to: "POST /v1/plans").map(body(of:)) == [["label": .string("work")]])  // the mini picks the ID
    #expect(await transport.requests(to: "POST /v1/plans/b/code").map(body(of:)) == [["code": .string("abc123")]])
    #expect(await transport.requests(to: "POST /v1/sessions/s1/interrupt").map(body(of:)) == [[:]])
}

@Test func errorsComeBackTyped() async throws {
    let transport = MockTransport()
    await transport.on("GET /v1/state") { _, _ in (401, #"{"error": "unauthorized"}"#) }
    await transport.on("POST /v1/requests/r1") { _, _ in (409, #"{"error": "This request isn't open."}"#) }
    await transport.on("GET /v1/doctor") { _, _ in (500, #"{"error": "The database is locked."}"#) }
    await transport.on("GET /v1/projects") { _, _ in (200, "not json") }
    let client = APIClient(baseURL: base, token: "wrong", transport: transport)

    await #expect(throws: APIError.unauthorized) { try await client.state() }
    await #expect(throws: APIError.conflict("This request isn't open.")) { try await client.answer(request: "r1", with: .allow) }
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
