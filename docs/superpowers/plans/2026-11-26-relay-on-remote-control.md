# Relay on Claude's Remote Control: implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task by task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Conversations move to Claude's own apps through Remote Control servers that Relay runs on the mini. Relay keeps the accounts, usage, moves and Claude Code updates, and Relay for Mac becomes a menu bar panel.

**Architecture:** Relay Host supervises one `claude remote-control` per served folder under the current plan, in tmux, with a settings file that only appends to the spool. Ingest adopts the chats those servers start, so the existing transfer journal can carry them to another plan as `--resume … --remote-control` windows. Usage comes from an idle `/usage` probe per plan. A release checker downloads, tests and pins new Claude Code builds. Relay for Mac's chat window is replaced by a `MenuBarExtra` panel.

**Tech stack:** Python 3.9 standard library (Host), tmux 3.3+, Claude Code native binary, Swift 6 / SwiftUI on macOS 26 (Relay for Mac, RelayHostKit), Swift Testing, unittest.

**Spec:** `docs/superpowers/specs/2026-11-26-relay-on-remote-control-design.md` (approved 26 November 2026). Read it before starting. Where this plan and the spec disagree, the spec wins.

## Global Constraints

- Host stays Python 3.9 standard library only (`Host/__init__.py`).
- Every Claude Code launch goes through `Host.plans.claude_command(cfg, plan_dir, args, extra_env)` and the pinned binary from `cfg.claude()`. Never touch `~/.local/bin/claude`.
- Every Remote Control chat runs with `--permission-mode bypassPermissions --settings <cfg.rc_settings>`.
- Server argv, exactly: `["remote-control", "--spawn", <mode>, "--permission-mode", "bypassPermissions", "--settings", <cfg.rc_settings>, "--remote-control-session-name-prefix", <folder name>, "--no-create-session-in-dir"]`.
- `rc-settings.json` never holds a prompt, question or approval: hooks only for SessionStart, UserPromptSubmit, Stop, StopFailure and SessionEnd.
- Moves are by hand only.
- Carry window: 24 hours. Idle close: 3 days. Usage probe: every 30 minutes. Release check: every 6 hours. Blocked-folder retry: 5 minutes.
- Release source: `https://downloads.claude.ai/claude-code-releases`, platform `darwin-arm64`, using `latest`. Never downgrade.
- Copy is plain English, sentence case, and labels have no trailing periods, as in the existing app.
- Tests:
  - Python: `/usr/bin/python3 -m unittest discover -s Tests -p "test_*.py"`
  - Swift: `swift test`
  - Both must be green before every commit.
- Commits end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- Deploy the host:
  1. `GIT_SSH_COMMAND="ssh -o BatchMode=yes -o HostKeyAlias=Charless-Mac-mini.local" git push charlesliu@charless-mac-mini-m6:Developer/relay relay-host-core:refs/remotes/macbook/relay-host-core`
  2. Over SSH on the mini: `git merge --ff-only macbook/relay-host-core && launchctl kickstart -k gui/$(id -u)/dev.relay.host`
- Deploy the app: `scripts/build-mac-client.sh`, then quit the running `.build/Relay for Mac.app` and open the new build.
- When the API shape changes, deploy the app before the host.

## Review Focus

1. **A served folder deleted or renamed on the mini:** the folder shows `error` with "Folder not found". No restart loop. (Task 3)
2. **The mini's Claude app starts serving a Relay folder again mid-run:** the server exits 69 and the folder shows `blocked`. Relay retries every 5 minutes, never in a tight loop. (Task 3)
3. **Move everything to a signed-out or limited account:** refused with a clear message before anything stops. (Task 5)
4. **Two folders with the same name** (`~/Developer/app` and `~/Work/app`): adding the second is refused with a clear message. (Task 2)
5. **The mini restarting mid-chat:** chats active in the last 24 hours come back under the current plan with Remote Control, and older ones don't. (Task 6)

---

## Phase 1: Remote Control servers

### Task 0: Clear the trial off the mini

- [ ] **Step 1:** On the mini, stop the trial windows. They hold the relay folder, and the moved trial chat is still running:
  ```bash
  tmux -L relay kill-window -t rc-trial-relay
  tmux -L relay kill-window -t rc-trial-resume
  pgrep -f "remote-control --remote-control-session-name-prefix Relay trial" || echo stopped
  ```
  Expected: `stopped`.

### Task 1: Remote Control settings file

**Files:**
- Modify: `Host/config.py`, adding the properties `rc_settings`, `check_root` and `releases`
- Modify: `Host/overlay.py`, adding `RC_HOOK_EVENTS`, `rc_settings(cfg) -> dict` and `write_rc_settings(cfg) -> Path`
- Modify: `Host/daemon.py`, where `HostApp.startup()` also calls `write_rc_settings`
- Test: `Tests/test_host_overlay.py`. Create it if it doesn't exist, using the setup style of `Tests/test_host_plans.py`.

