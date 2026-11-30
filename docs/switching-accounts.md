# Seeing your chats after a switch

A chat Relay runs belongs to the Claude account it runs on: Claude's apps show it to that account and no other. When you switch, Relay moves every chat to the new account, so they show under that account in Claude's apps. You don't need to sign out of one account and into another each time. Set each place you use Claude up once.

## On your iPhone or Android phone

The Claude app stays signed in to more than one account and switches between them without signing out ([Anthropic, 29 October 2026](https://x.com/claudeai/status/2115859380143030507)). Add each of your Claude accounts to it once. After a switch, choose the new account in the app's account menu, then Code: your folders and chats are there.

## On a Mac, in a browser

claude.ai keeps one account signed in per browser profile, so give each account a profile of its own, signed in once:

- **Chrome, Arc, Edge or Brave:** add a profile per account (Chrome: the profile button › Add), named after it ("Claude · Work"), and sign in to claude.ai there.
- **Safari:** Settings › Profiles › New Profile, one per account, and sign in to claude.ai in each.
- **A web app per account:** in Safari, open claude.ai/code in an account's profile and choose File › Add to Dock. Each web app keeps its own sign-in, and its own Dock icon to click after a switch.

After a switch, open the profile or web app for the account you switched to.

## The Claude desktop app

The desktop app signs in to one account at a time. Use a browser profile for each account other than the one the desktop app signs in to.

## Accounts in one organization

When two of your subscriptions are a personal plan and a Team or Enterprise seat on the same email address, claude.ai's account menu switches between them with no sign-out.

## Where Relay goes next

Relay knows which account runs your chats at every moment, so it could open the right place for you:

1. **Open Claude as the account in use (planned).** Settings would remember, for each account, the browser profile or web app that's signed in to it. Open Claude in the menu bar, and the notice after a switch, would open that one: Chrome-family browsers take a profile by name on the command line, and a web app opens like any app.
2. **A Claude window per account (explored).** A Relay window showing claude.ai, with one private store of website data per account, would show the account in use with no setup beyond one sign-in each. Google's sign-in refuses embedded web views, and Claude's own apps are better at being Claude, so it waits on how the first option is received.

What Relay won't do: copy sign-in cookies or tokens between profiles, or sign you in on your behalf. Each sign-in stays where you made it.
