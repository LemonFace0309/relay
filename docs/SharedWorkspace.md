# Shared tools and native remote access

Relay keeps account identity private and shares the local workspace around it. A third,
fourth, or fifth account follows the same provisioning path as the second account.

## Durable state and live processes

Project files, saved Code transcripts, file history, project and agent memory,
instructions, skills, rules, commands and portable settings use common local roots.
Each account retains its own native app data, Claude authentication, OAuth caches,
running SDK processes, scheduled jobs and Remote Control connection.

Live browser work uses a separate conversation worker, so Claude's idle engine can
close without closing that conversation's Aside REPL or tabs. Shell processes,
remote leases and account-bound artifact workers cannot be transferred as files.
Relay reconnects supported tools and waits for active work before moving a session.

## Tool registry

`Desktop/shared-tools.json` is the private, versioned source for shared MCP definitions.
It stores tool definitions and coordination policy, plus the hash last applied to
each profile. The default policy allows independent clients. A local tool can opt
into serialized calls; Aside also gets conversation-specific browser tab context.
HTTP, SSE and WebSocket tools keep their native transports and OAuth behavior.

The explicit Sync action imports user-scope MCP definitions from the original Claude
profile chosen in Settings. Only `mcpServers` entries are shared. Relay uses the empty
directory lock protocol inspected in Claude Code 2.1.319: atomic `mkdir` of
`<config>.lock`, a 10-second stale threshold, a 5-second heartbeat, and `rmdir` release.
It rereads fresh state while locked, checks the expected entry, backs up that private
state, changes only the requested entry, and atomically replaces the file. It never
replaces `.claude.json` with another account's file or invokes native MCP removal,
which also clears provider OAuth stores. Legacy config selection is honored.

Unchanged managed entries receive registry updates. Independent edits report a
conflict and stay intact. A deleted managed entry becomes an opt-out and is not
silently restored. Disabling a shared tool removes only an unchanged managed entry.
Repeated synchronization does not restart servers or rewrite unchanged definitions.
Future accounts inherit the registry during account creation. New tool definitions
use this path without adding another account-specific code branch.

Tool configuration and resource lifetime are separate concerns:

| Scope | Owner and extension point |
| --- | --- |
| Workspace | Registry definitions, shared files and local memory |
| Account | Official Claude sign-in, provider OAuth and Remote Control links |
| Conversation | Browser worker keyed by verified CLI UUID and server, independent of account count |
| Connection | Ordinary MCP transports and ephemeral request/response state |

`parallel` and `serial` tools keep their ordinary upstream connection lifetime.
The `browser` policy uses the persistent worker lifecycle and conversation tab
ownership. A future tool with live portable resources can add a lifecycle adapter
behind the same local worker protocol; it need not add account-specific routing.
Account-bound authentication and remote services still need explicit adapters.

Provider OAuth authorization remains per account. Configuration installed does not
mean authenticated or connected. Project-scoped definitions can override user tools
according to Claude's normal precedence; Relay does not rewrite repositories.

## Aside

Aside is one local browser shared by all profiles, pinned to the same local Aside
account. A content-addressed stdio proxy survives Relay app updates. It serializes
browser tool calls across clients and exposes tools for remembering a conversation's
tab target IDs. Verified SDK ancestry identifies the conversation; foreground window
selection is never used as tool provenance. A private local worker keeps each
conversation's Aside connection alive across account changes. It is separate from
other conversations' REPLs. A resumed client rechecks its owned tab IDs and reattaches
when needed. Existing page contents and the worker's JavaScript state remain in Aside.

Sessions with unverifiable provenance get isolated temporary context rather than
being assigned to whichever conversation happens to be visible. Tab ownership is a
coordination contract for agents; it is not a browser security sandbox.

## Remote Control

Use Claude's own phone app and switch to the Claude account that owns the session.
The local machine and its tools continue to do the work. Each profile has its own
native Remote Control connection; no Relay phone app or public Relay server exists.
Auto-connect is a default for future eligible sessions, not proof of an active
connection. Relay preflights idle work, disconnects the verified source switch,
requires a fresh off reading before retirement, then reconnects the destination.
Failure attempts to restore the source link. Historical bridge IDs are not
liveness evidence. See [RemoteControl.md](RemoteControl.md).

## Launcher

Claude Workspace is a resident application target for Launch Palette. Its warm path
reads the small workspace and ownership records, validates the exact running profile,
then activates that PID. History scans, tool provisioning, AX observation and Python
startup do not block a normal warm activation. Missing, ambiguous or changing state
falls back to Relay's full resolver. A focus action never submits a prompt.

## Sources

- [Claude MCP configuration and scopes](https://code.claude.com/docs/en/mcp)
- [Claude Remote Control](https://code.claude.com/docs/en/remote-control)
- [Aside CLI and MCP](https://docs.aside.com/help/developers.md)
