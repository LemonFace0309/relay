# Relay Host

Relay Host runs on the Mac mini and keeps your Claude Code sessions going there, under several Claude subscriptions ("plans"), one plan at a time. Every screen drives them through one small API.

- Each session is interactive `claude` in its own window of a private tmux server (`tmux -L relay`, session `relay`), started in the mini's logged-in GUI session, so it can use the Keychain, the Simulator and browsers. tmux owns the sessions: restarting or upgrading the host never stops one.
- Claude Code's hooks and status line go to a spool (`Host/hook.py`). The host turns them into numbered events in SQLite, and screens follow them live.
- Prompts are pasted only into an idle session, once. A prompt counts as delivered when Claude Code's own UserPromptSubmit hook says so.
- Permission requests, questions and plan approvals wait up to 25 minutes for a screen. If nobody answers, Claude's own dialog stays in the terminal. Relay never answers on its own.
- **Transfer all** moves every session to another plan at once: it stops each program, confirms it's gone by pid and start time, resumes the same conversation under the other plan, and tells the sessions that were mid-reply to continue. A journal lets a restarted host finish a transfer that was cut short. When the current plan runs out, this happens on its own (on by default).

Relay never reads, copies or moves sign-in tokens. Each plan signs in with Claude Code's own `claude auth login --claudeai`, and the sign-in stays in the mini's Keychain.

The design is `docs/superpowers/specs/2026-11-21-relay-host-design.html` (sections 4 to 7). The API is `docs/superpowers/specs/2026-11-25-relay-host-api.md`.

## Where it keeps things

On the mini:

- Host state (database, spool, overlay, logs): `~/Library/Application Support/Claude Relay/host`
- Plan folders, one `CLAUDE_CONFIG_DIR` each: `~/Library/Application Support/Claude Relay/profiles/<plan>`. Everything in them but `.claude.json` links to the one Claude home, so a conversation written under one plan is already on the other's disk.
- The shared Claude home: `~/.claude`. Your `settings.json` is never changed: Relay's hooks come in through `--settings host/overlay.json`.
- tmux socket `relay`, API on `127.0.0.1:7788`.

For development, `RELAY_HOST_ROOT=<folder>` puts all of it in that folder instead: `<folder>/host`, `<folder>/relay` (the plan folders) and `<folder>/home` (a stand-in Claude home), with its own tmux socket (`relay-dev-…`), so it can't touch the mini's real setup. Other overrides: `RELAY_HOST_PORT`, `RELAY_HOST_SOCKET`, `RELAY_HOST_PROJECTS` (the folder `/v1/projects` lists, `~/Developer` by default) and `RELAY_CLAUDE_BIN` (which `claude` to run).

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
/usr/bin/python3 -m Host new ~/Developer/gleam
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

`install` writes `~/Library/LaunchAgents/dev.relay.host.plist` and starts it. The agent runs only in the logged-in GUI session (`LimitLoadToSessionType Aqua`), is restarted if it stops (`KeepAlive`), and runs as `ProcessType Interactive`. The host launches its own copy of Claude Code, kept in `host/claude/<version>/claude` and pinned there on its first start, never the one Claude Code's installer updates (see Claude Code updates below). Logs go to `host/logs/host.log`. Running `install` again after an update restarts the host; the sessions keep running in tmux.

Then publish the API to your tailnet (HTTPS, tailnet only, nothing on the public internet):

```sh
tailscale serve --bg --https=443 http://127.0.0.1:7788
```

Screens then reach it at `https://<mini>.<tailnet>.ts.net`.

Run commands in the GUI session until the host is running: a command that has to start the tmux server itself would otherwise start it in an SSH login, where Claude Code can't reliably reach the Keychain. Once the LaunchAgent is up, every command is fine over SSH. An SSH session can't read a plan's sign-in, as macOS keeps the login keychain from it, so only the host itself, run by its LaunchAgent, records sign-ins: `plans` and `doctor` show each one as the host last checked it. A host started by hand with `serve` over SSH records none either, so start it with its LaunchAgent (`install`).

## Pair a device

```sh
/usr/bin/python3 -m Host pair "MacBook"
```

It prints a token once. In Relay for Mac, enter the host's address and the token; the app keeps it in its Keychain. The host stores only the token's SHA-256. Every API request needs `Authorization: Bearer <token>`.

## Add and sign in plans

```sh
/usr/bin/python3 -m Host plans add b "Work"     # a new plan comes last in priority; the first becomes current
/usr/bin/python3 -m Host plans login b          # prints a link; open it anywhere, sign in, paste the code back
/usr/bin/python3 -m Host plans                  # each plan: current (*), status, who, 5h and 7d usage
```

