# Relay handoff

Relay is a native SwiftUI/AppKit menu bar app for Charles’s two Claude subscriptions. The primary workflow is the **Code tab in Claude Desktop**. Terminal multiplexing is supplemental.

## Working and live-tested

- Both real Desktop accounts are independently signed in. The original app was never signed out.
- A real saved scratch conversation moved to the second account, received a new reply remembering the original response, and moved back with that new reply visible.
- Automatic switching then moved the same conversation back to the second account at the original account’s real 100% weekly limit. The original idle engine exited; the same session UUID and transcript remained.
- Accessibility was approved by Charles and authenticated with Touch ID. The app was tested as a normal LaunchServices-launched app, using its own permission.
- Automatic switching is enabled locally. Since 0.3.5 (29) a switch moves every conversation and stops replies in progress (Charles, 24 Nov 2026: "Literally pause an active conversations and move EVERYTHING to the other subscription"); automatic switching only waits while a draft is typed on screen. Since 0.3.5 (30) it also quits the old account's Claude app (Charles: "let's do the cleaner fix").

Read README.md, docs/Desktop.md and VERIFICATION.md before changing lifecycle behavior. Do not swap credentials or patch Claude. Do not inspect cookies, OAuth caches or Keychain secrets.

## Shared tools and launch performance — version 0.3.2

Installed build: **0.3.2 (8)**, both signed applications. The complete current
suites passed **259 Python + 54 Swift = 313 tests**. Launch Palette routing and
normal Left Command copy/paste were physically confirmed by Charles.

The durable browser worker survived a fresh native round trip, including the
automatic return at the original account's 100% limit. Both source SDKs exited;
the same worker and browser tab survived. The destination read the original
page handle and JavaScript marker, then closed only its test tab and released the
claim. Five owned scratch conversations were archived recoverably in both
accounts. Both test workers were released after their clients disconnected.
Charles's available-account Animation conversation and its Artifact view were
restored without stopping its work. Phone verification is deferred.
See VERIFICATION.md and docs/test-results.json for precise completed boundaries.

An earlier Aside service-side loss returned the exact tool error `REPL session
not found` while the Relay worker stayed alive. The installed Aside client clears
its obsolete REPL ID in that error path and reconnects on the next call. Relay
records `upstreamSessionResets` and reports possible JavaScript state loss. Do not
replay arbitrary code or release remembered claims automatically; verify tab IDs
and reconstruct handles. Page output, `Error:` code failures and other providers
must not trigger the adapter. The cause of that earlier provider loss was not
established; missing state must not be represented as preserved.

`Engine/shared_tools.py` provisions a versioned registry from any account's user MCP definitions. `config_file.py` changes only `mcpServers` entries while cooperating with Claude Code 2.1.319's empty-directory `.lock` protocol (10s stale / 5s heartbeat). **Never use `claude mcp remove` for registry replacement:** it clears provider OAuth stores. Both default and isolated legacy `.config.json` selection are supported. Preserve tool opt-outs across global disable/re-enable and never force-replace Aside during a normal Sync. Existing worker helpers stay immutable; startup upgrades only unchanged managed configurations.

`Engine/tool_proxy.py` is a dependency-free stdio MCP proxy. Aside browser calls are serialized across processes. Verified SDK ancestry binds durable tab IDs to the conversation; initially missing runtime evidence can upgrade later without losing claims. Browser REPL variables remain with the persistent conversation worker. Other tool transports stay native. Serialized policies reject asynchronous MCP tasks until a lifecycle adapter exists. The managed relay-workspace skill guides agents to the coordinated local Aside server.

Relay doesn't coordinate Remote Control (removed in 0.3.5; Charles, 23 Nov 2026: it must never hold up a move). Stopping the source engine ends any phone link, and the phone reopens the conversation in the account it moved to. `refresh_desktop` drops what older builds kept for it: `remoteAccess`, `remoteControlMethod`, `remoteControlObservation` and `remoteSetupIssue`. Once ownership commits, a later error must never reopen the retired source.

