# Relay Host Phase 1 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Relay Host's core on charless-mac-mini-m6, terminal first, with Transfer all and automatic transfer at the usage limit.

**Architecture:** Phase 1 has three parts, each finished and tested before the next:
- **Part A (this plan, in full):** the Phase 0 contract harness's parked fixes. It needs no mini, so it runs while Tailscale is sorted out.
- **Part B:** charless-mac-mini-m6 on Tailscale, with its memory checked, Claude Code pinned, the shared home and the plan sign-ins in place, and the contracts re-run from its GUI session.
- **Part C:** the host core: tmux sessions, hooks and status line into an event log, `relay new` / `ls` / `attach`, `relay transfer <plan>` with its journal, and automatic transfer at the limit.

Parts B and C get their own plans when Part A is done and the mini is reachable, because Part B's contract results can change what Part C builds.

**Tech Stack:** Python 3.9 standard library (`/usr/bin/python3`), tmux, the official `claude` CLI, unittest.

**Spec:** `docs/superpowers/specs/2026-11-21-relay-host-design.html` (revised 25 Nov 2026: one plan at a time) and `docs/superpowers/plans/2026-11-21-phase-0-follow-ups.md`.

## Global Constraints

- Python 3.9 standard library only.
- `/usr/bin/python3 -B -m unittest discover -s Tests` stays green.
- The harness never reads or copies sign-in tokens. It keeps refusing `~/.claude`, Relay's data folder, and paths inside them (`Contracts/README.md`).
- Part A makes no live contract run (a run spends usage and needs signed-in sandbox plans). Unit tests cover every change; the first live run is Part B's, on the mini.
- `Contracts/README.md` describes any behaviour a task changes.

## Review Focus

1. The narrowed write allow still admits every write a contract makes: C2's plan file under `home/plans/`, C4's edit of the plan's `CLAUDE.md` link (its real path is `home/CLAUDE.md`), and files in `project/`.
2. The run lock is released on every exit (normal, Ctrl+C, SIGTERM, an exception). A run killed with SIGKILL doesn't block the next one, because `flock` locks die with their process.
3. A bad `RELAY_CLAUDE_BIN`, or a lock held by another run, stops the run before any tmux server is killed or any file is written.
4. The C1, C3 and C5 judges return the same status the inline code did for the same observations. The one intended change is that C3 reports an unreadable transcript as ERROR, not FAIL.
5. Narrowing `Bash(echo:*)` doesn't make any other contract's Bash call need an approval it didn't need before.

---

### Task A1: Writes stay where contracts write

**Files:** Modify `Contracts/recorder.py` (`scoped_allow`); Test `Tests/test_contracts_recorder.py`.

**Interfaces:** Produces `WRITE_TOOLS = ("Write", "Edit", "MultiEdit", "NotebookEdit")`. A write is allowed only when its real path is inside `<root>/project`, inside `<root>/home/plans`, or exactly `<root>/home/CLAUDE.md`, where `<root>` is the sandbox root (`events.parent`). Reads stay allowed anywhere in the sandbox root.

- [ ] Tests:
  - `test_scoped_allow_denies_writes_to_the_harness_control_folder`: a Write to `events/control/x.decision.json` is denied.
  - `test_scoped_allow_denies_writes_to_the_overlay_and_home_settings`: Edits to `overlay.json` and `home/settings.json` are denied.
  - `test_scoped_allow_lets_contracts_write_where_they_do`: writes to `project/a.txt`, `home/plans/p.md` and `home/CLAUDE.md` are allowed.
  - `test_scoped_allow_still_reads_the_whole_sandbox`: a Read of `overlay.json` is allowed.
- [ ] Run them: the deny tests fail.
- [ ] Implement it, run the tests green, update the README's "What it touches" note, commit.

### Task A2: A Glob that climbs out is denied

**Files:** `Contracts/recorder.py`; `Tests/test_contracts_recorder.py`.

- [ ] Test `test_scoped_allow_denies_a_glob_with_a_parent_segment`: Glob patterns `project/../../*` and `<root>/project/../../x/*` are denied, and `**/*.md` is allowed.
- [ ] Run it: it fails. Deny any Glob whose `pattern` has a `..` path segment. Run it green and commit.

### Task A3: A decided result that replaces another is announced

**Files:** `Contracts/report.py` (`write_results`); `Tests/test_contracts_runner.py`.

- [ ] Tests:
  - `test_a_decided_result_replacing_another_is_announced`: with a PASS on file from `ranAt` X, a new FAIL returns the line `C4: this run's FAIL replaces the PASS from X.`
  - `test_a_first_result_is_not_announced`.
- [ ] Run them: they fail. Implement, run green, commit.

### Task A4: A bad `RELAY_CLAUDE_BIN` stops the run

**Files:** `Contracts/claude.py`, `Contracts/run.py` (`main`); `Tests/test_contracts_runner.py`.

**Interfaces:** Produces `claude.pin_problem(value: str | None) -> str | None`. It returns `None` when the variable is unset or names an executable file. Otherwise it returns `"RELAY_CLAUDE_BIN is set to <value>, which isn't an executable file. Fix it or unset it."` `storage.find_claude` would otherwise fall back to the installed `claude` without saying so.

- [ ] Tests:
  - `test_pin_problem_names_a_missing_binary`.
  - `test_pin_problem_accepts_an_executable_and_an_unset_variable`.
  - `test_main_refuses_a_bad_pin_before_touching_tmux`: `_cleanup` is patched and never called, and `main` returns 2.
- [ ] Run them: they fail. Implement, run green, commit.

### Task A5: The echo allow covers only C3's two commands

**Files:** `Contracts/sandbox.py` (`write_overlay`), `Contracts/c3_live_progress.py`; `Tests/test_contracts_sandbox.py`.

