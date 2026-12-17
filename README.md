# Relay

Relay keeps your Claude Code chats running on a Mac that stays on, with all your Claude accounts signed in there. When one account runs low, Switch moves every chat to another, and you carry on in Claude's own apps.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/menu-bar-panel-dark.png">
    <img src="docs/images/menu-bar-panel-light.png" width="370" alt="Relay's menu bar panel on the host. Three Claude accounts, Personal, Work and Client, each show their 5-hour and weekly usage. Personal is in use with 92% of its week gone, shown in amber, and a Switch button sits beside Work. Below are the folders api, ios-app and web-app.">
  </picture>
</p>

## Why

You pay for more than one Claude plan, or use a team's seats, and you keep hitting the limit on one while the others sit idle. Moving to another means signing out, signing back in and finding the chat you were in. And Claude Code on a laptop stops when the lid closes.

Relay moves the work to a Mac that stays on, where each account signs in once and stays signed in. The menu bar shows how much of each account is left. When one runs low, one click moves every chat to another account, where Claude remembers the whole conversation, and a reply that was cut off carries on by itself.

## How it works

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/how-it-works-dark.svg">
  <img src="docs/images/how-it-works-light.svg" alt="Claude's apps (the desktop app, claude.ai/code and Claude on iPhone) connect through Claude Code's Remote Control to the host, a Studio Mac mini. On the host, Relay Host keeps Claude Code running in the folders api, ios-app and web-app, under the account in use, Personal, with Work and Client signed in beside it. Switch moves every chat to another account. A paired MacBook Pro runs Relay for Mac in its menu bar and reaches the host through remote access over Tailscale.">
</picture>

- The **host** is the Mac that stays on, a Mac mini or any other. Relay Host runs there. It keeps a Claude Code Remote Control server running for each folder you choose, so each folder shows up in Claude's apps as a place to start chats. Chats from the last day come back by themselves after a restart or a crash.
- An **account** is one of your Claude subscriptions, signed in on the host. Every chat runs on the account in use.
- **Switch** moves every chat to another account. Relay never switches by itself.
- A **paired Mac** is another Mac with Relay for Mac in its menu bar, such as your laptop. It shows the host's accounts and folders, and its Switch moves the host's chats.
- **Remote access** lets a paired Mac reach the host. Tailscale publishes Relay Host to your tailnet and nowhere else.

You read and type in Claude's apps. The conversations live there and in Claude Code on the host, and Relay keeps each chat's title and state, never what was said. What Relay does manage is Claude Code itself. Relay Host tries each new release on the host before using it, and stays on the last one that worked.

## What you need

