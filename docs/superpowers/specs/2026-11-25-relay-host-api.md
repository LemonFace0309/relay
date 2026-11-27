# Relay Host API v1: the contract

Relay Host (`Host/api.py`) serves this API and Relay for Mac (`Sources/RelayHostKit`) uses it. Both follow this file exactly. Design section 4.4 explains why it is shaped this way.

## Transport

- The host listens on `127.0.0.1:7788`. On the mini, `tailscale serve` publishes it to the tailnet as `https://<mini>.<tailnet>.ts.net`.
- Every request needs `Authorization: Bearer <token>`. Tokens come from `python3 -m Host pair <device>` and are stored hashed. A missing or wrong token gets `401 {"error": "unauthorized"}`.
- Request and response bodies are JSON (UTF-8). An error is `{"error": "<plain sentence>"}` with a 4xx or 5xx status.
- Times are Unix seconds as numbers. Fields that may be missing are `null`, never absent.
- `/v1` only grows. Clients ignore fields and event types they don't know. The one exception: on 26 November 2026 the automatic move at a usage limit was removed on request, with its `settings` in the state and `POST /v1/settings`. Moving plans is always done by hand. A plan that runs out is still marked `limited`.

## Objects

**Plan**
```json
{"id": "a", "label": "charles.liu0309", "priority": 0, "current": true,
 "signedIn": true, "emailMasked": "ch•••@gmail.com", "subscription": "max",
 "status": "ok", "loginExpiresAt": 1766000000,
 "usage": {"fiveHour": {"usedPercentage": 12.0, "resetsAt": 1764030000},
           "sevenDay": {"usedPercentage": 78.0, "resetsAt": 1764290000},
           "observedAt": 1764020000.5}}
```
- `status` is one of `ok`, `limited` (a window at 100% that hasn't reset), `signed_out` or `cooling` (for 2 minutes after a failed transfer).
- `usage`, `fiveHour` and `sevenDay` may each be `null`, which means unknown, not 0.

**Session**
```json
{"id": "7f3c9a1e-…", "plan": "a", "cwd": "/Users/charles/Developer/gleam", "project": "gleam",
 "title": "Fix the lesson list", "state": "idle", "created": 1764020000.0, "updated": 1764020100.0,
 "model": "opus", "permissionMode": "default", "scheduledTask": null, "archived": false}
```
- `state` is one of `starting`, `idle`, `running`, `needs_you`, `stopped`, `error` or `parked`. `parked` means saved with no program running, and the next prompt starts it.
- `project` is the folder the session belongs to, as Claude's sidebar groups it: the last component of `cwd`, except that a worktree belongs to the project it was made from (`…/gleam/.claude/worktrees/brave-curie` is `gleam`), and a session in one of the Claude app's scratch folders belongs to none (`null`).
- `title` is `null` until the session has a name: the Claude app's, else Claude Code's, else the first line of the first prompt, cut at 60 characters with "…".
- `scheduledTask` is the ID of the scheduled task this conversation ran for (`"nightly-reposts"`), or `null`.
- `archived` is `true` once the session is archived in the Claude app. Archived sessions are left out of `/v1/state`; a `session.updated` saying `archived: true` means take it out of the list.
- Sessions include every conversation in the mini's Claude home that Relay didn't start, under any account or in any app. Relay lists one once its record has gone two minutes unchanged, as `parked` under the current plan. Where the Claude app keeps a record of its own for it (`~/Library/Application Support/Claude/claude-code-sessions`), Relay takes the app's title, scheduled task, archive state and a worktree's project from it, and follows later changes there within a minute. The next prompt resumes it with `claude --resume`. Relay won't resume one another Claude on the mini still has open: the session gets a `notice` saying so, and the prompt waits until it's closed there. Transfers leave such a conversation alone until Relay has run it.

**Request** (something waiting on you)
```json
{"id": "7f3c9a1e-toolu_01AB", "session": "7f3c9a1e-…", "kind": "permission", "tool": "Bash",
 "input": {"command": "npm test"}, "status": "open", "opened": 1764020050.0}
```
- `kind` is one of `permission`, `question` (AskUserQuestion) or `plan` (ExitPlanMode).
- For a `question`, `input` is Claude Code's own, with `questions: [{question, options: [{label, description}], multiSelect}]`.
- For a `plan`, `input.plan` holds the plan's markdown.
- `status` is one of `open`, `answered` or `expired`. `expired` means the hold ran out and Claude's own dialog is showing in the terminal.

**Event**
```json
{"seq": 43, "t": 1764020050.2, "session": "7f3c9a1e-…", "type": "tool.started", "data": {…}}
```
`session` is `null` for host-wide events.

## Event types and their `data`

| type | data |
|---|---|
| `session.created` | `{"session": Session}` |
| `session.updated` | `{"session": Session}`, the session as it is now, after its title, folder, task, archive state, plan, model or permission mode changed |
| `session.state` | `{"state": "running", "error": null}`; `error` is StopFailure's type, e.g. `"rate_limit"` |
| `session.moved` | `{"from": "a", "to": "b", "reason": "transfer"}`; `reason` is always `transfer` |
| `message.user` | `{"text": "…", "promptId": "uuid or null"}` |
| `message.assistant` | `{"text": "…"}`, Claude's final reply for the turn |
| `tool.started` | `{"toolUseId": "toolu_…", "tool": "Bash", "summary": "npm test"}` |
| `tool.finished` | `{"toolUseId": "toolu_…", "tool": "Bash", "ok": true, "error": null}` |
| `request.opened` | `{"request": Request}` |
| `request.answered` | `{"id": "…", "behavior": "allow", "answers": null}` |
| `prompt.status` | `{"id": "uuid", "status": "queued"}`; `status` is `queued`, `sent`, `delivered` or `failed` |
| `folder.state` | `{"folder": Folder}`, the folder as it is now, whenever its server's state, link or detail changes |
| `claude.status` | `{"claude": Claude}`, as in the state, whenever any of it changes: a pin, or a look for a newer release (`checkedAt` moves with each) |
| `plan.usage` | `{"plan": "a", "usage": {…as in Plan…}}` |
| `plan.status` | `{"plan": Plan}` |
| `transfer` | `{"id": "…", "target": "b", "phase": "started", "reason": "button", "relaunch": false}`; `phase` is `started`, `done` or `failed`. `reason` is `button` for a move. `relaunch` is `true` when nothing moves and everything restarts on the current plan (the `target`): `reason` is then `update`, so that a new Claude Code release takes over (or one chosen by hand), or `settings`, so that a changed `rc-settings.json` does (each server keeps the file's hash from its start and starts no chat once it differs) |
| `notice` | `{"text": "Moved to Plan B · A resets 3:40 PM", "level": "info"}`, or "Restarted Claude Code on Plan A" after a restart for an update ("… for a settings change" after one for `rc-settings.json`); `level` is `info` or `warn` |

The `summary` in `tool.started` comes from the tool's input:
- `Bash`: `command`, first line, at most 120 characters.
- `Read`, `Write`, `Edit`, `MultiEdit` and `NotebookEdit`: the file path.
- `Glob` and `Grep`: `pattern`.
- `WebFetch`: `url`.
- Other tools: an empty string.

## Folders

Relay runs one Remote Control server for each folder it serves, under the current plan. A `Folder` is `{"name": "relay", "path": "/Users/charles/Developer/relay", "spawn": "same-dir", "state": "serving", "url": "https://claude.ai/code?environment=…", "detail": ""}`. `name` is the folder's last component and identifies it. `state` is `starting`, `serving`, `blocked` (the Claude app or another terminal already serves it; `detail` says what to turn off, and Relay tries again every 5 minutes), `error` (`detail` says why, and Relay starts it again with a growing delay) or `stopped`. `url` is the link that opens the folder in Claude, and is null until the server is `serving`. A chat one of these servers starts appears as a session like any other.

## Claude Code

Relay launches its own copy of Claude Code, pinned in the mini's `host/claude/<version>/claude`, and moves to a newer release only once it passes Relay's release test there. Every six hours Relay looks for Claude's latest release. A release newer than the one in use is tried with the test on the current plan (a server, a chat, a move to another plan, and `/usage`). One that passes is pinned at once, so every launch uses it from then on, and the servers and chat windows already running start again on it once no reply is under way, or after 30 minutes whatever runs (a `transfer` with `reason` `update`). Relay never goes back to an older release on its own; `python3 -m Host claude use <version>` does, by hand, and the release it goes back from is then held until Charles goes forward to it the same way.

`Claude` is `{"version": "2.1.332", "candidate": "2.1.340", "checkedAt": 1764020000.0, "result": "failed", "step": "chat", "detail": "The chat didn't reply within 60 seconds."}`.
- `version` is the Claude Code every launch uses, or `null` before Relay has pinned one.
- `checkedAt` is when Relay last looked for a newer release, or `null` before it first looked. There's no look while the current plan has no room for the test; one comes once it has.
- `result` says how that look went, and is `null` before the first:
  - `current`: there's no release newer than `version`. `candidate`, `step` and `detail` are `null`.
  - `passed`: `candidate` passed every step, and `detail` says which ran ("The server, chat, move and usage steps passed."). It was pinned, so it's `version` now. Going back from it by hand makes the status `held` at once.
  - `failed`: `candidate` didn't pass `step`, which is `server`, `chat`, `move` or `usage`, and `detail` says what didn't happen there. Relay stays on `version`. Every later look gives `candidate` the same verdict, without testing it again, until a newer release is out. Only `python3 -m Host claude check`, by hand, tries it again.
  - `held`: Charles went back from `candidate` by hand, to `version`, and the status says so as soon as he does. Every later look gives it this verdict, without testing it, until a newer release is out or he goes forward to it by hand. `detail` says so ("You went back from it by hand, so Relay waits for a newer release."). A by-hand `python3 -m Host claude check` tests it again, and pins it if it passes.
  - `error`: Relay couldn't check. `step` is `null` and `detail` says why: Relay couldn't reach the release server, download `candidate` (which is `null` when the look itself failed), or run the test itself, or there's another plan and none had room for the test's move step: limited, signed out or past its sign-in. Then `detail` names each plan and what Charles can do ("Relay tests each new Claude Code with a move to another plan. Sign in to Plan B again, and the next look tests 2.1.340."). With one plan alone there's no move to test. That says nothing of the release. Relay tries again 30 minutes later, up to 3 times in a row, then with the next look.
- `detail` is plain English, for the panel to show as it is.

## Routes

| Method and path | Body | Response |
|---|---|---|
| `GET /v1/state` | | `{"plans": [Plan], "sessions": [Session], "requests": [Request], "folders": [Folder], "claude": Claude, "lastSeq": 42, "host": {"version": "1", "claudeVersion": "2.1.330"}}`; `claudeVersion` is `claude.version` |
| `GET /v1/events` | `Last-Event-ID: 42` header or `?after=42` | `text/event-stream`, described below |
| `GET /v1/sessions/{id}/timeline?before=SEQ&limit=200` | | `{"events": [Event], "more": false}`, oldest first |
| `POST /v1/sessions` | `{"cwd": "…", "plan": null, "model": null, "permissionMode": null}` | `201 {"session": Session}` |
| `POST /v1/sessions/{id}/prompts` | `{"id": "uuid", "text": "…"}` | `202 {"id": "uuid", "status": "queued"}`; the same `id` again returns the existing status |
| `POST /v1/sessions/{id}/interrupt` | `{}` | `202 {}` |
| `GET /v1/sessions/{id}/terminal` | | `{"text": "…"}`, the pane's last 200 lines |
| `POST /v1/transfer` | `{"plan": "b"}` | `202 {"transfer": {"id": "…", "target": "b", "phase": "started"}}`. `409` before anything stops when the plan is signed out ("Plan B is signed out."), its sign-in has expired ("Plan B's sign-in expired. Sign in again first.") or it's limited ("Plan B has no room until 3:40 PM."), is already current, or another transfer is running; `404` for an unknown plan |
| `POST /v1/requests/{id}` | `{"behavior": "allow"}`, `{"behavior": "deny", "message": "…"}` or `{"answers": ["Red"]}` | `200 {"id": "…", "status": "answered"}`, or `409` when the request isn't open |
| `POST /v1/plans` | `{"label": "work"}` | `201 {"plan": Plan, "signin": {"url": "https://…"}}` |
| `POST /v1/plans/{id}/code` | `{"code": "…"}` | `200 {"plan": Plan}` |
| `POST /v1/folders` | `{"path": "/Users/charles/Developer/relay", "spawn": "same-dir"}` | `201 {"folder": Folder}`; `spawn` is `same-dir` (the default) or `worktree`. `400` for a path that isn't a folder, `409` when a folder with that name is already served |
| `DELETE /v1/folders/{name}` | | `{name}` is the folder's name, percent-encoded (`My%20App`, `caf%C3%A9`; a `+` may stay as it is). `200 {}` once that folder's server and the chats it ran have stopped, which can take up to a minute while a chat finishes (a server gives its chats 30 s); those chats rest, for Resume by hand. `404` for a name Relay doesn't serve, `409` when the server wouldn't stop |
| `GET /v1/projects` | | `{"root": "/Users/charles/Developer", "projects": [{"name": "relay", "path": "/Users/charles/Developer/relay"}]}` |
| `GET /v1/doctor` | | `{"checks": [{"name": "Plan b signed in", "ok": false, "detail": "Run Add plan again"}]}` |

A new plan gets its ID from the mini: the first of `a`, `b`, `c`… that no plan uses and no folder left by an earlier plan holds, since that folder keeps its old sign-in. The returned `Plan` carries the ID to send the sign-in code to. A client may still pass `id` (letters, digits, `-` and `_`) to choose it.

A conversation Relay didn't start shows its turns from Claude Code's own record: your prompts, each tool step and how it ended, and the last thing Claude said in each turn, as the same event types a live session gets. Those events have a negative `seq`, in record order, so they come before every live event and keep their numbers as the record grows. Once Relay runs the conversation, its turns from then on come from the hooks. Record events appear only in timeline pages, never on the event stream. Page back with `before` set to the oldest `seq` held, negative or not.

## The event stream

```
id: 43
event: tool.started
data: {"seq":43,"t":1764020050.2,"session":"7f3c…","type":"tool.started","data":{…}}

: ping

```
- Right after the headers the host writes a comment, `: ready`. URLSession hands a stream to the app only once body bytes arrive, so without it a quiet host looks like it's still connecting until its first ping.
- The stream then sends every stored event after the client's `Last-Event-ID` (or `?after=`), in order, then new ones as they're stored.
- A comment line `: ping` goes out every 15 seconds. A client that hears nothing for 45 seconds reconnects.
- Each event goes out exactly once per connection. On reconnect, the client sends the last `id` it handled.
