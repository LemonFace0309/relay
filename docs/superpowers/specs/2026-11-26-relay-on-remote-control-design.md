# Relay on Claude's Remote Control: design

Status: draft for Charles's approval, 26 November 2026. Supersedes the conversation parts of `2026-11-25-relay-for-mac-design.md` and adds the Claude Code update check approved on 26 November.

## Intent

Charles works on the Mac mini from his MacBook and his phone, across several Claude subscriptions. Until now Relay tried to be the place where the conversations happen: its own chat window, its own API, and typing into Claude Code through tmux. That window will always trail Claude's own apps on new chats (folder, model, effort), photos, approvals and whatever Claude ships next. It also isn't future-proof.

Claude Code already has Remote Control: a server on the mini that Claude's own apps (desktop, claude.ai/code, the phone's Code tab) can start and continue chats on. Charles already uses it through the mini's Claude app and likes it. So conversations move to Claude's apps, and Relay keeps only what Claude doesn't do: several accounts on one mini, their sign-ins and usage, moving everything from one account to another when Charles says so, and keeping Claude Code up to date without breaking any of that.

Charles's decisions, in his words:
- Option 1, "Claude's apps for conversations, Relay for accounts": "let's do this".
- Who runs the servers: "yes, with bypass and ability to configure the models and effect and add photos and all of that etc".
- "Remove the automatic move at the limit feature too completely. I'll do everything manually" (done in 7ad7326).
- Updates: "We can do the relay tests each release itself".
- Phone control must keep working. He asked "if I want to remotely control my mini from my phone, can relay still run the servers?" and the answer was yes.

## Goals

1. Every chosen folder on the mini is served by Claude Code's own `claude remote-control`, under the current account and in bypass mode. Charles can start and continue chats from the Claude app, claude.ai/code or his phone, and choose the model, effort and photos in Claude's own UI.
2. Move everything to another account: the servers come back under that account, and every chat that was running carries on there with its history.
3. The accounts window in Relay for Mac shows each account's sign-in and usage, the current account, Move everything here, Add plan, the served folders and their state, and the Claude Code version and update status.
4. Claude Code stays current. Each new release is tested on the mini against what Relay relies on before Relay uses it.

## Non-goals

- A chat window in Relay for Mac, in any form. The sidebar, timeline, composer, approvals UI and New Session sheet go away.
- Automatic moves at a usage limit (removed on request).
- Serving one folder under two accounts at once. A folder can only be served once per machine, so one account is current at a time.
- Moving conversations that run inside the mini's Claude app. They stay there.
- Browsing past conversations in Relay.
- An iPhone app. The phone uses Claude's app.

## Anti-goals (failures even if it works)

- Relay standing between Charles and Claude in a chat. No hook that holds a prompt, question or approval: in a Remote Control chat, Claude's apps answer their own questions.
- Driving the Claude app's interface (clicks, Accessibility, app copies). That's the fragile part being left behind.
- A release that breaks Remote Control, moves or usage reaching Charles's work.
- Changing the mini's Claude app settings behind Charles's back.

## What the trial on the mini showed (26 November, Claude Code 2.1.330)

