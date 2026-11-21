# Relay Host contract suite (Phase 0)

Runs the real `claude` against the assumptions Relay Host depends on and records PASS, FAIL or ERROR for each contract (C1 to C6).

## What it touches

- Only `~/.relay-contracts` (override with `--root PATH` or `RELAY_CONTRACTS_ROOT`). It refuses any path inside `~/.claude` or Relay's own data folder.
- Two private tmux servers, `relay-contracts` and `relay-contracts-bg`, stopped on every exit including Ctrl+C.
- One LaunchAgent, only while C6 runs.

A full run makes about fifteen short `haiku` turns.

## Sign in each sandbox plan once

The sandbox has two plans, `a` and `b`, each with its own config folder. Run:

    /usr/bin/python3 -B -m Contracts.run --check

It prints the exact `CLAUDE_CONFIG_DIR=<plan> claude auth login --claudeai` command for every plan that isn't signed in, and `Ready` when both are. The suite never reads or copies sign-in tokens.

To remove a sandbox sign-in: `CLAUDE_CONFIG_DIR=<plan> claude auth logout`.

## Run

    /usr/bin/python3 -B -m Contracts.run            # all contracts
    /usr/bin/python3 -B -m Contracts.run C1 C4      # some
    /usr/bin/python3 -B -m Contracts.run --long     # include C2's 10-minute hold

Exit code: 0 all pass, 1 any FAIL or ERROR, 2 setup problem (not signed in, old tmux, no claude), 130 Ctrl+C.

## Results

`Contracts/results/<claude version>.json`, merged by contract ID across runs, plus a table on screen. FAIL is a finding, not a bug: keep the observed values. ERROR means the harness broke.
