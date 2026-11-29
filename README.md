# Relay

Relay runs Charles's Claude Code work on his Mac mini under several Claude subscriptions ("plans"), one at a time, and moves everything from one to another when he says so. The conversations live in Claude's own apps (the desktop app, claude.ai/code and the phone), through the Remote Control server Relay runs on the mini for each folder it serves.

It has two parts:

- **Relay Host** (`Host/`, Python 3.9 standard library only) runs on the mini, started by its LaunchAgent. It keeps each plan's sign-in and usage, reading each plan's `/usage` with a `claude` started for that reading, the active plan's every 5 minutes and the others' every 15, runs one `claude remote-control` server per served folder under the current plan, brings chats back after a restart, moves everything to another plan when asked, and tries each new Claude Code release on the mini before it uses it. Its API listens on `127.0.0.1:7788`, and `tailscale serve` publishes it to the tailnet. [Host/README.md](Host/README.md) covers it in detail.
- **Relay for Mac** (`Sources/RelayForMac`, with its API client in `Sources/RelayHostKit`) is a menu bar panel for that API, run on the MacBook and on the mini, where a plan is an account: each account's usage and sign-in (its 5-hour window and its week, each with when it resets, each model's own week such as Fable's under it, and how old a reading is once it's past twice how often the mini reads it), Switch, which moves everything to that account, Add account…, the folders the mini serves and Add folder…, the Claude Code in use and what's new about it, and the notices that ask something of Charles. A notice dismissed on one Mac disappears on the other, and switching the active account from either shows on both. It opens at login, and the gear menu has an Open at login toggle.

Relay never reads, copies or moves a sign-in token. Each plan signs in with Claude Code's own `claude auth login --claudeai` on the mini, and the sign-in stays in the mini's Keychain.

## Set up the mini

A new mini needs its groundwork first (tmux, Claude Code, Tailscale, Remote Login, automatic login): [docs/mini-setup-prompt.md](docs/mini-setup-prompt.md). Then, in the mini's GUI session (Terminal there, or Screen Sharing), not over SSH:

```sh
cd ~/Developer/relay
/usr/bin/python3 -m Host install     # writes the LaunchAgent dev.relay.host and starts it
/usr/bin/python3 -m Host doctor
tailscale serve --bg --https=443 http://127.0.0.1:7788
```

`scripts/deploy-host.sh` does the same from the MacBook over SSH, copying the repository there first. [HANDOFF.md](HANDOFF.md) says how a change reaches the mini after that.

## Pair a Mac

On the mini:

```sh
/usr/bin/python3 -m Host pair "MacBook"
```

It prints a token once. In Relay for Mac, choose Pair…, then enter the mini's address (`https://<mini>.<tailnet>.ts.net`) and the token. The app keeps the token in its Keychain, and the host keeps only its SHA-256.

Relay for Mac on the mini itself needs no pairing. Relay Host keeps a token for it in `~/Library/Application Support/Claude Relay/host/local-token` (mode 0600), and the app there reads it and connects to `http://127.0.0.1:7788`. Its footer reads "This Mac · Claude Code <version>", or "Relay Host not answering" in amber.

## Add a plan

In Relay for Mac, choose Add account…, name it, open the sign-in page it shows, sign in with that Claude account and paste the code back. On the mini, the same is:

```sh
/usr/bin/python3 -m Host plans add b "Work"
/usr/bin/python3 -m Host plans login b
```

The first plan becomes the current one. To work under another, choose Switch on its row, or run `/usr/bin/python3 -m Host transfer b`: the servers start again under it, and each chat from the last day carries on there.

## Watch the mini

`/usr/bin/python3 -m Host watch` is one live screen of what Relay is doing on the mini: the active account and its week, with each model's own week its reading has (`c.liu0309 active (week 2%, Fable 3%)`), the Claude Code it runs and any problem, in the panel's words; the chats live or active in the last hour, each with the subagents and background shells its program still runs (`9 subagents working`), as a restart would wait for them; each folder's server; and Relay Host's latest log lines. ↑↓ choose, Enter watches a chat or a server live, read-only (← → step to the others, q or Esc comes back), and q quits. It changes nothing of Relay's. On the mini, `~/Desktop/Relay – watch.command` opens it in Terminal (it links to `scripts/watch-mini.command`); from the MacBook, run `ssh -t charless-mac-mini-m6 'cd ~/Developer/relay && /usr/bin/python3 -m Host watch'`.

## Build and test

Relay needs an Apple Silicon Mac with macOS 14 or later, Swift 6.2 or later, and the system Python 3.9 from the Xcode Command Line Tools.

```sh
/usr/bin/python3 -m unittest discover -s Tests -p "test_*.py"
swift test
scripts/build-mac-client.sh          # signs .build/Relay for Mac.app, and installs nothing
```

On both Macs the app lives at `~/Applications/Relay for Mac.app`: build it, then copy `.build/Relay for Mac.app` there. On the mini, build from a window of Relay's tmux server (`tmux -L relay`), because codesign needs the login keychain, which plain SSH can't reach.

`scripts/mock-host.py` stands in for Relay Host, for working on the panel without the mini. `Contracts/` runs the real `claude` against what Relay Host relies on: see [Contracts/README.md](Contracts/README.md).

## Where things are

- `Host/`: Relay Host. Its API, which both parts follow exactly, is [docs/superpowers/specs/2026-11-25-relay-host-api.md](docs/superpowers/specs/2026-11-25-relay-host-api.md).
- `Sources/RelayHostKit` and `Sources/RelayForMac`: Relay for Mac.
- `Contracts/`: the contract suite, and its results for each Claude Code version.
- `Tests/`: the Python tests (`test_host_*.py`, `test_contracts_*.py`) and the Swift tests (`RelayHostKitTests`).
- `scripts/`: building Relay for Mac, deploying Relay Host, and the mock host.
- `docs/superpowers/`: the designs and plans, kept as history. The current design is [docs/superpowers/specs/2026-11-26-relay-on-remote-control-design.md](docs/superpowers/specs/2026-11-26-relay-on-remote-control-design.md).

[HANDOFF.md](HANDOFF.md) is for whoever works on Relay next, and [VERIFICATION.md](VERIFICATION.md) says what has been checked and how.