- `claude remote-control`, started by Relay in tmux under a plan's folder (`CLAUDE_CONFIG_DIR`) with the pinned binary, connected and appeared in Claude's apps as an environment named after the folder: "Connected · relay · relay-host-core", capacity 1/32, `https://claude.ai/code?environment=env_…`. The environment ID stayed the same across restarts for the same folder and account. An idle server uses about 108 MB.
- Its options: `--permission-mode` (bypassPermissions among them), `--settings <file>` (read once at start, applies to the chats it starts), `--spawn same-dir|worktree|session`, `--capacity`, `--remote-control-session-name-prefix`, `--name`.
- First run per account folder asks "Enable Remote Control? (y/n)". The first run per folder also asks for the spawn mode, unless `--spawn` is passed. The answer is saved for the folder.
- One server per folder per machine. "Error: This folder is already served by the Claude app on this device. Turn Remote Control off for it there first." and "…already served by a terminal `claude remote-control` on this device. Stop it first." Both exit with status 69. A killed server can hold the folder for a moment after its tmux window goes.
- The mini's Claude app already serves folders. In `~/Library/Application Support/Claude/remote-control-state.json`, the current account serves pathlete, humanpost and claude-editing, and two other accounts serve pathlete, humanpost and gleam.
- A move works. A conversation from plan a, resumed under plan b with `claude --resume <id> --remote-control --permission-mode bypassPermissions --settings <file>` in tmux, showed "/remote-control is active · Continue here, on your phone, or at https://claude.ai/code/session_…", kept its history, and ran in bypass. Claude warned that thinking preserved under the other organization can't be reused, so the first reply after a move is slower and uses more tokens.
- From Claude's docs: Remote Control needs a claude.ai sign-in, which Relay's plans already use. A conversation shows only in the apps of the account it runs under. There is no API to list or drive Remote Control sessions. A server gives up after about 10 minutes without network.
- Not yet seen: whether the chats a server starts run Relay's status line, which is the usage source. Charles's phone test of model, effort and photos on the trial server is also still to come.

## Approaches

1. **Relay runs the servers (chosen).** One `claude remote-control` per served folder, under the current account, supervised by Relay Host. It is programmatic and testable, and it reuses Relay's accounts, tmux, resume and transfer journal. Costs: about 100 MB per folder, and the mini's Claude app must stop serving those folders.
2. **The mini's Claude app stays the server, and Relay switches its account.** One familiar app, but it means driving the app's interface and pausing on every app update, as Claude Relay 0.3 does. Rejected for fragility.
3. **Relay for Mac stays the chat client, rebuilding folder, model, effort and photos.** One window for every account, but it always trails Claude's own apps. Charles chose Claude's apps.

## Design

### Settings for Remote Control chats

Relay writes `<host>/rc-settings.json` at start, alongside `overlay.json`. It holds:
- Relay's status line, for usage.
- Relay's non-blocking hooks, so Relay knows each chat's session ID, transcript, account and turn state: SessionStart, UserPromptSubmit, Stop, StopFailure and SessionEnd. These only append to the spool.
- `skipDangerousModePermissionPrompt: true`, because Charles chose bypass.
- Nothing about the usage limit: Relay leaves Claude Code's default, so a chat that a usage limit stopped waits and carries on after the reset. Charles chose this on 27 November 2026; `overlay.json` leaves it too.

It has no PermissionRequest hook and no held PreToolUse. Every server and resumed chat gets `--settings <host>/rc-settings.json`.

### Served folders

