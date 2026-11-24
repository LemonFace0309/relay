# One App at a Time Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A switch leaves only the new account's Claude app running, and no copy of a conversation saves over its owner's newer progress.

**Architecture:** `switch_accounts` closes copies with SIGKILL and owners with SIGTERM. `AppModel.handoff` runs the engine switch first, then quits the source app with Claude's normal Quit, then opens the target. The reorder deletes the switch's cancel step.

**Tech Stack:** Python 3.9 standard library (Engine, unittest), Swift 6 / SwiftUI (Relay app, Swift Testing).

**Spec:** `docs/superpowers/specs/2026-11-24-one-app-at-a-time-design.md`

## Global Constraints

- Python 3.9 standard library only; `/usr/bin/python3 -B -m unittest discover -s Tests` stays green.
- `swift build` with zero warnings; `swift test` green.
- Never force-quit Claude: quit only through `NSRunningApplication.terminate()`.
- Never signal a process whose pid, procStart or `/claude` binary changed since Claude recorded it (`_engine_now`).
- Build number 30 in `scripts/build.sh`.

## Review Focus

1. An engine that is both the source's and the conversation's owner gets SIGTERM, never SIGKILL (its last turn must be saved).
2. The target opens only after the source has terminated, or after the 30 s wait has run out.
3. A source app that won't quit doesn't fail the switch: the move stands and the notice names the app to quit.
4. A target that was already running with work in it is not quit.
5. Nothing in the app still sets or reads the deleted cancel state.

---

### Task 1: Engine — copies close without saving

**Files:** Modify `Engine/desktop.py` (`_signal`, `switch_accounts`); Test `Tests/test_desktop.py`.

**Interfaces:**
- Produces: `DesktopStore._signal(engine, sig=signal.SIGTERM)`, with the same return contract (record / None / False).

- [ ] Tests first. Each records `(pid, sig)` from a patched `desktop.os.kill` that calls the real kill:
  - `test_switch_closes_the_targets_copy_without_letting_it_save`: the target's engine for a moved conversation gets `SIGKILL`; the source's engine for it gets `SIGTERM`.
  - `test_switch_closes_the_sources_copy_of_a_conversation_the_target_owns_without_saving`: guard `complete` → target; the source's engine gets `SIGKILL` and nothing else.
  - `test_switch_lets_the_source_save_what_it_owns`: the source's own engine gets only `SIGTERM`.
- [ ] Run them: the first two fail (SIGTERM is sent).
- [ ] Implement: `_signal` takes `sig`; leftover source copies and the target-copy pass use `signal.SIGKILL`. The target-copy pass re-reads the target's engines (`_live_engines([target])`) instead of reusing the earlier scan, so it also catches a copy started meanwhile.
- [ ] Full Python suite green; commit.

### Task 2: App — one app at a time

**Files:** Modify `Sources/Relay/AppModel.swift`, `Sources/Relay/PopoverView.swift`, `Sources/RelayCore/SwitchHold.swift`; Test `Tests/RelayCoreTests/SwitchHoldTests.swift` (or the file holding the `SwitchResult` tests).

**Interfaces:**
- Produces: `SwitchResult.sourceStillOpen(source: String, target: String) -> String`, which returns "Claude in A is still open. Quit it before you continue in B, so it can’t save over a conversation that moved."

- [ ] Test `sourceStillOpenNamesBothAccounts` for the exact text above; run it; it fails (no such function).
- [ ] Implement it.
- [ ] `AppModel`:
  - Extract `quitClaude(_ account: Account) async -> Bool`. It finds the app by `desktopPid` and calls `terminate()`. It polls `isTerminated` every 500 ms for up to 60 polls. It returns true when the app was closed or not running. `relaunch` uses it and keeps its current errors.
  - Rewrite `handoff` in this order:
    1. The automatic limited-target check.
    2. A fresh `observe`/`post` of the source.
    3. `desktop-switch`.
    4. `quitClaude(source)`.
    5. Open the target: `desktop-open` and `waitUntilSignedIn` when it isn't running; when it is, reload it if history is pending and nothing blocks the reload, else activate it.
    6. `openMoved`.
  - A target that doesn't sign in becomes a `ReopenIssue` (`SwitchResult.reopenFailed`), not a failed switch.
  - Delete `canCancelHandoff`, `cancelRequested`, `cancelHandoff()` and their checks, the preview's setting of them, and the panel's Cancel button.
- [ ] `swift build` (0 warnings) and `swift test` green; commit.

### Task 3: Docs, build 30, review, live check

- [ ] README, HANDOFF.md and docs/Desktop.md describe the new order and the owners/copies rule. Bump the build to 30. Run `scripts/build.sh` and verify signatures.
- [ ] Have a fresh reviewer review the whole branch. Fix Critical and Important findings, each with a failing test first.
- [ ] Live check, once Charles agrees to the install:
  - the old app terminates;
  - the new app lists everything;
  - the target's stale engines died without a `last-prompt` row after the switch;
  - this conversation resumes at its newest message.