**Interfaces:** Produces `sandbox.ECHO_COMMANDS = ("echo relay-c3-one", "echo relay-c3-two")`. The overlay's allow list becomes `["Bash(echo relay-c3-one)", "Bash(echo relay-c3-two)"]`, and C3's `PROMPT` names both commands.

- [ ] Tests:
  - `test_overlay_allows_only_c3s_two_echo_commands`.
  - `test_c3_prompt_names_the_allowed_commands`.
- [ ] Check that no other contract's prompt asks for an `echo`: C2's approval command must still raise a request.
- [ ] Run the tests: they fail. Implement, run green, commit.

### Task A6: C1, C3 and C5 decide in `judge()`

**Files:** `Contracts/c1_prompt_delivery.py`, `Contracts/c3_live_progress.py`, `Contracts/c5_usage_signal.py`; `Tests/test_contracts_judges.py`.

**Interfaces:** Each module gets `judge(observed: dict) -> tuple[str, str]`, as C2, C4 and C6 already have. `run()` only observes, then returns `ContractResult(ID, *judge(observed))` with the observed dict.
- C1 records an early stop as `observed["stopped"] = {"prompt": n, "missing": "UserPromptSubmit"}` (FAIL) or `{"prompt": n, "missing": "Stop"}` (ERROR).
- C3 records `transcript_unparsed`, the count of lines that weren't JSON objects.
- C5 records `observed["error"]` where it returned ERROR.

- [ ] Tests. The C1, C3 and C5 PASS/FAIL cases mirror the current inline rules:
  - C1: `test_c1_judge_passes_exact_quick_single_submits`, `test_c1_judge_fails_a_lost_prompt`, `test_c1_judge_errors_when_stop_never_came`, `test_c1_judge_fails_a_slow_or_repeated_submit`.
  - C3: `test_c3_judge_passes_full_coverage_within_a_second`, `test_c3_judge_fails_missing_hooks`, `test_c3_judge_fails_a_slow_transcript`, and `test_c3_judge_errors_on_a_transcript_it_cannot_read` (unparsed lines, or lines with no prompt line found).
  - C5: `test_c5_judge_passes_when_both_plans_report_both_windows`, `test_c5_judge_fails_an_incomplete_plan`, `test_c5_judge_errors_on_a_harness_error`.
- [ ] Run them: they fail. Move the rules into `judge()`, run green, commit.

### Task A7: A run lock

**Files:** `Contracts/run.py`; `Tests/test_contracts_runner.py`.

**Interfaces:**
- Produces `run_lock(root: Path)`, a context manager. It takes `fcntl.flock(LOCK_EX | LOCK_NB)` on `<root>/run.lock` and writes its pid there.
- When another process holds the lock, it raises `RunInProgress` with that pid.
- `main` takes the lock before `_cleanup`, for `--check` too. When it can't, it prints `A contract run is in progress (pid N). Try again when it finishes.` and returns 2.

- [ ] Tests:
  - `test_a_second_run_is_refused_while_the_lock_is_held`: a second open file description holds the lock, `main(["--check", "--root", tmp])` returns 2, and `_cleanup` is never called.
  - `test_the_lock_is_released_after_main_returns`.
- [ ] Run them: they fail. Implement, run green, update the README, commit.

### Task A8: C6 starts with an empty probe log

**Files:** `Contracts/c6_background_signin.py`; `Tests/test_contracts_judges.py`.

- [ ] Test `test_c6_resets_the_probe_log`: `_reset_probe_log(bg)` empties an existing `probe.log` and creates a missing one.
- [ ] Run it: it fails. Implement it, and call it in `run()` before the agent loads. Run green and commit.

### Task A9: C4 records the edit refusal from the transcript

**Files:** `Contracts/c4_cross_plan_resume.py` (`_edits`); `Tests/test_contracts_judges.py`.

**Interfaces:**
- Produces `_refusal_from_transcript(transcript: Path, tool_use_id: str) -> str | None`. It returns the first 300 characters of the error `tool_result` for that tool use, or `None`.
- `_edits` uses it when no `PostToolUseFailure` came for the refused edit.

- [ ] Tests:
  - `test_c4_reads_the_refusal_from_the_transcript`, with a synthetic JSONL holding an `is_error` `tool_result`.
  - `test_c4_refusal_is_none_without_an_error_result`.
- [ ] Run them: they fail. Implement, run green, commit.

### Task A10: Smaller harness fixes

**Files:** `Contracts/tmux_session.py`, `Contracts/run.py` (`preflight`), `Contracts/c4_cross_plan_resume.py`; the matching tests.

- [ ] **tmux errors.** A failing `Tmux._run` with `check=True` raises `TmuxError` naming the command, the exit code and tmux's stderr.
  - Test `test_a_tmux_error_includes_its_stderr`: an unknown tmux command's error text appears in the exception.
- [ ] **`kill_server` failures.** `kill_server` raises `TmuxError` unless tmux exits 0 or says there was no server.
  - Test `test_kill_server_without_a_server_is_quiet`.
- [ ] **Preflight.**
  - Add a problem when a plan's `authMethod` isn't the subscription login.
  - Add `Plans a and b are signed in to the same account (<email redacted>). Sign one in to the other account.` when both plans report the same `email`.
  - Tests: `test_preflight_flags_two_plans_on_one_account` and `test_preflight_flags_a_non_subscription_login`, with a patched `auth_status`.
- [ ] **C4's markers.** C4 removes earlier `relay-contract-c4-` lines from `home/CLAUDE.md` before it runs.
  - Test `test_c4_clears_its_old_markers`: other lines are kept.
- [ ] Run the tests: they fail. Implement, run the full suite green, update the README's exit-code and preflight notes, commit.
