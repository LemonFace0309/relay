# Relay

A native macOS menu bar companion for your Claude Code subscriptions, focused on the **Code tab in the Claude desktop app**. SwiftUI and AppKit, without an Electron wrapper or third-party Python packages.

## Status

Version 0.3.5 changes how a switch decides what is safe and what moves:

- **Running work.** Relay never stops a Claude Code engine that has a command running, a task file open, or a background agent that worked in the last five minutes. It checks again immediately before stopping one, and names the conversation and account when it waits.
- **Drafts.** Only the moving conversation's own draft blocks a switch. A draft in another conversation in the destination window doesn't, because Claude saves drafts per conversation.
- **Everything moves.** After a switch, Relay hands the source account's other idle conversations to the destination too. **Move all conversations here…** in an account's ··· menu does the same on its own. Conversations with running work, or with Remote Control on, stay where they are, and Relay lists them by name.
- **Settings.** When the destination app hasn't loaded newer shared history and nothing runs in it, Relay restarts it before importing, so Claude opens Relay's copy with its effort and Bypass permissions instead of importing and dropping them. Bypass counts as carried over only when Claude records it was chosen in that window. Otherwise Relay picks the effort and permission mode in the destination's own menus, including on Claude 6.28899.6, which doesn't mark the current effort choice.
- **The panel.** It says why Switch at usage limit is waiting, and a wait message clears once its cause does. It shows both usage windows: see Usage below.

Version 0.3.2 includes shared MCP tools, a persistent Aside connection per conversation, native Remote Control handoff, and a resident workspace launcher. It also reports provider-side browser session loss so agents verify remembered tabs and rebuild handles safely. Launch Palette's Right Command + C shortcut targets Claude Workspace. A normal warm launch validates the owning app and activates its exact process directly, without Python startup, history scans or AX observation. The menu-bar icon opens the account panel.

Built, installed and tested with both real subscriptions. A saved conversation moved to the second account, received a reply remembering the original response, returned to the original account, then switched automatically at the original account’s real weekly limit. The same session UUID and shared transcript survived each move. See VERIFICATION.md for the checks and boundaries.

Version 0.1.1 also syncs the full native Code history catalog. The original profile’s 470 session records now appear in the second profile, rather than just conversations individually switched through Relay.

Version 0.1.3 fixes a prompt-guard deadlock when browsing the same mirrored conversation opens idle engines in both accounts. It also preserves scheduled-run provenance, so historical check-ins keep their native categorization. The 48 old content-calendar check-ins have been archived in both accounts; their schedule remains paused.

## Use

1. Unzip Claude Relay.zip and keep both applications together. Open Claude Workspace.app to return to Claude; Claude Relay.app manages the menu-bar service. The two-arrow menu-bar icon opens the account panel. Both apps are already installed in your Applications folder.
2. Add another subscription and sign in in its separate official Claude window. Existing accounts stay signed in. Use Settings → Add account for a third, fourth or fifth account.
3. Choose Allow access. macOS requires Accessibility access to read Claude’s controls. It may also request Automation permission to open saved conversations.
4. Open an independent local Code conversation, then choose **Switch to [account]**. Relay verifies history, account identity, project, model, effort and permission mode before retiring the original idle engine. It refreshes the destination through Claude’s native Reload action, so returning to an existing view shows the latest history.
5. After the first verified move, enable **Switch at usage limit**. It waits for an idle conversation while Claude or Relay is active.

Open activates a named account. Open by default sets the preference for a new workspace. The app shortcut returns to your actual current workspace, even if it contains a draft or the account has reached a limit. It does not move or resubmit work. Use an account's options → Move current conversation here for an explicit move. If a move is interrupted, use Return to the original account.

App-launch shortcuts should target **Claude Workspace.app**, kept beside **Claude Relay.app**. The launcher stays resident to handle repeated shortcuts and has no independent account or history. It forwards uncertain/cold launches to Relay's full resolver. Other launchers can open `claude-relay://open`; this fixed action accepts no prompt or command payload. Starting Relay at login, or with `--background`, keeps it in the menu bar.

Settings → Tools → **Sync from…** imports user-scope MCP definitions from any connected account. The registry provisions future accounts, preserves independent edits and per-account removals, and updates only unchanged managed entries. Aside uses one pinned local browser account, serialized calls, and a persistent worker per conversation. Switching accounts reconnects to that conversation's browser work. Settings shows configuration counts; provider OAuth sign-in still belongs to each account.

Existing engines keep their current tool connections until they reconnect. A handoff refreshes only an idle destination whose tool configuration is stale; unrelated running work stays in place.

