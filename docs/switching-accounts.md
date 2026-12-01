# Seeing your chats after a switch

A chat Relay runs belongs to the Claude account it runs on: Claude's apps show it to that account and no other. When you switch, Relay moves every chat to the new account, so they show under that account in Claude's apps. You don't need to sign out of one account and into another each time. Set each place you use Claude up once.

## On a Mac, in the Claude app

Relay can keep a copy of the Claude app for each of your accounts, each signed in once:

1. In Relay's Settings › Claude app, turn on **Open Claude when you switch**.
2. Open each account there once, and sign in to Claude as that account. Its row shows who to sign in as.

From then on, Switch opens Claude as the account you switched to and quits the copy for the account you left, whether the switch was made on this Mac or another. **Claude · Relay**, which Relay puts in Applications, opens Claude as the account in use. Give it a shortcut in Spotlight or Raycast: its name never changes with the account's, so one shortcut always opens the right one.

How it works: each copy is Relay's own copy of the Claude app, opened with a data folder of its own (`--user-data-dir`) and a Claude Code folder of its own (`CLAUDE_CONFIG_DIR`), in `~/Library/Application Support/Claude Relay/Claude apps/<Mac>/<account letter>`. Relay's app is `Claude apps/App.noindex/Claude (Relay).app`, a clone of the Claude app you installed, made the first time it's needed and kept up to date by Claude itself. Because it's a separate app, opening Claude from the Dock, Spotlight or a shortcut opens yours, not the account's, and Spotlight doesn't list Relay's. Your own Claude app is never touched, and Relay never reads what Claude keeps in a copy's folder. A copy belongs to its Mac's address and its account's letter, so renaming an account changes nothing. If a Mac gives a removed account's letter to a new account, the old copy goes to the Trash first, so the new account never opens signed in as the old one.

Worth knowing:

- Anthropic doesn't document opening its app with a data folder of its own. If a Claude update stops it working, use a browser profile per account (below) until Relay catches up.
- Each copy runs the whole Claude app, so Relay keeps only the account in use open. In the Dock and ⌘-Tab it's called Claude and looks like yours, with an icon of its own beside yours.
- On a disk where Relay can't make its copy, such as a home folder on another disk, the account's Claude runs from your Claude app, and the Dock can bring it forward instead of yours, as before.

## On your iPhone or Android phone

The Claude app stays signed in to more than one account and switches between them without signing out ([Anthropic, 29 October 2026](https://x.com/claudeai/status/2115859380143030507)). Add each of your Claude accounts to it once. After a switch, choose the new account in the app's account menu, then Code: your folders and chats are there.

## On a Mac, in a browser

claude.ai keeps one account signed in per browser profile, so give each account a profile of its own, signed in once:

- **Chrome, Arc, Edge or Brave:** add a profile per account (Chrome: the profile button › Add), named after it ("Claude · Work"), and sign in to claude.ai there.
- **Safari:** Settings › Profiles › New Profile, one per account, and sign in to claude.ai in each.
- **A web app per account:** in Safari, open claude.ai/code in an account's profile and choose File › Add to Dock. Each web app keeps its own sign-in, and its own Dock icon to click after a switch.

After a switch, open the profile or web app for the account you switched to.

## The Claude desktop app, without Relay's copies

The desktop app signs in to one account at a time. Use a browser profile for each account other than the one the desktop app signs in to.

## Accounts in one organization

When two of your subscriptions are a personal plan and a Team or Enterprise seat on the same email address, claude.ai's account menu switches between them with no sign-out.

## Where Relay goes next

Relay knows which account runs your chats at every moment, so it could open the right place for you:

1. **Open Claude as the account in use.** Built for the Claude app on a Mac, above (1 December 2026). For browsers, Settings could remember the profile or web app signed in to each account and open that one after a switch: Chrome-family browsers take a profile by name on the command line, and a web app opens like any app.
2. **A Claude window per account (explored).** A Relay window showing claude.ai, with one private store of website data per account, would show the account in use with no setup beyond one sign-in each. Google's sign-in refuses embedded web views, and Claude's own apps are better at being Claude, so it waits on how the first option is received.

What Relay won't do: copy sign-in cookies or tokens between profiles, or sign you in on your behalf. Each sign-in stays where you made it.
