# Verification

How Relay is checked, and what has been seen on the mini. The designs and the record of each change are in `docs/superpowers/`.

## The automated suites

```sh
/usr/bin/python3 -m unittest discover -s Tests -p "test_*.py"
swift test
```

- **Python, 828 tests.** Relay Host's tests (`Tests/test_host_*.py`) run the whole host against a fake `claude` (`Tests/host_fakes.py`) that records its arguments and environment, prints a sign-in link, plays a chat through Relay's real hook command, and stays up until it's killed. Each test gets a temp folder and a tmux socket of its own, and the ingest tests read real Claude Code 2.1.330 hook records (`Tests/fixtures/host-hooks-2.1.330.jsonl`). The contract suite's own parts are tested in `Tests/test_contracts_*.py`, and `python3 -m Host watch` runs in a terminal of the tests' own against a real tmux server (`Tests/test_host_watch.py`).
- **Swift, 261 tests.** `ClaudeCopiesTests` (since 1 December) covers each account's copy of the Claude app: its folder, telling its process from any other Claude's however its folder's path is spelled, the account its folder was made ready for, and in-use.json, and, since 4 December, the account a switch left while Relay for Mac was closed, whose Claude it quits once the new account's opens. Since 2 December it covers Relay's own copy of the Claude app, which each account's Claude opens from: where it is, in a folder Spotlight skips and none of the Applications folders; the Claude app installed never being it, or anything in its folder, however the path is spelled; its making when missing, cloned under a temporary name and then renamed, one test with a real `clonefile` of a small app; the Claude app installed opening when a clone fails, with nothing half made left; a copy never touched again once made, or replaced when Relay's other app made it meanwhile; a copy left half made taken away once the copy is there, unless it changed in the last 10 minutes; and what Open opens, with the same arguments as before. `RelayHostKitTests` covers Relay for Mac's models and their decoding, the API client, the event stream, the store that follows it, pairing, the token for a screen on the mini, what the panel shows, and, since 30 November, pairing links, the list of Macs (its move from the one pairing before it), each Mac's name in the foot and the advice, account removals and the host's settings, and, since 1 December, an account's rename (and its field: the name it opened with, a refused name, the wait for the host), what Settings › Claude app says of each account, the account Claude opens as, and when a chat's notification is posted and what the panel offers while macOS shows none or asks, and, since 3 December, the warning that asks whether to restart now, which carries its Restart now button, and, since 6 December, how long a development run lasts before it quits itself.
- `swift test` has 0 warnings.

The fake can't show what Claude Code itself does, which is what the next two checks are for.

## Claude Code itself

- **The contract suite** (`Contracts/`, [Contracts/README.md](Contracts/README.md)) runs the real `claude` in a sandbox, with two sandbox plans, against what Relay Host relies on: prompt delivery, approvals, live progress, resuming under another plan, the usage signal and signing in from the background. Its results for each version are in `Contracts/results/`.
- **The release test** (`Host/release_check.py`) runs on the mini for each new Claude Code release, before Relay uses it: a Remote Control server; a chat started as Relay starts its own, whose hooks must report what Relay follows a chat by, with its Bash tool run in Manual mode with no prompt; the chat moved to another plan; and `/usage`. A release that fails a step isn't pinned, and the panel says which step and why.

## Seen on the mini

From 27 November 2026, with Claude Code 2.1.332 and two plans:

