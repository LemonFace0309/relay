# Verification

Current release: **0.3.2**, personally signed for Charles's Mac. Validation spans
19–20 November 2026. This is a local build rather than a notarized public release.
The final automated counts and installed-state evidence are recorded in
[docs/test-results.json](docs/test-results.json).

## Launcher and keyboard

Launch Palette's **Right Command + C** opens the installed Claude Workspace helper.
Charles physically tested it and confirmed **“Quick and correct.”** The helper
remains resident. Its warm path validates the process executable, account/profile
namespace and conversation ownership, then directly activates the exact Claude
PID. Python startup, native history scans and AX observation are outside that path.

A 200-route local benchmark measured p50 **0.82 ms**, p95 **1.14 ms**, first/max
**4.42 ms**. An installed helper activation measured **5.90 ms** once invoked.
These are route/helper measurements, not a claim that the full physical shortcut
is measured to the same precision.

After the reported Left Command interference, Launch Palette was restarted and
modifier state reset. Charles confirmed **“Copy/paste works again.”** No new hotkey
binding was added during that correction. Further Command-key simulation stopped.

## Native desktop handoff

The original live test moved a saved conversation to the second subscription,
received a real reply recalling the first response, returned with that new reply
visible, and moved automatically at the original account's actual 100% weekly
limit. The same CLI session UUID and shared transcript were preserved.

Version 0.3.1 adds stricter native readiness and recovery:

- Electron queues View → Reload. The old page can still expose ready-looking
  controls before unloading. Relay now waits for its AXWebArea to be replaced and
  for the exact conversation, model, enabled Model control, empty Prompt and idle
  work to return.
- If native import omitted saved reasoning effort, Relay restores it through that
  conversation's Model → Effort menu and waits for the native record to match.
  Live validation restored explicit Medium. Known usage annotations such as
  “Low Less usage” do not change model identity. Already-matching settings skip
  the interaction.
- Only an exact, verified, stale idle destination SDK is refreshed after MCP
  configuration changes. A live test retired that SDK while retaining both GUI
  applications and unrelated work.
- Graceful SDK shutdown appends native bookkeeping. The observed original
  873,280-byte conversation prefix remained unchanged. Known exact-session
  metadata appends are preserved; user/assistant/tool additions, changed original
  bytes, unknown record schemas and project changes stop the move.
- Resume checkpoint UUIDs must reference the verified main transcript. The native
  source's selected assistant UUID is checked before and after retirement.
- Both automatic error recovery and manual Return check authoritative journal
  ownership. A completed move retains the destination even if its final API reply
  failed. Unresolved ownership activates neither copy.

The installed 0.3.2 build completed a fresh manual move and automatic return at
the original account's actual 100% weekly limit. Both source SDKs exited. The
same CLI conversation, model, Medium effort and original Remote Control choice
were retained; no model prompt was submitted on the exhausted account.

## Browser and shared tools

Nine existing MCP definitions were configured in both real profiles, with no
configuration conflicts. Native HTTP/SSE/WebSocket transports and provider OAuth
remain account-managed. Configuration counts do not establish provider sign-in.
A third, fourth or fifth account uses the same registry provisioning path.

An ordinary request in a fresh Sonnet 5.5 conversation used the local Aside server
to open Example Domain in a background tab and remember that tab under verified
portable conversation context. The old failed scratch session had predated tool
setup. Its Anthropic `reasoning_extraction` refusal was not disabled, redirected
to another model/account, or treated as a Relay prompt-guard error.

Actual engine retirement exposed an Aside lifetime issue: its MCP shutdown closes
its REPL and owned tabs. The installed Aside code also has a default 30-minute
REPL idle expiry. Saving tab IDs alone was insufficient. The persistent worker
keeps a separate browser connection per verified conversation, with a scoped
Aside idle-timeout override. It uses private local Unix sockets and remains
independent of the Claude SDK's process group. No public Relay server is exposed.

Worker tests cover backend PID/JavaScript-state preservation after SDK exit,
conversation isolation, initialization replay, server requests, late provenance
promotion, prewarmed redirection, cancellation, crash recovery, changed definitions,
PID/root mismatch, and safe cleanup of unused workers. Useful workers are not
silently evicted or expired. See [docs/ToolProxy.md](docs/ToolProxy.md).

