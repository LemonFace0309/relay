# Relay handoff

Relay is Relay Host, on Charles's Mac mini, and Relay for Mac, its menu bar panel, which runs on both Macs. (It replaced an older menu bar app that switched accounts locally; that app is gone.) [README.md](README.md) says what each does and how to set them up, and [Host/README.md](Host/README.md) covers the host in detail.

## Read first

- The design: [docs/superpowers/specs/2026-11-26-relay-on-remote-control-design.md](docs/superpowers/specs/2026-11-26-relay-on-remote-control-design.md). Conversations live in Claude's own apps, through Remote Control. Relay keeps the accounts: their sign-ins and usage, moving everything between them, and Claude Code's updates.
- The API, which Relay Host and Relay for Mac both follow exactly: [docs/superpowers/specs/2026-11-25-relay-host-api.md](docs/superpowers/specs/2026-11-25-relay-host-api.md). Change it with every change to the API.
- The host's design, sections 4 to 7: [docs/superpowers/specs/2026-11-21-relay-host-design.html](docs/superpowers/specs/2026-11-21-relay-host-design.html).

## What always holds

- One conversation never runs in two programs. Relay starts a chat again only once its old program is confirmed gone, by pid and start time.
- Relay never holds a prompt, question or approval. `host/rc-settings.json` has hooks for SessionStart, UserPromptSubmit, Stop, StopFailure and SessionEnd, which only report, and, on a Mac whose `approvals` is `bypass` (Charles's, and the default), one PreToolUse hook that answers "allow" at once and leaves out AskUserQuestion and ExitPlanMode, so Claude's questions and plans still reach Charles. In bypass the file stays byte for byte what it always was, so no deploy restarts anything for it.
- Relay never makes Claude do work Charles didn't ask for. The only prompt it pastes is its continue message: into a turn that a move, a restart or a crash cut off, and, as he asked on 5 December 2026, into a chat window a usage limit stopped, 3 minutes after the reset Claude Code named, if nothing has carried it on by then. As he asked on 9 December 2026, a move or a restart that stops a chat's background work pastes a second kind, asking Claude to restart what's still needed, into a chat whose turn had ended or would carry on: never one whose last turn he stopped, that waits for his answer, or that an error other than a usage limit ended, and it says it approves nothing.
- Moves are by hand only: Switch in the panel, or `python3 -m Host transfer`.
- Every Claude Code launch goes through `Host.plans.claude_command`, with the binary Relay pinned (`cfg.claude()`). Nothing touches `~/.local/bin/claude`.
- Relay Host is Python 3.9 standard library only.
- Relay never reads, copies or moves a sign-in token, cookie or Keychain item.
- Copy is plain English in sentence case, and labels have no trailing periods.
- A pairing link carries a one-time code, never a token, and the host keeps only codes' and tokens' SHA-256.
- Relay for Mac never installs over a Relay Host it didn't install: a LaunchAgent running from another folder, as the mini's checkout, is only connected to.
- Only `Plans.add` makes a plan's row. Everything else writes a plan with `HostDB.update`, so a removed plan stays gone.

## Deploy

Push the branch to the mini from the MacBook:

```sh
GIT_SSH_COMMAND="ssh -o BatchMode=yes -o HostKeyAlias=<mini>.local" git push <you>@<mini>:Developer/relay relay-host-core:refs/remotes/macbook/relay-host-core
```

Then, over SSH on the mini: `git merge --ff-only macbook/relay-host-core && launchctl kickstart -k gui/$(id -u)/dev.relay.host`. First check that no move's journal is open (`select count(*) from transfers where finished is null` in `~/Library/Application Support/Claude Relay/host/host.db`) and that no turn is running. Relay for Mac is built with `scripts/build-mac-client.sh`, which writes `.build/Relay for Mac.app`. Quit the running app, copy the build to `~/Applications/Relay for Mac.app` and open it. Do this on both Macs. On the mini, build from a window of Relay's tmux server (`tmux -L relay`): codesign needs the login keychain, which plain SSH can't reach. When the API changes shape, deploy the app before the host.

## What the code doesn't show

- Relay for Mac on the mini connects to its own host with the token in `host/local-token`, and needs no pairing. The MacBook pairs once with `python3 -m Host pair <device>`. Both apps follow the host's events, so a dismissed notice (`notice.dismissed`) and a switched account show on both Macs. The app registers itself as a login item, on by default, with an Open at login toggle in the gear menu.
- Over plain SSH, macOS keeps the login keychain from Claude Code, which then says every plan is signed out. Only Relay Host's own process, in Charles's login session, records sign-ins, and a command over SSH shows that record. Anything that launches `claude` by hand runs in a window of Relay's tmux server (`tmux -L relay`), never straight over SSH.
- A folder can be served by one Remote Control server per Mac. If the mini's Claude app serves one of Relay's folders, it can take it in the moment a Relay server restarts: Relay's server exits 69, the folder shows blocked, and Relay tries again every 5 minutes. A server that ended unseen (a `kill -9`, or the mini restarting) leaves its registration with Claude's service for about 3 minutes, and a start meanwhile exits 69 too, with "already served by a terminal" and nothing on the mini serving the folder. Relay tells that apart: the folder shows Starting… ("Waiting for the old Remote Control registration to expire (about 3 minutes)."), not an error, and Relay tries again every 20 seconds. After a restart of the mini it knows a server was never stopped by Relay (`server_unstopped:<folder>` in the store, cleared when Relay stops one). Refused so for 5 minutes, or exiting any other way, the folder is in error.
- Since 2.1.339, Claude Code asks "This session belongs to another account" (Exit Claude Code, Change login, or Copy to <account> and continue) before it carries on a conversation under an account its transcript doesn't name as the owner, and the chat's Remote Control stays off until it's answered. Every move to another account hits it. Relay has Claude Code make the copy first, in a program of its own with no Remote Control, choosing Copy then Continue, and starts the chat on the copy (`Host/accounts.py`, `Sessions._carry_over`). The original stays with the old account, and Claude's apps show nothing of the copy from before the move. Relay never presses Enter on the other options, or Escape, which exits. A transcript with no `session-owner` record isn't asked about. Now and then the question waits for the first message instead, so a copy known to be needed is tried 3 times. The last owner is whoever ran the conversation last: T3 Code resumes Relay's parked chats under other accounts too, so a row's plan says nothing of it. The release check's move step makes the copy the same way. Every release from 2.1.339 to 2.1.350 failed that step until this was in, and Relay stayed on 2.1.337.
- Claude Code registers a new Remote Control environment each time a server starts, so a phone chat open on the old one shows "Not connected" after a restart. There's no fix for it in Claude Code 2.1.332.
- Each new Claude Code release passes Relay's release test on the mini (`Host/release_check.py`) before Relay pins it. The contract suite (`Contracts/`) checks the assumptions under that.

## Since the launch work (30 November 2026)

Relay was made for anyone to set up, as well as Charles: [docs/superpowers/specs/2026-11-30-launch-design.md](docs/superpowers/specs/2026-11-30-launch-design.md) has the decisions and the design, and [DEVELOPING.md](DEVELOPING.md) the trial runs and captures that check each screen without touching the real setup.

- Relay for Mac follows any number of Macs (`HostList`), one at a time in the panel, switched from the Mac's name at the panel's top. On first launch it migrates the one pairing it had (`hostURL` in the defaults, the token in the Keychain, whose service and account are unchanged). The bundle ID is still `com.charles.relayformac`.
- Setup (`Sources/RelayForMac/Setup`) opens by itself when the app knows no Mac. This Mac installs the Relay Host inside the app to `Claude Relay/runtime`, and the app updates that copy when its own is newer (`runtime/BUILD`). On the mini, Relay Host runs from `~/Developer/relay`, so the app connects to it and changes nothing.
- `relay://pair?…` and `relay://setup` are the app's URL scheme (`CFBundleURLTypes`, written by `scripts/build-mac-client.sh`).
- New host routes: `POST /v1/pair` (no token), `POST /v1/pairings`, `GET`/`DELETE /v1/devices`, `GET`/`POST /v1/access`, `POST /v1/settings`, `DELETE /v1/plans/{id}`, and `?path=` on `/v1/projects`. A new host no longer serves a fixed list of Charles's folders: setup asks.
- Notices name the host's own Mac (`Host.access.where`) instead of "the mini". The tests pin it to "the mini".
- Each Mac's `approvals` (bypass or ask) is chosen at setup and on each Mac's page in Settings (since 30 November, later that day). Charles's Macs stay on bypass.
- Claude as each account (1 December): Settings › Claude app › Open Claude when you switch keeps a copy of the Claude app for each account (`Sources/ClaudeCopies`) in `Claude Relay/Claude apps/<Mac>/<letter>`, opens the new account's on a switch and quits the one it left (`Sources/RelayForMac/ClaudeApps.swift`), and puts Claude · Relay (`Sources/ClaudeRelay`, built into the app's `Contents/Helpers`) in `~/Applications`. Claude · Relay reads `in-use.json`, so it works while Relay isn't running. Claude doesn't keep one process to a data folder, so nothing may open a copy that runs. Since 2 December every copy opens from Relay's own copy of the Claude app, `Claude apps/App.noindex/Claude (Relay).app` (`ClaudeApp.relayCopy`): macOS tells apps with one bundle ID apart by path, so the user's own Claude stays a separate app, and Spotlight skips `.noindex`, so it never lists Relay's. The copy is an APFS clone of the installed app (`clonefile`, under a temporary name, then renamed), made when missing and never touched after, as Claude's own updater keeps it current. A copy left half made beside it (`.*.making`) goes once it's 10 minutes old (`clearLeftovers`). A failed clone opens the installed app, as before, and `ClaudeApp.installed(outside:)` is never the copy.
- Still to do before a public download: a Developer ID signature and notarization (`scripts/build-mac-client.sh` signs with Apple Development or ad hoc).

## Tests

```sh
/usr/bin/python3 -m unittest discover -s Tests -p "test_*.py"
swift test
```

Both pass before every commit, and `swift build` has no warnings. The host's tests never run the real `claude`: `Tests/host_fakes.py` writes a fake one, and each test gets a temp folder and a tmux socket of its own. Two runs of the Python suite at once, in two checkouts, can trip each other up: some tests use fixed chat IDs, and each run's fake programs show in the other's listing of the Mac's processes.
