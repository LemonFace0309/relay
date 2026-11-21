# Desktop integration

The primary workflow is Claude Desktop’s Code tab; terminal support is supplemental.

## Workspace launcher and local memory — 0.2.0

Relay is the stable app-launch target. Native reopen events route through a coalescing queue, wait for initialization or a handoff, then activate the exact account PID returned by `desktop-api workspace-open`. A fixed `claude-relay://open` URL offers the same action. Login-item/background launches remain quiet. Opening the menu-bar icon keeps its normal popover behavior.

Foreground observations persist a minimal workspace pointer. Background polls cannot replace it. The resolver honors explicit conversation guards, then verified live writers, then the last-focused account, before choosing a fresh eligible account for a new workspace. A normal launch only focuses the existing view. An ownership redirect or cold launch can resume the exact CLI UUID after readiness, without moving or sending a prompt. A disconnected/removed fallback cannot implicitly adopt its old conversation.

Every Desktop profile shares the canonical projects tree, user instructions, skills, plans and file history, including project memory and both agent-memory roots. Audits repair absent links but retain independent conflicting data. These are shared files, not periodic memory copies. The live audit verified 35 project memory directories and write/read/update continuity across both real profiles. Cloud-account memory and already-loaded model context remain distinct.

Account-pool selection is independent of account count. It skips known limits, blocked/duplicate accounts and memory conflicts, ranks fresh reported usage before unknown reports, and cools failed destinations for 120 seconds. A busy source is a typed wait condition. Additional verified idle Desktop history observers are retained and protected by the prompt guard; they are not retired or treated as terminal writers.

## Verified

Original app: Claude 5.11492.5 / Code 2.1.325.
Isolated second account: Claude 6.6395.1 / Code 2.1.326.
Terminal CLI: 2.1.319.

The original app subsequently updated normally to 6.6395.1. Both live app instances were 6.6395.1 during the 0.2.0 launcher check; their PIDs remained unchanged through installation and activation.

Both real accounts remain signed in separately. A scratch conversation moved to the second account, received a reply remembering its original response, returned with the new reply visible, then moved automatically at the original account’s actual 100% weekly limit. Its original idle engine exited and its CLI session UUID stayed the same.

## Full native history

Sharing the CLI projects folder is insufficient for the native sidebar: Desktop keeps a separate account/org-scoped Code catalog. Version 0.1.1 syncs this catalog in both directions. A live audit found 470 original session records and one secondary record; after syncing, both catalogs had the same 470 conversation identities, 465 saved titles, three archived entries and nine worktree entries. An older saved conversation opened with its messages in the secondary app.

New mirrors use `local_<CLI UUID>` so the official resume URI can register the same record even before a running manager reloads its sidebar. Existing native view IDs remain unchanged. Fork and parent references are mapped to the destination’s native IDs.

The initial copy does not modify original records. Native destination records and edits are retained. Only an untouched Relay mirror in a closed app can be refreshed from its source. Per-account deletion tracking prevents resurrection. Atomic exclusive publication prevents replacing a native file created concurrently. Account credentials, MCP credentials, runnable schedules, queued input, process identities and auto-resume jobs are not catalog data and are excluded. The safe `scheduledTaskId` history field is retained: it identifies a past scheduled run without creating or enabling its schedule.

Native records are cached by device, inode, size, mtime and ctime so unchanged history is not reread every poll. On the live 470-session catalogs, a warm sync took about 0.06 seconds. The cache stores only the same allowed history fields, in private local storage. Its schema includes a digest of that field set; adding a field invalidates old projections so metadata cannot silently disappear behind a warm cache.

The native manager loads the catalog at app startup. Pending additions expose **Reload shared history…** in that account's options. Open remains a plain account activation. Reload requests normal native Quit, waits for termination, reopens that exact account, and resumes its selected CLI conversation. It never force-quits. Original active work is not restarted merely because a new record was mirrored.