- Claude Code 2.1.332 passed the release test, was pinned in `host/claude/2.1.332/claude` and rolled out to the servers. Every launch runs with `DISABLE_AUTOUPDATER=1`, and the versions Claude Code's own installer keeps were left as they were.
- Moves from one plan to the other and back took 1 to 2 seconds, from the command line over SSH, and every folder was served again under the plan moved to.
- Over SSH, `doctor` and `plans` show the sign-ins as Relay Host last read them, and no longer mark the plans signed out.
- Every hook runs Relay's own copy of `hook.py` and fails open. A probe showed why that matters: a hook whose script is missing exits 2, and Claude Code then blocks the prompt.
- Probes of Claude Code: SIGTERM runs SessionEnd with reason "other" and writes no stop mark to the transcript, two Ctrl-Cs end a chat with "prompt_input_exit", and a usage limit writes a `rate_limit` record.
- Charles's test from his phone (28 November): no chat ran in two programs, and no continue message went where it shouldn't. What it found (a server's chat lost when that server was stopped mid-turn, an archive in Claude's apps only disconnecting Remote Control, a phone chat started in Auto, a quiet host log) was fixed afterwards, and each fix has its own tests.
- At the deploy of those fixes: three chat windows whose transcripts held Claude Code's record of being ended or archived from another device or app (code 4090), after their last Remote Control status, were stopped and parked as Relay restarted, and stayed parked.

From 29 November 2026, with Claude Code 2.1.332 and three plans:

- The release test passed again, now with a chat started in Manual that ran Bash with no permission prompt and a question that still waited for an answer.
- Charles's phone, in a chat started in Auto: `ls` and a file write ran with no permission prompt, and Claude's question reached the phone. A chat started on claude.ai in Manual ran Bash with no prompt too.
- That folder's server stopped gently mid-turn (`kill -TERM`): the chat came back by itself within 2 minutes, and Claude carried its turn on once.
- A server killed with `kill -9` was refused a restart while Claude still had it registered, said so in host.log, and served again 3 minutes later.
- On 10 December 2026 (EST) the mini restarted, and four of eight folders' servers exited 69 for about 3 minutes while the old registrations ran out: Relay for Mac showed each as "Error · Remote Control exited with status 69", and Relay tried again after 1, 5, 30 and 120 seconds. They served by themselves at 9:04, 3 minutes in.
- A deploy took over all five running servers without restarting them. The token for a screen on the mini is in `host/local-token` (mode 0600), and the API answers it. Every plan's usage carries readings from Claude's own `/usage` screen.
- Relay for Mac on the mini connected with that token, with no pairing, and opens at login. Both Macs' apps were connected at once while a switch from a panel moved every chat to the other plan, in 3.8 seconds with none failed.
- `python3 -m Host watch`, from the mini's Desktop launcher, run in a 204 × 54 terminal with the real records:
  - It showed the plan, its week, Claude Code's version, the chats, the folders and host.log.
  - Enter watched a chat window, and a server for a chat from Claude's apps, and ← → stepped through them.
  - Every one of Relay's windows stayed 200 × 50, and Relay's session kept its own window.
  - q and Esc came back to the list with nothing of the watch's left in Relay's tmux.

From 30 November 2026, on the mini, with the launch work (branch `launch`), each in a trial that touched nothing of the real setup ([DEVELOPING.md](DEVELOPING.md)):

- Setup, walked through against `scripts/mock-host.py --fresh` in light and dark: every page and state captured, and the welcome's arc, the pull-back between pages and the rise into the menu bar read frame by frame at about 20 frames a second. Pairing by link, signing in and serving folders all reached the mock.
- This Mac, for real, from the copy of Relay Host inside the built app: the app found the Command Line Tools, tmux 3.8 and Claude Code 2.1.332, installed Relay Host to the trial's `runtime` under the LaunchAgent `dev.relay.host.sandbox` on port 7790, connected within seconds, and went on to the account step. The host named the Mac "Charles’s Mac Mini (m6)", a Mac mini, and held it awake with `caffeinate -s -w <its pid>` once the app turned keepAwake on. Turned off from the app: the LaunchAgent gone, the caffeinate gone, nothing on 7790, and the mini's own Relay Host untouched throughout.
- That run found that Tailscale.app's CLI acts as a CLI only with `TERM` set, so Relay Host, under launchd, couldn't read Tailscale at first. It sets `TERM` now, with a test.
- Settings and the panel, captured with the app paired to the mock by a real pairing link (`POST /v1/pair`).
- Approvals, on a trial Relay Host installed from the app: setup went on to "Should Claude ask first?"; `ask` through the API wrote `rc-settings.json` with no allow hook and no bypass default, and `bypass` wrote it back byte for byte. The live mini's file, read with this code, is byte for byte the one it runs on. The full Python suite passed on a quiet mini; under a load average near 60 (video renders), the release check's timing-bound tests failed on unchanged main as well.

