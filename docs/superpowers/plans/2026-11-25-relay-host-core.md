# Relay Host Core, API and Mac Client Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Charles's Claude plans run on charless-mac-mini-m6, and he drives every session from one Mac app on his MacBook. That means starting sessions, prompting, approving, watching progress, and Transfer all between plans.

**Architecture:**
- **Mini:** `Host/` is a Python package run by a LaunchAgent in the mini's GUI session. It does six things:
  - keeps each session as interactive `claude` in its own window of the `relay` tmux server;
  - records Claude Code's hooks and status line to a spool;
  - turns the spool into numbered events in SQLite;
  - delivers prompts;
  - holds approvals open until a screen answers;
  - transfers every session between plans.
- **API:** HTTP JSON plus one Server-Sent Events stream on 127.0.0.1, published to the tailnet by `tailscale serve`, with one token per device.
- **MacBook:** "Relay for Mac" is a SwiftUI app built on a `RelayHostKit` library (models, API client, event stream).

**Tech Stack:** Python 3.9 standard library (sqlite3, http.server), tmux 3.x, the official `claude` CLI, Swift 6 / SwiftUI, Swift Testing.

**Spec:** `docs/superpowers/specs/2026-11-21-relay-host-design.html`, as revised on 25 Nov 2026 (one plan at a time, Transfer all). Sections 4.1–4.5, 5, 6 and 7 apply. Phase 0 results are in `Contracts/results/2.1.330.json`.

## Global Constraints

- Python 3.9 standard library only. `/usr/bin/python3 -B -m unittest discover -s Tests` stays green, and `swift build` (zero warnings) and `swift test` pass.
- Relay never reads, copies or moves sign-in tokens. Plans sign in through `claude auth login --claudeai`.
- The API listens on 127.0.0.1 only. Every request but pairing needs `Authorization: Bearer <device token>`, and tokens are stored hashed.
- No `claude` flag bypasses permission prompts. Approvals go through the PermissionRequest and PreToolUse hooks; if no screen answers within the hold, Claude's own dialog stays in the tmux window.
- One conversation never has two writers. Before restarting a session, Relay confirms the old process is gone by pid and start time.
- Paths:
  - On the mini: host root `~/Library/Application Support/Claude Relay/host`, plans under `~/Library/Application Support/Claude Relay/profiles/<plan>`, shared home `~/.claude`.
  - For development and tests, `RELAY_HOST_ROOT` points at a folder holding `host/`, `relay/` (the store) and `home/`.
- Events are stored, then sent. Each has an increasing `seq`. Screens resume with `Last-Event-ID`.

## Review Focus

1. A prompt is never delivered twice. A retried POST with the same prompt ID is ignored, and a prompt is pasted only into an idle session.
2. A transfer never leaves two `claude` processes on one conversation. If the host crashes partway, a restart finishes the journaled transfer.
3. A permission request nobody answers returns no decision, so Claude's own dialog appears. It is never auto-allowed.
4. An SSE client that reconnects with `Last-Event-ID: N` gets every event after N exactly once.
5. The hook command returns at once for every event except held requests, even when the host is down: the spool is a plain append.

---

## Part C: the host core

### Task C1: Config, store and database

**Files:** Create `Host/__init__.py`, `Host/config.py`, `Host/db.py`; Test `Tests/test_host_db.py`.

**Interfaces:**
- `config.HostConfig(root: Path)` has these fields: `host` (`<root>/host`), `store_root` (`<root>/relay`), `shared_home` (`<root>/home`), `spool`, `requests`, `control`, `db_path`, `overlay`, `socket` (tmux socket name), `api_port` (7788).
  - `config.load()` builds it from `$RELAY_HOST_ROOT`.
  - Without the variable it uses the mini layout: host root under Application Support, `store_root` `~/Library/Application Support/Claude Relay`, shared home `~/.claude`, socket `relay`.
- `db.HostDB(path)` sets up SQLite in WAL mode. It has these tables:
  - `events(seq INTEGER PRIMARY KEY AUTOINCREMENT, t REAL, session TEXT, type TEXT, data TEXT)`
  - `sessions(id PRIMARY KEY, plan, cwd, title, state, created, updated, transcript, model, permission_mode, pid, pid_start, archived)`
  - `plans(id PRIMARY KEY, label, priority, config, usage, status, cooldown_until)`
  - `requests(id PRIMARY KEY, session, kind, data, status, answer, opened, answered)`
  - `prompts(id PRIMARY KEY, session, text, status, created, sent, delivered)`
  - `settings(key PRIMARY KEY, value)`
  - `devices(id PRIMARY KEY, name, token_hash, created, last_seen)`
  - `transfers(id PRIMARY KEY, target, phase, data, started, finished)`