**Interfaces:**
- Produces:
  - `HostConfig.rc_settings: Path`, which is `self.host / "rc-settings.json"`
  - `HostConfig.check_root: Path`, which is `self.host / "check"`
  - `HostConfig.releases: Path`, which is `self.host / "claude"`
  - `write_rc_settings(cfg) -> Path`

- [ ] **Step 1: The failing test.**
  ```python
  def test_remote_control_settings_never_hold_a_prompt(self):
      data = overlay.rc_settings(self.cfg)
      self.assertEqual(set(data["hooks"]), {"SessionStart", "UserPromptSubmit", "Stop", "StopFailure", "SessionEnd"})
      self.assertTrue(all(g["hooks"][0]["timeout"] == overlay.QUICK_TIMEOUT for gs in data["hooks"].values() for g in gs))
      self.assertEqual(data["statusLine"], overlay.overlay(self.cfg)["statusLine"])
      self.assertIs(data["skipDangerousModePermissionPrompt"], True)
      self.assertIs(data["autoContinueAtUsageLimit"], False)
      path = overlay.write_rc_settings(self.cfg)
      self.assertEqual((path, json.loads(path.read_text())), (self.cfg.rc_settings, data))
  ```
- [ ] **Step 2: Watch it fail.** Run `/usr/bin/python3 -m unittest Tests.test_host_overlay -v`. Expected: an `AttributeError` for `rc_settings`.
- [ ] **Step 3: Implement it.** Reuse `hook_command(cfg, "hook")`. Write the file with `atomic_json`, mode 0644.
- [ ] **Step 4: Watch it pass.** Run the same command.
- [ ] **Step 5: Commit** with "Relay Host: settings for Remote Control chats".

### Task 2: Served folders

**Files:**
- Modify: `Host/db.py`. Add `CREATE TABLE IF NOT EXISTS folders(name TEXT PRIMARY KEY, path TEXT NOT NULL UNIQUE, spawn TEXT NOT NULL DEFAULT 'same-dir', added REAL)` to the schema, and add `("remote", "TEXT")` to `ADDED_COLUMNS["sessions"]`.
- Create: `Host/folders.py`
- Test: `Tests/test_host_folders.py`

**Interfaces:**
- Produces:
  - `SPAWN_MODES = ("same-dir", "worktree")` and `DEFAULT_FOLDERS = ("pathlete", "humanpost", "gleam", "claude-editing", "relay")`
  - `class Folders(db: HostDB, cfg: HostConfig)`
  - `.rows() -> list[dict]`, sorted by name
  - `.get(name) -> Optional[dict]`
  - `.add(path: str, spawn: str = "same-dir") -> dict`
  - `.remove(name: str) -> None`
  - `.seed() -> list[str]`
  - Each row's name is the folder's basename.

- [ ] **Step 1: The failing tests.**
  ```python
  def test_add_and_remove_a_folder(self):
      (self.cfg.projects_root / "pathlete").mkdir(parents=True)
      row = self.folders.add(str(self.cfg.projects_root / "pathlete"))
      self.assertEqual((row["name"], row["spawn"]), ("pathlete", "same-dir"))
      self.assertEqual([r["name"] for r in self.folders.rows()], ["pathlete"])
      self.folders.remove("pathlete")
      self.assertEqual(self.folders.rows(), [])

  def test_add_refuses_what_it_cant_serve(self):
      with self.assertRaises(HostError) as missing:
          self.folders.add("/nope/app")
      self.assertEqual(missing.exception.status, 400)
      for parent in ("a", "b"):
          (self.cfg.test_tmp / parent / "app").mkdir(parents=True)
      self.folders.add(str(self.cfg.test_tmp / "a" / "app"))
      with self.assertRaises(HostError) as taken:   # Review Focus 4
          self.folders.add(str(self.cfg.test_tmp / "b" / "app"))
      self.assertEqual(taken.exception.status, 409)
      self.assertIn("already serves a folder named app", str(taken.exception))
      with self.assertRaises(HostError):
          self.folders.add(str(self.cfg.test_tmp / "a" / "app"), spawn="bogus")

  def test_seed_adds_the_default_folders_that_exist_once(self):
      for name in ("pathlete", "relay"):
          (self.cfg.projects_root / name).mkdir(parents=True)
      self.assertEqual(self.folders.seed(), ["pathlete", "relay"])
      self.folders.remove("relay")
      self.assertEqual(self.folders.seed(), [])   # seeding happens once
  ```
