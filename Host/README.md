# Relay Host

Relay Host runs on the Mac mini and keeps your Claude Code chats going there, under several Claude subscriptions ("plans"), one plan at a time. Claude's own apps hold the conversations, through the Remote Control server Relay runs for each folder it serves, and Relay for Mac's menu bar panel shows the plans, the folders and Claude Code through one small API.

- Each Remote Control server, and each chat Relay brings back, runs in its own window of a private tmux server (`tmux -L relay`, session `relay`), started in the mini's logged-in GUI session, so it can use the Keychain, the Simulator and browsers. tmux owns them: restarting or upgrading the host never stops one.
- A server that ends unseen, in a restart of the mini or a `kill -9`, leaves its registration with Claude's service for about 3 minutes, and every start meanwhile exits 69, "already served by a terminal". Relay tells that from the Claude app on the mini serving the folder (Blocked, for you to turn off) by what's on the screen and by finding nothing on the mini that serves the folder: the folder shows Starting… with "Waiting for the old Remote Control registration to expire (about 3 minutes).", and Relay tries again every 20 seconds. After a restart of the mini the host knows its servers ended unseen, because Relay hadn't stopped them (`server_unstopped:<folder>` in the store). A refusal that lasts 5 minutes, and any other way a server exits, is an Error, tried again after 1, 5, 30, 120 and then 300 seconds.
- Claude Code's hooks and status line go to a spool, through Relay's own copy of `Host/hook.py` (`host/hook.py`, written when the host starts), so a checkout of another branch in `~/Developer/relay` never takes it away. Each command ends `; exit 0`: whatever happens to the copy, no hook blocks a prompt or keeps Claude from stopping. The host turns them into numbered events in SQLite, and the panel follows them live.
- Nothing holds a permission request, question or plan approval: Claude's own apps answer them, in every chat. Every chat runs as in bypass, whatever mode Claude's apps started it in (Auto, Manual, Accept edits or Plan): `rc-settings.json` makes bypass the default mode, and its one other hook, PreToolUse, a shell `printf` that holds nothing, answers each tool call allowed at once, but Claude's questions (AskUserQuestion) and plans to approve (ExitPlanMode), which reach your phone. The release test starts a chat in Manual and requires its Bash tool to run with no prompt and Claude's question to still wait for you, so a release that stops honouring the hook, or lets it answer a question, fails there; its bypass chat still proves the footer Relay reads a chat window's turn by. In Auto, Claude Code can still ask: 2.1.330 sends a hook's allow to its auto-mode classifier when a server-side flag of Claude's is on, which can change without a release. The only prompts Relay pastes are its continue messages (below), into an idle chat, once, and it counts as delivered when Claude Code's own UserPromptSubmit hook says so. A prompt the chat window of an older Relay had queued fails when Relay Host starts, so it's never pasted later.
- **Move everything** takes every chat to another plan at once: it stops each program, confirms it's gone by pid and start time, resumes every conversation still open (a prompt or a reply in the last three days) under the other plan, and tells the ones that were mid-reply to continue. A journal lets a restarted host finish a move that was cut short.

Relay never reads, copies or moves sign-in tokens. Each plan signs in with Claude Code's own `claude auth login --claudeai`, and the sign-in stays in the mini's Keychain.

The design is `docs/superpowers/specs/2026-11-21-relay-host-design.html` (sections 4 to 7). The API is `docs/superpowers/specs/2026-11-25-relay-host-api.md`.

## Where it keeps things

On the mini:

- Host state (database, spool, Remote Control settings, logs, and the token of a screen on the mini): `~/Library/Application Support/Claude Relay/host`
- Plan folders, one `CLAUDE_CONFIG_DIR` each: `~/Library/Application Support/Claude Relay/profiles/<plan>`. Everything in them but `.claude.json` links to the one Claude home, so a conversation written under one plan is already on the other's disk.
- The shared Claude home: `~/.claude`. Your `settings.json` is never changed: Relay's hooks come in through `--settings host/rc-settings.json`. That file also sets `CLAUDE_CODE_REMOTE_MEMORY_DIR` to the shared home's real path, so a Claude Code memory note saves with no permission prompt: each plan's `projects` is a symlink to the shared home's, and Claude Code 2.1.332 asks before any write that resolves through a symlink. Memory is then `<shared home>/projects/<project>/memory`, the same files as before, and a subagent's "local" memory moves from `<project>/.claude/agent-memory-local/<name>` to `<shared home>/projects/<project>/agent-memory-local/<name>`.
- tmux socket `relay`, API on `127.0.0.1:7788`.