From 1 December 2026, Claude as each account (branch `claude-apps`), in a trial against the mock host, with the mini's own Claude app (6.28899.6) running throughout and never touched:

- The app put Claude · Relay in the trial's Applications, with Claude's icon and Relay's mark drawn from the Claude app installed, and kept `in-use.json` on the account in use.
- Three switches through the mock host's API, as from another Mac: each opened the new account's Claude in front within about half a second, with data and Claude Code folders of its own, and quit the one it left. `in-use.json` followed each one.
- A copy kept `HOME` and `PATH` and got its own `CLAUDE_CONFIG_DIR`. SIGTERM quits one, helpers too, in about half a second.
- Claude · Relay, opened as Spotlight opens it: it brought the open copy in front of Finder without opening a second, unhid it when it was hidden, and opened it again after it had quit, and quit itself each time.
- Claude doesn't keep one process to a data folder by itself: opened twice with one folder, it ran twice. Relay never opens a copy that runs.
- That trial found one copy known by two spellings of its folder (`/tmp` and `/private/tmp`: standardizing a path drops `/private` only once the folder exists), which kept the copy left from quitting. Copies are matched by their folder's real path now, with a test.
- Settings › Claude, captured in light and dark.

From 1 December 2026, on the mini, the pass before launch (branch `polish`), in trials as above:

- Every page and state of setup, captured at 2× in light and dark, with its foot measured: the bar with the steps and the buttons stays at one height on every page. Before, three pages pushed it down, by up to 17 points while This Mac installed. New states captured: a failed install, and a Mac with none of the Command Line Tools, tmux or Claude Code, which now fits its page whole.
- This Mac, for real, from the built app with approvals merged: the tools found, Relay Host installed, connected and on to "Should Claude ask first?" in about 3 seconds, its progress on the page's status line, then turned off with nothing left on 7790 and the live Relay Host untouched.
- The whole flow as a person goes through it (`RELAY_FOR_MAC_SETUP_TOUR=video`), at about 26 captures a second: This Mac, two accounts, three folders, the end, the panel's switch to the second account, and Settings with its pairing sheet; and Another Mac by a real pairing link to the mock. Each made into a video by `scripts/tour-video.py`.
- Later that day, after Charles's critique: Settings as one window with a sidebar (General, Claude app, each Mac) in place of tabs, the panel headed by the Mac it shows, and setup's words cut. Captured in light and dark, and the video tour run again with a second Mac, a Mac Studio, added by its link from the panel: the panel's heading, the end's Runs on and Settings' sidebar each named the Mac whose chats they were.

On 3 December 2026 (EST), after the restart-asks-first deploy (4d40543), a `launchctl kickstart` with rc-settings.json unchanged took over all seven servers and touched no chat. A chat whose shell Claude had stopped with TaskStop (New Videos Prep Nov 30) no longer counted as running background work; before, it held every restart. The Apple Watch chat's remaining agent counted, and its transcript kept growing.

On 5 December 2026 (EST), a move through `POST /v1/transfer` from a plan out of its week to one whose week had reset three minutes before stopped 15 chats in 27 seconds and brought back the 5 with a prompt or a reply in the last day, none failed. The other 10 stayed at rest, and Charles found them missing from Claude's apps; `python3 -m Host resume` brought each back on the new plan in about 8 seconds, at about 250 MB a program once settled. The three whose turns the weekly limit or the move had cut carried on with the continue message, and all three went back to work on the new plan. The one waiting on a question stayed, and its notice said so. The move's notice named the two chats whose background work it stopped. Then, after the week-kept deploy (c48051b), a `launchctl kickstart` with rc-settings.json unchanged took over all seven servers with two chats mid-turn and touched no chat. The new plan's next reading showed its new week, and host.log's MallocStackLogging lines, which had begun at 02:55 with one for each subprocess the daemon started, stopped with the restart. The carry-all deploy (f0eb516) went out by the same kickstart, and all 15 chats ran on; by its rule, a move then would have carried all 15.

