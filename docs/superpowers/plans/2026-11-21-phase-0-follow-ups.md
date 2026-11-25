# Phase 0 follow-ups

These items carry into Phase 1's plan. They come from the Phase 0 contract run on Claude Code 2.1.330. The run's raw output is in `Contracts/results/2.1.330.json`, and the findings are summarised in section 10 of `docs/superpowers/specs/2026-11-21-relay-host-design.html`.

## First in Phase 1

- **Bring `charless-mac-mini-m6` online and check its memory.** Connect it over the official Tailscale app, then check its memory with `sysctl -n hw.memsize`. It needs at least 32 GB. The mini wasn't reachable during Phase 0.
- **Re-run the checks on the mini.** Sign the sandbox plans in on the mini, then run `/usr/bin/python3 -B -m Contracts.run --long` from the mini's GUI login session, not over SSH.
- **Charles: match the second account's connectors and plugins.** Connect the same claude.ai connectors and synced plugins on your second account. It currently has 2 of the first account's 13 connectors, and none of its 12 synced marketing-plugin servers.

## What the findings mean for the design (already in section 10)

- **C1, delivery.** Strip `<pasted_content id="X">…</pasted_content id="X">` before confirming delivery. Both tags carry the same id.
- **C2, approvals.** An open request means "Needs you", so never paste while one is open. Check why writing a plan file under the linked `plans/` folder raises a PermissionRequest.
- **C4, shared files.** Claude Code's Edit tool refuses to write through symlinks. Don't rely on Claude editing `CLAUDE.md` or settings through a plan folder's links. Todos are still untested, because Haiku had no todo tool on 2.1.330.
- **C5, usage windows.** Treat every rate-limit window as optional, and a missing window as unknown. No live `StopFailure rate_limit` has been seen yet.
- **C6, sign-in.** Sign-ins last about four weeks, so warn before they expire. Record `loginExpiresAt` on every run.

## Parked harness fixes (first Phase 1 harness pass)

- **Narrow `scoped_allow`.** Limit writes to `project/`, `home/plans/` and `home/CLAUDE.md`. Today it also covers `events/control`, `overlay.json` and `home/settings.json`.
- **Glob patterns.** Deny any pattern with a `..` segment.
- **Replaced results.** Print a notice when a decided result replaces another decided result.
- **Binary pinning.** Refuse to run when `RELAY_CLAUDE_BIN` is set but doesn't resolve to the binary that would be pinned.
- **Echo rule.** Narrow the overlay's `Bash(echo:*)` allow to C3's two exact commands.
- **Contract structure.** Split C1, C3 and C5 into `observe()` and `judge()`, with tests. C2, C4 and C6 already have this.
- **Run lock.** Add one, so that `--check` or a second run can't kill a run that's in progress.
- **Probe log.** Truncate `bg/probe.log` when C6 starts.
- **Edit refusal.** Record the refusal text from the transcript, because `PostToolUseFailure` doesn't fire for it.
- **Smaller items:**
  - include tmux's stderr in error notes;
  - report `kill_server` failures;
  - have preflight check `authMethod` and that the two plans are different accounts;
  - stop C4's marker lines accumulating in the sandbox `CLAUDE.md`;
  - report a change in C3's transcript format as ERROR.
