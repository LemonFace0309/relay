# Relay

Relay keeps your Claude Code chats running on a Mac that stays on, under each of your Claude accounts, and moves every chat to another account when one runs out.

You use the chats from Claude's own apps: the desktop app, [claude.ai/code](https://claude.ai/code) and the Claude app on your iPhone. Relay serves your folders to them through Claude Code's Remote Control, from a Mac mini, an iMac, or the Mac you're on.

- **Always on.** Each folder you choose shows up in Claude as a place to start chats, on any device. Chats keep running when your laptop sleeps, and come back by themselves after a restart or a crash.
- **Every account.** Add each Claude subscription you have. The menu bar shows each one's 5-hour window and its week, and Switch moves every chat to another account in a few seconds, and can open Claude as that account, already signed in. Replies that were cut off carry on there.
- **Up to date, safely.** Relay tries each new Claude Code release on your Mac before it uses it, and stays on the one that works if a release breaks something Relay relies on.
- **Your sign-ins stay put.** Each account signs in with Claude Code's own `claude auth login`, kept in that Mac's Keychain. Relay never reads, copies or moves a sign-in token.

## What you need

- A Mac with Apple silicon on macOS 14 or later, that stays on. A Mac mini is ideal; a MacBook works while it's awake.
- A Claude subscription (Pro, Max, Team or Enterprise): Remote Control needs a claude.ai sign-in.
- On that Mac: Apple's Command Line Tools, [tmux](https://github.com/tmux/tmux) and [Claude Code](https://docs.anthropic.com/en/docs/claude-code). Setup checks for each, and gives you the command for any that's missing.
- To use it from another Mac: [Tailscale](https://tailscale.com) on both, signed in to one account, with HTTPS certificates turned on for your tailnet (Tailscale's admin console › DNS).

## Set it up

Open Relay for Mac. Setup takes about five minutes:

1. **Where should Claude run?** Choose This Mac to run Relay here, or Another Mac to pair with Relay on a Mac you've already set up.
2. **This Mac:** Relay checks for what it needs, installs Relay Host, offers to keep the Mac awake while it's plugged in, and asks whether Claude should ask first before it uses a tool.
3. **Your Claude account:** sign in on the page that opens, and paste back the code it shows. Add more accounts now or later.
4. **Folders:** choose the folders to work in. Each one becomes an environment in Claude's apps.
5. Open Claude, pick one of your folders, and start a chat. On your iPhone, it's in the Claude app under Code.

Relay lives in the menu bar from then on: your accounts and their usage, Switch, your folders, and the Claude Code your Mac runs.

### A Mac mini you use from your laptop

1. Set Relay up on the mini first, as This Mac (in person or over Screen Sharing).
2. On the mini, open Relay's **Settings**, choose **This Mac**, turn on **Remote access** (Relay asks Tailscale to publish it to your tailnet, and nowhere else), and under **Access to this Mac** choose **Make Link…**. Copy the link.
3. On your laptop, open Relay for Mac, choose **Another Mac**, and paste the link. With Universal Clipboard, copying on the mini is enough. A link works once, for 15 minutes.

The laptop now shows the mini's accounts and folders, and can switch accounts, add accounts and serve folders there. Pair as many Macs as you like. The mini's page in Settings lists each one, and removes one.

### More than one Mac running Relay

Relay can run on several Macs at once: a mini at home, a Mac Studio at work, and your laptop itself. Each runs the chats in its own folders, under its own current account. The menu bar shows one at a time, named at the top of the panel: choose its name to show another. In Settings, each Mac has a page of its own.

## Switching accounts

Choose Switch on an account in the menu bar. Relay stops each chat, confirms it's gone, starts your folders again under that account, and brings back every chat from the last day, with replies that were cut off carried on. Claude's prompt cache doesn't carry across accounts, so each chat's next reply costs a little more than usual.

A chat shows in the Claude apps of the account it runs on, so after a switch your chats are under the new account. You never need to sign out to see them:

- **The Claude app on a Mac:** turn on Settings › Claude app › Open Claude when you switch. Relay keeps a copy of the Claude app for each account, signed in once, and opens the new account's Claude when you switch. Claude · Relay, which it puts in Applications, opens the one in use from Spotlight or Raycast.
- **Your phone:** the Claude app keeps every account signed in and switches between them.
- **A browser:** a profile per account.

[docs/switching-accounts.md](docs/switching-accounts.md) says how to set each one up.

## How safe is it

Each Mac that runs Relay makes one choice for its chats, at setup and on its page in Settings:

- **Run without asking.** Claude's tools run without asking for permission, whatever mode Claude's apps started the chat in, so work carries on while you're away. Claude's questions and plans to approve still reach you. Serve only folders you'd let Claude work in unattended, on a Mac you'd let it work on.
- **Ask in Claude's apps.** Each chat keeps the mode you chose in Claude's apps (Manual, Auto, Accept edits or Plan), and Claude asks there before it runs a command or changes a file. A switch or a restart brings each chat back in its own mode.

Changing it starts that Mac's folders and chats again, their chats carried.

- Relay Host listens on 127.0.0.1 only. Another Mac reaches it through Tailscale, on your tailnet, never the public internet.
- Every request needs a device token. Relay Host stores only each token's SHA-256, and a pairing link carries a one-time code, not a token.
- Relay never holds a prompt, a question or an approval, and only pastes one message of its own: "continue", into a reply that a switch or a restart cut off.
- Your Claude settings, CLAUDE.md, skills and MCP servers are shared by every account, and Relay never changes them.

## Turning it off

Settings › This Mac › **Turn Off Relay Host** stops its folders and chats and keeps it from starting at login. Your accounts and records stay in `~/Library/Application Support/Claude Relay`, for when you set it up again. Delete that folder too to remove everything.

## When something's wrong

- **A folder says Blocked:** Claude's desktop app serves that folder on the same Mac. Turn Remote Control off for it there, and Relay takes it over within 5 minutes.
- **Chats drop when the Mac sleeps:** turn on Keep awake while plugged in, in Settings › This Mac, or set the Mac's Energy settings so it doesn't sleep.
- **Another Mac can't reach it:** check that Tailscale is connected on both, and that remote access is on in Settings on the Mac that runs Relay.
- **An account says Signed out:** choose Sign in again… on it in the menu bar.
- **Host Checks…** in the gear menu runs Relay Host's own health checks.

## Build it yourself

Relay needs Swift 6.2 or later and the system Python 3.9 from the Command Line Tools.

```sh
/usr/bin/python3 -m unittest discover -s Tests -p "test_*.py"   # Relay Host
swift test                                                      # Relay for Mac's model
scripts/build-mac-client.sh                                     # signs .build/Relay for Mac.app
```

The app carries its own copy of Relay Host (`Contents/Resources/RelayHost`), installs it to `~/Library/Application Support/Claude Relay/runtime`, and keeps that copy up to date. A Relay Host installed from a checkout of this repository (`python3 -m Host install`) is left as it is, and the app connects to it.

[DEVELOPING.md](DEVELOPING.md) covers working on Relay: trial runs that touch nothing of your real setup, the mock host, and how each screen is checked. [HANDOFF.md](HANDOFF.md) is for whoever works on Relay next, and [VERIFICATION.md](VERIFICATION.md) says what has been checked and how.

## Where things are

- `Host/`: Relay Host, Python 3.9 standard library only. [Host/README.md](Host/README.md) covers it in detail.
- `Sources/RelayForMac`: Relay for Mac, the menu bar app, setup and Settings. `Sources/RelayHostKit`: its model and API client. `Sources/ClaudeCopies`: a copy of the Claude app for each account, and `Sources/ClaudeRelay`: Claude · Relay, which opens the one in use.
- `docs/superpowers/specs/2026-11-25-relay-host-api.md`: the API, which both parts follow exactly.
- `Contracts/`: the contract suite, which runs the real `claude` against what Relay Host relies on.
- `Tests/`: the Python tests and the Swift tests (`RelayHostKitTests`, `ClaudeCopiesTests`).
