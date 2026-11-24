# Relay Host contract suite (Phase 0)

Runs the real `claude` against the assumptions Relay Host depends on and records PASS, FAIL, INCOMPLETE or ERROR for each contract (C1 to C6).

## What it touches

- `~/.relay-contracts` (override with `--root PATH` or `RELAY_CONTRACTS_ROOT`): a stand-in Claude home, the two plan folders, a test project, the event logs, and the plist for C6's LaunchAgent (`bg/dev.relay.contracts.plist`). The suite refuses your home folder, any folder that contains `~/.claude` or Relay's own data folder, any path inside those two in any letter case, and a sandbox whose own folders are symbolic links.
- Two Keychain items, one per sandbox plan. `claude auth login` creates each one, and Claude Code names it after the plan's folder path. The suite never reads them.
- Two private tmux servers, `relay-contracts` and `relay-contracts-bg`, stopped on every exit including Ctrl+C.
- One LaunchAgent, `dev.relay.contracts`, loaded from the sandbox only while C6 runs. Every run starts by booting it out and deleting its plist, both in the sandbox and in `~/Library/LaunchAgents`, where older versions of the suite put it.
- `Contracts/results/<claude version>.json` in this repository.
- `~/Library/Caches/relay-contracts.lock`, which lets one run, `--check` included, go at a time for your user, whether it was started in a GUI session or over SSH. Each run starts by stopping the suite's tmux servers and rewriting the sandbox's settings, which would break a run in progress.

Sessions in the sandbox may read anything in it, but the recorder lets them write only in `project/`, `home/plans/` and `home/CLAUDE.md`. The harness's control files, the settings overlay, Claude's settings, and the project's `.claude` folders and `.mcp.json` are off limits, so a session can't change its own rules.

A full run makes about fifteen short `haiku` turns.

## Sign in each sandbox plan once

The sandbox has two plans, `a` and `b`, each with its own config folder. Run:

    /usr/bin/python3 -B -m Contracts.run --check

It prints the exact `CLAUDE_CONFIG_DIR=<plan> claude auth login --claudeai` command for every plan that isn't signed in, and `Ready` when both are. The suite never reads or copies sign-in tokens. It also stops when a plan is signed in with something other than a Claude subscription, or when both plans are signed in to the same account: the contracts compare two subscriptions.

To remove a sandbox sign-in and its Keychain item: `CLAUDE_CONFIG_DIR=<plan> claude auth logout`.

## Run

    /usr/bin/python3 -B -m Contracts.run            # all contracts
    /usr/bin/python3 -B -m Contracts.run C1 C4      # some
    /usr/bin/python3 -B -m Contracts.run --long     # include C2's 10-minute hold

The run resolves the `claude` binary once (`$RELAY_CLAUDE_BIN` if set, else the installed one) and uses it for every launch, C6's LaunchAgent included. Its first line names that version and path. If the version reads differently at the end, every result of the run becomes ERROR. If `$RELAY_CLAUDE_BIN` names no executable file, the run stops with exit code 2 instead of falling back to the installed `claude`.

Exit codes:

- 0: every contract passed.
- 1: any FAIL, INCOMPLETE or ERROR.
- 2: a setup problem (not signed in, old tmux, no claude, a `$RELAY_CLAUDE_BIN` that isn't an executable), or another run is in progress.
- 130: Ctrl+C.
- 143: SIGTERM.
- 129: SIGHUP, for example a closed terminal.

Both tmux servers are stopped before any of these exits.

## Results

`Contracts/results/<claude version>.json`, merged by contract ID across runs, plus a table on screen. Each entry records its own `ranAt`.

- **PASS**: the spec's criterion was met.
- **FAIL**: a finding, not a bug. Keep the observed values.
- **INCOMPLETE**: a criterion wasn't exercised. Examples: C2 without `--long` (a hold under 10 minutes), or Haiku never used the todo, question or plan tool. Run that contract again (C2 with `--long`).
- **ERROR**: the harness broke, the recorder logged an error during that contract, Claude Code's version changed during the run, or C3 couldn't read the transcript (its format may have changed).

An INCOMPLETE or ERROR never replaces a PASS or FAIL already on file for that contract and version. It goes under `undecided` instead, and the run prints a line saying so.

## Before a Claude Code upgrade

The suite decides whether the mini may move to a new Claude Code version.

1. Install the candidate next to the current version, and point the suite at it: `export RELAY_CLAUDE_BIN=/path/to/candidate/claude`. Check that the run's first line names the candidate.
2. Run from the mini's GUI login session, not over SSH. The plans' sign-ins live in the login Keychain, which an SSH session can't reach, so preflight would call them signed out (spec section 4.2).

       /usr/bin/python3 -B -m Contracts.run --long

3. Treat anything but PASS as a stop. Don't upgrade until you have read that row. Some contracts already FAIL on the current version with a chosen fallback (spec section 10), so compare a candidate's FAIL with the same contract's observed values in the current version's results file.

## After a hard kill

If the runner was killed with SIGKILL, crashed or lost power, the next run cleans up when it starts. To clean up by hand:

    tmux -L relay-contracts kill-server
    tmux -L relay-contracts-bg kill-server
    launchctl bootout gui/$(id -u)/dev.relay.contracts
    rm -f ~/.relay-contracts/bg/dev.relay.contracts.plist ~/Library/LaunchAgents/dev.relay.contracts.plist
    pgrep -fl relay-contracts    # should print nothing

The `tmux` and `launchctl` commands report an error when there is nothing to stop, which is fine.