- [ ] **Step 2: Watch them fail.** Expected: `ModuleNotFoundError: Host.folders`.
- [ ] **Step 3: Implement `Host/folders.py`.**
  - Seeding runs once, guarded by the `folders_seeded` setting. It adds the `DEFAULT_FOLDERS` that exist under `cfg.projects_root`.
  - Paths are resolved with `Path.resolve()`.
  - Errors are `HostError`s with plain-sentence messages: 400 "There's no folder at <path>.", 409 "Relay already serves a folder named <name>.", and 400 for an unknown spawn mode.
- [ ] **Step 4: Watch them pass.** Also run `Tests.test_host_db` to check the migration still applies.
- [ ] **Step 5: Commit** with "Relay Host: the folders Relay serves".

### Task 3: Supervised servers

**Files:**
- Create: `Host/servers.py`
- Modify: `Tests/host_fakes.py`. Teach `FAKE_CLAUDE` the `remote-control` mode. Before the `--settings` line, when `args[:1] == ["remote-control"]`, log `rc-start` on every invocation and `rc-stop` on SIGTERM or SIGINT, then:
  - If the folder's basename is in the fake mode's `rc_served_by_app`, print "Error: This folder is already served by the Claude app on this device. Turn Remote Control off for it there first." and exit 69.
  - If `rc-enabled` is missing from `CLAUDE_CONFIG_DIR`, print "Enable Remote Control? (y/n)", read a line, and create the marker when it's `y`.
  - Otherwise log `rc-server`, print "·✔︎· Connected · <basename>" and "https://claude.ai/code?environment=env_fake<basename>", then sleep until SIGTERM or SIGINT, and exit 0.
- Test: `Tests/test_host_servers.py`, with tmux required, as in `Tests/test_host_transfer.py`.

**Interfaces:**
- Consumes: `Folders`, `write_rc_settings`, `claude_command`, `HostTmux`.
- Produces:
  - `class Servers(db, cfg, tmux, plans, folders)`
  - `.window(name) -> str`, which is `"rc-" + name`
  - `.argv(folder: dict, plan_id: str) -> list`, built through `claude_command` with the argv from Global Constraints
  - `.start_all(plan_id: str) -> None`
  - `.stop_all(timeout: float = 10.0) -> list[str]`, the names that wouldn't stop
  - `.check(now: Optional[float] = None) -> list[dict]`, the folders whose state changed. Each change is also emitted as a `folder.state` event `{"folder": FolderState}`.
  - `.states() -> list[dict]`, where FolderState is `{"name", "path", "spawn", "state", "url", "detail"}` and state is one of `starting | serving | blocked | stopped | error`
  - Constants: `RESTART_BACKOFF = (1.0, 5.0, 30.0, 120.0, 300.0)` and `BLOCKED_RETRY = 300.0`

- [ ] **Step 1: The failing tests.**
  ```python
  def test_a_server_serves_its_folder_after_enabling_remote_control_once(self):
      self.servers.start_all("a")
      states = self.wait(lambda: self.state("pathlete") == "serving")
      self.assertEqual(self.servers.states()[0]["url"], "https://claude.ai/code?environment=env_fakepathlete")
      (call,) = host_fakes.calls(self.cfg, "rc-server")
      self.assertEqual(call["argv"][:2], ["remote-control", "--spawn"])
      self.assertIn("--no-create-session-in-dir", call["argv"])
      self.assertEqual(call["argv"][call["argv"].index("--permission-mode") + 1], "bypassPermissions")
      self.assertEqual(call["env"]["CLAUDE_CONFIG_DIR"], str(self.cfg.plan_dir("a")))

  def test_a_folder_the_claude_app_serves_is_blocked_and_retried_slowly(self):   # Review Focus 2
      host_fakes.set_mode(self.cfg, rc_served_by_app=["pathlete"])
      self.servers.start_all("a")
      self.wait(lambda: self.state("pathlete") == "blocked")
      self.assertIn("Turn Remote Control off for pathlete in the Claude app", self.detail("pathlete"))
      starts = len(host_fakes.calls(self.cfg, "rc-start"))   # the fake logs each start attempt as rc-start
      self.servers.check(now=time.time() + 60)
      self.assertEqual(len(host_fakes.calls(self.cfg, "rc-start")), starts)       # not before 5 minutes
      host_fakes.set_mode(self.cfg)
      self.servers.check(now=time.time() + 301)
      self.wait(lambda: self.state("pathlete") == "serving")

  def test_a_server_that_exits_comes_back_with_backoff(self): ...   # kill the server pid, then: check() restarts it after 1 s, not before
  def test_a_missing_folder_is_an_error_not_a_loop(self): ...       # Review Focus 1: rmdir, then detail "Folder not found", no rc-start call
  def test_stop_all_waits_for_each_server_to_exit(self): ...        # stop_all() == [], no live rc-* windows, states "stopped"
  ```