**Installed worker validation:** a fresh scratch conversation opened one Example
Domain background tab and saved a page handle and JavaScript marker. It moved
from c597liu to the original account, then returned automatically. Source SDKs
83476 and 83932 exited; worker 83552 retained the same process identity and tab.
The returned Sonnet 5.5 Medium conversation had Remote Control ON. Its actual
Aside tool call read `relayRoundtripPage.title()` and `relayRoundtripMarker`
without recreating or reattaching either: the results were “Example Domain” and
the original marker. It then closed only that test tab and released its claim.
An independent browser listing confirmed that exact tab was gone.

An earlier return had protected an unsent draft before disconnecting or creating
a transaction. Charles sent or cleared the draft and explicitly continued the
test. Relay did not submit that draft or stop his other jobs.

During that earlier pause, the old test tab and provider REPL disappeared while
the Relay worker remained alive. The resumed tool returned `REPL session not
found`; the next call established a fresh REPL, reported the old handle as
undefined, verified the missing tab and released only its old claim. The cause
of the provider-side loss was not established. Version 0.3.2 records this exact
observed error as `upstreamSessionResets`, preserves claims for verification and
reports possible JavaScript state loss. It never replays the failed code. Three
new regressions distinguish this error from page output, code errors and other
providers. This recovery does not reconstruct missing tabs or JavaScript state.

Both installed applications match the signed release archive. Relay was left
running with `--background`; the current Workspace helper is resident. Its final
activation confirmed the available account's exact GUI PID in **8.21 ms**. The
native user conversation was restored, including its Artifact view, with its
running work left intact. Five owned scratch conversations were archived in both
native catalogs. Both durable test workers were released after their clients
disconnected; all owned test-tab claims were cleaned up.

## Remote Control and phone

Both real Desktop profiles' native Code preferences and selected-session
Environment switches were inspected. Relay preserves the original per-session
ON/OFF choice, disconnects the source before preparing, and requires a fresh
verified OFF reading before retirement. Failed preparation restores the source;
completed ownership restores the destination. The original choice is journaled
for recovery after a Relay restart.

Charles will check the phone later. **Cross-device message receipt and remote
prompt submission remain unverified.** Use Claude's own phone app with the account
that owns the conversation; account navigation is intentional. There is no Relay
phone UI. Native defaults or saved bridge IDs do not prove phone delivery.

## History, memory and existing work

The original native catalog contained 470 records and the secondary contained
one. Catalog synchronization restored the same 470 identities, all 465 saved
titles, three archived records and nine worktree records. An older conversation
opened with its saved messages. Subsequent real and test sessions add to those
initial counts; the final manifest records the current catalogs.

Of 469 initial CLI UUIDs, 394 transcript files existed. The remaining 75 older
June–August conversations had no original local transcript; Charles explicitly
left recovery of those messages out of scope. Metadata cannot reconstruct them.

All 35 existing project-memory folders and both agent-memory roots resolved to
shared files across the two real profiles. Temporary write/read/update checks
passed in both directions and were cleaned up. Conflicting independent data is
retained and reported. Cloud Chat memory remains a separate account service.

All 48 historical content-calendar check-ins were archived in both native
catalogs. Their hourly schedule remains disabled. Past scheduled-run provenance
is retained without duplicating executable schedules.

The earlier blocked Duolingo editing request was submitted once after Charles
explicitly requested starting it. Later editing sessions continue separately.
Artifact links and saved monitor checkpoints remain; live comment-reply workers
were not republished or represented as migrated.

## 0.3.5: what 23 Nov 2026 showed, and what is checked

Live findings that led to 0.3.5, from the two real accounts on Claude Desktop 6.28899.6 and engine 2.1.330:

- **Running work.** Claude Code's session file says `idle` between turns while background commands it started are still running, and nothing in the window's controls labelled them. A 0.3.4 switch stopped the "Share workout to Pathlete feature planning" engine. Claude recorded its two background commands as `killed`, the move then cancelled on the shutdown's `queue-operation` rows, and the conversation's pending follow-up was lost.
- **What a Bash call looks like.** Every Bash tool call, foreground or background, is a direct child shell of its engine started from `~/.claude/shell-snapshots/`, and it holds its output file in `/private/tmp/claude-<uid>/<project>/<session>/tasks/` open while it runs. An in-process background agent holds no file open.
- **Imports.** Claude's import drops the effort level and turns Bypass permissions into Accept edits, and keeps Bypass only when `bypassChosenInApp` is true. A running app lists only the conversations it loaded at launch.
- **Drafts.** Claude saves drafts per conversation in Local Storage (`composer-draft:epitaxy-local_<id>`).
- **Accessibility in a background window.** Presses on a background Claude window's web pop-ups (the Usage control) did nothing. Escape keys posted to that app opened its Rewind dialog. The effort, permission-mode and usage-dialog automation therefore waits for a probe with the window in front.

