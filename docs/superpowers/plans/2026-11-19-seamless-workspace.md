# Seamless workspace implementation plan

**Goal:** One stable app shortcut that follows the active Claude Code workspace, shares all supported local memory, and scales to five accounts.

**Architecture:** Relay owns a persisted foreground-workspace pointer and routes external open events to an exact official Claude process. Independent signed-in profiles share verified durable roots; automatic switching selects across the account pool with failed-destination cooldowns.

**Tech stack:** Existing SwiftUI/AppKit and dependency-free Python engine.

**Spec:** `docs/Seamless-workspace.md`.

## Global constraints

- No Claude restarts, prompts, artifact publishing or job resubmission during the live launcher test.
- Never copy credentials, process registries, queued prompts or runnable schedules.
- Never replace conflicting user files or weaken permissions.
- Keep a hotkey focus action separate from a conversation handoff.
- Keep project memory scoped to its project while sharing it across accounts.

## Task 1: Complete and audit durable-state sharing

Files: `Engine/storage.py`, `Engine/desktop.py`, new `Tests/test_workspace.py`.

- [x] Add failing tests for agent-memory roots, writes visible across five profiles, missing-link repair, conflict preservation and runtime/auth isolation.
- [x] Extend the portable root list with agent memory; add a non-destructive audit/repair method returning conflicting root names.
- [x] Run this audit for existing Desktop profiles and before opening a destination. Publish continuity status in account metadata; refuse an unsafe automatic destination.
- [x] Run focused tests, then the engine suite.

## Task 2: Persist and resolve the current workspace

Files: new `Engine/workspace.py`, `Engine/desktop.py`, `Tests/test_workspace.py`, `Sources/RelayCore/Models.swift`, `Sources/Relay/AppModel.swift`.

- [x] Test foreground-only recording, same-session ownership redirect, removed/disconnected fallback, exhausted current-process focus, five-account fallback and no prompt/reload/handoff side effects.
- [x] `record_focus(store, account_id)` derives the selected CLI UUID from that account's native record and stores a minimal workspace pointer.
- [x] `resolve_account(store)` returns the current explicit conversation owner or the last usable foreground profile; otherwise choose a ready account with available usage before an unknown account.
- [x] Expose `desktop-api workspace-open`, which opens only the resolved profile and returns `launchAccountId` with the snapshot.
- [x] Pass the actual foreground account in native observations; background polls must not move the workspace pointer. Update it atomically on handoff commit/cancellation.
- [x] Verify the focused tests.

## Task 3: Stable native launch and account-pool behavior

Files: `Sources/Relay/RelayApp.swift`, new `WorkspaceLauncher.swift`, `AppModel.swift`, `PreferencesView.swift`, new `Sources/RelayCore/AccountRouting.swift`, `Tests/RelayCoreTests/ModelTests.swift`, `scripts/build.sh`.

- [x] Test account selection through five accounts, known limits vs unknown reports, blocked/duplicate accounts, failed-destination cooldowns, and queued/coalesced launch requests.
- [x] Queue app reopen events until initialization/handoff completes; call the engine routing action and activate its exact PID. Launch at login stays in the menu bar.
- [x] Keep the menu icon's panel behavior; add a strict `claude-relay://open` entry point for other launchers without arbitrary commands or prompt payloads.
- [x] Use the account-pool selector for manual/automatic candidates; a failed destination must not trap automatic routing on account two.
- [x] Add compact continuity status in Settings and an all-account menu-bar representation beyond two accounts.
- [x] Build and run Swift tests, then validate a five-account visual preview.

## Task 4: Install, connect Launch Palette and verify

- [x] Run complete engine tests and Swift checks; build/sign/install without restarting Claude.
- [x] Change only Launch Palette's Right Command + C mapping to the stable Claude Workspace launcher. The 0.3 launcher remains resident and directly focuses a verified warm owner.
- [x] Verify the saved Launch Palette mapping and native launcher action: existing second-account PID/conversation activated without a Claude restart or test prompt.
- [x] Physical Right Command + C acceptance check: Charles confirmed “Quick and correct.” After Launch Palette restart/modifier reset, Charles also confirmed normal Left Command copy/paste.
- [x] Verify all current memory roots resolve to the canonical files and run a temporary cross-profile memory round trip with cleanup.
- [x] Verify background launch and native reopen; unit-test login-item policy and queued/coalesced requests. A full macOS logout/login was not performed.
- [x] Update README, handoff, test manifest, signed app archive, source archive and checksums. Report the live-service limitations accurately.

## Review focus

- A stale source window for a moved conversation must route back to the committed owner.
- A launch arriving during a transaction must not activate the wrong copy from a stale snapshot.
- Existing independent memory must survive a repair attempt byte-for-byte.
- A disconnected/failed middle account must not prevent account five from being chosen.
- A normal app focus must preserve drafts and must never submit, replay or restart work.