- `HostDB` methods:
  - `add_event(session, type, data) -> int`
  - `events_after(seq, limit=500) -> list[dict]`
  - `last_seq()`
  - upsert and get helpers for each table
  - `setting(key, default)` and `set_setting(key, value)`

- [ ] Tests:
  - `test_events_are_numbered_and_read_back_after_a_seq`
  - `test_settings_round_trip`
  - `test_two_connections_see_each_others_events` (WAL)
  - `test_config_uses_relay_host_root`
- [ ] Implement, run green, commit.

### Task C2: The hook and the overlay

**Files:** Create `Host/hook.py` (run as `/usr/bin/python3 -I Host/hook.py hook|statusline --root <host root>`), `Host/overlay.py`; Test `Tests/test_host_hook.py`.

**Interfaces:**
- The `hook` mode reads the event JSON from stdin, appends `{"t", "event", "data"}` to `spool/<session>.jsonl`, and returns at once. Two kinds wait for an answer:
  - **PermissionRequest:** it writes `requests/<rid>.json` (`rid` is `<session>-<tool_use_id or ms>`) and polls `control/<rid>.decision.json` every 0.2 s for up to `hold_seconds` (default 1500). The answer comes out as `permission_output(behavior, message)`.
  - **PreToolUse for AskUserQuestion and ExitPlanMode:** the same hold, using `question_output` and `plan_output`.
  - These helpers are imported from `Contracts.recorder`. A timeout prints nothing, so Claude's own dialog shows.
- The `statusline` mode appends `{"event": "statusline"}` and prints `<model> · 5h <n>% · 7d <n>%`.
- `overlay.write_overlay(cfg) -> Path` writes `hooks` for SessionStart, UserPromptSubmit, PreToolUse, PermissionRequest, PostToolUse, PostToolUseFailure, Notification, Stop, StopFailure, SubagentStop, PreCompact and SessionEnd, plus `statusLine` and `autoContinueAtUsageLimit: false`.

- [ ] Tests:
  - `test_hook_appends_to_the_sessions_spool_and_returns`
  - `test_a_permission_request_waits_for_its_decision`
  - `test_an_unanswered_request_returns_nothing`
  - `test_a_question_returns_the_answers`
  - `test_statusline_records_rate_limits_and_prints_a_line`
  - `test_overlay_hooks_every_event`
- [ ] Implement, run green, commit.

### Task C3: Ingest: spool to events and session states

**Files:** Create `Host/ingest.py`; Test `Tests/test_host_ingest.py` with fixtures copied from real 2.1.330 hook logs (`Tests/fixtures/host-hooks-2.1.330.jsonl`).

**Interfaces:**
- `Ingest(db, cfg).poll()` reads new spool lines (it keeps byte offsets in `settings`) and new request files. It turns them into events and session states:

