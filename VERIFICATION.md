# Verification

How Relay is checked, and what has been seen on the mini. The designs and the record of each change are in `docs/superpowers/`.

## The automated suites

```sh
/usr/bin/python3 -m unittest discover -s Tests -p "test_*.py"
swift test
```

- **Python, 667 tests.** Relay Host's tests (`Tests/test_host_*.py`) run the whole host against a fake `claude` (`Tests/host_fakes.py`) that records its arguments and environment, prints a sign-in link, plays a chat through Relay's real hook command, and stays up until it's killed. Each test gets a temp folder and a tmux socket of its own, and the ingest tests read real Claude Code 2.1.330 hook records (`Tests/fixtures/host-hooks-2.1.330.jsonl`). The contract suite's own parts are tested in `Tests/test_contracts_*.py`, and `python3 -m Host watch` runs in a terminal of the tests' own against a real tmux server (`Tests/test_host_watch.py`).
- **Swift, 128 tests.** `RelayHostKitTests` covers Relay for Mac's models and their decoding, the API client, the event stream, the store that follows it, pairing, the token for a screen on the mini, and what the panel shows.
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

## Not seen yet

- The rest of the fixes since that phone test, on the mini, among them the allow hook that keeps every chat in bypass; and usage that a status line alone can't mark full, notices dismissed on every screen, and the token for a screen on the mini.
- Relay for Mac running on the mini itself, connected with that token, opening at login, and staying in step with the MacBook's app.
- `python3 -m Host watch` on the mini, from its Desktop launcher and over SSH: Relay's windows staying 200 × 50 while it watches, ← → in Terminal, and nothing of the watch's left in Relay's tmux once it comes back.