The prompt guard prevents concurrent writes through mirrored profiles. Before an explicit handoff, two idle native engines choose the oldest verified process as owner rather than blocking each other. A foreign busy engine always blocks a competing prompt. PID start times are verified against the OS, so stale records for reused PIDs do not claim ownership. Normal Relay handoffs retain their stricter transaction and process identity checks and assign an explicit owner.

All 48 historical content-calendar check-ins were archived through Claude's native Archive action in both accounts on 19 November 2026. The original hourly schedule was already disabled and remains disabled. The second account's sidebar had shown these as ordinary chats because the earlier projection omitted their scheduled-run provenance; version 0.1.3 corrects that projection.

The audit found 75 June–August transcript IDs absent from the original Claude stores and all other local Claude copies checked. Those messages cannot be recovered from the native index; Charles explicitly deferred that recovery. The available transcript files remain shared. A private backup of both native catalogs was made before the initial sync.

## Contract

Extra accounts use an unmodified APFS-cloned vendor bundle, private desktop user data and a separate CLAUDE_CONFIG_DIR. Durable CLI directories are shared; auth and runtime directories remain separate.

Only the official Code window’s controls and selected local URL are observed. The reader records usage, plan, draft presence and session identity, without saving arbitrary UI text or extracting credentials. Accessibility is required.

An atomic preparing journal blocks prompts in both copies. The destination is opened with the official claude://resume URI, targeted to its exact process. Relay waits for both the visible view and the saved native record under the intended account.

Existing native view IDs may differ from CLI UUIDs; lookup uses the exact CLI UUID. The original transcript’s inode and complete content prefix are verified. Official imports may touch mtime. Idle engines and graceful shutdown may append inspected exact-session metadata: cost counters, last prompt, title, agent name, ATIS latch, bridge bookkeeping, and a relocated record only for the unchanged project path. The SDK's `mode: normal` denotes ordinary non-coordinator execution and is separate from permissions. A `permission-mode` append must exactly match the captured permission mode. Unknown types, unexpected fields, coordinator mode, changed permissions, user/assistant/tool additions, and rewritten original bytes stop the move. All original bytes and permitted appended metadata remain in place.

After focusing the destination’s Prompt control, native View → Reload refreshes the renderer. This avoids a focused Browser pane intercepting Reload and makes an already-open view read the updated on-disk history. Electron queues Reload: the old page can appear ready before unloading. Relay waits for the native web area's identity to change and for the expected conversation, enabled Model control and empty Prompt to return. It does not restart the app or unrelated engines.

Model, effort, permission mode, cwd, target identity and all live writers are checked before stopping the exact original idle engine. The process start time protects against PID reuse. A completed journal permits prompts only from the destination config root. Interrupted/cancelled moves return to the source.

An existing idle destination SDK can be reused for its exact conversation even before a handoff journal exists. Active destination work, terminal writers and duplicate destination engines still block preparation.

## Version and lifecycle limits

Both source and target bundles must match an inspected version. A per-profile vendor-recognized local configuration pins updater checks because native update relaunches can drop --user-data-dir. A watchdog closes only a Relay-owned clone that appears outside its expected profile; readiness is cleared after any restart.

Independent local folders are supported. Worktrees, remote/linked sessions, drafts, encrypted Code environment overrides, active tools/background jobs and ambiguous writers are refused. Imports can omit effort. Relay selects it in the exact conversation's native Model → Effort menu, retains model identity, and waits for the saved native record to match. Re-selecting an inherited default can be a no-op, so restoration can briefly select a supported neighboring effort before returning to the requested value. No prompt is sent during that operation. Unknown or ambiguous controls stop the move.

Artifact automatic comment replies are a live account service. The resumed design conversation retained its ten artifact links and saved monitor checkpoints, but Claude reported that its comment monitors could not restart. Its saved automatic-reply ledger belonged to the original account. The generic vendor notice does not establish the exact restart failure; the CLI has separate notices for explicit organization mismatches. No artifacts were republished and no automatic replies were enabled during recovery.

Recovery copies precede every move. Native Delete/Rewind behavior is outside the prompt guard and is not claimed to preserve an independent duplicate copy.
