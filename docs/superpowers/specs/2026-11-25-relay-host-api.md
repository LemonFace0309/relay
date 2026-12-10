# Relay Host API v1: the contract

Relay Host (`Host/api.py`) serves this API and Relay for Mac (`Sources/RelayHostKit`) uses it. Both follow this file exactly. Conversations live in Claude's own apps, through the Remote Control servers Relay runs on the mini (`2026-11-26-relay-on-remote-control-design.md`), so the API is what Relay for Mac's menu bar panel shows: each plan's sign-in and usage, moving everything to another plan, the served folders, Claude Code, and the notices that ask something of Charles.

## Transport

- The host listens on `127.0.0.1:7788`. On the mini, `tailscale serve` publishes it to the tailnet as `https://<mini>.<tailnet>.ts.net`.
- Every request but `POST /v1/pair` needs `Authorization: Bearer <token>`. Tokens come from a pairing link's one-time code (`POST /v1/pair`, below) or from `python3 -m Host pair <device>`, and are stored hashed. A missing or wrong token gets `401 {"error": "unauthorized"}`.
- A screen on the mini itself doesn't pair. Each time the host starts, it makes sure of a device for it, `This Mac`, and of its token in `<host>/local-token` (`~/Library/Application Support/Claude Relay/host/local-token` on the mini): the token and nothing else, readable by Charles's user only, and written whole. A client there reads the file and sends `Authorization: Bearer <the file's contents>` to `http://127.0.0.1:7788`. The token stays the same across restarts of the host. Once the file or the device is gone, the next start makes a new token, and the old one stops working, so a client that gets `401` reads the file again: Relay for Mac tries the token it finds there once, then offers pairing. No response carries it, and the host never logs it.
- Request and response bodies are JSON (UTF-8). An error is `{"error": "<plain sentence>"}` with a 4xx or 5xx status. A route the host doesn't have answers `404 {"error": "There's no such route."}`.
- Times are Unix seconds as numbers. Fields that may be missing are `null`, never absent.
- `/v1` only grows. Clients ignore fields and event types they don't know. There are two exceptions:
  - On 26 November 2026 the automatic move at a usage limit was removed on request, with its `settings` in the state and `POST /v1/settings`. Moving plans is always done by hand. A plan that runs out is still marked `limited`.
  - On 27 November 2026 the chat window gave way to the menu bar panel, and what only it used went: the state's `sessions` and `requests`, the routes for a chat's timeline, prompts, interrupt, terminal and resume, for starting a session, and for answering a request, and the `tool.*` and `request.*` events. Claude's own apps list the chats and answer their questions. `python3 -m Host resume <id>` brings a chat back by hand on the mini.

## Objects

**Plan**
```json
{"id": "a", "label": "personal", "priority": 0, "current": true,
 "signedIn": true, "emailMasked": "pe•••@example.com", "subscription": "max",
 "status": "ok", "loginExpiresAt": 1766000000,
 "usage": {"fiveHour": {"usedPercentage": 12.0, "resetsAt": 1764030000},
           "sevenDay": {"usedPercentage": 78.0, "resetsAt": 1764290000},
           "models": {"Fable": {"usedPercentage": 51.0, "resetsAt": 1764290000}},
           "observedAt": 1764020000.5}}
```
- `status` is one of `ok`, `limited`, `signed_out` or `cooling` (for 2 minutes after a failed transfer). `limited` means a turn failed at a usage limit that still counts, or the plan's `/usage` screen read a window at 100% that hasn't reset. A chat's status line at 100% doesn't make a plan `limited` by itself: one read a week as full four minutes after `/usage` read it at 62%, and the plan wasn't.
- `usage` is the latest reading, a chat's status line's or the plan's `/usage` screen's, whichever came last: the numbers the panel shows. `usage`, `fiveHour` and `sevenDay` may each be `null`, which means unknown, not 0.
- `models` is each model's own weekly limit, as the plan's `/usage` screen last showed it ("Current week (Fable)"): a window like `sevenDay`, keyed by the name the screen shows (`Fable`, `Sonnet only`). It's `{}` when the screen showed none. Only the screen reports them, so a status line's reading keeps the screen's last. It's there once Relay Host has read the plan's `/usage` with this release; before that, a reading leaves it out, and a client reads that as none. A model's week at 100% doesn't make a plan `limited`: the plan's other models still work.
- `usage` also holds what `limited` is decided by, which the panel needn't read: `screen`, the `/usage` screen's own latest reading (`{"fiveHour", "sevenDay", "observedAt"}`, as above), which a status line's coming after it doesn't replace, and `limitedUntil`, when a usage limit a turn failed at stops counting. Each is there once Relay Host has one.