- [ ] **Step 2: Watch them fail.**
- [ ] **Step 3: Implement `Host/servers.py`.**
  - `check()` reads each window's screen with `tmux.capture`.
  - "Enable Remote Control? (y/n)" gets `send_keys(window, "y", "Enter")`. Charles opted in.
  - "Connected · " plus the `environment=` URL means `serving`.
  - A dead pane whose last screen says "already served by the Claude app" means `blocked`.
  - "already served by a terminal" means waiting for Relay's own old pid to exit, then retrying.
  - Any other dead pane restarts on `RESTART_BACKOFF`.
  - `stop_all` sends `C-c`, waits for the pane pid to exit, then kills the window.
  - State lives in memory; the daemon is the only writer.
- [ ] **Step 4: Watch them pass.**
- [ ] **Step 5: Commit** with "Relay Host: Remote Control servers for each folder".

### Task 4: Wire servers into the daemon, and adopt their chats

**Files:**
- Modify: `Host/daemon.py`.
  - `HostApp` builds `self.folders` and `self.servers`.
  - `startup()` writes `rc-settings`, calls `folders.seed()` and calls `servers.start_all(current plan)`.
  - `tick()` calls `servers.check()` every `CHECK_SECONDS`.
  - `run()` shutdown leaves the servers running, the way tmux sessions survive host restarts.
- Modify: `Host/ingest.py`. A SessionStart with no `relay`, from a known plan's `config`, adopts the chat: a sessions row with `id = session_id`, `plan`, `cwd`, `transcript`, `state "idle"`, `created`/`updated = t` and `remote "server"`. Later hooks then reach the existing handlers.
- Modify: `Host/api.py`. `GET /v1/state` gains `"folders": app.servers.states()`. Add `POST /v1/folders {path, spawn?}`, which returns `201 {"folder": FolderState}` and starts that server, and `DELETE /v1/folders/{name}`, which stops it and returns `200 {}`.
- Modify: `docs/superpowers/specs/2026-11-25-relay-host-api.md`: the folders rows and the `folder.state` event.
- Test: `Tests/test_host_ingest.py`, `Tests/test_host_api.py`

- [ ] **Step 1: The failing tests.**
  ```python
  # test_host_ingest.py: add spool_raw(name, records), next to spool(), to append records as-is to cfg.spool / f"{name}.jsonl"
  def test_a_chat_a_server_started_is_adopted(self):
      t = 1795269000.0
      self.spool_raw("chat-1", [{"t": t, "event": "SessionStart", "relay": None, "config": self.plan_a,
                                 "data": {"session_id": "chat-1", "cwd": "/Users/charles/Developer/relay",
                                          "transcript_path": "/x/chat-1.jsonl", "source": "startup"}}])
      self.ingest.poll()
      row = self.db.get("sessions", "chat-1")
      self.assertEqual((row["plan"], row["remote"], row["state"], row["cwd"]), ("a", "server", "idle", "/Users/charles/Developer/relay"))
      self.spool_raw("chat-1", [{"t": t + 1, "event": "UserPromptSubmit", "relay": None, "config": self.plan_a,
                                 "data": {"session_id": "chat-1", "prompt": "hi"}}])
      self.ingest.poll()
      self.assertEqual(self.db.get("sessions", "chat-1")["state"], "running")
  # test_host_api.py: state has "folders"; POST /v1/folders → 201 with name; DELETE → 200; DELETE unknown → 404
  ```
- [ ] **Step 2: Watch them fail.** Then implement, and watch them pass.
- [ ] **Step 3: Deploy the host. Live check on the mini:**
  - `tmux -L relay list-windows` shows `rc-*` windows.
  - `GET /v1/state` folders: gleam and relay are `serving`; pathlete, humanpost and claude-editing are `blocked` by the Claude app.
  - Tell Charles which folders to turn off in the mini's Claude app, and confirm they go `serving` within 5 minutes.
- [ ] **Step 4: Commit** with "Relay Host: servers start with the host, and their chats are adopted".

## Phase 2: Moves

### Task 5: Move everything with servers and Remote Control chats

**Files:**
- Modify: `Host/sessions.py`. Add `REMOTE_PERMISSION = "bypassPermissions"` and `resume_remote(sid: str, plan_id: str) -> None`.
  - It launches `--resume <claude id> --remote-control --permission-mode bypassPermissions --settings <cfg.rc_settings>`, with `RELAY_SESSION=sid`, in window `sid` and the row's cwd.
  - It sets `remote "window"`, `plan` and `state "starting"`.
  - `resume(sid)` routes to it when the row has `remote` set.
- Modify: `Host/transfer.py`.
  - `Transfer(db, cfg, sessions, plans, servers=None, sync=None)`.
  - `begin` refuses a target that isn't `ok`, before anything stops: 409 "<label> is signed out." or "<label> has no room until <time>."
  - Entries also carry remote chats that are live and updated within `CARRY_SECONDS = 24 * 3600`. Each entry records its `remote`.
  - `finish` calls `servers.stop_all()` before stopping sessions, and `servers.start_all(target)` after `set_current`.
  - Remote entries resume through `resume_remote`. Mid-turn ones get `CONTINUE`, as today.