A switch is one engine call, `DesktopStore.switch_accounts`: claim each conversation (`preparing`, so neither account accepts a prompt), stop every engine the source's app runs for it whatever it is doing, then mark it `complete` for the target or restore its record when an engine won't stop. Engines are re-read just before stopping (same pid, procStart and `/claude` binary); a changed one is never signalled. Because every engine has stopped before anything opens in the target, each transcript is final and nothing is verified afterwards — 0.3.5 (29) deleted prepare/commit, the transcript fingerprints, the exit-metadata interpretation and the destination tool refresh. The journal records the conversation that was on screen as a finished move with its settings; the app opens it in the target and repairs its effort and permission mode against `import_status`. Once the switch has run, a later problem must never reopen or roll back the source.

Only one Claude app runs at a time (0.3.5 (30)). Claude warms likely conversations in the background (`[WarmLifecycle]`, armed while its window is hidden, and also after wake and focus changes). An engine that closes re-appends what it holds in memory: its `last-prompt` checkpoint (`leafUuid`), title, permission mode, mode, PR link, worktree state and session owner, and Claude Code keeps the newest of each. So the old account's app, left in the background, warmed copies of what had moved, and a copy that closed after the new account continued re-saved stale values over newer ones. Verified in 2.1.330's code; whether an older checkpoint also hides newer messages that continue from it was not established. The app now runs the engine switch, quits the source's app with its normal Quit (it stays in front until then), and only then opens the target. An owner is the one the owner record names, or with none, the engine the prompt guard lets write (a replying one, else the oldest). Owners stop with SIGTERM and save; copies stop with SIGKILL and don't: the target's engines for what moves, and the source's engines for what another account owns. Before Relay quits or reloads any Claude app, `close_copies` closes that app's copies the same way. A source app that won't quit doesn't fail the switch; the panel says to quit it. A target whose app was never signed in is refused before anything moves. The switch's Cancel button is gone, because nothing opens before the move.

Native Reload is asynchronous: wait for replacement of the exact conversation's AXWebArea, then verify the same session/model, enabled Model control, empty Prompt and idle work. Seeing the old page after View → Reload is not completion. If an import omitted saved effort, restore it through the verified Model → Effort menu and poll the saved native record. Skip that interaction when all saved settings already match. Known usage annotations in Model labels must not change model identity.

Aside closes its REPL and owned tabs on MCP EOF/termination. Its default idle expiry also closes that REPL. A persistent conversation worker is required; saving target IDs alone is insufficient. Keep browser workers independent of SDK process groups, isolate REPLs by verified conversation UUID, and retain old workers while their configuration remains compatible. Do not silently kill a useful worker during app updates or definition changes.

Read `docs/SharedWorkspace.md` and `docs/ToolProxy.md` for extension points and validation boundaries.

## Seamless workspace

Launch Palette's Right Command + C mapping targets the installed Claude Workspace.app. The resident launcher validates the exact executable, profile, config namespace, account identity and conversation owner before focusing its running PID. Its warm path avoids Python, history and AX. A changing/uncertain state forwards to Relay's full resolver. Runtime timings use OSLog subsystem com.charles.clauderelay/category WorkspaceLaunch. Native app reopen and `claude-relay://open` share routing; the menu-bar icon opens the panel. Do not restore the shortcut to a particular Claude copy.

`Engine/workspace.py` records the foreground account/native view/CLI UUID and resolves an explicit conversation owner before the last-focused account. Without explicit ownership, verified busy writers or the oldest idle engine determine the live copy. A normal focus preserves the existing view; a cold launch or ownership redirect can use the exact saved session URI, with a readiness wait for cold windows. A fallback after removing an account must not silently import that account's conversation.

`agent-memory` and `agent-memory-local` join the existing shared roots. `DesktopStore.audit_continuity` upgrades missing links and preserves conflicting directories. Conflicting profiles are excluded from automatic destinations. All 35 real project memory folders and both agent-memory roots passed file-identity checks and temporary cross-profile write/update tests.

The account-pool selector supports later accounts, prefers fresh reported usage over unknown usage, and excludes exhausted, blocked, duplicate and conflicting profiles. Failed automatic destinations receive a two-minute cooldown. A switch stops busy engines and background work; only a draft typed on screen holds an automatic one. A conversation also open in a terminal, open in a third account, or whose engine Relay can't match to Claude's record stays where it is.

See docs/Seamless-workspace.md for the continuity contract and docs/superpowers/plans/2026-11-19-seamless-workspace.md for the implementation plan. Preserve those distinctions: local shared memory is not cloud Chat memory, a hotkey focus is not a handoff, and saved monitor checkpoints are not running workers.