**Host** (the state's `host`)
```json
{"version": "1", "claudeVersion": "2.1.332", "name": "Charles’s Mac mini", "model": "Mac mini"}
```
- `name` is the Mac's own name, as its Sharing settings have it, and `model` its kind as System Information names it ("Mac mini", "MacBook Pro"), which a screen shows it by. Either is `null` when the host can't read it.

**Settings** (the state's `settings`)
```json
{"keepAwake": false, "approvals": "bypass"}
```
- `approvals` is `bypass` (every chat's tools run without asking, as Relay always ran them; Claude's questions and plans still wait for an answer) or `ask` (each chat keeps the mode Claude's apps started it in and asks there; servers start chats in Manual when the apps don't say, and a chat brought back keeps the mode its hooks last reported, Manual for `default` or `bypassPermissions`). `bypass` unless set. A change rewrites `rc-settings.json` (the allow hook and the bypass default only with `bypass`), so every server and chat window starts again on it: a `transfer` with `reason` `settings`, their chats carried. In `bypass` the file is byte for byte what Relay always wrote.
- `keepAwake`: the host holds its Mac awake while it's on power, for as long as Relay Host runs (`caffeinate -s -w <its pid>`), so a Mac that sleeps when idle doesn't take every server off the network. Off unless a screen turns it on; Relay for Mac offers it as it sets up a Mac that stays on.

**Event**
```json
{"seq": 43, "t": 1764020050.2, "session": null, "type": "notice", "data": {…}}
```
`session` is `null` for host-wide events, and the chat's ID for an event of Relay Host's record of a chat.

**Session**, a chat as Relay Host records it, which `session.created` and `session.updated` carry:
```json
{"id": "7f3c9a1e-…", "plan": "a", "cwd": "/Users/someone/Developer/gleam", "project": "gleam",
 "title": "Fix the lesson list", "state": "idle", "created": 1764020000.0, "updated": 1764020100.0,
 "model": "opus", "permissionMode": "default", "archived": false}
```
- `state` is one of `starting`, `idle`, `running`, `error`, `stopped` or `parked`, or `needs_you` for a turn an earlier Relay held an approval for. A program runs for the chat in all but `parked` and `stopped`: a chat at rest comes back by hand, with `python3 -m Host resume <id>`.
- `archived` is `true` for a conversation that an earlier Relay listed from the Claude home and found archived in the Claude app. Nothing archives one now.
- The panel reads `id` and `archived`, and the rest is Relay Host's record.

## Event types and their `data`

What the panel reads:

| type | data |
|---|---|
| `plan.usage` | `{"plan": "a", "usage": {…as in Plan…}}`, whenever a reading's numbers change, and at each `/usage` reading of the plan, every 5 minutes for the current plan and every 15 for the others, and 3 minutes after one of the plan's windows resets when that comes first, though they be the same, so `observedAt` says how fresh they are |
| `plan.status` | `{"plan": Plan}`. When the current plan changes, as a move does, the plan it leaves and the plan it goes to each get one, in that order, stored in one write, so a screen keeps the plan it has as current until the second comes. A rename (`PATCH /v1/plans/{id}`) stores one, with the plan under its new name |
| `transfer` | `{"id": "…", "target": "b", "phase": "started", "reason": "button", "relaunch": false}`; `phase` is `started`, `done` or `failed`. `reason` is `button` for a move. `relaunch` is `true` when nothing moves and what runs restarts on the current plan (the `target`): `reason` is then `update`, so that a new Claude Code release takes over (or one chosen by hand), which restarts the servers alone, their chats carried, or `settings`, so that a changed `rc-settings.json` does (each server keeps the file's hash from its start and starts no chat once it differs), which restarts everything |
| `notice` | `{"text": "Moved to Plan B · A resets 3:40 PM", "level": "info"}`, or "Restarted Claude Code 2.1.340 on Plan A." after a restart for an update, naming the release it went to ("Restarted Claude Code on Plan A for a settings change." after one for `rc-settings.json`), then each server's chat that continues in a new session and any background work it stopped: the chats Relay is asking to restart theirs, and those left stopped, which makes it a `warn`. A move names both too ("Moved to Plan B · asking gleam: Fix the build to restart the background work the move stopped"); `level` is `info` or `warn`. Every notice is host-wide. One that asks Charles to bring a chat back also has `"chat": "<the chat's ID>"` (below), which other notices leave out. The `warn` that asks whether to restart over the work a restart waits for has `"action": "restart"`: a screen shows Restart now with it, which calls `POST /v1/restart`, and the host takes it off (`notice.dismissed`) once the restart goes or nothing waits any more |
| `notice.dismissed` | `{"seq": 43}`: Charles dismissed that `warn` notice on a screen (`DELETE /v1/notices/{seq}`), so every screen that shows it takes it off. It's stored with the dismissal, once |
| `folder.state` | `{"folder": Folder}`, the folder as it is now, whenever its server's state, link or detail changes |
| `claude.status` | `{"claude": Claude}`, as in the state, whenever any of it changes: a pin, or a look for a newer release (`checkedAt` moves with each) |
| `session.state` | `{"state": "running", "error": null}`, whenever a chat's state changes; `error` is StopFailure's type, e.g. `"rate_limit"`. A chat that waits for Charles stops waiting once its state is one in which a program runs |
| `session.created`, `session.updated` | `{"session": Session}`, the chat as it is now, once Relay first knows it and after its title, folder, plan, model or permission mode changed. An archived chat stops waiting for Charles |
| `plan.removed` | `{"plan": "b"}`: the plan was removed (`DELETE /v1/plans/{id}`), from this screen or another, so every screen takes it off |
| `settings` | `{"settings": Settings}`, every setting as it is after a change from any screen |

The rest of Relay Host's record of each chat goes out too, with the chat's ID in `session`: `session.moved`, `message.user` and `prompt.status`. `message.user` says a prompt reached the chat, with nothing of what was asked: only `promptId`, the prompt Relay pasted, or `null` for one typed in Claude's apps. Claude's own apps show what a chat did. No client reads them, they may change, and a client skips them like any type it doesn't know.

## Chats that wait for Charles

Some notices ask Charles to bring a chat back by hand, on the mini, and end with the command that does it ("Claude Code stopped mid-turn in gleam: Fix the login screen. Bring it back on the mini with: python3 -m Host resume 7f3c9a1e"): a chat that stopped mid-turn, one Relay couldn't start again, one another program on the mini has open, one Relay couldn't check, and one whose Remote Control didn't start. Each is a `warn` notice whose `chat` names the chat.

- `GET /v1/state` lists them in `notices`, as the events that brought them, from the last day, oldest first, so a screen that wasn't connected then still shows them, with every other `warn` notice of the last day that Charles hasn't dismissed: a cut-off turn that didn't carry on, as after a revival at night, or a window Relay couldn't close. Older ones are left to `python3 -m Host ls`.
- A chat stops waiting once it runs again, whatever started it: a resume by hand, a move or a revival (a `session.state` with `starting`, `idle`, `running`, `needs_you` or `error`). An archived chat stops waiting too, and its notice leaves `notices`.
- `DELETE /v1/notices/{seq}` forgets a `warn` notice Charles dismissed, so no screen shows it again: a `notice.dismissed` event takes it off every screen that shows it now, and `notices` leaves it out for one that connects later.

## Folders

Relay runs one Remote Control server for each folder it serves, under the current plan. A `Folder` is `{"name": "relay", "path": "/Users/someone/Developer/relay", "spawn": "same-dir", "state": "serving", "url": "https://claude.ai/code?environment=…", "detail": ""}`. `name` is the folder's last component and identifies it. `state` is `starting` (a folder whose server is on its way up, or waits: `detail` is empty, or says why, as "Waiting for the old Remote Control registration to expire (about 3 minutes)." for a server that ended unseen, as in a restart of the mini, whose registration with Claude's service lasts that long and refuses every start meanwhile with status 69; Relay tries again every 20 seconds, and refused so for 5 minutes it is an `error`), `serving`, `blocked` (the Claude app or another terminal already serves it; `detail` says what to turn off, and Relay tries again every 5 minutes), `error` (`detail` says why, and Relay starts it again with a growing delay) or `stopped`. `url` is the link that opens the folder in Claude, and is null until the server is `serving`. Relay Host records each chat one of these servers starts as a Session.

## Claude Code

Relay launches its own copy of Claude Code, pinned in the mini's `host/claude/<version>/claude`, and moves to a newer release only once it passes Relay's release test there. Every six hours Relay looks for Claude's latest release. A release newer than the one in use is tried with the test on the current plan (a server, a chat, a move to another plan, and `/usage`). One that passes is pinned at once, so every launch uses it from then on, and the servers already running start again on it once no reply is under way, however long that takes, their chats carried on in windows of their own (a `transfer` with `reason` `update`). A chat window keeps the release it runs until its next resume. Relay never goes back to an older release on its own; `python3 -m Host claude use <version>` does, by hand, and the release it goes back from is then held until Charles goes forward to it the same way.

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
| `GET /v1/state` | | `{"plans": [Plan], "folders": [Folder], "claude": Claude, "notices": [Event], "transfer": {"id": "…", "target": "b", "phase": "started", "reason": "button", "relaunch": false}, "lastSeq": 42, "host": Host, "settings": Settings, "sessions": [Session]}`; `sessions` are the chats whose program runs (every state but `parked` and `stopped`, archived ones left out), each as `session.created` carries it, so a screen knows their titles, folders and states from the moment it connects: Relay for Mac notifies when one finishes a turn, and `session.state` says only the new state. A client from before it ignores it, and a host from before it sends none; `claudeVersion` is `claude.version`, `notices` are the warnings a screen that connects now still needs (below), and `transfer` is the move or restart under way, as its `transfer` event carries it, or `null` while none is, so a screen that connects mid-move knows of it |
| `GET /v1/events` | `Last-Event-ID: 42` header or `?after=42` | `text/event-stream`, described below |
| `POST /v1/transfer` | `{"plan": "b"}` | `202 {"transfer": {"id": "…", "target": "b", "phase": "started"}}`. `409` before anything stops when the plan is signed out ("Plan B is signed out."), its sign-in has expired ("Plan B's sign-in expired. Sign in again first.") or it's limited ("Plan B has no room until 3:40 PM."), is already current, or another transfer is running; `404` for an unknown plan |
| `POST /v1/plans` | `{"label": "work"}`, or `{"id": "b", "label": "work"}` to sign plan b in again | `201 {"plan": Plan, "signin": {"url": "https://…"}}`. With `id`, the plan the mini has under it keeps its place and gets a new link: the panel's Sign in again… on a plan that's signed out or whose sign-in runs out within a week, and its sheet's every retry, so no try makes another plan |
| `POST /v1/plans/{id}/code` | `{"code": "…"}` | `200 {"plan": Plan}`. `409` once that sign-in has ended, as a wrong code ends it ("This sign-in has ended. For a new link, choose Sign in again… on the plan in Relay for Mac, or run on the mini: python3 -m Host plans login b") |
| `POST /v1/folders` | `{"path": "/Users/someone/Developer/relay", "spawn": "same-dir"}` | `201 {"folder": Folder}`; `spawn` is `same-dir` (the default) or `worktree`. `400` for a path that isn't a folder, `409` when a folder with that name is already served |
| `DELETE /v1/folders/{name}` | | `{name}` is the folder's name, percent-encoded (`My%20App`, `caf%C3%A9`; a `+` may stay as it is). `200 {}` once that folder's server and the chats it ran have stopped, which can take up to a minute while a chat finishes (a server gives its chats 30 s). Those chats rest, and `python3 -m Host resume <short id>` on the mini brings one back. `404` for a name Relay doesn't serve, `409` when the server wouldn't stop |
| `POST /v1/restart` | `{}` | `202 {}`: Restart now. The restart that waits on a turn or background work under way (a new Claude Code, or `rc-settings.json`) goes at the daemon's next check, over that work. It answers the question the host asked: with none out, nothing restarts, and should what waits change before that check, as when servers start refusing chats, the answer is forgotten and a new question asked. The question stays in `GET /v1/state`'s `notices` however long it waits |
| `DELETE /v1/notices/{seq}` | | `200 {}` once no screen is shown that `warn` notice again, and no chat waits with it, and its `notice.dismissed` event is stored; `404` for a seq that's no `warn` notice, or one dismissed already, which stores no event |
| `GET /v1/projects` | `?path=~/Code`, optional | `{"root": "/Users/someone/Developer", "parent": "/Users/someone", "projects": [{"name": "relay", "path": "/Users/someone/Developer/relay"}]}`: the folders in `path`, or in the projects folder, which is `RELAY_HOST_PROJECTS`, else `~/Developer`, else the first of `~/Code`, `~/Projects`, `~/src`… there is, else the home folder; hidden ones left out, 500 at most. `parent` is the folder above, `null` at `/`. `400` for a `path` that isn't a full path, `404` for one that isn't a folder |
| `PATCH /v1/plans/{id}` | `{"label": "Work"}` | `200 {"plan": Plan}` with the plan under its new name, and one `plan.status` event, so every screen updates. The name is trimmed and 1 to 40 characters: `400` "Give the account a name." for none, `400` "A name can be up to 40 characters." for more; `409` "Another account is already called Work." when another plan has it (compared trimmed, ignoring case; a plan's own name in another case is allowed); `404` for an unknown plan. Nothing else changes: not the sign-in, the plan's ID or folder, the current plan, or anything running |
| `DELETE /v1/plans/{id}` | | `200 {}` once the plan is signed out with Claude Code's own `claude auth logout` and its row is gone, with a `plan.removed` event. Its folder stays, so its ID is never given to another plan. `409` for the current plan ("Everything runs on Work now. Switch to another account before removing it.") and while a move is under way; `404` for an unknown plan |
| `POST /v1/settings` | `{"keepAwake": true}`, `{"approvals": "ask"}` | `200 {"settings": Settings}`, every setting as it is now, and a `settings` event when one changed; a change of `approvals` starts every server and chat again (above). `400` for a setting Relay doesn't have (`{"autoTransfer": …}` among them: the automatic move stays gone), a value of the wrong type, or an `approvals` that isn't `bypass` or `ask` |
| `POST /v1/pairings` | `{}` | `201 {"pairing": {"code": "…", "expiresAt": 1764020900.0, "link": "relay://pair?host=https%3A%2F%2Fmini.tailnet.ts.net&code=…&name=Charles%E2%80%99s%20Mac%20mini", "address": "https://mini.tailnet.ts.net"}, "access": Access}`: a one-time code for another Mac, which works once, for 15 minutes; the host keeps its SHA-256. `link` and `address` are `null` while Tailscale doesn't publish the host (`access` says why) |
| `POST /v1/pair` | `{"code": "…", "device": "Charles's MacBook Pro"}` | **No token.** `201 {"token": "…", "device": {"id": "…", "name": "…"}, "host": {"name": "…", "model": "…"}}`: the code exchanged, once, for a device token of the Mac asking. `401` for a code this host never made or that's been used, `410` for one that ran out, `400` for a device name that isn't 1 to 60 characters |
| `GET /v1/devices` | | `{"devices": [{"id": "…", "name": "MacBook", "created": 1764020000.0, "lastSeen": 1764020100.0, "local": false}], "you": "…"}`: the screens paired, oldest first, `local` for the screen on the host's own Mac; `you` is the device asking |
| `DELETE /v1/devices/{id}` | | `200 {}`: that device's token stops working. `409` for the host's own screen (`local`) and for the device asking; `404` for an unknown one |
| `GET /v1/access` | | `{"access": Access}`, how another Mac can reach the host: `{"state": "on", "reason": null, "address": "https://mini.tailnet.ts.net", "detail": null}`. `state` is `on` (Tailscale publishes the API at `address`, to the tailnet only), `ready` (`POST /v1/access` can publish it) or `unavailable`, with `reason` one of `missing`, `stopped`, `signed_out`, `no_https` (HTTPS certificates are off for the tailnet), `taken` (Tailscale publishes something else at that address) or `error`, and `detail`, a sentence that says what to do |
| `POST /v1/access` | `{}` | `200 {"access": Access}` after `tailscale serve --bg --https=443 http://127.0.0.1:7788`. `409` with what's missing, in `detail`'s words, or what Tailscale said; while Serve is off for the tailnet, the link Tailscale prints to turn it on |
| `GET /v1/doctor` | | `{"checks": [{"name": "Plan b signed in", "ok": false, "detail": "Signed out. To sign it in again, choose Sign in again… on the plan in Relay for Mac, or run on the mini: python3 -m Host plans login b"}]}` |

Relay Host runs Tailscale's CLI with `TERM` set: Tailscale.app's own binary acts as its CLI only then, and under launchd, which sets none, it tries to open the app instead.

A new plan gets its ID from the mini: the first of `a`, `b`, `c`… that no plan uses and no folder left by an earlier plan holds, since that folder keeps its old sign-in. The returned `Plan` carries the ID to send the sign-in code to. A client may still pass `id` (letters, digits, `-` and `_`) to choose it.

## The event stream

```
id: 43
event: notice
data: {"seq":43,"t":1764020050.2,"session":null,"type":"notice","data":{…}}

: ping

```
- Right after the headers the host writes a comment, `: ready`. URLSession hands a stream to the app only once body bytes arrive, so without it a quiet host looks like it's still connecting until its first ping.
- The stream then sends every stored event after the client's `Last-Event-ID` (or `?after=`), in order, then new ones as they're stored.
- A comment line `: ping` goes out every 15 seconds. A client that hears nothing for 45 seconds reconnects.
- Each event goes out exactly once per connection. On reconnect, the client sends the last `id` it handled.