Relay for Mac installs Relay Host itself, from the copy inside the app, into `~/Library/Application Support/Claude Relay/runtime`, with the LaunchAgent below run from there. A LaunchAgent that runs it from a checkout of this repository, as on Charles's mini, is left to whoever installed it.

For development, `RELAY_HOST_ROOT=<folder>` puts all of it in that folder instead: `<folder>/host`, `<folder>/relay` (the plan folders) and `<folder>/home` (a stand-in Claude home), with its own tmux socket (`relay-dev-…`), so it can't touch the mini's real setup. Other overrides: `RELAY_HOST_PORT`, `RELAY_HOST_SOCKET`, `RELAY_HOST_PROJECTS` (the folder `/v1/projects` lists: `~/Developer` when unset and there, else the first of `~/Code`, `~/Projects`, `~/src` and the like there is, else the home folder), `RELAY_HOST_LABEL` (the LaunchAgent's label, for a trial install beside the real one) and `RELAY_CLAUDE_BIN` (which `claude` to run).

Run every command from the repository root, with the system Python: `cd ~/Developer/relay && /usr/bin/python3 -m Host <command>`.

## Run it in development

```sh
cd ~/Developer/relay
export RELAY_HOST_ROOT=~/relay-host-dev RELAY_HOST_PORT=7799
/usr/bin/python3 -m Host plans add a "Personal"
/usr/bin/python3 -m Host plans login a        # open the link, paste the code back
/usr/bin/python3 -m Host pair laptop          # prints a token, once
/usr/bin/python3 -m Host serve                # the daemon: Ctrl-C stops it, sessions keep running
```

In another terminal, with the same two variables:

```sh
/usr/bin/python3 -m Host ls
curl -s -H "Authorization: Bearer <token>" http://127.0.0.1:7799/v1/state
curl -sN -H "Authorization: Bearer <token>" "http://127.0.0.1:7799/v1/events?after=0"
```

A development root signs in its own plans (each plan folder gets its own Keychain item, named after its path). To try things without a subscription, point `RELAY_CLAUDE_BIN` at the fake `claude` the tests use (`Tests/host_fakes.py` writes one).

When you're done: `tmux -L <socket> kill-server` (the socket is in `serve`'s first log line) and delete the folder.

## Install it on the mini

From the mini's GUI session (Terminal there, or over Screen Sharing), not SSH:

```sh
cd ~/Developer/relay
/usr/bin/python3 -m Host install
/usr/bin/python3 -m Host doctor
```

`install` writes `~/Library/LaunchAgents/dev.relay.host.plist` and starts it. The agent runs only in the logged-in GUI session (`LimitLoadToSessionType Aqua`), is restarted if it stops (`KeepAlive`), and runs as `ProcessType Interactive`. The host launches its own copy of Claude Code, kept in `host/claude/<version>/claude` and pinned there on its first start, never the one Claude Code's installer updates (see Claude Code updates below). Logs go to `host/logs/host.log`: each server's start, exit and block, each chat that ends, rests, parks or comes back and why, and what became of each cut-off turn, by ID, never what was asked or answered. A command writes there too, each line marked with it, such as `[python3 -m Host transfer]`. Running `install` again after an update restarts the host; the sessions keep running in tmux.

Then publish the API to your tailnet (HTTPS, tailnet only, nothing on the public internet). Settings › Macs › Remote access › Turn On does this (`POST /v1/access`), and says what's missing first: Tailscale itself, its sign-in, HTTPS certificates for the tailnet, or another site at that address. Relay Host runs Tailscale.app's CLI with `TERM` set, as that binary is a CLI only then; under launchd, which sets none, it tries to open the app. By hand:

```sh
tailscale serve --bg --https=443 http://127.0.0.1:7788
```

Screens then reach it at `https://<mini>.<tailnet>.ts.net`.

Run commands in the GUI session until the host is running: over SSH, neither a command nor `serve` starts the tmux server, and each says so, as one started in an SSH login would run every program there, where Claude Code can't reliably reach the Keychain. Once the LaunchAgent is up, every command is fine over SSH. An SSH session can't read a plan's sign-in, as macOS keeps the login keychain from it, so only the host itself, run by its LaunchAgent, records sign-ins: `plans` and `doctor` show each one as the host last checked it. A host started by hand with `serve` over SSH records none either, so start it with its LaunchAgent (`install`).

