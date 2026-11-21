# Shared stdio tools

`Engine/tool_proxy.py` and `Engine/tool_worker.py` use Python 3.9+ and its standard library. Their immutable installed copies are invoked through:

```text
/usr/bin/python3 /immutable/integration/tool_proxy.py --root /private/Desktop --account ACCOUNT --server SERVER
```

It reads `state.json` and `shared-tools.json` at connection startup. The account must exist and its private configuration namespace must match. An explicit `CLAUDE_CONFIG_DIR` from either the launching CLI or the saved upstream environment cannot select another profile. Generic stdio connections load changes on reconnect. Browser workers also check the registry before new work while preserving their pinned upstream generation; cancellation and responses needed by already running work still flow.

The registry entry is `{definition: {type?: "stdio", command, args?: [], env?: {}}, enabled: true, coordination: "browser" | "serial" | "parallel"}`. Additional manifest fields are ignored. Definitions and environment values never appear in diagnostics; upstream stderr is discarded. Valid JSON-RPC errors and tool results remain part of the MCP protocol and pass through.

`serial` and `browser` coordinate `tools/call` across processes and accounts using `tools/locks/SERVER.lock`. Notifications and other methods continue flowing while a call waits. A lock lasts until that call's response, error, or upstream termination. `parallel` forwards calls concurrently. All policies preserve caller IDs, resources, prompts, server initiated requests, and arbitrary tool arguments. The proxy does not edit JavaScript.

A queued cancellation removes the request without executing it. A working cancellation is sent upstream; if it remains unanswered after two seconds, its owning process stops that upstream process group before unlocking and ends that MCP connection. With `browser`, idle client EOF or SDK termination detaches the frontend and preserves its durable backend. Disconnect during active work cancels that client's requests; its call lock remains held until completion or bounded cancellation cleanup. Upstream EOF, invalid output, and upstream crashes end that worker and release its locks. Other conversation workers remain alive. Services that continue remote work after disconnection require an additional lifecycle adapter for execution-level exclusion.

## Durable browser connection

The installed Aside CLI's bundled `runMcp` code explicitly handles stdin EOF, transport close, SIGTERM, SIGINT and SIGHUP by calling `closeReplSession`, which calls `trpcClient.cli.replClose`. Its default idle release also closes that session after 30 minutes. Keeping tab IDs while terminating this MCP child therefore loses live tab contents. The durable worker owns that child independently of the Claude SDK, and sets `ASIDE_MCP_REPL_IDLE_TIMEOUT_MS=0` only when the configured executable is Aside. It never changes a global provider setting.

Aside's browser service can also lose its REPL while the MCP child and Relay worker remain alive. Its client returns the exact tool error `REPL session not found`, clears the obsolete REPL ID, and establishes a fresh REPL on the next call. Relay records this observed loss as `upstreamSessionResets` in the worker metadata and browser-context result. It preserves remembered tab claims for verification, reports that JavaScript state may be gone, and never replays the failed JavaScript. The agent verifies remembered IDs with `listBrowserTabs()` and rebuilds handles before continuing. Normal page output, code errors prefixed with `Error:`, and other providers do not trigger this adapter.

One worker owns one upstream connection and one verified conversation UUID. Other conversations receive separate children and JavaScript globals. A new SDK authenticates locally through its actual PID/start time and verified session ancestry. That evidence is checked again for every new request and immediately before a queued tool call dispatches. Missing or rebound runtime evidence rejects new work and never reassigns the worker. Its initialization is replayed from the same upstream negotiation; a different protocol/capability set is rejected. Concurrent same-conversation clients receive correctly routed requests and responses, with private internal request IDs restored to their original types and values at each frontend. Server initiated requests route to the responsible client, and disconnect produces a protocol error to the upstream requestor.

A provisional connection gets its own worker. When verified ancestry becomes available, its existing worker and tab claims are bound once to that UUID. If a destination SDK prewarmed an unused MCP connection before its runtime record appeared, that empty backend may bridge to the conversation's existing worker. A provisional backend with tool state or owned tabs cannot replace an existing verified backend; both are preserved and the conflict is reported. A verified worker never changes UUID.

Worker metadata is under `tools/workers/SERVER`, with private 0700 directories and 0600 files. Unix sockets live under `/tmp/relay-UID-ROOT_HASH` with the same permissions, keeping paths below macOS's `sockaddr_un` limit. Handshakes verify root/UID binding, exact worker PID/start, context, IPC version, and the hash of the upstream definition. No TCP listener, copied authentication store, tool result, page content, URL, or JavaScript state is persisted. Compatible immutable helper directory updates reconnect to the old worker; they do not create a second REPL. Upstream definition changes are rejected for a live conversation's pinned generation, preserving its worker and tabs until explicit release or a future migration adapter. New conversations can use the new definition.