- Modify: `Host/daemon.py`, so `Transfer` receives the servers.
- Modify: `Tests/host_fakes.py`. `FAKE_CLAUDE` accepts `--remote-control` and prints "/remote-control is active · Continue here, on your phone, or at https://claude.ai/code/session_fake".
- Test: `Tests/test_host_transfer.py`

- [ ] **Step 1: The failing tests.**
  ```python
  def test_a_move_restarts_the_servers_and_carries_recent_chats(self):
      # servers serving on a; chat "recent" adopted (remote "server", updated 1 h ago); chat "old" updated 2 days ago
      result = self.transfer.run("b")
      self.assertEqual(result["phase"], "done")
      self.assertEqual(host_fakes.calls(self.cfg, "rc-server")[-1]["env"]["CLAUDE_CONFIG_DIR"], str(self.cfg.plan_dir("b")))
      (launch,) = [c for c in host_fakes.calls(self.cfg, "session") if c["argv"][:2] == ["--resume", "recent"]]
      self.assertIn("--remote-control", launch["argv"])
      self.assertEqual(launch["argv"][launch["argv"].index("--permission-mode") + 1], "bypassPermissions")
      self.assertEqual(self.db.get("sessions", "recent")["remote"], "window")
      self.assertFalse([c for c in host_fakes.calls(self.cfg, "session") if "old" in c["argv"]])

  def test_a_move_to_a_plan_without_room_stops_nothing(self):   # Review Focus 3
      host_fakes.sign_in(self.cfg, "b", loggedIn=False); self.plans.refresh()
      with self.assertRaises(HostError) as refused:
          self.transfer.run("b")
      self.assertIn("signed out", str(refused.exception))
      self.assertEqual(host_fakes.calls(self.cfg, "rc-stop"), [])   # the fake logs SIGTERM/SIGINT as rc-stop
  ```
  Plus: a remote chat that was mid-turn gets exactly one `CONTINUE` prompt after the move.
- [ ] **Step 2: Watch them fail.** Then implement, and watch them pass. The full suite must also pass: existing transfer tests keep their behaviour for tmux sessions.
- [ ] **Step 3: Commit** with "Relay Host: a move restarts the servers and carries recent Remote Control chats".

### Task 6: Chat windows: idle close, revive after a restart, relaunch

**Files:**
- Modify: `Host/sessions.py`. Add:
  - `IDLE_CLOSE_SECONDS = 3 * 86400` and `REVIVE_SECONDS = 24 * 3600`
  - `close_idle(now: Optional[float] = None) -> list[str]`, which closes `remote "window"` chats whose `updated` is older than 3 days. The rows become `parked`.
  - `revive(now: Optional[float] = None) -> list[str]`, which resumes remote chats updated within 24 hours whose program isn't running, under the current plan.
- Modify: `Host/transfer.py`. Add `relaunch(reason: str = "update") -> dict`: the same journal with `target = current`, skipping the switch. `begin` gets `relaunch: bool = False` so `source == target` is allowed for it.
- Modify: `Host/daemon.py`. `startup()` calls `sessions.revive()` after `servers.start_all`. `tick()` calls `close_idle()` every `REFRESH_SECONDS`.
- Test: `Tests/test_host_sessions.py`, `Tests/test_host_transfer.py`

- [ ] **Step 1: The failing tests.**
  - `test_close_idle_closes_only_windows_idle_three_days`
  - `test_revive_brings_back_only_chats_from_the_last_day`, for Review Focus 5. It fakes a host restart by killing the window, then calls `revive()`. The chat updated 2 hours ago is relaunched with `--remote-control`, and the one updated 30 hours ago isn't.
  - `test_relaunch_restarts_servers_and_resumes_chats_on_the_same_plan`
- [ ] **Step 2: Watch them fail.** Then implement, and watch them pass.
- [ ] **Step 3: Deploy the host. Live check:**
  - Start a chat from Charles's Claude app in relay. Move everything to c597liu.
  - The chat continues in c597liu's app, and gleam and relay serve under c597liu.
  - Move back.
- [ ] **Step 4: Commit** with "Relay Host: Remote Control chats are closed when idle and come back after a restart".

## Phase 3: Usage

### Task 7: Usage from `/usage`

**Files:**
- Create: `Host/usage_probe.py`, with:
  - `USAGE_SECONDS = 1800.0`
  - `parse_usage(screen: str, now: float) -> Optional[dict]`
  - `class UsageProbe(db, cfg, tmux, plans)` with `.tick(now: Optional[float] = None) -> list[str]`, which returns the plan ids it read