## Pair a device

Relay for Mac on the host's Mac makes a pairing link (Make Link…, under "Access to …" on the Mac's page in Relay's Settings), or, over SSH:

```sh
/usr/bin/python3 -m Host pair --link      # relay://pair?host=…&code=…&name=…, once Tailscale publishes the API
/usr/bin/python3 -m Host pair "MacBook"   # a token, printed once, for an address-and-token pairing
```

A link carries the host's tailnet address, its name and a one-time code: Relay for Mac on the other Mac sends the code to `POST /v1/pair`, the one route that needs no token, and gets a token of its own. A code works once, for 15 minutes, and the host keeps only its SHA-256. The same "Access to …" section in Settings lists the Macs paired, and removes one (`DELETE /v1/devices/{id}`), whose token then stops working.

`pair "MacBook"` prints a token once. In Relay for Mac, enter the host's address and the token; the app keeps it in its Keychain. The host stores only the token's SHA-256. Every API request needs `Authorization: Bearer <token>`. `pair` is for a Mac other than the mini, such as the MacBook.

A screen on the mini itself needs no pairing. Each time the host starts, it makes sure of a device for it, "This Mac", whose token it keeps in `host/local-token`: the token and nothing else, readable by your user only, and written whole. A client on the mini reads the file and sends its contents as the Bearer token to `http://127.0.0.1:7788`. The token stays the same when the host restarts, so an app running there stays connected. Delete the file to replace the token: the next start makes a new one, and the old one stops working.

## Ask first, or run without asking

Each Mac's `approvals` setting (Settings › Macs › While Relay runs, setup's "Should Claude ask first?", or `POST /v1/settings {"approvals": "ask"}`) decides what `rc-settings.json` holds. `bypass`, the default and how Relay always ran, adds the PreToolUse hook that answers each tool call allowed and makes bypass the default mode. `ask` leaves both out: servers start chats in Manual when Claude's apps don't say, Claude's apps' own mode holds, and a chat Relay brings back keeps the mode its hooks last reported (Manual for `default`, which `--permission-mode` doesn't take, or for `bypassPermissions`). A change rewrites the file, and with servers running, `keep_settings` starts every server and chat window again on it, chats carried. The release test always checks bypass, whatever the setting: a release that breaks it fails for every Mac. In `ask`, a turn waiting at a permission prompt isn't known to Relay as waiting: a switch carries it on, and Claude asks again in the new account's apps.

## Keep the Mac awake

With `keepAwake` on (Settings › Macs, or `POST /v1/settings {"keepAwake": true}`), Relay Host runs `caffeinate -s -w <its pid>`: the Mac stays awake while it's on power, the display can still sleep, and the assertion ends with the host however it ends. Relay for Mac turns it on as it sets up a Mac that isn't a laptop. A command never holds the Mac awake.

## Turn it off

```sh
/usr/bin/python3 -m Host uninstall
```

Stops Relay Host, removes its LaunchAgent, and stops Relay's tmux server, with every server and chat window in it. The accounts, records and chats stay, for `install` to pick up again. Settings › Macs › Turn Off Relay Host runs it for Relay for Mac's own install.

## Add and sign in plans

```sh
/usr/bin/python3 -m Host plans add b "Work"     # a new plan comes last in priority; the first becomes current
/usr/bin/python3 -m Host plans login b          # prints a link; open it anywhere, sign in, paste the code back
/usr/bin/python3 -m Host plans                  # each plan: current (*), status, who, 5h and 7d usage
```

A plan that isn't current can be removed (`DELETE /v1/plans/{id}`, Settings › Macs › an account's ⋯ › Remove…): Claude Code's own `claude auth logout` signs its folder out, and its row goes. The folder stays, so its ID is never given to another plan. Only `Plans.add` makes a plan's row; whatever reads a plan on a thread of its own (a usage reading, a sign-in check) writes with `HostDB.update`, which never makes one, so a plan removed meanwhile stays gone.

`plans login` runs `claude auth login --claudeai` in tmux window `login-<plan>` and reads its link from the screen. Relay for Mac does the same through `POST /v1/plans` and `POST /v1/plans/{id}/code`, and the host records the sign-in at once. After `plans login`, the host records it at its next check, within 10 minutes, and over SSH `plans login` can't confirm it itself and says so. A plan's status is `ok`, `limited`, `signed_out`, or `cooling` for two minutes after a transfer to it failed. `limited` means a turn failed at a usage limit that still counts, or the plan's `/usage` screen showed the session or the week for all models at 100%, not yet reset. A chat's status line at 100% alone doesn't count: one once read a week as full while `/usage` read 62%. The status line still updates the numbers shown.