- A Mac with Apple silicon on macOS 14 or later to be the host. It stays on and stays logged in, and a locked screen is fine. A MacBook works too, but its chats stop while it sleeps.
- One or more Claude subscriptions: Pro, Max, Team or Enterprise. Each account signs in to claude.ai, which Remote Control needs.
- On the host, Apple's Command Line Tools, tmux 3.3 or newer from Homebrew, and Claude Code. Setup checks for each and gives you the command for any that's missing.
- Swift 6.2 or later to build Relay for Mac. It comes with Xcode 26 and its Command Line Tools.
- To use the host from another Mac, [Tailscale](https://tailscale.com) on both, signed in to the same account, with MagicDNS and HTTPS Certificates turned on in Tailscale's admin console, under DNS.

## Install

There's no signed download yet, so for now you build Relay for Mac from this repository. Do it on each Mac you'll use: the host, and any Mac you'll pair with it.

```sh
git clone https://github.com/LemonFace0309/relay.git
cd relay
scripts/build-mac-client.sh
ditto ".build/Relay for Mac.app" "/Applications/Relay for Mac.app"
open "/Applications/Relay for Mac.app"
```

The script builds the app and signs it with your Apple Development certificate, or ad hoc if you have none. It installs nothing itself. Relay for Mac carries Relay Host inside it and installs it when you set up the host.

To update, run `git pull` and the script again, quit Relay from its gear menu, and copy the new build over the old one. Relay for Mac updates the host's copy of Relay Host when its own copy is newer.

## Set up the host

Open Relay for Mac on the Mac that will be the host. Setup opens by itself.

1. **Where should Claude run?** Choose This Mac.
2. **Set up this Mac.** Relay looks for the Command Line Tools, tmux and Claude Code, and shows the command for anything missing. The switch that keeps this Mac awake while it's plugged in starts on, unless the Mac is a laptop. Choose Set Up Relay.
3. **Should Claude ask first?** Run without asking keeps work going while you're away. Ask in Claude's apps has Claude ask before it runs a command or edits a file. You can change it later in Settings.
4. **Add your Claude account.** Give it a name for the menu bar, then choose Sign In… to open Claude's sign-in page in your browser. Sign in as that account, copy the code the page shows, paste it into Relay and choose Finish. Add Another Account… signs in the next one.
5. **Folders on this Mac.** Select the folders to work in, or use Choose… for one anywhere on the Mac. Each becomes a place to start chats in Claude's apps.
6. **Relay is running.** Open Claude, pick one of your folders and start a chat. On iPhone it's in the Claude app, under Code.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/setup-where-claude-runs-dark.png">
    <img src="docs/images/setup-where-claude-runs-light.png" width="380" alt="Setup's first step, Where should Claude run?, with This Mac chosen over Another Mac.">
  </picture>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/setup-claude-accounts-dark.png">
    <img src="docs/images/setup-claude-accounts-light.png" width="380" alt="Setup's account step, Your Claude accounts, listing Personal, Work and Client with their masked emails, and Add Another Account below.">
  </picture>
</p>

After that, Relay lives in the menu bar. Its icon is a small Mac mini. To use the host from your laptop, pair the laptop as described in [Give another Mac access](#give-another-mac-access).

## Everyday use

### Switch accounts

Each account in the panel shows its 5-hour window and its week, in amber once either reaches 90%. Point at another account and choose Switch.

Relay stops each chat, checks that it has stopped, starts your folders again under the new account, and brings back every chat that's still open: any with a message in the last three days, after which Relay closes an idle chat anyway. A reply that was cut off carries on by itself. A notice then says when the old account resets, such as "Moved to Work · Personal resets 3:40 PM".

Worth knowing before you switch:

- Background work that Claude started in a chat, such as a shell or an agent, stops with the switch. The notice names those chats.
- Claude's prompt cache doesn't carry across accounts, so each chat's next reply costs a little more than usual.
- A chat shows in the Claude apps of the account it runs on, so after a switch your chats are under the new account. [A Claude app for each account](#a-claude-app-for-each-account) makes that one click on a Mac.
- Since Claude Code 2.1.339, a chat can only move to another account as a copy: Claude Code asks first, and Relay answers Copy for you. Claude remembers the whole conversation, but Claude's apps show only what comes after the switch, and the original stays with the old account.

### When an account hits its limit

If you don't switch, a reply the 5-hour limit stopped carries on by itself about 3 minutes after the limit resets, unless Claude Code carried it on already or you've written in that chat since. Relay waits if something is typed in the chat's box on the host, or Claude is asking something there. It leaves a chat whose limit resets more than 6 hours later, such as a week's limit, for you to switch or continue. Chats started in the Claude apps since the last switch or Claude Code update run in their folder's server, where Relay can't type, so only Claude Code's own continue reaches them.

### Get a notification when a chat finishes

Relay for Mac sends a macOS notification when a chat finishes, needs you or stops. It's on from the start, in Settings › General. macOS asks only once whether Relay may show them, and only when you choose Allow… in the panel or in Settings › General.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/panel-notifications-dark.png">
    <img src="docs/images/panel-notifications-light.png" width="388" alt="The bottom of the menu bar panel, with the row Get a notification when a chat finishes and an Allow button.">
  </picture>
</p>

Clicking one opens Claude as the account in use if you've set up a Claude app for each account, and claude.ai/code otherwise. Relay notifies only while it's running and connected to the host, and not while a switch moves the chats.

### A Claude app for each account

On a Mac, Relay can keep a separate Claude app for each account, each signed in once, so a switch never means signing out.

1. Install the Claude desktop app from [claude.ai/download](https://claude.ai/download) if you haven't.
2. In Settings › Claude app, turn on Open Claude when you switch.
3. Choose Sign In… beside each account. That account's own Claude opens. Sign in there with the email the row shows.

From then on, Switch opens Claude as the account you switched to and quits the one you left.

Relay runs these from its own copy of the Claude app, so your usual Claude stays a separate app, untouched and signed in as you. Opening Claude from the Dock, Spotlight or a shortcut opens yours, not the account's, which has a Dock icon of its own. The copy is kept in Relay's folder, where Spotlight doesn't list it, and starts as a clone of yours, so it takes no extra disk space until Claude updates.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/settings-claude-app-dark.png">
    <img src="docs/images/settings-claude-app-light.png" width="560" alt="Settings, Claude app page. Open Claude when you switch is on. Personal and Work are signed in, Work is in use, and Client needs signing in. Below is Claude · Relay, with Show in Finder.">
  </picture>
</p>

While this is on, Relay also keeps **Claude · Relay** in the Applications folder in your home folder. It opens Claude as whichever account is in use. Its name never changes, so a shortcut to it in Spotlight, Raycast or LaunchPalette always opens the right account.

On your phone, the Claude app keeps several accounts signed in at once. In a browser, a profile per account does the same. [docs/switching-accounts.md](docs/switching-accounts.md) has the steps for both.

### Rename an account

In Settings, on the host's page, choose ⋯ › Rename… beside an account, or double-click its name. Type the new name and press Return, or Esc to keep the old one. Every Mac shows the new name, and the account's chats and sign-ins stay as they were.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/settings-host-dark.png">
    <img src="docs/images/settings-host-light.png" width="520" alt="Settings, the host's page, called This Mac on the host itself. It lists the accounts with a ⋯ menu each, the chat settings Ask before running commands and Keep awake while plugged in, and Access to this Mac, where Remote access is on, Make Link gives another Mac access, and a paired MacBook Pro can be removed.">
  </picture>
</p>

### Give another Mac access

On the host, open Settings from the gear at the bottom of the panel, and choose This Mac.

1. Under Access to this Mac, turn on Remote access. Relay asks Tailscale to publish Relay Host to your tailnet. If something is missing, such as HTTPS certificates, the row says what.
2. Choose Make Link…, then Copy Link. A link works once, for 15 minutes.
3. On the other Mac, open Relay for Mac and choose Another Mac. Paste the link and choose Pair. With Universal Clipboard, copying on the host is enough.

The other Mac's panel now shows the host. Pair as many Macs as you like. Each one is listed under Access to this Mac, where Remove takes its access away.

Relay can also run on more than one host, say a Mac mini at home and a Mac Studio at work. The panel shows one host at a time. Choose the name at the top of the panel to show another, or to add one.

## Safety and privacy

- **Sign-ins stay in the host's Keychain.** Each account signs in with Claude Code's own `claude auth login`, which keeps the sign-in there. Relay never reads, copies or moves a sign-in token.
- **Remote access stays on your tailnet.** Relay Host listens on 127.0.0.1, and Tailscale publishes it over HTTPS to your tailnet only, never the public internet. Every request needs a device token, and another Mac gets one only by pairing. Relay Host keeps only each token's SHA-256, and a pairing link carries a one-time code, never a token.
- **Ask before running commands is off by default.** Chats run their tools without asking, so work carries on while you're away, and Claude's questions and plans to approve still reach you. Serve only folders you'd let Claude work in unattended. To have Claude ask in its apps before it runs a command or changes a file, turn on Ask before running commands on the host's page in Settings. Changing it restarts that Mac's folders, and their chats carry on.
- **Relay stays out of your chats.** The one message it ever sends is the request to continue a reply that a switch, a restart or a crash cut off. Your Claude settings, CLAUDE.md, skills and MCP servers are shared by every account, and Relay doesn't change them.

## Troubleshooting

- **You use another VPN beside Tailscale.** Relay for Mac reaches the host through Tailscale's own network interface, and asks Tailscale itself for the host's address, so the other VPN's routes, proxy and DNS can't take the connection, even with Use Tailscale DNS turned off. You can leave it on.
- **Notifications don't appear.** When the panel says "Notifications for Relay are off in System Settings", choose Open Settings… and allow them for Relay for Mac. Also check that Notify me when a chat finishes is on in Settings › General.
- **Settings › Claude app says "Needs signing in".** That account's Claude hasn't been opened on this Mac yet. Choose Sign In… beside it and sign in with the email the row shows. You do this once per account, on each Mac.
- **The host can't be reached.** The line at the bottom of the panel turns amber and says the host isn't connected, and Relay keeps trying. Check that the host is awake and logged in, that Tailscale is connected on both Macs, and that Remote access is on in the host's Settings. On the host itself, Host Checks… in the gear menu runs Relay Host's own checks, and if Relay Host isn't running, Set Up Again… starts it.
- **A folder says Blocked.** Claude's desktop app on the host is serving that folder through its own Remote Control. Turn Remote Control off for it there, and Relay takes the folder back within 5 minutes.
- **An account says Signed out.** Choose Sign in again… on it in the panel. It keeps its name and its place.

## Turn it off

On the host, Settings › This Mac › Turn Off Relay Host… stops its folders and chats and keeps it from starting at login. Your accounts and records stay in `~/Library/Application Support/Claude Relay` for when you set it up again. Delete that folder as well to remove everything.

## More

- [Host/README.md](Host/README.md) covers Relay Host in depth: its commands, where it keeps things, and how switching and Claude Code updates work.
- [docs/switching-accounts.md](docs/switching-accounts.md) explains how to see your chats after a switch, in the Claude app, on your phone and in a browser.
- [docs/superpowers/specs/2026-11-25-relay-host-api.md](docs/superpowers/specs/2026-11-25-relay-host-api.md) is the API that Relay Host and Relay for Mac both follow.
- [DEVELOPING.md](DEVELOPING.md) is for working on Relay. It covers trial runs that leave your own setup alone, the mock host, and how each screen gets checked. [HANDOFF.md](HANDOFF.md) is for whoever works on Relay next, and [VERIFICATION.md](VERIFICATION.md) says what has been checked and how.

The tests:

```sh
/usr/bin/python3 -m unittest discover -s Tests -p "test_*.py"   # Relay Host, about 15 minutes
swift test                                                      # Relay for Mac's model
```

`Host/` is Relay Host, Python 3.9 standard library only. `Sources/RelayForMac` is Relay for Mac, with its model and API client in `Sources/RelayHostKit`. `Sources/ClaudeCopies` keeps a Claude app for each account, and `Sources/ClaudeRelay` is Claude · Relay. `Contracts/` runs the real `claude` against what Relay Host relies on.

## License

Relay is open source under the [MIT License](LICENSE). Fork it and make it yours.
