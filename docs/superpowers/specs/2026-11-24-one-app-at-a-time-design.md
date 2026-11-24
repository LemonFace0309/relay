# One Claude app at a time

**Why.** After a switch, the old account's Claude app stayed open in the background. Claude warms likely
conversations in the background (`[WarmLifecycle]`, armed while its window is hidden), so within a minute it started
engines for conversations that had just moved, and re-warmed them for hours. When such a copy closes, Claude
Code re-appends what it holds in memory: its `last-prompt` checkpoint, title, permission mode, mode, PR link,
worktree state and session owner. Claude Code keeps the newest of each, so a copy that closes after the owner
has moved on puts the owner's newer values back to the copy's old ones. (Verified in 2.1.330's code. Whether
an older checkpoint also hides newer messages that continue from it is not established.)

Charles, 24 Nov 2026: "is there a cleaner solution to that? One that isn't janky. Like we gracefully close all
working sessions or something so they don't restart the idle engines?" He chose "one app at a time": "let's do
the cleaner fix".

## Goals

- After a switch, only the new account's Claude app runs.
- No copy of a conversation saves over its owner's newer progress.
- The new app lists every conversation without a separate reload, because it starts fresh.

## Non-goals

- What moves (still everything), third accounts and terminal sessions are unchanged.

## Anti-goals

- Force-quitting Claude, or interrupting the new account's own running work.
- A refused quit leaving the switch half done.

## Approaches

1. **Watch for warmed copies and stop them.** Rejected: it races Claude's warm lifecycle for as long as the
   old app runs.
2. **Turn off Claude's warming.** Rejected: that would mean patching Claude.
3. **One app at a time (chosen).** The switch stops the old account's conversations, quits its app with
   Claude's normal Quit, then opens the new account's app.

## Design

**Owners save, copies don't.** A conversation's owner is the account its owner record names. With no record,
it is the account of the engine the prompt guard lets write it (`history.conflicting_writer`: one that is
replying, else the oldest). In `switch_accounts`, the source's own engines get SIGTERM, so each saves its final
point. The switch closes copies with SIGKILL, so they exit without writing:

- the target app's engines for the conversations that move;
- the source app's engines for conversations another account owns.

A copy holds nothing of its own, because the prompt guard refused its prompts.

**Before Relay quits or reloads any Claude app**, `close_copies` closes that app's copies the same way. Those are
its desktop engines for conversations another account owns, or that another engine writes, a terminal session
included. Terminal sessions themselves are never stopped.

**The app's order.**
1. The engine switch runs first. The source app stays in front throughout, so it has little reason to warm
   anything.
2. Relay quits the source app through its normal Quit and waits up to 30 s. Nothing runs in it any more, so
   Claude's "Claude is still working" prompt doesn't appear.
3. Relay opens the target app. If it was closed, a fresh launch lists every conversation. If it was already
   running, the existing rule applies: reload it when it hasn't listed newer history and nothing runs in it,
   otherwise bring it forward.
4. Relay opens the conversation that was on screen and repairs its settings, as before.

The target opens only after the source has closed, so the target never continues a conversation while an
old copy could still save over it.

**When the old app won't close.** This happens if its quit prompt is up (something Relay kept is still
working), or if an installed app keeps Claude up out of sight. The switch still finishes and says so: Claude
in A is still open, and Charles should quit it before continuing in B.

**Cancel goes away.** The switch no longer opens anything before it moves, so nothing is left to cancel.

## Left to the builder

Exact status wording and the poll interval.