- **Storage:** a `folders` table holds path, name, spawn mode (`same-dir` by default) and when each was added. The first run seeds it with every folder the mini's Claude app serves for any account (pathlete, humanpost, gleam, claude-editing), plus relay. Charles adds and removes folders in the accounts window, picking from the folders in `~/Developer`.
- **One server per folder:** each runs in its own tmux window under the current plan, through `claude_command(plan_dir, ["remote-control", "--spawn", mode, "--permission-mode", "bypassPermissions", "--settings", rc-settings, "--remote-control-session-name-prefix", name, "--no-create-session-in-dir"])`, started in the folder.
- **No empty chats, and stopping archives (my call):** with `--no-create-session-in-dir`, a server doesn't open an empty chat each time it starts, so a move doesn't leave a fresh empty chat in every folder. Stopping such a server archives its chats instead of leaving them for a restarted server to bring back. Claude's docs say a plain restart in the same folder brings back chats from the last four hours. So only Relay ever brings a chat back, and one conversation can never run in two processes. The first phase confirms this on the mini.
- **First-run prompt:** Relay answers "Enable Remote Control?" with y, the first time for each plan. Charles opted in.
- **Folder state:** each folder is `starting`, `serving` (with the environment URL read from the server's screen), `blocked` (the Claude app serves it, so the fix is to turn Remote Control off for that folder in the mini's Claude app), `stopped` or `error` (with the screen's last lines).
- **Supervision:** the daemon restarts a server that exits, with backoff. It retries a blocked folder every few minutes. On "already served by a terminal", it waits for its own old process to exit before starting again.
- **Stopping:** Ctrl-C in the window, wait for the process to exit, then close the window.

### Chats

A chat a server starts is an ordinary Claude Code session. Its hooks reach Relay's spool with its session ID, and `CLAUDE_CONFIG_DIR` names the plan. Ingest adopts these chats into the sessions table, marked as started by Remote Control: today it ignores sessions it didn't start. Relay records whether each chat is mid-turn and whether its process is alive.

**Bringing chats back (my call):** whenever Relay has to stop a server or a chat window, it uses the same path as a move. This covers moves, Claude Code updates and crashes. Relay notes the chats to carry, stops, then resumes each one in its own window, under the current plan. A chat is carried when its process is alive and it had a prompt or a reply in the last 3 days, the span after which an idle chat window closes. (Until 5 December 2026 it was the last 24 hours, which left open chats behind at a move; Charles asked for every open chat to be carried.) Others stay on disk, archived in the old account's apps.

**Chat windows (my call):** a resumed chat runs in its own `claude --resume … --remote-control` window. Ending or archiving it in Claude's apps only disconnects it, and from the phone only `/exit` ends the process. So:
- Relay closes a resumed chat's window after 3 days without a prompt or a reply. The conversation stays on disk.
- When the mini restarts, or a window dies, Relay resumes the chats that were live in the last 3 days.
- `python3 -m Host resume <id>` brings back any older one by hand.

### Moving everything

Moving reuses the transfer journal (`Host/transfer.py`) with new steps:
1. Note the chats to carry under the current plan: live ones with a prompt or reply in the last 3 days, whether a server started them or they're resumed chat windows.
2. Stop the current plan's servers and resumed chat windows.
3. Make the target plan current.
4. Start a server for every folder under the target.
5. Resume each noted chat under the target, each in its own tmux window, with `--resume <id> --remote-control --permission-mode bypassPermissions --settings rc-settings` in its folder. A chat that was mid-turn gets the existing CONTINUE prompt, pasted as today.
6. Announce the move with the existing notice.

Moved chats now appear in the target account's Claude apps. The first reply is slower, because of the organization note above. Moves are by hand only: Move everything here, or `python3 -m Host transfer <plan>`.

### Usage (my call)

The status line is Relay's usage source. It runs in interactive chats: the trial's resumed chat under c597liu reported rate limits. Chats a server starts probably don't run it, because they have no terminal. So Relay keeps one idle `claude` per account in a hidden tmux window, under that account's folder. Every 30 minutes it types `/usage` there and reads the 5-hour and 7-day percentages and reset times off the screen.

`/usage` asks Claude's servers for the numbers without a model call, so it spends no usage. That keeps every account's bars fresh, the current account and the others alike. Status lines from running chats update them in between. The first phase confirms that `/usage` spends nothing. If it does, the interval becomes 2 hours. The release test checks that `/usage` still reads correctly.

### Accounts window (Relay for Mac)

One small window replaces the session window.
- **Accounts:** each shows its label, masked email and subscription, with 5-hour and 7-day bars and reset times. Each has its status (ok, limited, signed out, sign-in expiring), Current or Move everything here, and Add plan… (name only).
- **Folders:** each folder has its state, Open in Claude (the environment URL), and add and remove. A blocked folder says exactly what to turn off in the mini's Claude app.
- **Claude Code:** the version in use, the last check, and the last result: passed, or failed at a named step.
- **Connection:** the mini's connection state and Pair Again.
- **Pairing fix:** pairing from `RELAY_FOR_MAC_HOST` must not delete a different host's stored token. A test build pointed at the mock host currently wipes the mini's token.

### Host API

- `GET /v1/state` gains `folders` and `claude`. `claude` reports the version in use, the candidate, its last check, its result and which step failed.
- New: `POST /v1/folders {path, spawn?}`, `DELETE /v1/folders/{name}`, and `GET /v1/projects` (kept for the add picker).
- Kept: plans, sign-in, `POST /v1/transfer`, doctor, events.
- Removed once the accounts window ships, because only the chat window used them: prompts, timeline, interrupt, terminal, request answers, and session create and resume. The importer and `Host/claude_app.py` go with them.

### Claude Code updates

- **Checking:** every 6 hours, read `https://downloads.claude.ai/claude-code-releases/latest`. Act only on a version newer than the one in use, and never go backwards. Releases come from the same place Claude's installer uses: `<base>/<version>/manifest.json`, then `<base>/<version>/darwin-arm64/claude`.
- **Downloading:** save the binary to `<host>/claude/<version>/claude`. Check its sha256 and size against the manifest, then run `--version`. Never touch `~/.local/bin/claude`.
- **When to test:** run the release test on the current plan, with Haiku, in a throwaway folder `<host>/check/`. Skip the test while the current plan is limited or signed out, and try again later.
- **The test itself** (the candidate passes only if every step passes):
  1. A server starts in the check folder and reports Connected.
  2. A chat with `--remote-control` reports Remote Control active, replies to a prompt, and its status line reports usage.
  3. With two or more plans, that chat resumes under another plan with `--remote-control` and remembers what it was told.
  4. `/usage` in an idle chat still reads as two percentages with reset times.
- **Visibility:** the check chats are named "Relay release check" and stopped at once. They may show briefly in the account's Claude apps.
- **On a pass:** pin the candidate. The pinned binary becomes a host setting that `HostConfig.claude()` reads at run time, so no reinstall is needed. Restart each server once it has no running chat. Resumes and new servers use the new version straight away.
- **On a failure:** stay on the current version, show which step failed, and retry only with the next release.
- **Versions on disk:** keep the previous version for a rollback by hand, with `python3 -m Host claude use <version>`, and delete older ones.

### One-time switchover

1. Deploy. The servers start, and the folders the Claude app serves show as blocked.
2. Charles turns off Remote Control for those folders in the mini's Claude app. The accounts window lists them.
3. Relay's servers take over. The Claude app's own conversations and scheduled tasks carry on unchanged.

## Testing

- **Unit tests:** use the existing fake claude, taught to act as `remote-control`: print Connected and an environment URL, exit 69 with either "already served" message, and ask the enable question once. Cover supervision, blocked folders, adopting chats from hooks, moves with servers and resumed chats, and the update download, verify, test, pin and failure paths.
- **Live checks on the mini:** run the trial steps above. Move everything both ways with a chat running, and run one real release test against `latest`.
- **Charles:** from his phone, a new chat in a served folder with a chosen model, effort and a photo, in bypass. After a move, the chat continues in the other account's app.

## Left to the builder

- tmux window names, backoff numbers, and how prompts and the environment URL are read from a server's screen.
- How to tell a server-started chat's process is alive.
- The phase order, as long as Relay keeps working between deploys. Suggested: settings, servers and adoption, then moves, the accounts window, updates, and finally removing the chat code.
- Test doubles and fixtures.

## Calls made for Charles to check

1. **Served folders:** pathlete, humanpost, gleam, claude-editing and relay. Change them in the accounts window.
2. **New chats share the folder** (same-dir). It's a per-folder setting, so any folder can switch to a git worktree per chat.
3. **No empty chat per folder.** Stopping a server archives its chats, and only Relay brings chats back.
4. **What a move carries:** every open chat: those with a prompt or reply in the last 3 days, after which idle resumed windows close.
5. **Usage freshness:** from `/usage` every 30 minutes for every account, with no model calls, plus running chats' status lines.
6. **Bypass with no confirmation step:** `skipDangerousModePermissionPrompt` is set in the Remote Control settings.

## Noticed on the mini, outside this design

- The shared settings run a Stop hook that needs the `lcu` MCP server, which isn't on the mini, so "Stop hook failed" appears in every chat. This belongs with moving Charles's setup to the mini, along with the 28 missing skills and CLAUDE.md.
