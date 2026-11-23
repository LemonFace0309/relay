# Switch Moves Everything Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A switch stops every conversation in the old account, mid-reply ones included, and hands all of them to the new one.

**Architecture:** `DesktopStore.move_all` becomes `switch_accounts`, the one engine call a switch makes. The app's `handoff` opens the target, calls it, then opens and repairs the conversation that was on screen. The prepare/commit transaction, transcript verification and destination tool refresh are deleted.

**Tech Stack:** Python 3.9 standard library (Engine, unittest), Swift 6 / SwiftUI (Relay app, Swift Testing).

**Spec:** `docs/superpowers/specs/2026-11-24-switch-moves-everything-design.md`

## Global Constraints

- Python 3.9 standard library only; `/usr/bin/python3 -B -m unittest discover -s Tests` must stay green.
- `swift build` with zero warnings; `swift test` green.
- Never stop a terminal (non-`claude-desktop`) engine; never stop a process whose pid/procStart changed since Claude recorded it.
- A conversation is claimed (`phase: preparing`) before its engines are stopped, and ends `complete` for the target or restored.
- Build number 29 in `scripts/build.sh`.

## Review Focus

1. A conversation on screen with no running engine still moves and is opened in the target.
2. An engine that ignores SIGTERM leaves its conversation claimable again (record restored), never stuck in `preparing`.
3. The journal's session must not stay authoritative with stale data: `reconcile_guard` runs first, and the journal is rewritten as the finished move.
4. Destination copies that are mid-reply are stopped too (two writers otherwise).
5. A failure after the engine call reports that everything moved and names what to open, not "failed".

---

### Task 1: Engine — `switch_accounts`

**Files:** Modify `Engine/desktop.py` (move_all → switch_accounts, import_status, _carry_count, desktop_api); Test `Tests/test_desktop.py`.

**Interfaces:**
- Produces: `DesktopStore.switch_accounts(source_id, target_id) -> {"moved": [str], "paused": [str], "kept": [{"title", "reason"}], "owners": int}`; API action `switch` returns `dict(snapshot, switched=result)` with `handoff` = the journal.
- Journal after a switch with a movable conversation on screen: `{"id", "phase": "complete", "sessionId", "nativeSessionId" (target's id for it), "sourceNativeSessionId", "source", "target", "permittedConfig", "model", "effort", "permissionMode", "bypassChosenInApp", "targetAccountUuid", "completedAt"}`.
- `import_status(id)` accepts the journal when `phase == "complete"`.

- [ ] Rename the `move_all` tests to `test_switch_*`; flip the busy expectations: `test_switch_stops_replying_and_working_conversations_and_lists_them_as_paused` (busy engine stopped, title in `paused`, record → target), `test_switch_stops_a_conversation_even_while_one_of_its_engines_is_busy`.
- [ ] Add `test_switch_moves_the_conversation_on_screen_without_an_engine` (journal complete, `sessionId == self.cli_id`, `permissionMode == "plan"`, owner record → target), `test_switch_stops_destination_copies_whatever_they_are_doing` (busy target engine stopped), `test_import_status_reads_the_finished_switch` (`importReady` once the target record exists, `settingsMismatch == ["permissionMode"]` when it differs), `test_carry_count_includes_conversations_mid_reply`, `test_switch_turns_automatic_switching_back_on_after_a_failure_pause`.
- [ ] Run them: they fail (no `switch_accounts`, busy kept, no journal for an engine-less conversation).
- [ ] Implement; run the full suite green; commit.

### Task 2: Engine — delete what the switch no longer uses

**Files:** Modify `Engine/desktop.py`; Delete `Engine/session_tools.py`, `Tests/test_session_tools.py`; Modify `Tests/test_desktop.py`, `scripts/rehearse_move.py`.

- [ ] Delete `prepare_handoff`, `commit_handoff`, `cancel_handoff`, `preflight_handoff`, `live_cli`, `_work_issue`, `_moving_draft_issue`, `verify_handoff_transcript` and every helper only it uses, `_verify_source_branch`, `transcript_fingerprint`, the history-backup copy, `selected_record`'s background-work wait; API actions `prepare`, `commit`, `cancel`, `handoff-preflight`, `refresh-target-tools`, `move-all`.
- [ ] Delete their tests; keep every test that exercises the guard, history, workspace, usage, observation and switch.
- [ ] `grep` shows no reference to a deleted name; full suite green; commit.

### Task 3: App — one Switch flow

**Files:** Modify `Sources/Relay/AppModel.swift`, `Sources/Relay/PopoverView.swift`, `Sources/RelayCore/SwitchHold.swift`, `Sources/RelayCore/Models.swift`, `Sources/RelayCore/HandoffRecovery.swift` (delete if only the old flow uses it); Tests `Tests/RelayCoreTests/*`.

**Interfaces:**
- Consumes: action `desktop-switch` → `Snapshot.switched: SwitchResult?`, `Snapshot.handoff`.
- Produces: `SwitchResult {moved: [String], paused: [String], kept: [KeptConversation]}` with `toast(target:) -> String` and `keptNotice(source:) -> String?`; `SwitchHold.reason(source:)` only for unsent text.

- [ ] Tests first: `switchToastNamesPausedConversations` ("Now in B · 3 conversations. Paused mid-reply: “X”, “Y”. Say “continue” to pick them up."), `switchToastWithNothingPaused`, `holdIgnoresBackgroundWork`; run, see them fail.
- [ ] Rewrite `handoff` around `desktop-switch`; delete `carryOver`, `moveAll(to:)`, `moveConversation(to:)`, `retryKept`, `WaitingSwitch` and its recheck, `preflightWait`, `recoverHandoff`, the account-menu items and the "Return to …" banner.
- [ ] `swift build` (0 warnings) and `swift test` green; commit.

### Task 4: Docs, build 29, review

- [ ] README and HANDOFF describe the new switch; build 29 via `scripts/build.sh`; verify signatures.
- [ ] Final whole-branch review by a fresh reviewer; fix Critical/Important with a failing test first.
- [ ] Ask Charles before installing build 29; live check: switch while a reply runs, see it paused and listed, say "continue" in the new account.