| Spool record | Event | State |
|---|---|---|
| SessionStart | `session.state` | idle; also records the transcript path and model |
| UserPromptSubmit | `message.user` and `prompt.status` (delivered, matched by text after stripping the paste wrapper, as C1 found) | running |
| PreToolUse | `tool.started` | |
| PostToolUse / PostToolUseFailure | `tool.finished` | |
| request file | `request.opened` | needs_you |
| Notification | `notice` | |
| Stop | `message.assistant` (`last_assistant_message`) | idle |
| StopFailure | `session.state` with `error` | error |
| SessionEnd | | stopped |
| statusline | `plan.usage` (the session's plan, both windows) | |

- `Ingest.on_limit` is a callback for a StopFailure `rate_limit`, or for usage of 100 or more on the current plan.

- [ ] Tests:
  - `test_a_real_turn_becomes_user_tool_and_assistant_events`
  - `test_states_follow_the_hooks`
  - `test_a_long_paste_matches_its_prompt`
  - `test_statusline_updates_the_plans_usage`
  - `test_a_rate_limit_failure_calls_on_limit`
  - `test_poll_never_reads_a_line_twice`
- [ ] Implement, run green, commit.

### Task C4: Plans

**Files:** Create `Host/plans.py`; Test `Tests/test_host_plans.py`.

**Interfaces:**
- `Plans(db, cfg)` has:
  - `add(plan_id, label) -> Path`, which calls `Store(cfg.store_root, cfg.shared_home).prepare_profile(id)` and gives the plan the lowest priority;
  - `list()`, which returns each plan with its sign-in from `claude auth status --json`: `loggedIn`, `email`, `subscriptionType`, `loginExpiresAt`;
  - `current()` and `set_current(id)`;
  - `next_with_room(exclude) -> id | None`, which skips plans that are limited (a window at 100% that hasn't reset), signed out, or cooling down;
  - `trust(plan_dir, project)`, which seeds `hasTrustDialogAccepted`, as `Contracts.sandbox.seed_trust` does.
- `signin_start(plan_id)` runs `claude auth login --claudeai` in tmux window `login-<plan>` and returns the URL it prints. `signin_code(plan_id, code)` pastes the code. `signin_status(plan_id)` reports the result.

- [ ] Tests:
  - `test_add_creates_a_linked_profile`
  - `test_next_with_room_skips_limited_signed_out_and_cooling`
  - `test_current_plan_round_trips`
  - `test_signin_reads_the_url_from_the_window` (fake `claude` script)
- [ ] Implement, run green, commit.

### Task C5: Sessions and prompt delivery

**Files:** Create `Host/sessions.py`; modify `Contracts/tmux_session.py` (`Tmux(..., session=...)`); Test `Tests/test_host_sessions.py`, using a fake `claude` script that records its arguments and environment and stays up.

**Interfaces:**
- `Sessions(db, cfg, tmux)` has:
  - `create(cwd, plan=None, model=None, permission_mode=None) -> id`, which starts `claude --session-id <uuid> --settings <overlay> …` with `CLAUDE_CONFIG_DIR=<plan dir>` in window `<id>`;
  - `resume(id, plan)`, which runs `claude --resume <id>`;
  - `stop(id) -> bool`, which confirms the process group is gone;
  - `interrupt(id)`, which sends Escape;
  - `terminal(id)`, which captures the pane;
  - `deliver()`, which pastes the oldest queued prompt of each idle session, marks it `sent`, and starts a parked session first.
- `queue_prompt(session, prompt_id, text)` is idempotent: the same ID returns the existing row.

- [ ] Tests:
  - `test_create_runs_claude_under_the_plans_config_dir`
  - `test_a_repeated_prompt_id_is_queued_once`
  - `test_a_prompt_waits_for_idle`
  - `test_a_parked_session_starts_before_its_prompt`
  - `test_stop_confirms_the_process_is_gone`
- [ ] Implement, run green, commit.

### Task C6: Transfer all

**Files:** Create `Host/transfer.py`; Test `Tests/test_host_transfer.py` (fake `claude`).

**Interfaces:** `Transfer(db, cfg, sessions, plans).run(target, reason) -> dict` does the following, writing each step to the `transfers` journal first:
1. Write the journal: target, and each live session's id, state and plan.
2. Stop every `claude` and confirm each is gone.
3. Set the current plan to the target.
4. Resume each session under the target in its window.
5. Queue the continue message ("Continue from where the previous turn stopped. Read the saved conversation and existing tool results before repeating any action.") for each session that was running.
6. Emit `session.moved` for each session, then `notice`.

`recover()` finishes an unfinished journal on start. Automatic transfer is `on_limit`: when `settings.auto_transfer` is on (the default) and a plan has room, it calls `run(next, "limit")`.

- [ ] Tests:
  - `test_transfer_moves_every_session_and_continues_the_running_ones`
  - `test_no_two_processes_run_one_session`
  - `test_recover_finishes_a_half_done_transfer`
  - `test_auto_transfer_picks_the_next_plan_with_room`
  - `test_auto_transfer_off_does_nothing`
- [ ] Implement, run green, commit.

### Task C7: Daemon and CLI

**Files:** Create `Host/daemon.py`, `Host/cli.py` (`python3 -m Host <command>`), `Host/launchagent.py`; Test `Tests/test_host_cli.py`.

**Interfaces:**
- `daemon.run(cfg)`:
  - writes the overlay;
  - starts the tmux server;
  - runs `Transfer.recover()`;
  - loops `ingest.poll()` and `sessions.deliver()` every 0.25 s;
  - serves the API (Task D1) on a thread.
- The CLI has these commands:
  - `serve`;
  - `plans`, `plans add <id> <label>`, `plans login <id>`;
  - `new <dir> [--plan]`;
  - `ls`;
  - `attach <id>`, which runs `tmux -L relay attach -t relay:<id>`;
  - `transfer <plan>`;
  - `pair <device>`, which prints a token;
  - `doctor`;
  - `install`, which writes `~/Library/LaunchAgents/dev.relay.host.plist` (`LimitLoadToSessionType Aqua`, `KeepAlive`, `ProcessType Interactive`) and bootstraps it.

- [ ] Tests:
  - `test_ls_lists_sessions_with_their_states`
  - `test_pair_prints_a_token_and_stores_its_hash`
  - `test_install_writes_an_aqua_only_agent`
  - `test_doctor_reports_signed_out_plans`
- [ ] Implement, run green, commit.

## Part D: the API

### Task D1: HTTP API with SSE

**Files:** Create `Host/api.py`; Test `Tests/test_host_api.py`, against a live server on a random port using `http.client`.

**Interfaces:** These routes, as in design section 4.4:
- `GET /v1/state` returns plans (with usage, status and current), sessions, settings and `lastSeq`.
- `GET /v1/events` is SSE (`id:`, `event:`, `data:`). It resumes from `Last-Event-ID` or `?after=`, sends a `: ping` every 15 s, and polls the database every 0.25 s.
- `GET /v1/sessions/{id}/timeline?before=` returns a page of events.
- `POST /v1/sessions` takes `{cwd, plan?, model?, permissionMode?}`.
- `POST /v1/sessions/{id}/prompts` takes `{id, text}` and returns 202 with the prompt status.
- `POST /v1/sessions/{id}/interrupt`.
- `GET /v1/sessions/{id}/terminal`.
- `POST /v1/transfer` takes `{plan}`.
- `POST /v1/requests/{id}` takes `{behavior: allow|deny, message?}` or `{answers: [...]}`. It writes the decision file.
- `POST /v1/plans` takes `{id, label}` and starts the sign-in, returning `{url}`. `POST /v1/plans/{id}/code` takes `{code}`.
- `POST /v1/settings` takes `{autoTransfer}`.
- `GET /v1/projects` lists folders under the mini's `~/Developer`.
- `GET /v1/doctor`.
- `401` without a valid token.

Tests:
- `test_state_needs_a_token`
- `test_events_resume_after_last_event_id`
- `test_prompt_post_is_idempotent`
- `test_answering_a_request_writes_its_decision`
- `test_transfer_post_runs_a_transfer`
- `test_sse_sends_new_events_live`

- [ ] Write the tests, see them fail, implement, run green, commit.

## Part E: Relay for Mac

### Task E1: RelayHostKit

**Files:** Modify `Package.swift` (targets `RelayHostKit`, `RelayHostKitTests`, executable `RelayForMac`); Create `Sources/RelayHostKit/{Models,APIClient,EventStream,Store}.swift`; Test `Tests/RelayHostKitTests`.

**Interfaces:**
- Codable models matching the JSON above.
- `APIClient(baseURL, token)` has async methods for every route.
- `EventStream` parses SSE (fields `id`, `event`, `data`, and `:` comments), reconnects with `Last-Event-ID`, and backs off.
- `HostStore` (`@MainActor`, Observable) applies events to its sessions, timelines, requests, plans and usage. It queues prompts offline, each with its own UUID, and sends them once.

Tests:
- `sseParserHandlesSplitChunksAndComments`
- `storeAppliesEventsInOrder`
- `promptRetryKeepsItsID`
- `reconnectSendsLastEventID`

- [ ] Write the tests, see them fail, implement, run green, commit.

### Task E2: The app

**Files:** Create `Sources/RelayForMac/*.swift`, `scripts/build-mac-client.sh`.

What the app has:
- **Pairing:** enter the host URL and a token from `relay pair`. The token is stored in the Keychain.
- **Main window:**
  - a sidebar of sessions grouped by project, each with its state tag;
  - a timeline of prompts, replies and folded tool steps, with permission, question and plan cards that answer inline;
  - a composer;
  - a toolbar showing the current plan and each plan's usage, with **Transfer all to…** and the **Transfer at usage limit** switch;
  - **New session**, which picks a project from `/v1/projects`.
- **Notifications** for requests.

Follow the 0.3 design direction: native and quiet, with no decorative cards.

- [ ] Build it, sign it, launch it against a local host, and check every element of section 4.5's list. Commit.

## Part F: on the mini

### Task F1: Deploy and verify

- [ ] Prerequisites, all Charles's: Tailscale signed in on both machines; Remote Login on the mini, or Tailscale SSH.
- [ ] `scripts/deploy-host.sh`:
  - copies the repository to `~/Developer/relay` on the mini (rsync over ssh);
  - runs `python3 -m Host install`;
  - runs `tailscale serve --bg --https=443 http://127.0.0.1:7788`;
  - runs `python3 -m Host doctor`.
- [ ] Sign in each plan from the Mac app (Add plan, then open the URL on the MacBook and paste the code).
- [ ] Pair the MacBook. Then the live check:
  - start a session;
  - prompt it;
  - approve a request;
  - press Transfer all, and see the session continue on the other plan.