The host reads each signed-in plan's `/usage` itself: the current plan's every 5 minutes, and the moment it becomes the current one, and every other plan's every 15, a failed reading again 5 minutes later. A plan whose session, week or model's week resets before its next reading is read 3 minutes after the reset instead: Relay for Mac shows nothing for a window that has reset until a reading shows the new one. Each reading starts its own `claude` in tmux window `usage-<plan>` and closes it once it's read: one left running kept showing the numbers it had fetched after a week was reset mid-way. That `claude` runs no hook and no MCP server, never turns Remote Control on, and is told its session ID, so a transcript of it, if a Claude Code release saved one, is removed after the reading (2.1.330 saves none). It starts with `--no-chrome`, so "Claude in Chrome extension detected" isn't asked; if a release asks it anyway, the host answers Escape, which keeps browser tools off. Besides the session and the week, `/usage` shows a week of each model's own, such as "Current week (Fable)": the host stores and serves each by its name, Relay for Mac shows it under the week, and a model's week at 100% makes no plan limited, as the plan's other models still work. One reading takes about 4 seconds, most of it the `claude` starting. `doctor` warns three days before a sign-in expires. Renew it with Sign in again… on the plan in Relay for Mac, which the panel offers for a plan signed out or within a week of its sign-in's end, or run `plans login` again: either signs in the same plan, where adding it again would make another.

## Chats

A chat starts in Claude's apps, in a folder Relay serves, and runs in that folder's Remote Control server, in bypass mode. Every chat Relay brings back, after a move, a restart or by hand, runs in a window of its own with `claude --resume <id> --remote-control <name> --name <name> --permission-mode bypassPermissions --settings host/rc-settings.json`, so it carries on in the current plan's Claude apps, listed there under its own title and not a name Claude Code makes up. The name is the chat's `customTitle` (Claude Code's `custom-title.json` beside its transcript) or, failing that, Relay's stored title, the first prompt without the @-mentions of files Claude's apps put at its start (a chat that began with only an attachment is named by the file's name), cut at a word to 60 characters with "…"; a chat with neither has no name. A name that starts with "-" is passed as `--remote-control=<name>`, so it can't be read as a flag. The folder is marked trusted in the plan's `.claude.json` first, so no chat stops at the trust prompt.

Since Claude Code 2.1.339, a chat that starts under an account that doesn't own it, as every chat a move takes to another account does, first stops at a question: "This session belongs to another account", with Exit Claude Code, Change login, or Copy to <account> and continue. Until it's answered, the chat's Remote Control stays off and it takes no prompt. So before Relay starts such a chat, it has Claude Code copy it to that account: `claude --resume <id> --fork-session --session-id <new id>`, in a window of its own (`copy-<chat>`) with no Remote Control and none of Relay's hooks, where Relay chooses Copy to <account> and continue, then Continue on "Copy this session to <account>?", and stops that program once the copy is there (`Host/accounts.py`). The chat then starts on the copy as above, and isn't asked again. The original stays with the account it ran on. Claude's apps don't show the copy's messages from before the move: that's Claude Code's own rule for a conversation from another account. A move is your choice to take your chats to that account, so Copy is Relay's answer for you, as turning Remote Control on is. Relay never presses anything else there: Enter only on those two options, after reading them on the screen, and never Escape, which would exit. Who owns a chat is its transcript's last `session-owner` record, whichever program ran it last (T3 Code too), and a plan's account is the one in its folder's `.claude.json`: a chat the account already owns isn't copied. Now and then Claude Code shows its prompt box first and asks only once a message is sent, which Relay never does there, so when the account is known not to own the chat Relay starts the copy again, 3 times in all. If Claude Code doesn't copy it (it never asks, asks something else, or offers no Copy), the chat doesn't start, and the move's notice or the resume says why. A copy cut short by a restart of the host is stopped as the host starts.

```sh
/usr/bin/python3 -m Host ls              # each chat, its state, plan and folder
/usr/bin/python3 -m Host resume <id>     # bring one back by hand
```

