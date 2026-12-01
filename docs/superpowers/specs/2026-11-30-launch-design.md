# Relay for everyone: setup, several Macs, and what launch needs

Charles, 30 November 2026: "I'd like to launch Relay as a project on X later… create a high craft, aesthetic onboarding so users can add their account… add settings so that users can configure different environments for where execution can happen… a remote Mini… a different Mini… just run locally too… be minimal, get an MVP out there, but address the most common concerns." And: "when I switch accounts… I have to manually log out and log back in on the browser. Is there any way to do that more simply?"

## Decisions

- **A Mac is where Claude runs.** The user said "environments"; Claude's apps already use "environment" for each folder a Remote Control server serves, so Relay calls each Mac that runs Relay Host a Mac, and lists them in Settings › Macs. Relay for Mac follows one at a time in the panel, switched from the gear menu; each Mac keeps serving its folders whichever one the panel follows. Following several at once would make the panel a dashboard, which nobody asked for.
- **This Mac installs itself.** The app carries Relay Host (`Contents/Resources/RelayHost`), copies it to `Claude Relay/runtime`, and installs its LaunchAgent from there, so moving or updating the app never pulls it out from under running chats. It only connects to a Relay Host installed some other way, such as the mini's checkout.
- **Pairing is one link.** `relay://pair?host=…&code=…&name=…` carries a one-time code (15 minutes, stored hashed), never a token. It's made on the host's Mac, and pasted, or opened, on the other Mac. Universal Clipboard makes copy-on-the-mini, paste-on-the-laptop one motion. Address and token pairing stays, behind "Use an address and token instead".
- **Remote access through Tailscale, turned on from Settings.** The host runs `tailscale serve` itself, and says first what's missing: Tailscale, its sign-in, HTTPS certificates, or an address already in use. The API stays on 127.0.0.1, and nothing reaches the public internet.
- **Common concerns, minimal answers.** Keep the Mac awake (a `caffeinate` bound to the host's pid). Remove an account. Revoke a paired Mac. Turn Relay Host off. Browse for folders anywhere, not only `~/Developer`. A new host serves no folders until setup asks.
- **Ask first, or run without asking: each Mac's choice.** Charles's Macs stay on bypass, byte for byte. Setup asks "Should Claude ask first?" after This Mac is set up, and Settings › Macs can change it, which starts that Mac's folders and chats again on the settings that go with it. In ask, chats keep the mode Claude's apps gave them, across switches and restarts too.

## Setup's design

### Directions explored

Three rendered side by side (welcome and the choice of Mac), at the window's real size, in the app itself:

- **A. Stage.** One cast above the page, re-posed for each step. The dot from the panel, which travels to the account everything runs on, becomes the work moving from the Mac to your devices. **Chosen:** it carries the product's own signature into setup, so the panel later feels like the same object.
- **B. Rail.** The steps listed down a sidebar, as an installer. The clearest structure, but it reads as a settings form and has no moment anyone remembers.
- **C. Assistant.** App icon, three feature rows, a full-width button. Rejected as the template every app ships, and the full-width button is iOS's, not the Mac's.

A took B's compact selection rows in place of its tall cards.

### The system

Setup uses the panel's tokens (`Theme`): the graphite text ramp, the system accent for selection and the one action, amber only for what needs attention, `PillButtonStyle`, `Theme.spring` and `Theme.quick`. It adds one size, a 26 pt semibold title tracked -0.4, which only setup's pages use, and `SetupMetrics`: a 600 × 560 window, a 440 pt column, a 64 pt bar, and the page spring (0.45, 0.9).

### Storyboard

`Stage.swift` opens with it. The cast is posed for each step (welcome, here, there, account, folders, ready). The camera is closer on the welcome and the end (×1.22 and ×1.1), and every point and size is scaled about the stage's top, so the camera moves rather than the cast. The dot's choreography is a function of time since the pose began: an arc (2.2 s, slow in and out, swelling 20% at the top), an orbit while installing, a rest in the current account's chip, and on the last step a held beat, a dip, a 1.2 s rise, and a landing under Relay's icon at the Dock's running-mark size. A light breathes under the Mac that runs Relay (3.6 s). Reduce Motion stands everything at its pose's end.

### What the captures and frames caught

- The cast was too small and the welcome had a dead band. The camera move and a larger cast fixed it, and "what you need" (a Mac that stays on, a Claude subscription, about five minutes) fills the band with something worth knowing.
- The Mac appeared twice mid-move. A symbol content transition cross-faded the glyph on a size change instead of moving it.
- Titles smeared into each other between pages. The page leaving now fades in 0.12 s and the page arriving comes on the spring 0.1 s later.
- The rise into the menu bar arrived in 0.35 s, not 1.6. A trace showed the one render after a pose change still drew by the old pose's clock, so the dot's end point was carried there by the stage's spring. The clock now resets in the render that first sees a pose, and the stage's animation never carries the dot.
- Small fixes: the dot landed between two menu bar icons; the account chip truncated; three filled folders read as a brick; an ambiguous "Up"; half a row at the folder list's foot; Back on the last page; "signed in on 127.0.0.1" for this Mac; busy buttons that looked disabled.
- Settings: the sidebar list's selection drew black in captures, so the list draws its own. The inline rename field took focus with its text selected, so a stray key renamed the Mac; it's a Rename… button now.

### Critique, one round

A critic with no stake in the work scored the first finished pass against the Apple Design Award categories: Interaction 5, Visuals and Graphics 4, Delight and Fun 4, Inclusivity 5, **overall 4**. Its findings, and what was done:

1. **The hero was a menu bar glyph blown up**: SF Symbols at 100 pt read as a router. Fixed with Relay's own drawings (`DeviceArt`): 1.25 pt hairlines over opaque bodies, a soft shadow on the desk, a Mac mini with its ports and one steady status light, a MacBook and an iPhone whose screens light.
2. **The camera followed no rule**: the working steps were closer than the welcome. Fixed: two states only, Hero (236 tall, the Mac largest) and Work (196), so a page's title sits at one height through the working steps.
3. **Pages crossed**: both titles, and both button labels ("GeContinued"), showed at once. Fixed: out (0.1 s, lifting 6 pt), then in (0.22 s, from 8 pt below, at 0.09 s), and labels change while the page is blank.
4. **The finale happened in a corner**: a grey strip that read as a toolbar, a dot that slid through the icon. Fixed: a desktop fades in, the Mac in front of it, its menu bar with Relay's icon at a set place; the dot rises from the Mac's light, slows into place under the icon, and a ring pulses once.
5. **The dot moved like a slider**: fastest at the top of its arc, gone before it landed. Fixed: thrown, steady across and rising and falling under gravity (0.75 s), landing in the MacBook's screen, then the iPhone's, each lit a moment as it arrives.
6. **Copy about the plumbing**: "Runs your chats", "Keeps your chats running in the background", "Add 3 Folders", "Connect to a Mac already running Relay".
7. **A raw link in the field**: a link that reads now shows as the Mac it pairs with, and Change.
8. **Settings apart from the panel**: a signed-out account is amber with Sign In…, paired Macs no longer all look like laptops, and Pair Again… shows only when this Mac's token is gone or refused.

Also: the progress dots reach 3:1, the status light is steady (a light that breathes means a Mac asleep), and the drawn menu bar carries no Apple logo.

Left, with the critic's suggestions: finding Relay Macs on the tailnet to pair with in one click instead of a link; dropping the real panel open from the icon at the end; naming an account after its sign-in, from its email.

### A second pass, 1 December

Every page and state again, at 2× in light and dark, with approvals merged, and the whole flow as a video (DEVELOPING.md). What it caught, and what changed:

- **The bar moved.** This Mac, Folders and the end were taller than their room, so they pushed the steps and buttons down 2 to 5 points, and 17 while This Mac installed, where "Connecting…" took a line of its own. The page now has the room between the stage and the bar and no more: the bar never moves, and a page taller than its room scrolls, its foot fading while more waits below. The stage sits 10 points higher, which every page needed.
- **One status line.** What's under way ("Copying Relay Host…") and what went wrong replace the page's subtitle, in place, instead of a line under its controls; a failed install offers Try Again. The line changes at once, never fading one sentence over another.
- **A Mac with nothing installed.** Its page ran off the window. Each command to run now sits under what it's for, whole, the notes that only repeated the command went, and Keep this Mac awake waits until everything's there.
- **Folders below the fold.** The list showed exactly five, so the sixth and after looked absent. It shows half a sixth, fading, while more wait below.
- **Small things.** The checklist lost its icons, which said nothing the names didn't, and Keep this Mac awake lines up with it; the account chips' ends were cut (SwiftUI's continuous capsule strokes them flat at that size); "Pair a Mac" no longer breaks across lines; the welcome's Mac reads as a Mac at 11 points; widows in the approvals choices; "Account name" for "Name"; "In use" for "Everything runs on it"; "Claude Code on this Mac".
- **Add account… and Sign in again…** now work as setup's account step does: Sign In… opens Claude's page by itself, the code goes in, and Start Over makes a new link, where the window had a separate button to open the page.

### A third pass, after Charles's critique (1 December)

"One thing that's confusing is just knowing where the Claude sessions actually run, because we can add multiple Macs." And: less text, no stepper where nothing is a step, fewer dividers, and the Settings tabs side by side were ugly.

- **Where chats run, said where it's asked.** The panel is headed by the Mac it shows, and its name is the menu that shows another or adds one (from the gear menu, where nobody looked). Setup's choices say "Chats run on this Mac mini" and "Chats run on a Mac already running Relay"; its folders page is "Folders on this Mac"; its end leads with "Runs on". In Settings each Mac's page says "Runs your chats in gleam, pathlete and relay".
- **Settings is the list of those places.** One window with a sidebar, General, Claude app, then each Mac, instead of three tab tiles with a second sidebar inside one of them. Each Mac's page opens with setup's drawing of it, its light on while it's connected, then its groups on quiet cards with no rules between rows; the footers under every section went, and each row keeps at most one short line. Text buttons and pills from the rest of the app replace the system's bordered buttons; Forget and Turn Off are at the foot of a Mac's page.
- **Fewer words.** The welcome is "Claude Code, from anywhere" and the two halves of Relay, a line each; the stepper shows only on the four steps that do something. Every subtitle fits a line, the checklist and the end lost their rules, and the account and approvals lines were halved.

## Seeing chats after a switch

A Remote Control chat shows only in the Claude apps of the account it runs on, so a switch moves where it shows. On phones, the Claude app now holds several accounts at once ([Anthropic, 29 October 2026](https://x.com/claudeai/status/2115859380143030507)). In a browser, a profile per account does the same. [docs/switching-accounts.md](../../switching-accounts.md) says how. What Relay can add, in order:

1. **Open Claude as the account in use.** Relay remembers the browser profile or web app signed in to each account, and Open Claude, and the notice after a switch, open it. Chrome-family browsers take a profile on the command line. Small, robust, and it needs no sign-in through Relay.
2. **A Claude window per account.** claude.ai in a Relay window with one private `WKWebsiteDataStore` per account would follow a switch with nothing to set up. But Google's sign-in refuses embedded web views, and it puts Relay back between people and Claude, which the design of 26 November chose against.
3. **Never:** moving sign-in cookies or tokens between profiles, or signing in on someone's behalf.

## Open

- A Developer ID signature, notarization, and a disk image for the download.
- Open Claude as the account in use (above).
- The bundle ID is still `com.charles.relayformac`. Changing it means migrating the defaults and the login item.