On 5 December 2026 (EST), after the limit-continue deploy (e6960aa), a `launchctl kickstart` with rc-settings.json unchanged took over all seven servers and touched none of the 16 open chats, and sent no prompt. The new screen reading, run on the same captures as the code it replaced, found the prompt box in all 15 chat windows: in the 3 that list the chat's agents under the box, the old reading saw no box, and in one of them no running turn. The 3 boxes showing Claude Code's dim suggestion read as nothing typed. Every usage-limit stop in the mini's transcripts from the last three days, 54 of them, was read for the reset it names: the 5-hour limit, the week's and Fable's, with a date and without, and with "· out of usage credits" after it. A week's reset more than 6 hours away read as one left for Charles.

On 6 December 2026 (EST), after the read-after-reset deploy (c269782), a `launchctl kickstart` with rc-settings.json unchanged touched no chat, and every plan was read again within half a minute. That evening one plan's 5-hour window, read at 6:56pm with its reset at 7, was read again at 7:03, 186 seconds after the reset, where its next reading was due at 7:11. That afternoon, before the fix, the same plan's week had reset at 4 and was missing from its row until the next reading at 4:08.

On 6 December 2026 (EST), the first move under the carry-all rule (f0eb516), sent through `POST /v1/transfer` a minute after the current plan's week ran out at 7:46pm: it stopped all 18 open chats and brought every one back under the other plan in 26 seconds, none failed. 14 of them had had no prompt or reply for more than a day, which a move before that rule would have left at rest; 9 of those were last active on 5 December, when `python3 -m Host resume` brought them back by hand. The two chats the weekly limit had cut mid-turn got the continue message 5 seconds after starting again, and each resumed the background agents the limit had stopped. The move's notice named the one whose background work it stopped.

On 16 December 2026 (EST), why every Claude Code release since 2.1.339 (7 December) had failed the release test's move step, "The chat resumed under <plan> didn't reply within 60 seconds", keeping Relay on 2.1.337: probed on the mini with 2.1.350, Haiku and the check folder, as the test runs.

- A chat resumed under another account shows "This session belongs to another account" (Started as another account, Logged in as <its account>; Exit Claude Code, chosen at first, Change login, Copy to <account> and continue; "enter to confirm · esc to exit") in place of Claude's prompt box, and its Remote Control stays off. In 47 of 51 starts it showed about 0.3 seconds in, before the box. In the other 4 the box came first, with no question 3 to 4 seconds on, and the question came only with the first prompt typed; once Remote Control had come on before it, the chat's earlier messages withheld ("Remote Control doesn't show this conversation's earlier messages on your other devices, because they may be from a different account or organization").
- Copy asks once more, "Copy this session to <account>?", with Go Back chosen and Continue. Continue copies the conversation into a new session the signed-in account owns (a session-owner record for it, a derived-from record naming the original, the messages with their own IDs and times, nothing of Remote Control) and carries on there: "Copied to <account>. The original stays with the account that started it." The original keeps its owner. A copy made in a program with Remote Control got none in that program, 90 seconds on.
- Resumed with `--remote-control <name>` under the same account, a copy isn't asked about, its Remote Control comes on, it takes the name, and Claude still knows the conversation's code word. Claude's apps get none of what came before the copy (`noHistoryBackfill`), with the same line as above.
- `--fork-session --session-id <id>` puts the copy at that ID, with the original's name. It still asks, and writes nothing until the question is answered: a program stopped unanswered leaves no copy ("No conversation found with session ID"). `--allow-account-switch` works only with `--print`, and an interactive chat started with it is asked all the same; `--print` with a local command (`/cost`) changed no owner. A transcript with no session-owner record isn't asked about, under either plan; those 2.1.337 writes have them. The mini's parked chats name owners other than their rows' plans: T3 Code resumed them under other accounts since.
- With the copy step (`Host/accounts.py`), the release test of 2.1.350 passed every step, its move in 5 seconds with the copy, and left no window, transcript, copy or session folder behind. The next run that reached the move met the late question in the copy's program, whose box showed with no question, and failed there, so a copy the plan's account is known to need now gets up to 3 programs. The next run to reach the move met the late question again at the first try, and passed with the second, its move in 8 seconds.
- Copied as a move copies a chat, 12 new chats, 6 of them run with Remote Control on, were each asked at the first try, about 1.7 seconds a copy, with 2.1.351. Among copies, only the release test's met the late question: at the first try in 3 of the 4 runs that got that far, and never at a second.
- After the deploy (4da8a2d), `python3 -m Host claude check` on the live host tried 2.1.351, out that day: it passed every step, its copy again at the second try, and Relay pinned it. The 8 servers started again on it 6 seconds later, with no chat open to carry on, and the panels' notice became "Restarted Claude Code 2.1.351 on <plan>."