`plans login` runs `claude auth login --claudeai` in tmux window `login-<plan>` and reads its link from the screen. Relay for Mac does the same through `POST /v1/plans` and `POST /v1/plans/{id}/code`, and the host records the sign-in at once. After `plans login`, the host records it at its next check, within 10 minutes, and over SSH `plans login` can't confirm it itself and says so. A plan's status is `ok`, `limited` (a window at 100% that hasn't reset), `signed_out`, or `cooling` for two minutes after a transfer to it failed. `doctor` warns three days before a sign-in expires; run `plans login` again to renew it.

## Start sessions

```sh
/usr/bin/python3 -m Host new ~/Developer/gleam                # on the current plan
/usr/bin/python3 -m Host new ~/Developer/relay --model opus --permission-mode acceptEdits
/usr/bin/python3 -m Host ls
```

The project folder is marked trusted in the plan's `.claude.json` first, so no session stops at the trust prompt. Permission modes are `default`, `acceptEdits` and `plan`; nothing that skips permission prompts.

States: `starting`, `idle`, `running`, `needs_you` (a request is waiting), `error` (the last turn failed), `parked` (no program; the next prompt starts it) and `stopped` (no program, and nothing is resent until you resume it). A program that ends while idle is parked; one that ends mid-turn, or crashes, is stopped. After the mini restarts, idle sessions come back parked and mid-turn ones stopped.

```sh
/usr/bin/python3 -m Host resume <id>     # start a stopped session again
```

## Attach from a terminal

```sh
/usr/bin/python3 -m Host attach 7f3c     # any unique start of the ID
```

It runs `tmux -L relay attach-session -t relay:<id>`. Detach with Ctrl-b d; the session keeps running. From the MacBook: `mosh charless-mac-mini-m6 -- sh -c 'cd ~/Developer/relay && /usr/bin/python3 -m Host attach 7f3c'`.

## Transfer

```sh
/usr/bin/python3 -m Host transfer b
```

Every session moves to plan b: replies in progress stop, each program is confirmed gone, each conversation resumes under b in its own window, and the ones that were mid-reply get "Continue from where the previous turn stopped. Read the saved conversation and existing tool results before repeating any action." Each timeline gets one line, such as "Moved to Work · Personal resets 3:40 PM". A prompt sent during a transfer waits and goes once its session is back. Claude's prompt cache doesn't carry across plans, so each session's next turn costs more of the new plan than usual.

Automatic transfer: when the current plan runs out (a turn fails with `rate_limit`, or the status line shows a window at 100%), the host moves everything to the next plan in priority order that isn't limited, signed out or cooling. If there is none, it says so once and waits. Turn it off or on with `POST /v1/settings {"autoTransfer": false}` (the switch in Relay for Mac).

## Claude Code updates

Every six hours the host looks for Claude Code's latest release, and tries one newer than the one in use with its release test, on the current plan: a Remote Control server, a chat that's stopped mid-turn, the chat resumed under another plan with room, and `/usage`. The test's chats are named "Relay release check" and deleted afterwards. A release that passes is pinned, every launch uses it from then on, and what already runs starts again on it once no reply is under way. One that fails is reported, and the host tries again only with a newer release. The host keeps the version in use and the one before it.

```sh
/usr/bin/python3 -m Host claude check          # try the latest release now, and use it if it passes
/usr/bin/python3 -m Host claude use 2.1.332    # go back to the version before, or forward again
```

## Health

```sh
/usr/bin/python3 -m Host doctor
```

Checks Claude Code, tmux, each plan's sign-in, expiry and shared-home links, disk space, the LaunchAgent and Tailscale. It exits 1 when any check fails. The same list is `GET /v1/doctor`.

## API in brief

Everything is in the contract (`docs/superpowers/specs/2026-11-25-relay-host-api.md`). A screen loads `GET /v1/state`, then follows `GET /v1/events` from its `lastSeq` with `Last-Event-ID` or `?after=`. Events are stored before they're sent, numbered, and each goes out once per connection; `: ping` comes every 15 seconds. A stream opened with no cursor starts with what happens next.

Beyond the contract (it only grows): `POST /v1/sessions/{id}/resume`, and the events `session.updated` (a session's title, model or permission mode changed), `settings` (autoTransfer changed) and `request.answered` with `"status": "expired"` when a request stops waiting on screens (its hold ran out, or it was answered in the terminal).

## Tests

```sh
/usr/bin/python3 -B -m unittest discover -s Tests
```

The host's tests are `Tests/test_host_*.py`. They never run the real `claude`: a fake one (`Tests/host_fakes.py`) records its arguments and environment, prints a sign-in link, plays a session through the real hook command, and stays up until it's killed. Each test gets a temp folder and its own tmux socket (`relay-host-test-<pid>-<n>`), killed afterwards. The ingest tests read real Claude Code 2.1.330 hook records from `Tests/fixtures/host-hooks-2.1.330.jsonl`.