## Recovery — version 0.1.3

The two idle copies of an unhanded mirrored conversation must not block each other. `history.conflicting_writer` verifies OS process start times, blocks on foreign busy writers, then permits the oldest verified idle engine. Explicit conversation ownership and handoff journals remain authoritative, except that a switch's `preparing` claim outranks the journal of the last move. A switch closes every desktop copy the target had open of what it moves, without letting it save; terminal writers keep a conversation where it is.

The user-reported Duolingo prompt block was recovered in the second account. Charles explicitly requested starting that blocked job; it was submitted there with the original request's approval-before-rescheduling condition. Do not resubmit it or restart either Claude app while its work runs. Automatic switching was restored after maintenance.

The 48 old content-calendar check-ins are archived in both native catalogs. Their hourly task remains disabled. History now includes safe `scheduledTaskId` provenance, and the read-cache schema is a digest of the projection field set. Never copy the runnable schedule or restart those check-ins as part of history sync.

The design conversation's Artifact notices concern live comment-monitor workers failing to resume. Links and monitor checkpoints remain saved; its reply ledger belongs to the original account. The generic vendor notice is not proof of an explicit organization mismatch. Do not republish artifacts or restart automatic replies without user direction.

Validation for that historical release: 89 Python tests and 10 Swift tests. The current release's full results are in VERIFICATION.md and docs/test-results.json.

## History correction — version 0.1.1

Charles correctly reported that the secondary app only listed the switched scratch conversation. CLI transcript sharing did not populate Desktop’s separate account/org-scoped catalog. Engine/history.py now syncs the full catalog; both real profiles contain the same 470 records. Native UI inspection confirmed project groups and an older conversation’s saved messages in the secondary account.

Preserve the catalog’s exclusive writes, UUID deduplication, destination edits, deletion tracking, safe-field projection and file-identity cache. New copies need canonical resume IDs, with fork references remapped; an unloaded mirror must not cause the subsequent resume URI to create a second native view. Keep active work out of these records.

Reload is an explicit action when a running native app needs new rows loaded. It uses normal Quit, never force-quit, and resumes the selected CLI UUID in the same account. Do not automatically restart an account when new history appears.

There are 75 older transcript IDs with no local transcript found. Charles said to leave their recovery out of scope. Do not invent or regenerate those messages.

## Design direction

Charles rejected the original design’s cards, spacing, dividers, pills, weak hierarchy and redundant copy. The new panel uses one native surface, compact aligned usage rows and explicit actions. Data is the focal point. No decorative cards, generic status pills, large branding, repeated promises or theatrical motion.

Use the installed **charles-unslop**, **charles-polish**, **emil-animations**, and **interface-craft** skills. Respect native macOS controls, light/dark appearance, keyboard use and Reduce Motion.

Two fresh Claude Code sessions reviewed the earlier version:

- Structural review: d504799f-cb8d-4bf9-9509-951115f5fb5d
- Interaction review: 1aef4f22-032e-4321-b8e0-7bc96f81af38

Their feedback drove the structural redesign and fixes to selection, refresh, polling, progress, cancellation, error persistence, contrast and effective toggle states. Session transcripts remain in the normal Claude Code history.

A third fresh Claude Code session, dd5c2d47-ce09-4b4a-b075-f5e6807e1a46, received the completed integration and made the final UI changes directly: redundant header removal, consolidated footer controls, larger hit areas, baseline/edge alignment and visible settings errors. The parent reviewed and validated those edits.

## Ownership and checks

UI: Sources/Relay/PopoverView.swift, PreferencesView.swift.
Behavior: AppModel.swift, DesktopAccess.swift.
Transactions: Engine/desktop.py.
Native history: Engine/history.py and Tests/test_desktop_history.py.

For a final visual pass, edit only the two UI files. Preserve the handoff, authentication, profile and transcript code. Do not change the user’s existing projects or account settings.

Build: scripts/build.sh.
Python tests: /usr/bin/python3 -m unittest discover -s Tests -v.
Swift tests: swift test --build-system native --scratch-path ../../work/swift-native.

The signing stage is an extensionless bundle in work/swift-native/signing/RelayBundle; the distributable is ../Claude Relay.zip. The installed app is in the user’s Applications folder. Do not sign a .app inside the File Provider-backed Documents workspace.