Settings → Remote Control → **Connect new Code sessions** sets the shared default and the running Desktop profiles' native Code preference. On your phone use Claude with the account that owns the conversation. Before a move, Relay verifies idle work, turns off the source session's native Remote Control link, checks again before retirement, then reconnects the destination. A failed move attempts to restore the source link. The phone must switch accounts after a cross-account move; existing connection URLs do not transfer.

New Code sessions are indexed across connected accounts during background checks and before opening a closed profile. **Open** always activates the named account and preserves its current window. When Claude's cached sidebar has new shared history to load, the account's options offer **Reload shared history…**. That requests Claude’s normal Quit flow and reopens the selected conversation in the same account. Claude can ask about active work; Relay never force-quits it. Reload is explicit so new history does not interrupt your work.

## Continuity

Desktop imports preserve the actual Claude Code session UUID and saved transcript. Extra profiles share project memory, instructions, skills, plugins, plans and file history through the original Claude configuration directory.

Project auto memory and agent memory now share the same files across profiles, rather than periodically copying them. A live audit verified all 35 existing project memory folders, plus user and local agent-memory roots, across the two real accounts. A temporary write/read/update test passed through both profiles and was cleaned up. Existing independent data is preserved and flagged for review; the app never replaces a conflicting memory folder. Settings shows local memory continuity.

Memory remains scoped to its project. Sharing saved notes does not inject a new note into a model request already in flight; Claude reads memory when loading its context. Claude Chat's cloud memory is an independent account service and is not merged by Relay.

Native catalog sync preserves saved titles, dates, model/effort settings, archived entries, worktree metadata, scheduled-run provenance and fork relationships. Existing destination views are matched by CLI session UUID, so they are not duplicated or overwritten. Edits made in either account are retained; untouched Relay copies can refresh from their source while that app is closed. Removing an entry does not cause sync to recreate it in that account. Catalog entries whose original transcript is unavailable remain history records; Relay cannot reconstruct missing messages from a title.

Login, cookies, account caches and runtime services remain managed by the official Claude app. Relay does not extract, decrypt or copy OAuth tokens or cookies.

Live processes, prompt caches and unsent drafts cannot migrate as files. Shared tools reconnect using the registry. Aside's conversation worker remains alive separately from Claude's engine, preserving its REPL and tabs across a handoff. Browser restarts or tool-definition changes still require recovery. Other account-specific live services need their own adapters. When Desktop import omits reasoning effort, Relay restores it through the native Model menu and verifies that Claude saved it. Independent local folders are supported. Worktrees, linked sessions, cloud, SSH and saved encrypted Code environment overrides are refused.

Artifact links and saved monitor checkpoints can remain in history even when Claude cannot restart their automatic comment-reply workers in the other account. Those live workers are not portable conversation state. Relay does not republish artifacts or enable automatic replies during a move.

The adapter is guarded to inspected Claude versions **5.11492.5**, **6.6395.1**, **6.28899.2** and **6.28899.6**, plus later patch releases of those builds (for example 6.28899.9). A new build still requires validation; until then Relay shows a notice, disables Switch and pauses shared history instead of failing silently. For 6.28899.2 (added in 0.3.3), the View → Reload menu was inspected, and the first live move is the final check. For 6.28899.6 (added in 0.3.4), the session records it writes were compared with older ones (no new or missing keys Relay reads); its first live move is the final check. Remote Control handling stays limited to 6.6395.1.

Each extra account uses an unmodified, signature-verified local copy of the official Claude app. APFS initially shares its disk blocks. Private profiles pin their own updater configuration because Claude’s native updater can drop the profile argument on relaunch. The original app keeps its normal update behavior. Relay also closes a Relay-owned app copy that relaunches outside its expected profile.

## Usage

Menu bar initials identify the accounts; percentages show the more-used available window for each. The panel distinguishes five-hour and weekly windows. Missing windows stay unknown, and an expired reset never becomes a fabricated zero.

Each Claude window's Usage button shows just one window; Claude's Usage dialog lists them all. Relay reads the dialog whenever it's open in a Claude window, and once during each switch while the destination is in front. A window read from the dialog stays on show until it resets, dimmed and marked with its age once it's more than 15 minutes old; switching decisions use only current readings. Where Claude's dialog lists no 5-hour limit for an account, the panel says "No 5-hour limit".