- Fixture (already in the repo): `Tests/fixtures/usage-2.1.330.txt`. It's the real 2.1.330 `/usage` panel, numbers changed. It has "Current week (all models) … 42% used", "Resets Nov 26 at 2pm (America/New_York)" and no "Current session" block.
- Modify: `Tests/host_fakes.py`. `FAKE_CLAUDE` answers the typed text `/usage` by printing the fixture's text.
- Modify: `Host/daemon.py`. `tick()` calls `usage.tick()`, which runs each plan when its 30 minutes are due.
- Test: `Tests/test_host_usage_probe.py`

**Interfaces:**
- Produces a usage object of the same shape ingest stores: `{"fiveHour": {"usedPercentage": float, "resetsAt": float} | None, "sevenDay": {...} | None, "observedAt": float}`. Map "Current session" to `fiveHour` and "Current week (all models)" to `sevenDay`. Ignore other blocks.

- [ ] **Step 1: The failing tests.**
  ```python
  def test_the_usage_panel_reads_the_weekly_window(self):
      now = datetime(2026, 11, 26, 7, 0, tzinfo=ZoneInfo("America/New_York")).timestamp()
      usage = usage_probe.parse_usage(FIXTURE.read_text(), now)
      self.assertEqual(usage["sevenDay"], {"usedPercentage": 42.0, "resetsAt": datetime(2026, 11, 26, 14, 0, tzinfo=ZoneInfo("America/New_York")).timestamp()})
      self.assertIsNone(usage["fiveHour"])

  def test_a_session_window_and_a_reset_in_the_next_year(self):
      screen = "  Current session\n  ███ 12% used\n  Resets 7:30pm (America/New_York)\n\n  Current week (all models)\n  █ 3% used\n  Resets Jan 2 at 9am (America/New_York)\n"
      now = datetime(2026, 12, 31, 20, 0, tzinfo=ZoneInfo("America/New_York")).timestamp()
      usage = usage_probe.parse_usage(screen, now)
      self.assertEqual(usage["fiveHour"]["usedPercentage"], 12.0)   # 7:30pm already passed today, so tomorrow
      self.assertEqual(datetime.fromtimestamp(usage["fiveHour"]["resetsAt"], ZoneInfo("America/New_York")).date(), date(2027, 1, 1))
      self.assertEqual(datetime.fromtimestamp(usage["sevenDay"]["resetsAt"], ZoneInfo("America/New_York")).year, 2027)

  def test_unreadable_screens_change_nothing(self):
      self.assertIsNone(usage_probe.parse_usage("Loading…", 0.0))

  def test_the_probe_reads_each_signed_in_plan_on_its_own_schedule(self): ...   # tick() stores usage for a and b, emits plan.usage, and a second tick within 30 min reads nothing
  ```
- [ ] **Step 2: Watch them fail.** Then implement, and watch them pass.
  - Each plan gets one idle window, `usage-<plan>`: plain `claude` under the plan in `cfg.check_root`, no Remote Control, created and trusted on first use.
  - The probe types `/usage` and Enter, waits up to 10 s for "% used", captures the screen, and presses Escape.
  - It keeps `limitedUntil` when it stores.
  - It skips a plan that's signed out.
- [ ] **Step 3: Live check.** Deploy, and both plans show 7-day numbers in `GET /v1/state` within a minute of start.
- [ ] **Step 4: Commit** with "Relay Host: usage from /usage for every plan".

## Phase 4: Menu bar panel

### Task 8: RelayHostKit: folders, and the pairing rule

**Files:**
- Modify: `Sources/RelayHostKit/Models.swift`.
  - Add `ServedFolder: Codable, Hashable, Sendable, Identifiable`, with `name`, `path`, `spawn`, `state` (String) and optional `url` and `detail`.
  - `HostState` gains `folders: [ServedFolder]`, decoded as `[]` when absent.
  - `EventData` gains `.folderState(ServedFolder)` from `folder.state`, with the payload `{"folder": …}`.
- Modify: `Sources/RelayHostKit/APIClient.swift`. Add `addFolder(path: String, spawn: String? = nil) async throws -> ServedFolder` and `removeFolder(name: String) async throws`.
- Modify: `Sources/RelayHostKit/Store.swift`. Add `public private(set) var folders: [ServedFolder]`, applying the event and the load, plus `addFolder(path:)` and `removeFolder(name:)`, which upsert or remove optimistically and report failures through `problem`.
- Create: `Sources/RelayHostKit/Pairing.swift` with `public enum PairingPolicy { public static func tokenToForget(previous: URL?, new: URL, fromEnvironment: Bool) -> URL? }`. It returns `previous` only when it differs from `new` and `fromEnvironment` is false.
- Test: `Tests/RelayHostKitTests/ModelDecodingTests.swift`, `HostStoreTests.swift`, `APIClientTests.swift`, and a new `PairingTests.swift`.

