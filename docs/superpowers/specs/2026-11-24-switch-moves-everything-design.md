# Switch moves everything — design

Approved by Charles on 24 Nov 2026 ("Yes, build it").

## Intent

Switch becomes an easy way to swap between subscriptions. Charles: "when I switch, don't only
switch the current conversation. Literally pause an active conversations and move EVERYTHING to
the other subscription. I know it's destructive—that's fine. I can manually resume." Remove the
complexity around active conversations.

## Approaches

- **Stop first, then move (chosen).** Every engine the old account runs is stopped before anything
  opens in the new one, so each transcript is final. Nothing needs proving afterwards.
- Keep today's order and skip the busy checks. Rejected: the conversation would still move while its
  engine runs, so the transcript check stays, and it fails whenever a stopped reply writes.
- Per-conversation moves. Rejected: that is what Charles is moving away from.

## Design

1. Open the other account and wait until it is signed in (unchanged). If it must restart to list
   newer conversations, it does so first when nothing runs there (unchanged).
2. One engine call, `switch`, under the move lock:
   - stops every Claude Code engine the old account's app runs, mid-reply ones included, after a
     claim that makes both accounts refuse prompts in them;
   - hands each conversation to the new account, including the one on screen even when no engine
     runs for it, and earlier conversations still recorded as the old account's;
   - stops any copy the new account had open of those conversations, whatever it was doing;
   - records the conversation on screen, with its effort and permission mode, in the journal as a
     finished move, so the new account's copy can be checked and repaired;
   - returns what moved, what was paused mid-reply, and what stayed and why.
3. The app opens the conversation that was on screen in the new account, reloads it, and restores
   its effort and permission mode (Claude's import still drops them). Then it reads usage.
4. Toast: "Now in c597liu · 19 conversations. Paused mid-reply: “X”, “Y”. Say “continue” to pick
   them up."

## What goes

Waits for unsent text, background work and replies; the kept-and-retry logic; the transcript
fingerprints and exit-metadata checks; the source-branch check; the history backup copies; the
destination tool-refresh module (a freshly started engine loads current tools); the separate
prepare, commit, cancel and preflight steps; the single-conversation move and "Move all
conversations here…" menu items; the "Return to …" recovery for an unfinished prepare.

## What stays

Version gates, setup checks, history sync, the prompt guard and its owner records, effort and
permission restore, usage reading, automatic switching at the usage limit, and the conversation
kinds that cannot move: ones running on another machine, worktree or linked sessions, ones open in
a terminal, and ones open in a third account.

## Calls made for Charles (he can veto)

- Automatic switching works the same way, but does not fire while he is typing a message on screen.
- Unsent text in other conversations stays in the old account's window.
- Nothing resumes automatically in the desktop app. The only way would be Relay typing "continue"
  into each paused conversation, which takes over the window. The Mac mini host can resume cleanly
  with `claude --resume <id>`, so it will.
- Terminal sessions are left alone: Relay manages the desktop app, not the user's own terminals.

## Builder's latitude

Names, the exact toast wording within the shape above, and how the app reports a failure after the
move already happened (the move stands; the message says what to open by hand).