There are at most 32 live workers per tool, 8 clients per worker, 256 pending requests per direction, and bounded transport buffers. Capacity fails closed; existing useful workers and tabs are never evicted. A fully unused worker can expire after 60 seconds only when it has no attached client, no owned tab IDs, and has never dispatched an upstream tool call. Used workers and their browser state never expire automatically. Stale private metadata and socket files can be pruned after their exact process has exited; PID reuse never authorizes a signal. A backend crash is reported on reconnect so the model verifies remembered tabs instead of claiming that content survived.

Administration uses the immutable helper and the same private root:

```text
python3 -B /immutable/integration/tool_worker.py --root /private/Desktop --status
python3 -B /immutable/integration/tool_worker.py --root /private/Desktop --server aside --release-worker WORKER_ID
```

Release requires no attached clients or pending work and refuses owned tabs. An explicit `--discard-owned-tabs` also releases its claims and closes that worker's browser session. `--release-all` has the same checks across that root. Cleanup waits for verified exit and never sends signals to a PID read from metadata. These commands are a manual cleanup seam, not an automatic account-switch action.

Future persistent tools can reuse the private worker/IPC lifetime, configuration-generation pinning, and request engine. They require an explicit lifecycle adapter for initialization replay compatibility, session resource cleanup, and any remote asynchronous work. Generic `serial`/`parallel` servers retain their existing connection lifetimes.

Coordinated policies support synchronous `tools/call` only. They remove the server's task capability, mark optional task execution forbidden, omit tools requiring tasks, and reject task-augmented calls before dispatch with a fixed error requiring `parallel` or a future task lifecycle adapter. `parallel` preserves task capabilities, descriptors, calls, and `tasks/*` methods. These fields follow the [MCP task specification](https://modelcontextprotocol.io/specification/2025-11-25/basic/utilities/tasks).

The transport uses one event loop with bounded lines (16 MiB), queued bytes (64 MiB per direction), and pending requests (256 per direction). No worker threads write JSON to stdout. Oversized or invalid upstream messages close the connection with fixed diagnostic text.

## Browser ownership

The `browser` policy adds two tools. `relay_browser_context` returns the current conversation's owned `targetIds` and `portable`. `relay_browser_tabs` accepts `{action: "remember" | "release", targetIds: [string]}`. Remember is an explicit ownership declaration; Relay does not inspect, create, navigate, attach, or close any browser tab. Release removes only the calling context's claims. Another live conversation's claims cannot be taken, and a failed multi-tab claim makes no partial changes.

Portable identity comes only from a UUID session record under the selected account's `configDir/sessions`, with a PID in the proxy's ancestor chain and a process start time matching `ps`. The nearest unambiguous matching ancestor supplies the session UUID. An environment session ID, Relay's workspace selection, and the frontmost Claude window do not supply identity. Without verified runtime provenance, a random connection context is used and reported as nonportable. Each browser context operation retries verification until a session is established, allowing a runtime record written after MCP startup to upgrade the connection. Upgrade atomically moves that connection's existing tab claims into the verified session while preserving other owners. Once verified, the connection never changes to another session UUID.

`tools/browser/SERVER.json` contains only tab IDs and claim metadata: session or connection UUID, portability, and process IDs/start times for liveness. The durable worker's PID/start is an ownership lease, so a disconnected SDK does not make its still-open tabs reclaimable by another conversation. A stable session can recover its IDs and reconnect to its existing backend through another account. Claims of a different inactive context may be explicitly reclaimed. PID reuse does not preserve ownership. Browser data, URLs, tokens, page contents, and REPL variables are not copied into this file.

The browser REPL description directs the model to read its context before browsing, create its own tabs, obtain only those new tabs' target IDs using `listBrowserTabs`, and remember them. After handoff it must re-read context and check or reattach its IDs with `attachBrowserTab(targetId)`. JavaScript state may survive in that conversation's worker, but handles must be checked before reuse. Existing user tabs must not be claimed or navigated.

Focused verification:

```sh
PYTHONDONTWRITEBYTECODE=1 /usr/bin/python3 -B -m unittest discover -s Tests -p test_tool_proxy.py -v
PYTHONDONTWRITEBYTECODE=1 /usr/bin/python3 -B -m unittest discover -s Tests -p test_tool_worker.py -v
```