- [ ] **Step 1: The failing tests.**
  - `foldersDecodeAndUpdateFromEvents`
  - `addFolderPostsThePathAndShowsItAtOnce`
  - `aPairingFromTheEnvironmentNeverForgetsAnotherHostsToken`:
    ```swift
    #expect(PairingPolicy.tokenToForget(previous: mini, new: mock, fromEnvironment: true) == nil)
    #expect(PairingPolicy.tokenToForget(previous: mini, new: mock, fromEnvironment: false) == mini)
    #expect(PairingPolicy.tokenToForget(previous: mini, new: mini, fromEnvironment: false) == nil)
    ```
- [ ] **Step 2: Watch them fail.** Then implement, and watch `swift test` pass.
- [ ] **Step 3: Commit** with "RelayHostKit: served folders, and pairing that never forgets another host".

### Task 9: Relay for Mac becomes a menu bar panel

**Files:**
- Modify: `Sources/RelayForMac/RelayForMacApp.swift`.
  - Replace the main `WindowGroup` with `MenuBarExtra("Relay", systemImage: …) { AccountsPanel(model: model) }.menuBarExtraStyle(.window)`.
  - Keep the `Settings` scene.
  - Keep the pairing and Add Plan sheets, opened from the panel.
- Create: `Sources/RelayForMac/AccountsPanel.swift`, about 360 points wide, with three sections:
  - Accounts: reuse the rows from `PlansView.swift`, with usage bars, Current, Move everything here and Add plan….
  - Folders: each with a status dot and state line, Open in Claude when there's a `url`, a remove action, and Add folder… picking from `store.projects()`.
  - Claude Code: `host.claudeVersion` for now; Task 13 adds the update line.
  - The connection state and Pair Again go at the foot.
- Modify: `Sources/RelayForMac/AppModel.swift`. `pair(host:token:fromEnvironment:)` uses `PairingPolicy.tokenToForget`, and `pairFromEnvironment` passes `true`.
- Modify: `scripts/build-mac-client.sh`. Set `LSUIElement = true` in the Info.plist, so there's no Dock icon.
- Leave the chat views in place but unreferenced. Task 14 deletes them.

- [ ] **Step 1:** `swift build` passes, and `swift test` still passes.
- [ ] **Step 2: Live check with LCU.**
  - The menu bar icon opens the panel.
  - Both accounts show usage.
  - Folders show `serving`, and Open in Claude opens the environment URL.
  - Add folder adds a project, and its state turns `serving`.
  - No Dock icon appears.
  - Screenshot it for Charles.
- [ ] **Step 3: Deploy the app.**
- [ ] **Step 4: Commit** with "Relay for Mac: a menu bar panel for accounts, folders and Claude Code".

## Phase 5: Claude Code updates

### Task 10: Find, download and verify a release

**Files:**
- Create: `Host/releases.py`, with:
  - `BASE = "https://downloads.claude.ai/claude-code-releases"` and `PLATFORM = "darwin-arm64"`
  - `newer(a: str, b: str) -> bool`, comparing numerically
  - `latest(fetch=fetch_bytes) -> str`
  - `download(version: str, root: Path, fetch=fetch_bytes, run=subprocess.run) -> Path`, which writes `root/<version>/claude`
  - `prune(root: Path, keep: set[str]) -> list[str]`
- Test: `Tests/test_host_releases.py`, with a fake `fetch` mapping URL to bytes.

- [ ] **Step 1: The failing tests.**
  - `test_newer_compares_numbers_not_text`: `newer("2.1.330", "2.1.99")` is True, and `newer("2.1.326", "2.1.330")` is False.
  - `test_download_checks_the_manifest_checksum_and_size`: a good payload lands with mode 0755. A tampered payload raises `HostError` "The download didn't match Claude's checksum." and leaves nothing on disk.
  - `test_download_checks_the_binary_reports_its_version`: `--version` must start with the version.
  - `test_prune_keeps_only_the_named_versions`
- [ ] **Step 2: Watch them fail.** Then implement, and watch them pass. Commit with "Relay Host: download and verify Claude Code releases".

### Task 11: The release test

**Files:**
- Create: `Host/release_check.py`, with:
  - `CheckResult = NamedTuple("CheckResult", [("passed", bool), ("step", Optional[str]), ("detail", str)])`
  - `class ReleaseCheck(cfg, tmux, plans)` with `.run(binary: str, plan_id: str) -> CheckResult`
  - The steps, in order: `"server"`, `"chat"`, `"move"` (only with another signed-in plan that has room) and `"usage"`.
- Modify: `Tests/host_fakes.py`.
  - The fake mode `rc_never_connects` makes the remote-control server print nothing after the enable step.
  - The fake mode `no_statusline` makes a session skip its status line.
- Test: `Tests/test_host_release_check.py`

