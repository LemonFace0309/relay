# Relay for Mac: design direction

Charles, 25 Nov 2026, on the first pass: "super jank and ugly… It needs to feel aesthetic, clean to use, simple, premium, but also very intuitive… ultra smooth and fluid… iterate in a loop to actually make it good." I worked by the charles-unslop, interface-craft and charles-polish skills, plus the Emil skills.

## Audit of the first pass (23:28 screenshot)

**Structure**
- Every plan's usage, Transfer all and the automatic switch sit at the top of each session. They are global, they repeat on every session, and they push the conversation down.
- Each problem and notice is a banner stacked under that strip.
- One plan runs at a time now, but the subtitle still names the plan beside each session.

**Duplicated mechanisms**
- An approval line ("Allowed Bash · git push…") sits right above the tool row for the same command.
- "Live" shows the whole time a connection works.

**Weight against importance**
- Tool rows, the least important content, carry the heaviest type: a bold tool name and a monospaced absolute path.
- Timings sit on a far-right edge, adding a third vertical line.

**No hierarchy between speakers**
- "You" and "Claude" are both small grey labels over plain text on the same surface.

**Stock controls**
- The Transfer all popup button, the GroupBox approval card, and the Deny and Allow buttons are all defaults.
- Stop and Send are separate buttons under a box that has a stray square in it.

**Sidebar noise**
- Every row carries a state word (Idle, Stopped, Parked), and Needs you is stock orange.

**Rhythm**
- 60 pt between tool rows against a tight usage grid, so the spacing has no scale.

## Direction

- **Product:** a window onto Claude Code sessions that keep working on Charles's Mac mini. He reads what Claude did, answers what it needs, and moves everything to another plan.
- **Character:** calm, exact, attentive.
- **World:** a colleague who has been working overnight and leaves a clear note. That means graphite surfaces, the system accent for selection, and one amber signal for "needs you".
- **Moment:** when Claude needs you, the composer becomes the answer. The request is stated in the timeline, and Allow, Deny, or "tell Claude what to do instead" sit where you'd type. That is one place to act, with ⌘↩ to allow.
- **Signature:** each turn's work folds into one plain sentence ("Read 2 files and ran 2 commands in 3 s"). While Claude is working, that sentence shows the step in progress.

**Concept:** *each session reads like a note from a colleague who kept working while you were away: what they did, what they need from you, and nothing else.*
- **Empty:** a quiet invitation to start.
- **In use:** the live sentence.
- **Done:** the reply, with the work folded beneath it.

The concept rules out tool rows at full weight, plan dashboards inside sessions, and a status word on every row.

## Decisions

**Layout**
- The sidebar groups sessions: "Needs you" first, then projects in a steady alphabetical order, each project's sessions newest first. Only a session that needs you moves, so nothing shifts under the pointer while Claude works. (The first build sorted by recent activity; the List left a ghost row when several rows and sections moved at once.)
- Only these states get a mark: needs you (an amber dot), working (a quiet spinner) and error (a red dot).
- The current plan and its two usage bars live at the foot of the sidebar. Clicking them opens every plan, where each other plan offers "Move everything here". (The automatic switch was removed on 26 November: moving is always by hand.)

**Timeline**
- Your prompts are raised bubbles on the right. Claude's replies are the page itself, at 14 pt in a 680 pt measure.
- Tool steps group into one work line per run of steps, and the line opens to show each step.
- File paths are shown relative to the session's folder.

**Requests and controls**
- A request is one focal card. Permission and plan answers live in the composer bar, and question options are answered in the card.
- The composer is one field with the send button inside it. While Claude works, the button becomes Stop.
- The connection shows only when it isn't live. Notices are transient toasts.

**Tokens**
- **Graphite ramp, dark:** page #141415, raised #232324.
- **Graphite ramp, light:** page #fbfbfc, raised #f0f0f2.
- **Text:** primary, secondary and muted roles.
- **Hairline:** primary text at 8%.
- **Amber signal:** #E8B04B dark, #9A5F0C light.
- **Red:** #E8776A dark, #B3412F light.
- **Type:** SF Pro and SF Mono (platform convention, as in Relay 0.3) at 11, 12, 13, 14 and 17 pt, weights 400, 500 and 600.
- **Radii:** 6, 8, 12 and 14.
- **Spacing:** a 4 pt grid.