Automated: the Python suite is 347 tests (new: `Tests/test_engine_work.py`, and in `Tests/test_desktop.py` the running-work, draft, move-all, reload-blocker, settings and Bypass cases, including one per finding of the whole-branch review and of the first live run below). The Swift suite is 69 tests (new: `SwitchHoldTests`, covering waiting lines, move-all summaries, which settings differ and wait rechecks).

First live run of Move all after installing 0.3.5 (c597liu → charles.liu0309, run through the engine's `desktop-api move-all`, as the app does):
- **c597liu runs its own Claude copy, 6.6395.1**, where Relay reads each conversation's Remote Control switch, but only for the conversation on screen. With Remote access on, Move all demanded that reading, which only a single switch takes, so it refused every move from that account: "Verify this conversation’s Remote Control switch is off". Move all now checks each conversation it would stop against Claude's own saved flags instead (`steeredByRemoteClient`, `remoteControlUserEnabled`), and keeps those a phone is using or that have Remote Control turned on. On builds whose switch Relay can't read, the account-wide Remote Control log check still runs.
- **Leftover copies.** c597liu still had an idle copy of a conversation charles.liu0309 already owned. Move all now closes such a copy: its record already refuses prompts there, so it needs no claim and the record stays as it is.
- **Reassigned conversations.** A conversation an earlier, cancelled move had left with c597liu was still open in charles.liu0309, where its prompts were refused. Move all now also stops such idle destination copies when it reassigns the conversation, so the next prompt there starts from the transcript.

Claude's Model, permission and Usage controls, recorded the same day (Tasks 6–9):
- **How.** LCU refuses to drive either Claude app (`agent_host_refused`): an agent that could click in the app showing its own approval prompts could approve itself. Relay's old probe pressed controls and sent Escape, which had opened Claude's Rewind dialog, so it was removed. `scripts/watch_controls.swift` only watches while Charles opens each control by hand. It recorded both windows: charles.liu0309 on 6.28899.6 and c597liu on 6.6395.1. The layouts are in `Tests/RelayCoreTests/Fixtures/`.
- **Effort.** Both versions put an "Effort Max" item in the Model menu that opens Low, Medium, High, Extra, "Max 3.5× or more usage" and Ultracode. On 6.28899.6 no choice is marked as checked, which is why restoring effort failed with "Claude did not expose one native Effort submenu…". Relay now takes the current level from the "Effort …" item's own label when nothing is marked, and reads levels past Claude's usage notes. Ultracode is never a saved effort, so it is ignored.
- **Permission mode.** The button shows the current mode. Its menu offers Manual, Auto, Plan, Accept edits and Bypass permissions, each followed by a description. During a switch, Relay now picks the saved mode there when the destination's copy lacks it. Picking Bypass in Claude's own menu is also what makes Claude keep it. If that fails, the switch still names the mode to pick by hand.
- **Usage.** Each window's Usage button shows one window: weekly on charles.liu0309, the 5-hour one on c597liu. The Usage dialog lists them all as meters ("36% used" on 6.28899.6, a bare number on 6.6395.1), each with a reset line or "Starts with your first message". charles.liu0309's dialog lists no 5-hour limit at all, only the week and usage credits. Claude keeps no usage numbers on disk: its usage history file is sampled hours apart, with no reset times, and its logs carry none. A background window doesn't draw the dialog: c597liu's button stayed "expanded" with nothing inside after the earlier probe pressed it. So Relay reads the dialog only when it is open in a window, and during a switch while the destination is in front. Dialog windows are kept, for display only, until they reset.
- **Drafts (Task 9) not done.** Checking whether Claude keeps text Relay places in a composer means typing into a Claude window, which an agent shouldn't do in the app it runs in. Switches keep the message that names the conversation with unsent text.

A second independent review of this work found no critical issues once checked against the recording. Its findings are fixed, each with a test that failed first. Relay now opens the Usage dialog only in a Claude window in front, with an empty composer and nothing running, and closes whatever it opened. It trusts a dialog reading only after a full walk of the window and two reads that agree. A bare meter number counts only when its scale is clear. A 5-hour button whose reset time has already passed counts as reset, so a stale background window no longer pins an account at 100%.

The first test move on build 25 (charles.liu0309 → c597liu, effort High, Bypass) was cancelled: "The source conversation changed during handoff (new “data-flow-records” entry)". Claude Code 2.1.330, which charles.liu0309's engines run, writes new entries when an idle engine exits.
- **`data-flow-records`** is a provenance log naming tool calls (`tool_use_id`), replies (`response_id`, `listed`) and Claude's own notices (`event_…`). It is accepted when its shape is exact and every item it names is already in the conversation. One that names something new still cancels.
- **`data-flow-incomplete`** carries numeric codes only.
- **`frame-link`** belongs to the metadata block written with each turn and again on exit. It is accepted only when it repeats the last artifact count; a higher count means something new was made.

Replaying the real transcripts, the cancelled move's exit entries and this morning's exits now pass, and the real prompt that followed is still caught.

Automated after these changes: 359 Python tests and 91 Swift tests.

The independent review of the branch found no critical issues and eight important ones. All are fixed with a test that failed first:
- move-all decided from a stale status, and wrote its records only at the end;
- it touched conversations owned elsewhere, and terminal sessions;
- it skipped the version and Remote Control checks;
- it could run past the 50-second limit on the app's calls to the engine;
- a failed relaunch of the destination could break a switch;
- automatic waits from engine checks were silent;
- the wait recheck could race a starting switch;
- a work message could name the wrong account.

A recent-activity rule now applies only to background-agent task links (5 minutes). A foreground Bash call's task file is deleted when the call ends. The stand-in engine in the desktop tests is a compiled native binary named `claude` that launchd adopts. A copied system binary is killed at launch, and a direct child lingers as a zombie that `kill(pid, 0)` still reports alive.

## Automated and native coverage

The full current suites passed **259 Python + 54 Swift = 313 tests**. An earlier
isolated worker run timed out once in
`test_unused_disconnected_workers_expire_but_used_repl_state_never_expires` while
initializing its second fake client. That test then passed alone, and the full
259-test run passed unchanged. Its isolated-run timeout is retained in the work
log; it was not silently excluded or given a longer timeout.

The complete Python suite uses isolated profiles and real subprocesses. It covers
history/metadata preservation, conflicts and opt-outs, native-config locking,
auth/runtime isolation, exact-session guards, process identity, SDK refresh,
crash/cancellation recovery, and the optional terminal PTY supervisor. Fake
subprocess tests do not by themselves establish a live subscription switch.

Swift checks cover usage/reset parsing, five-account routing, current-workspace
ownership, warm activation, drafts and unreadable windows, native Remote Control
and effort parsing, reload readiness and authoritative handoff recovery.

The compact native panel and Settings were reviewed using Charles Polish,
Charles Unslop, Emil Animations and Interface Craft. Earlier light/dark, five-account
and failure/loading previews were inspected. The menu opens without a forced
settings focus outline, and keyboard navigation remains available.

## Environment and boundaries

- Apple Silicon, macOS 27.0.1, Swift 6.4, system Python 3.9.6.
- Both current GUI profiles use Claude Desktop 6.6395.1. The earlier original
  5.11492.5 adapter is retained; native Code engines inspected were 2.1.325/326.
- Optional terminal CLI 2.1.319. Config writes cooperate with its inspected empty
  directory lock protocol and never invoke MCP removal that clears OAuth stores.
- Both applications are built and signed together. Final verification compares
  installed binaries/resources with the app archive and checks for bytecode in
  signed resources.

Independent saved local conversations are supported. Active tools/background
jobs, drafts, worktrees, cloud/SSH/linked sessions, encrypted Code environment
overrides, ambiguous writers and unknown Desktop versions block a move. Running
OS processes and account-specific remote services need their own lifecycle
adapters. Native Delete/Rewind actions remain outside the prompt guard.

Run from the source directory:

```sh
/usr/bin/python3 -m unittest discover -s Tests -v
swift test --build-system native --scratch-path ../../work/swift-native
scripts/build.sh
```