## Seen on the MacBook

On 29 November 2026, one `/usage` reading as the reader takes one, with Claude Code 2.1.330, the MacBook's own sign-in and a tmux server of its own: the prompt after 1.8 seconds, the panel 0.8 seconds after `/usage`, and 3.7 seconds from start to window closed. It saved no transcript of its session, and added one `/usage` line to the prompt history. `--no-session-persistence` refuses an interactive claude.

On 6 December 2026, a development run of Relay for Mac, a trial following a host that isn't there, quit itself 7 seconds after it started with `RELAY_FOR_MAC_QUIT_AFTER=6`, saying so on standard error; with `0` it was still running 12 seconds in.

## Not seen yet

- Since 16 December: a move of real chats to another account, each copied there first (`Host/accounts.py`), with the move's notice naming any that couldn't be; a resume by hand of a chat T3 Code last ran under another account.
- Since 1 December: Claude as each account on the MacBook, with real sign-ins; a copy whose window was closed, which Relay quits and opens again, as only its Dock icon could ask it for a window; a Claude update installed from a copy; Claude · Relay from a Spotlight or Raycast shortcut.
- Since 30 November: pairing a second Mac over a real tailnet with a link; Remote access › Turn On with `tailscale serve` on a Mac that has never published it; the Keychain path of a pairing (the trials keep tokens in a file); the app updating a runtime it installed when a newer app opens; setup on macOS 14, which opens through `relay://setup`; a clean Mac without the Command Line Tools, tmux or Claude Code.

- Each plan's `/usage` read by a claude of its own, the current plan's every 5 minutes and the others' every 15, and nothing of the readers' sessions left in the check folder's project, with the mini's 2.1.332.
- Fable's week under every account's week on both Macs' panels, the 5-hour window's and the week's resets, and "as of" on an old reading.
- A notice dismissed on one Mac leaving the other Mac's panel.
- A chat archived in Claude's apps since these fixes staying parked.
- The watch opened by a double-click in Terminal, and over SSH from the MacBook.
- A restart waiting for every agent a long chat's program runs, however far back in its transcript it started: the reel chat's transcript is 14 MB, and Relay counted only the agents named in its last 4 MB until this was fixed.
- A release that background work holds waiting however long, asking after an hour with Restart now, and going only then or once the work ends; its notice naming each chat that continues in a new session and any whose work it stopped. The question staying on a Mac that connects days later, and Restart now answering only the question it was asked.
- A settings restart that waits putting back the file the servers run on when one refuses a chat.
- A folder whose server crashed waiting for the background work its chats run on before ending them.
- A restart and a crash bringing back every chat with a prompt or a reply in the last three days, not only the last day's, as a move did on 6 December.
- Relay for Mac, opened after a switch it missed while closed, opening the new account's Claude and quitting the old one's.
- A chat window a usage limit stopped carried on by Relay 3 minutes after the reset, with Claude Code's own continue going first in the others, and one with a draft in its box waiting until the draft is gone.
