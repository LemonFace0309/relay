# One Claude workspace across accounts

Charles's requirement: the existing app hotkey must return to his current work, adding accounts must not require new shortcuts, and local Code memory and durable state must stay shared.

## Chosen design

Keep official signed Claude profiles for independent authentication, with Relay as the stable launch entry point. Claude Workspace remains resident and directly activates a verified warm owner; uncertain or cold launches forward the fixed open URL to Relay. Activation-only launchers trigger its native become-active callback. Changing Launch Palette to a specific secondary Claude copy would break at the next account switch. A single Relay launch action routes every future account.

The menu-bar icon still opens the account panel. Opening the Relay application from Launch Palette returns to the current workspace. A login-item launch starts only the menu-bar service. Repeated launch events coalesce while initialization or a handoff is finishing.

## Meaning of current workspace

1. Persist actual foreground Claude account and selected local conversation after observing its native controls. Background activity never changes this pointer.
2. A completed/cancelled handoff's per-conversation owner overrides an obsolete foreground copy of that same conversation.
3. If its account is running and owns the current view, activate that exact validated process. Preserve its window, draft, tools and scroll position; do not send a prompt or reload the app. An ownership redirect can resume the exact conversation in its owning process; an unrelated destination draft must stay intact.
4. If closed, reopen the same profile and wait for its native window before resuming the exact saved UUID. A saved draft in that same profile leaves native window/composer restoration in control, without an additional navigation. An unreadable or loading window cannot erase the saved workspace pointer. Never silently move the conversation merely because the app hotkey was pressed. If a removed/disconnected account forces a fallback, open a fresh workspace instead of adopting its conversation.
5. Without a saved workspace, prefer an authenticated account with reported remaining usage, then another authenticated account with unknown usage. Exclude known exhausted, duplicate, blocked and disconnected accounts when selecting a new working account.
6. During a handoff, queue the launch until the committed owner is known. A failed move keeps the source authoritative.

## Three, four, five accounts

The account pool has no two-account special case. Each new account receives private authentication/runtime storage and links to the existing durable workspace. It is signed in through the official app and deduplicated by account identity. Signing in to new subscriptions remains interactive; synthetic tests do not establish real sign-in for accounts not yet supplied.

Verified idle Desktop copies preloaded by history browsing remain protected by the transaction guard and do not prevent a handoff through a later account. Busy or terminal writers still prevent the move.

Automatic switching keeps the current account until a real limit, waits for a safe idle boundary, then selects from the whole eligible pool. A failed destination gets a cooldown so it cannot repeatedly prevent use of a third account. Never replay a successful prompt or start the same job twice.

The popover lists every account with scrolling for larger pools. The menu bar stays compact; with more than two accounts it identifies the current account and the number of additional accounts. Its tooltip includes every account's usage.

## Continuity contract

| State | Mechanism / behavior |
| --- | --- |
| User instructions, rules, skills, commands, plugins | One shared on-disk location under the original Claude config |
| Project auto memory | Shared `projects` tree, including each repository's `memory` directory; preserve project boundaries |
| Agent persistent memory | Share `agent-memory` and `agent-memory-local` roots as well |
| Plans, task files, transcript, file history | Existing shared durable roots; never share process/session registries |
| Native history titles, archives, forks and dates | Existing safe catalog projection; synchronize closed profiles before opening; preserve destination edits and deletion tracking |
| Current conversation | Stable Claude Code UUID and an explicit handoff owner |
| Open composer, scroll position, tools and live context | Hotkey only focuses the existing process, preserving these in place |
| Account switch | Verify saved transcript and settings, wait for idle, then open the same UUID under the destination account |
| Draft or attachment during a move | Keep the source intact and wait; do not reconstruct an opaque native attachment or submit a draft |
| Model, effort, edit permissions | Preserve/verify using the existing guarded transaction; never enable broader permissions to make a move succeed |
| Credentials, cloud Chat memory, connector authentication | Remain with their official accounts; no token or cookie copying |
| Running processes, remote sessions, Artifact comment workers | Cannot be made portable by copying files; remain process/account-bound and must never be falsely reported as migrated |
| Scheduled work | Preserve past-run provenance; never duplicate runnable schedules or reactivate paused tasks |

Claude Code documents project auto memory and its storage separately from user instructions: [official memory documentation](https://code.claude.com/docs/en/memory). The live audit found 35 project memory directories; both current profiles already resolve the shared projects tree to the same files. Agent memory roots were missing from the sharing contract.

The shared note is available to every profile when Claude loads memory. An already-running model request retains the context it was sent; sharing a file cannot retroactively change that request.

## Repair and verification

Setup and background audits create missing links only when there is no destination data. An independent file/directory is preserved and reported as a conflict; it is never silently replaced. An account with conflicting durable roots is excluded from automatic destinations. The settings screen reports memory continuity without making the main menu a diagnostic dashboard.

Test five isolated profiles; write/read/update memory through different accounts; verify equal file identity, instructions and histories; retain separate credentials and runtime registries. Test routing through a moved conversation, cold start, removed account, exhausted account, stale usage, a busy handoff and repeated launch events. Test the real Launch Palette hotkey without restarting either running Claude app or sending a user prompt.

## Boundary

This makes local Claude Code behave as a shared workspace. It cannot merge Anthropic's independent cloud-account services into one account, or transplant a running OS process into another subscription. Preserve work and make such boundaries explicit rather than silently losing state or starting duplicate jobs.