For more than two accounts, the menu bar shows the current account and the additional-account count. The scrollable panel and tooltip include every account. Routing is tested with five isolated profiles; the two real signed-in subscriptions were used for live verification. A failed destination gets a two-minute cooldown so it cannot repeatedly prevent a later account from being selected. Running work and drafts are wait conditions, not failed destinations.

Refresh reads Claude’s official controls without spending model tokens. Freshness is available on hover. Repeated unchanged controls do not move a reset into another week.

## Optional terminal use

Settings → Terminal command installs a relay launcher without changing claude or your shell setup. Terminal logins are separate from Desktop logins.

    relay
    relay --continue
    relay --resume <session-uuid>
    relay accounts
    relay doctor

The terminal supervisor uses official CLAUDE_CONFIG_DIR, statusLine JSON and structured hooks. It never swaps global credentials or parses assistant prose for limits. Failed turns resume the same saved prompt; successful exhausted turns open the next account idle. Each account is tried at most once per unsuccessful turn. It does not add permission-bypass flags.

## Build and test

Requires Apple Silicon, macOS 14+, Swift 6.2+, and Python 3 from Xcode Command Line Tools. Tested with macOS 27.0.1, Swift 6.4, Python 3.9.6, terminal Claude Code 2.1.319 and desktop engines 2.1.325/2.1.326.

    /usr/bin/python3 -m unittest discover -s Tests -v
    swift test --build-system native --scratch-path ../../work/swift-native
    scripts/build.sh

Before trusting a new Claude Code or Claude Desktop version with real moves, rehearse one on a private copy of real data. The script copies one conversation's records, transcript and Relay state into a temporary folder, runs Relay's real preflight, prepare, import and commit there with stand-in engine processes, and deletes the folder afterwards. `--flush` takes a JSON list of the rows the stopping engine should append; `--return-trip` moves the conversation back as well:

    /usr/bin/python3 -B scripts/rehearse_move.py SOURCE_ACCOUNT TARGET_ACCOUNT CLI_SESSION_ID --return-trip

Shared history has the same kind of rehearsal. It copies both apps' complete conversation lists and Relay's sync record into a temporary folder, runs the real sync with both apps open and then as if reopened, and checks that every conversation is in both accounts with its title and that only Relay-made copies changed. Conversations in folders of other accounts that once signed in to either app are shared too, read-only:

    /usr/bin/python3 -B scripts/rehearse_history.py [--restore-deleted]

The build uses a local Apple Development signing identity when available, otherwise ad hoc signing. This is a personal build, not a notarized public release. Build products go to work/ and Claude Relay.zip goes beside this source folder. An extensionless signing stage avoids File Provider metadata interfering with signing in Documents.

## Local files and recovery

Metadata lives in ~/Library/Application Support/Claude Relay. Desktop metadata is in Desktop/; terminal metadata is separate at the parent. Atomic private journals and per-conversation guards coordinate handoffs.

`Desktop/shared-tools.json` is a private versioned registry and may contain provider configuration secrets already present in the original MCP definitions. Only sanitized names/counts reach the UI. Config-only MCP updates use the native empty-directory lock protocol inspected in Claude Code 2.1.319, preserving OAuth stores and unrelated JSON keys. Fresh private backups live under `Desktop/tools/backups/`. Legacy user-config selection is honored. See [shared workspace architecture](docs/SharedWorkspace.md), [proxy protocol](docs/ToolProxy.md) and [native Remote Control](docs/RemoteControl.md).

Setup adds one UserPromptSubmit guard to existing Claude settings, preserving other hooks and saving a private backup. Its helper lives in a private versioned integration directory, so moving or updating the app does not break it. The guard coordinates handed-off and mirrored conversation UUIDs. For mirrored conversations without an explicit handoff owner, the oldest verified idle engine remains usable; a busy writer in another account blocks a competing prompt. A completed handoff explicitly assigns the writable account.

Before a move, Relay retains a private transcript recovery copy under Desktop/history-backups. Native Claude Delete/Rewind operations are outside the prompt guard. Recovery copies may contain conversation content and remain on this Mac.

Removing an account keeps its official profile and sign-in. Quitting Relay does not delete conversations or credentials. Before uninstalling an integration with completed moves, return guarded conversations to their intended account and remove Relay’s desktop-guard hook from Claude settings. Source and the settings backup are available for inspection.

Official interfaces: [multiple CLI accounts](https://code.claude.com/docs/en/authentication#log-in-with-multiple-accounts), [status line](https://code.claude.com/docs/en/statusline), [hooks](https://code.claude.com/docs/en/hooks), and [Desktop continuity](https://code.claude.com/docs/en/desktop#coming-from-the-cli).