**Motion**
- Springs that can be interrupted: response 0.35 and damping 0.86 for layout, 0.25 for presses.
- New blocks rise 6 pt and fade in.
- Every animation respects Reduce Motion.

## Iteration log

Each pass was built, run against `scripts/mock-host.py`, captured window by window and frame by frame, and critiqued before the next.

1. **Structure and visual language.**
   - Rewrote the sidebar, timeline, composer, plans footer and toasts against the tokens above.
   - Found the app was drawing in macOS's compatibility look: `swift build` records SDK 14.0 in the binary, so macOS 27 withheld Liquid Glass. `scripts/build-mac-client.sh` now records the real SDK with `vtool`, and the app gets glass toolbar buttons, the floating sidebar selection, the soft scroll-edge blur under the title and a glass composer.
2. **What the frames showed.**
   - Durations counted the wait for your answer ("1m 6s" for 3 seconds of work). A block's time is now the time its steps ran, overlaps counted once (tested).
   - The live line fell back to the finished sentence between steps, so it flickered. While a turn runs the last block stays live and reads "Thinking…" between steps, and a Thinking line holds the place before the first step.
   - Text swaps crossfaded on top of each other. Changing text now rolls (the old line lifts away faster than the new one rises in), and the composer's buttons swap in place: one round button morphs between send and stop.
3. **The moment, refined.** Tinting the composer's glass amber read as olive mud. The glass stays neutral and takes a 1 pt gold ring (`signalEdge`) while Claude waits on you, matching the card's dot and the sidebar's.
4. **Alignment and surfaces.**
   - With scroll bars that take room, the timeline centred left of the composer. The composer now measures whether the timeline overflows and takes the same inset.
   - A short timeline left the scroll view's own background (#FEFEFF) above it. The content now fills the view at its foot, so the page is one surface.
   - Restored the system toolbar so text scrolled under the title gets the native edge blur.
5. **Questions and sheets.**
   - Choices got number keycaps (⌘1–⌘9) and descriptions in one column.
   - New Session became a palette: type, ↑↓, Return; rows show how many sessions a folder already has.
   - Pairing shows the command to run on the mini with a copy button. Add Plan suggests the next free ID. Host Checks colours only what's wrong.
   - Every sheet shares one layout and the composer's pills.
6. **Details.**
   - The plans popover opens upward from the footer.
   - "Move everything here" became a compact pill, so keyboard focus follows its shape.
   - Toasts hug their text.
   - Each timeline block is its own VoiceOver stop.
   - A session whose request timed out reads "Waiting in the terminal".

7. **The sidebar, as Claude's own.**
   - A Group and Sort menu sits beside New Session: group by Status, Date, Folder or None; sort by Last Updated, Date Created or Name; Show Scheduled Runs; Reset to Defaults. The choices last between launches.
   - The defaults are Folder and Last Updated, with scheduled runs hidden. A run that needs you shows anyway.
   - What needs you stays on top in every grouping, the longest wait first.
   - Dates group the way Notes does: Today, Yesterday, the previous 7 and 30 days, then months, then years.
   - A worktree's session sits under the project it came from, and the Claude app's scratch sessions under No folder.
   - Shown runs of one task share its name, so each row says when it ran.
   - The host now names a conversation the way the Claude app does, because it reads the app's own records. That replaced 195 of 213 imported titles, among them 56 that read "Background (from the session that started this one):".

8. **The chat window gave way to the menu bar panel** (26 and 27 November).
   - Conversations moved to Claude's own apps, through the Remote Control servers Relay runs on the mini (`2026-11-26-relay-on-remote-control-design.md`). Relay for Mac became a menu bar panel: each plan's sign-in and usage, Move everything here, the served folders, Claude Code, and the notices that ask something of Charles.
   - The sidebar, timeline, composer, approvals, plans footer, toasts and New Session went, with what only they used: the store's sessions, timeline, requests and outbox, the markdown blocks, the notifications for requests, and the host's routes for them.
   - What carried over: the tokens above, the pill buttons, the press and spring motion, the plan rows with their usage bars, and pairing, Add a plan and Host checks, now small windows of their own.

**Found outside the UI:** URLSession hands over an event stream's response only once body bytes arrive. An idle host sends nothing for 15 seconds, so the app showed "Connecting…" that long after every connect. The mock now writes `: ready` right after the headers. The real host and the API contract need the same line.