- [ ] **Step 1: The failing tests.**
  - `test_a_good_build_passes_every_step`
  - `test_a_server_that_never_connects_fails_at_server`, giving `CheckResult(False, "server", …)` within the 60 s limit, faked down with a short timeout argument
  - `test_a_chat_without_usage_fails_at_chat`
  - `test_the_move_step_is_skipped_with_one_plan`
  - `test_the_check_leaves_no_windows_behind`
- [ ] **Step 2: Watch them fail.** Then implement, and watch them pass.
  - All work happens in `cfg.check_root`, with windows named `check-*`, which are always killed in a `finally`.
  - Chats use `--model haiku`, and their name prefix is "Relay release check".
- [ ] **Step 3: Commit** with "Relay Host: the release test".

### Task 12: Pin, schedule and report

**Files:**
- Create: `Host/updater.py`, with:
  - `CHECK_SECONDS = 6 * 3600`
  - `class Updater(db, cfg, plans, transfer, check: ReleaseCheck, fetch=fetch_bytes)`
  - `.tick(now: Optional[float] = None) -> Optional[dict]` and `.use(version: str) -> None`
- Modify: `Host/daemon.py`.
  - At start, if the `claude_bin` setting names an executable, set `cfg.claude_bin` to it.
  - `tick()` calls `updater.tick()`.
  - `GET /v1/state` gains `"claude": {"version", "candidate", "checkedAt", "result", "step", "detail"}`, and a `claude.status` event fires when it changes.
- Modify: `Host/cli.py`. Add `claude use <version>` and `claude check`.
- Modify: `docs/superpowers/specs/2026-11-25-relay-host-api.md`: the `claude` object and the event.
- Test: `Tests/test_host_updater.py`

- [ ] **Step 1: The failing tests.**
  - `test_a_newer_release_that_passes_is_pinned_and_servers_relaunch`: the `claude_bin` and `claude_version` settings change, `cfg.claude()` returns the new path, and `transfer.relaunch` is called once, after no chat is mid-turn.
  - `test_a_failed_release_is_reported_and_not_pinned`
  - `test_no_check_while_the_current_plan_is_limited`
  - `test_never_downgrades`
  - `test_use_switches_back_to_a_kept_version`
  - `test_only_the_current_and_previous_versions_stay_on_disk`
- [ ] **Step 2: Watch them fail.** Then implement, and watch them pass.
- [ ] **Step 3: Live check.** On the mini, run `python3 -m Host claude check` against `latest`.
  - It's 2.1.332 or newer, so it should pass and pin.
  - Folders relaunch, and Charles's chats continue.
- [ ] **Step 4: Commit** with "Relay Host: test, pin and roll out new Claude Code releases".

### Task 13: Show updates in the panel

**Files:**
- Modify: RelayHostKit. Add `ClaudeStatus` (decoded from `claude`, optional) and the `.claudeStatus` event. The store keeps `claude`.
- Modify: `AccountsPanel.swift`, which shows:
  - "Claude Code 2.1.332" with the last check time.
  - "2.1.340 didn't pass Relay's checks: <step>" when the last result is a failure.
- Test: `ModelDecodingTests` and `HostStoreTests`, for decoding and the event.
- [ ] Watch the tests fail, implement, and watch them pass. Run an LCU check of the panel, deploy the app, and commit with "Relay for Mac: Claude Code updates in the panel".

## Phase 6: Cleanup

### Task 14: Remove the chat-only code

- [ ] **Step 1: Host.**
  - Delete:
    - the API routes for prompts, timeline, interrupt, terminal, request answers, and session create and resume
    - `Host/imports.py` and `Host/claude_app.py`, with the importer calls in `daemon.py`
    - their tests: `Tests/test_host_claude_app.py`, and the importer and API tests for removed routes
  - Keep `Sessions.resume` for the CLI and moves.
- [ ] **Step 2: Mac.**
  - Delete `SidebarView.swift`, `SessionDetailView.swift`, `TimelineViews.swift`, `MarkdownView.swift`, `Notifier.swift` (if only requests used it) and the New Session sheet.
  - Delete from RelayHostKit: `SessionList.swift`, `Timeline.swift`, `WorkBlocks.swift`, `Markdown.swift`, `Outbox.swift`, and the store's session and timeline code.
  - Delete their tests.
  - `scripts/mock-host.py` keeps only what the panel uses.
- [ ] **Step 3: Docs.**
  - Rewrite `docs/superpowers/specs/2026-11-25-relay-host-api.md` to the remaining contract.
  - Add an iteration-log entry to the Relay for Mac design saying the chat window was replaced by the menu bar panel.
- [ ] **Step 4:** Both suites pass, `swift build` is clean, both are deployed, and the panel live check from Task 9 passes again.
- [ ] **Step 5: Commit** with "Relay Host and Relay for Mac: remove the chat window and what only it used".