States: `starting`, `idle`, `running`, `error` (the last turn failed), `parked` (no program) and `stopped` (no program, cut off mid-turn). A chat window whose program ends comes back on its own when it had a prompt or a reply in the last three days, its cut-off turn carried on once Claude had begun to answer it; any other rests, parked or stopped, until it's brought back by hand. A chat window closes after three days without a prompt or a reply, unless background work still runs in it. When a folder's server ends unseen, in a crash say, its chats can run on without it: Relay ends what it left and brings the chats back in windows of their own, but never while one runs background work, which would stop for good. Then it waits however long that work takes, and a warning says which chats it waits for. Ending, archiving or deleting a chat window's chat in Claude's apps, or opening it on another device, only disconnects its Remote Control, which Claude Code records with code 4090, so Relay then stops its program and parks it: it's never carried or brought back on its own, and `resume` brings it back. Only Claude Code's own record counts, never a screen quoting it, and never a disconnect it offers to reconnect, as when the connection fails: such a chat runs on. A chat a server runs that's ended there rests once it's clear its server isn't stopping, about 30 seconds on; one whose server was stopping comes back with the server's others. A move carries every chat still open, with a prompt or a reply in the last three days; the rest stay on disk.

A chat window whose turn a usage limit stopped ("You've hit your 5-hour limit · resets 9am (America/New_York)") gets the continue message 3 minutes after the reset that message names, once for each stop, if its transcript still ends there: Claude Code's own continue, which it sends some chats a minute or so after a reset, goes first, and a chat it or Charles carried on is left alone. Nothing is typed while something other than Claude's prompt box shows, a turn runs, or a draft is typed in the box: Relay looks again every few seconds. A stop whose reset is more than 6 hours away (a week's limit, say), or that names none (a spend limit), is left for Charles, and so is a chat its folder's server runs, which has no window to type into.

## Attach from a terminal

```sh
/usr/bin/python3 -m Host attach 7f3c     # any unique start of the ID
```

It runs `tmux -L relay attach-session -t relay:<id>`. Detach with Ctrl-b d; the session keeps running. From the MacBook: `mosh <mini> -- sh -c 'cd ~/Developer/relay && /usr/bin/python3 -m Host attach 7f3c'`.

## Watch it live

```sh
/usr/bin/python3 -m Host watch
```

One screen, read afresh every 2 seconds: the active account and its week, with each model's own week its reading has (`freelance active (week 2%, Fable 3%)`), the Claude Code Relay runs, the folders serving, and in red or amber what the panel warns of (Relay Host not answering, a folder blocked, a move under way, a plan signed out or limited); the chats live or active in the last hour, newest first, each working, needs you (a question or a plan to approve waits), idle, starting, failed, or for an hour after, parked or stopped, and `in claude.ai` for one its folder's server runs, after the subagents and background shells its program still runs, as `Sessions.background` counts them for a restart (`9 subagents working`, `2 background shells`, `9 subagents, 1 shell working`); each folder's server; and host.log's last 8 lines, chats named by their titles. Enter watches the chosen chat's window, or a folder's server, which is what a chat in claude.ai shows, read-only: ← → step through the list, q or Esc comes back. It reads host.db read-only, takes no lock of Relay's, and starts, stops or types into nothing of Relay's. While watching, it adds tmux sessions of its own, `relay-watch-<pid>-<n>`, grouped with `relay`, and a control-mode client that keeps Relay's windows at 200 × 50 whatever the terminal's size; all of them go when it comes back.

## Transfer

```sh
/usr/bin/python3 -m Host transfer b
```

Every chat moves to plan b: replies in progress stop, each program is confirmed gone, the servers start again under b, each chat still open (a prompt or a reply in the last three days) resumes under b in its own window, and the ones that were mid-reply get "Continue from where the previous turn stopped. Read the saved conversation and existing tool results before repeating any action.", unless the turn was waiting for Charles (an approval, a question, a plan to approve), which doesn't carry on, and a notice says so. Every chat comes back in bypass, and a turn carries on whatever mode it ran in: Auto, Manual, Accept edits or Plan, as Claude's apps can start a chat. The panel gets one notice, such as "Moved to Work · Personal resets 3:40 PM". A move also stops background work Claude started in a chat (a shell, a Monitor or an agent), which dies with its program. A chat that had some gets this in place of that line, mid-reply or not: "Relay restarted this chat, which stopped the work it had running in the background. Check what that work already finished, start again only what's still needed, and continue from where you left off. Read the saved conversation and existing results before repeating any action. Relay sent this on its own: it doesn't answer or approve anything you were waiting for me to decide." Nothing is sent to a chat whose last turn Charles stopped, that waits for his answer, or whose turn ended in an error other than a usage limit. The notice says which is which: "Moved to Work · asking web-app: Fix the build to restart the background work the move stopped", or "Moved to Work and stopped background work in web-app: Fix the build" for work left stopped. An agent that Claude Code says is waiting on background work of its own counts as running for up to 12 hours. A restart does the same. Claude's prompt cache doesn't carry across plans, so each chat's next turn costs more of the new plan than usual. Moves are by hand only: Switch in the panel, or `transfer`.

## Claude Code updates

Every six hours the host looks for Claude Code's latest release, and tries one newer than the one in use with its release test, on the current plan: a Remote Control server; a chat started as Relay starts its own, whose hooks must report what Relay follows a chat by, stopped mid-turn and then as Relay stops one; the chat moved to another plan with room, copied first to that plan's account as a move copies it; and `/usage`. The test's chats are named "Relay release check" and deleted afterwards. A release that passes is pinned, every launch uses it from then on, and the servers start again on it once no reply or background work (a shell or an agent Claude started in the background) is under way, their chats carried on in windows of their own. A reply or background work holds it however long it takes: Relay never stops either on its own. After an hour of waiting, a warning on every screen names the chats it waits for, with Restart now, which goes at once over that work. Once the servers start again, a notice names each chat that continues in a new session (Claude shows the old one as archived) and any whose background work a Restart now stopped, which Relay asks Claude to restart where it can. The same holds for a restart for `rc-settings.json`: servers that refuse chats ask at once, and a settings file a deploy changed while work ran waits for it, rather than restarting everything as the host starts. A chat window keeps the release it runs until its next resume. One that fails is reported, and the host tries again only with a newer release. The host keeps the version in use and the one before it.

Some releases start with an announcement in place of Claude's prompt box that closes itself after about a minute (2.1.334's "Autocompact now defaults to 400k tokens", whose last line says "Esc to close"). Everywhere the host waits for the prompt box (the release test's chats, a chat window's continue message, a `/usage` reading) it answers one with Escape, which closes it as its timeout does and changes no setting, again every 3 seconds while it stays, never while the box is up or a turn runs, and never Enter, which would pick the notice's first option. Its words aren't logged, only that a window showed one. The same places answer "Claude in Chrome extension detected", which an account that has never answered it is asked as each `claude` starts, with an Escape that comes again every 3 seconds while it shows (a dialog not yet taking keys loses one): it keeps browser tools off, as they were (the `/usage` reader's `--no-chrome` normally prevents it), and Enter is never sent.

```sh
/usr/bin/python3 -m Host claude check          # try the latest release now, and use it if it passes
/usr/bin/python3 -m Host claude use 2.1.332    # go back to the version before, or forward again
```

## Health

```sh
/usr/bin/python3 -m Host doctor
```

Checks Claude Code, tmux, each plan's sign-in, expiry and shared-home links, Relay's copy of the hook (that it's there and runs), disk space, the LaunchAgent and Tailscale. It exits 1 when any check fails. The same list is `GET /v1/doctor`.

## API in brief

Everything is in the contract (`docs/superpowers/specs/2026-11-25-relay-host-api.md`). A screen loads `GET /v1/state`, then follows `GET /v1/events` from its `lastSeq` with `Last-Event-ID` or `?after=`. Events are stored before they're sent, numbered, and each goes out once per connection; `: ping` comes every 15 seconds. A stream opened with no cursor starts with what happens next.

The stream also carries Relay Host's own record of each chat (`session.moved`, `message.user` and `prompt.status`), which no screen reads: Claude's own apps show what a chat did, so none of them holds what was asked or answered. The spool file of a chat at rest is emptied once read.

## Tests

```sh
/usr/bin/python3 -B -m unittest discover -s Tests
```

The host's tests are `Tests/test_host_*.py`. They never run the real `claude`: a fake one (`Tests/host_fakes.py`) records its arguments and environment, prints a sign-in link, plays a session through the real hook command, and stays up until it's killed. Each test gets a temp folder and its own tmux socket (`relay-host-test-<pid>-<n>`), killed afterwards. The ingest tests read real Claude Code 2.1.330 hook records from `Tests/fixtures/host-hooks-2.1.330.jsonl`.
